"""TILO breathing-guidance experiment dashboard backend.

The implementation intentionally leaves the supplied BioSync executable intact.
BioSync owns the raw E4/Zephyr recording; this process tails its CSV files, marks
baseline/test intervals, controls the Dynamixel, and writes a synchronized log.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import math
import os
import re
import subprocess
import threading
import time
import webbrowser
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from datetime import datetime
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import numpy as np
from scipy.signal import butter, filtfilt, find_peaks
import websockets

try:
    from dynamixel_sdk import COMM_SUCCESS, PacketHandler, PortHandler
except ImportError:  # simulation remains available without the SDK
    COMM_SUCCESS = 0
    PacketHandler = PortHandler = None


PROTOCOL_VERSION = 2.0
BAUDRATE = 1_000_000
ADDR_OPERATING_MODE = 11
ADDR_TORQUE_ENABLE = 64
ADDR_PROFILE_ACCELERATION = 108
ADDR_PROFILE_VELOCITY = 112
ADDR_GOAL_POSITION = 116
ADDR_PRESENT_POSITION = 132
EXTENDED_POSITION_MODE = 4
TORQUE_ENABLE = 1
TORQUE_DISABLE = 0
PULSES_PER_DEGREE = 11.378
INSPIRATION_FRACTION = 0.458  # split used in the supplied Blender trajectory
VALID_CONDITIONS = {"Static", "Light", "Motion", "Light+Motion"}


def iso_now() -> str:
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


def safe_name(value: str) -> str:
    cleaned = re.sub(r"[^0-9A-Za-z가-힣_.-]+", "_", value.strip())
    return cleaned.strip("._") or "participant"


def blender_waveform_normalized(t_norm: float) -> float:
    """Exact Fourier trajectory from the supplied TILO controller."""
    t = float(np.clip(t_norm, 0.0, 1.0)) * 10.0
    w = math.pi / 5.0
    theta = -30.874088
    theta += 28.399587 * math.cos(w * t) - 14.349339 * math.sin(w * t)
    theta += 0.189372 * math.cos(2 * w * t) + 2.217746 * math.sin(2 * w * t)
    theta += 1.718131 * math.cos(3 * w * t) + 0.141681 * math.sin(3 * w * t)
    theta += -0.036796 * math.cos(4 * w * t) + 0.534673 * math.sin(4 * w * t)
    theta += 0.384801 * math.cos(5 * w * t) + 0.052438 * math.sin(5 * w * t)
    return float(np.clip((theta + 65.0) / 65.0, 0.0, 1.0))


def target_from_baseline(baseline_rr: float, direction: str, percent: float) -> tuple[float, float]:
    """Apply percent to respiratory *rate*, then return rate and period."""
    if not (1.0 <= baseline_rr <= 60.0):
        raise ValueError("baseline RR must be between 1 and 60 breaths/min")
    if not (0.0 <= percent < 95.0):
        raise ValueError("percent must be between 0 and 95")
    factor = 1.0 - percent / 100.0 if direction == "slower" else 1.0 + percent / 100.0
    target_rr = baseline_rr * factor
    return target_rr, 60.0 / target_rr


def estimate_rr_from_waveform(samples: list[tuple[float, float]]) -> float | None:
    """Fallback RR estimate when Zephyr's respiration_rate field is unavailable."""
    clean = [(float(t), float(v)) for t, v in samples if np.isfinite(t) and np.isfinite(v)]
    if len(clean) < 30:
        return None
    times = np.asarray([x[0] for x in clean], dtype=float)
    values = np.asarray([x[1] for x in clean], dtype=float)
    order = np.argsort(times)
    times, values = times[order], values[order]
    times, unique_idx = np.unique(times, return_index=True)
    values = values[unique_idx]
    duration = times[-1] - times[0]
    if duration < 20:
        return None
    dt = float(np.median(np.diff(times)))
    if not (0.002 <= dt <= 1.0):
        return None
    fs = 1.0 / dt
    grid = np.arange(times[0], times[-1], dt)
    signal = np.interp(grid, times, values)
    signal = signal - np.median(signal)
    if np.std(signal) < 1e-9:
        return None
    low, high = 0.05 / (fs / 2.0), min(0.70 / (fs / 2.0), 0.99)
    if not (0 < low < high < 1):
        return None
    filtered = filtfilt(*butter(2, [low, high], btype="bandpass"), signal)
    peaks, _ = find_peaks(
        filtered,
        distance=max(1, int(fs * 1.5)),
        prominence=max(np.std(filtered) * 0.25, 1e-9),
    )
    if len(peaks) < 3:
        return None
    intervals = np.diff(grid[peaks])
    intervals = intervals[(intervals >= 1.5) & (intervals <= 12.0)]
    if len(intervals) < 2:
        return None
    return float(60.0 / np.mean(intervals))


def first_number(row: dict[str, str], preferred: tuple[str, ...], excluded: tuple[str, ...] = ()) -> float | None:
    lowered = {k.lower(): k for k in row}
    for name in preferred:
        key = lowered.get(name.lower())
        if key is not None:
            try:
                value = float(row[key])
                return value if math.isfinite(value) else None
            except (TypeError, ValueError):
                pass
    excluded_set = {x.lower() for x in excluded}
    for key, raw in row.items():
        if key.lower() in excluded_set or "time" in key.lower():
            continue
        try:
            value = float(raw)
            if math.isfinite(value):
                return value
        except (TypeError, ValueError):
            continue
    return None


class TailCSV:
    def __init__(self, path: Path):
        self.path = path
        self.offset = 0
        self.header: list[str] | None = None
        self.partial = ""

    def read_new(self) -> list[dict[str, str]]:
        if not self.path.exists():
            return []
        size = self.path.stat().st_size
        if size < self.offset:
            self.offset, self.header, self.partial = 0, None, ""
        with self.path.open("r", encoding="utf-8-sig", errors="replace", newline="") as handle:
            handle.seek(self.offset)
            chunk = handle.read()
            self.offset = handle.tell()
        if not chunk:
            return []
        text = self.partial + chunk
        lines = text.splitlines(keepends=True)
        if lines and not lines[-1].endswith(("\n", "\r")):
            self.partial = lines.pop()
        else:
            self.partial = ""
        rows: list[dict[str, str]] = []
        for line in lines:
            fields = next(csv.reader([line]))
            if self.header is None:
                self.header = fields
                continue
            if len(fields) == len(self.header):
                rows.append(dict(zip(self.header, fields)))
        return rows


class BioSyncMonitor:
    def __init__(self, recordings_root: Path):
        self.auto_discover=True
        self.next_discovery=0.0
        self.recordings_root = recordings_root
        self.session_dir: Path | None = None
        self.readers: dict[str, TailCSV] = {}
        self.latest = {"respiration": None, "respiration_rate": None, "eda": None, "hr": None, "hr_low_quality": None}
        self.signal_times = {}
        self.valid_since = None
        self.e4_stable_since=None
        self.e4_live={}
        self.e4_cache_at=0.0
        self.waveforms = {"ecg": deque(maxlen=750), "breathing": deque(maxlen=180)}
        self.last_seen = None
        self.status = "BioSync session not attached"

    def set_root(self, root: str) -> None:
        self.recordings_root = Path(root).expanduser().resolve()
        self.session_dir = None
        self.readers.clear()
        self.signal_times.clear()
        self.valid_since = None
        self.status = f"Waiting for BioSync in {self.recordings_root}"

    def _find_latest(self) -> Path | None:
        if not self.recordings_root.exists():
            return None
        candidates = [p for p in self.recordings_root.iterdir() if p.is_dir()]
        candidates.sort(key=lambda p: (p.name if re.match(r"^\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}",p.name) else "",p.stat().st_mtime), reverse=True)
        for candidate in candidates:
            if (candidate / "zephyr").exists() or (candidate / "e4").exists():
                return candidate
        return None

    def attach_latest(self) -> bool:
        session = self._find_latest()
        if session is None:
            self.status = "No BioSync recording session found"
            return False
        if session != self.session_dir:
            self.session_dir = session
            paths = {
                "breathing": session / "zephyr" / "breathing.csv",
                "hr": session / "zephyr" / "hr.csv",
                "ecg": session / "zephyr" / "ecg.csv",
                "eda": session / "e4" / "csv" / "gsr.csv",
            }
            self.readers = {name: TailCSV(path) for name, path in paths.items()}
            self.signal_times.clear()
            self.valid_since = None
            self.e4_stable_since=None
            self.e4_live={}
            self.e4_cache_at=0.0
            self.latest = dict.fromkeys(self.latest)
            for wave in self.waveforms.values(): wave.clear()
            self.status = f"Attached: {session.name}"
        return True

    def poll(self) -> dict[str, list[dict[str, str]]]:
        if self.auto_discover and time.monotonic()>=self.next_discovery:
            self.attach_latest()
            self.next_discovery=time.monotonic()+1
        if self.session_dir is None:
            self.attach_latest()
        if self.session_dir is None:
            return {"breathing": [], "hr": [], "eda": [], "ecg": []}
        result = {name: reader.read_new() for name, reader in self.readers.items()}
        for row in result["breathing"]:
            self.latest["respiration"] = first_number(row, ("breathing",))
            self.signal_times['breathing'] = first_number(row, ('wall_time',))
            self.waveforms['breathing'].append(self.latest['respiration'])
        for row in result["hr"]:
            def field(key):
                try:
                    value = float(row[key])
                    return value if math.isfinite(value) else None
                except (ValueError, KeyError, TypeError): return None
            self.latest['hr'] = field('heart_rate')
            self.latest['respiration_rate'] = field('respiration_rate')
            self.latest['hr_low_quality'] = field('hr_low_quality')
            self.signal_times['hr'] = field('wall_time')
        for row in result['ecg']:
            self.signal_times['ecg'] = first_number(row, ('wall_time',))
            self.waveforms['ecg'].append(first_number(row, ('ecg_mV',)))
        for row in result["eda"]:
            self.latest["eda"] = first_number(
                row,
                ("eda_us", "gsr_us", "eda", "gsr", "conductance_us", "value"),
                ("wall_time", "lsl_time"),
            )
            self.signal_times['eda'] = first_number(row, ('wall_time',))
        self.last_seen = max((v for v in self.signal_times.values() if v is not None), default=None)
        self.readiness()
        return result

    def e4_readiness(self):
        if self.session_dir and time.monotonic()-self.e4_cache_at>=0.2:
            self.e4_cache_at=time.monotonic()
            try:
                snapshot=json.loads((self.session_dir/'e4'/'live_status.json').read_text(encoding='utf-8'))
                if not isinstance(snapshot,dict):raise ValueError('E4 status must be an object')
                self.e4_live=snapshot
                self.e4_read_error=None
            except (OSError,ValueError) as exc:
                # A writer can temporarily truncate this file. Keep the last valid
                # snapshot; its original sample timestamps still expire after 3 s.
                self.e4_read_error=type(exc).__name__
        now=time.time();seen=self.e4_live.get('seen',{})
        signals={key:0<=now-seen.get(key,0)<3 for key in ('ppg','gsr')}
        eda=self.e4_live.get('eda_us')
        ppg=self.e4_live.get('ppg',[])
        has_ppg=len(ppg)>=16 and all(isinstance(v,(int,float)) and math.isfinite(v) for v in ppg)
        valid=all(signals.values()) and has_ppg and isinstance(eda,(int,float)) and math.isfinite(eda) and eda>0
        if not valid:self.e4_stable_since=None
        elif self.e4_stable_since is None:self.e4_stable_since=time.monotonic()
        stable=time.monotonic()-self.e4_stable_since if self.e4_stable_since else 0
        if valid:self.latest['eda']=eda
        else:self.latest['eda']=None
        return dict(valid=valid,ready=valid and stable>=10,stable_s=stable,signals=signals,
            status=self.e4_live.get('status','E4 대기'),eda_us=eda,ppg=self.e4_live.get('ppg',[]),read_error=getattr(self,'e4_read_error',None),
            note='PPG·EDA 수신과 유효 EDA 확인입니다. 착용 품질·PPG 심박 정확도를 보증하지 않습니다.')

    def readiness(self):
        now = time.time()
        fresh = {key: self.signal_times.get(key) is not None and 0 <= now-self.signal_times[key] < 3 for key in ('hr','ecg','breathing')}
        valid = all(fresh.values()) and (self.latest.get('hr') or 0)>0 and (self.latest.get('respiration_rate') or 0)>0 and self.latest.get('hr_low_quality')==0
        if not valid: self.valid_since = None
        elif self.valid_since is None: self.valid_since = time.monotonic()
        stable = time.monotonic()-self.valid_since if self.valid_since is not None else 0
        reasons = [key+' 데이터가 최근 3초 안에 들어오지 않았습니다' for key,ok in fresh.items() if not ok]
        if fresh['hr'] and ((self.latest.get('hr') or 0)<=0 or self.latest.get('hr_low_quality')!=0): reasons.append('심박수 또는 ECG 품질을 확인하세요')
        if fresh['hr'] and (self.latest.get('respiration_rate') or 0)<=0: reasons.append('유효한 호흡수가 없습니다')
        if valid and stable<10: reasons.append('정상 신호 10초 연속 확인 중')
        return dict(ready=valid and stable>=10, valid=valid, receiving=any(fresh.values()), status=('ready' if valid and stable>=10 else 'checking' if valid else 'poor' if any(fresh.values()) else 'waiting'), stable_s=stable, signals=fresh, ages={key:max(0,now-value) if value is not None else None for key,value in self.signal_times.items()}, reasons=reasons, e4_note='E4 PPG·EDA 상태는 별도 장비 확인에 표시됩니다.')

    @property
    def alive(self) -> bool:
        return self.last_seen is not None and time.time() - self.last_seen < 3.0


class DynamixelMotor:
    def __init__(self, simulation: bool = False):
        self.simulation = simulation
        self.port = None
        self.packet = None
        self.motor_id: int | None = None
        self.home_position: int | None = 0 if simulation else None
        self.present_position: int | None = 0 if simulation else None
        self.goal_position: int | None = 0 if simulation else None
        self.connected = simulation
        self.status = "Simulation" if simulation else "Disconnected"
        self._last_read = 0.0

    @staticmethod
    def _signed(value: int) -> int:
        return value - (1 << 32) if value > 0x7FFFFFFF else value

    @staticmethod
    def _unsigned(value: int) -> int:
        return (1 << 32) + value if value < 0 else value

    def connect(self, port_name: str, requested_id: int | None, velocity: int = 65) -> None:
        if self.simulation:
            self.connected = True
            self.motor_id = requested_id if requested_id is not None else 1
            self.status = "Simulation connected"
            return
        if PortHandler is None:
            raise RuntimeError("dynamixel-sdk is not installed")
        self.disconnect()
        port = PortHandler(port_name)
        packet = PacketHandler(PROTOCOL_VERSION)
        if not port.openPort():
            raise RuntimeError(f"Could not open {port_name}")
        if not port.setBaudRate(BAUDRATE):
            port.closePort()
            raise RuntimeError(f"Could not set {BAUDRATE} baud")
        ids = [requested_id] if requested_id is not None else list(range(10))
        found = None
        for candidate in ids:
            _, result, _ = packet.ping(port, int(candidate))
            if result == COMM_SUCCESS:
                found = int(candidate)
                break
        if found is None:
            port.closePort()
            raise RuntimeError("No Dynamixel found (searched ID 0-9)" if requested_id is None else f"Motor ID {requested_id} not found")
        packet.write1ByteTxRx(port, found, ADDR_TORQUE_ENABLE, TORQUE_DISABLE)
        result, _ = packet.write1ByteTxRx(port, found, ADDR_OPERATING_MODE, EXTENDED_POSITION_MODE)
        if result != COMM_SUCCESS:
            port.closePort()
            raise RuntimeError("Failed to set Extended Position Control mode")
        packet.write4ByteTxRx(port, found, ADDR_PROFILE_VELOCITY, int(velocity))
        packet.write4ByteTxRx(port, found, ADDR_PROFILE_ACCELERATION, 200)
        result, _ = packet.write1ByteTxRx(port, found, ADDR_TORQUE_ENABLE, TORQUE_ENABLE)
        if result != COMM_SUCCESS:
            port.closePort()
            raise RuntimeError("Failed to enable torque")
        raw, result, _ = packet.read4ByteTxRx(port, found, ADDR_PRESENT_POSITION)
        if result != COMM_SUCCESS:
            port.closePort()
            raise RuntimeError("Failed to read initial motor position")
        self.port, self.packet, self.motor_id = port, packet, found
        self.home_position = self._signed(raw)
        self.present_position = self.home_position
        self.goal_position = self.home_position
        self.connected = True
        self.status = f"Connected {port_name}, ID {found}, home {self.home_position}"

    def set_angle(self, angle_deg: float) -> int | None:
        if not self.connected or self.home_position is None:
            return None
        goal = self.home_position + int(round(angle_deg * PULSES_PER_DEGREE))
        self.goal_position = goal
        if self.simulation:
            self.present_position = goal
            return goal
        result, _ = self.packet.write4ByteTxRx(
            self.port, self.motor_id, ADDR_GOAL_POSITION, self._unsigned(goal)
        )
        return goal if result == COMM_SUCCESS else None

    def update_present(self) -> int | None:
        if not self.connected:
            return None
        if self.simulation:
            return self.present_position
        if time.time() - self._last_read < 0.1:
            return self.present_position
        self._last_read = time.time()
        raw, result, _ = self.packet.read4ByteTxRx(self.port, self.motor_id, ADDR_PRESENT_POSITION)
        if result == COMM_SUCCESS:
            self.present_position = self._signed(raw)
        return self.present_position

    def return_home(self) -> None:
        self.set_angle(0.0)
        self.status = "Returning to stored initial position"

    def disconnect(self) -> None:
        if self.port is not None and self.packet is not None and self.motor_id is not None:
            try:
                self.packet.write1ByteTxRx(self.port, self.motor_id, ADDR_TORQUE_ENABLE, TORQUE_DISABLE)
            except Exception:
                pass
            try:
                self.port.closePort()
            except Exception:
                pass
        if not self.simulation:
            self.connected = False
            self.status = "Disconnected"
            self.port = self.packet = None
            self.motor_id = None


@dataclass
class ExperimentConfig:
    participant: str = "pilot"
    session_name: str = "pilot_motion"
    condition: str = "Static"
    direction: str = "slower"
    percent: float = 30.0
    min_angle: float = -10.0
    max_angle: float = 0.0
    motor_velocity: int = 65
    experiment_mode: str = "formal"
    baseline_seconds: int = 180
    require_e4: bool = True
    use_tilo: bool = True


class ExperimentController:
    LOG_FIELDS = [
        "timestamp_iso", "elapsed_s", "condition", "baseline_rr_bpm", "target_rr_bpm",
        "cycle_duration_s", "respiration_raw", "respiration_rate_bpm", "eda_us", "heart_rate_bpm",
        "tilo_phase", "tilo_cycle", "tilo_angle_deg", "tilo_goal_position", "tilo_present_position",
        "biosync_session",
        "sensor_valid", "hr_low_quality", "hr_source_time", "ecg_source_time", "breathing_source_time",
    ]

    def __init__(self, biosync_root: Path, results_root: Path, simulation: bool = False):
        self.lock = threading.RLock()
        self.monitor = BioSyncMonitor(biosync_root)
        self.motor = DynamixelMotor(simulation)
        self.results_root = results_root
        self.config = ExperimentConfig()
        self.baseline_rr: float | None = None
        self.baseline_source: str | None = None
        self.target_rr: float | None = None
        self.cycle_duration: float | None = None
        self.mode = "idle"
        self.started_at = None
        self.baseline_started_at = None
        self.baseline_rows: list[dict[str, Any]] = []
        self.baseline_rates: list[float] = []
        self.baseline_wave: list[tuple[float, float]] = []
        self.phase = "idle"
        self.cycle = 0
        self.angle_deg = 0.0
        self.last_error = ""
        self.notice = "Open BioSync, click Start, then attach the newest session."
        self.test_dir: Path | None = None
        self.last_saved_path: str = ""
        self.baseline_session = None
        self.baseline_participant = None
        self.armed = False
        self.task_context = None
        self.task_events = []
        self.signal_lost = False
        self.baseline_quality = None
        self.flow_step="home"
        self.preview_deadline = None
        self.settings_path=Path(__file__).resolve().parent/'dashboard_settings.json'
        self.biosync_exe = str(Path.home()/"Desktop"/"BioSync"/"BioSync"/"BioSync.exe")
        try:
            preferences=json.loads(self.settings_path.read_text(encoding='utf-8'))
            if Path(preferences.get('biosync_root','')).is_dir():self.monitor.set_root(preferences['biosync_root'])
            if Path(preferences.get('biosync_exe','')).is_file():self.biosync_exe=preferences['biosync_exe']
        except (OSError,ValueError):pass
        self.log_handle = None
        self.log_writer = None
        self.ui_series=deque(maxlen=60)
        self.ui_series_at=0.0
        self.task_end_reason=None
        self.task_ended_at=None
        self.answered_trials=set()
        self.log_timing={'rows':0,'delayed_intervals':0,'max_interval_s':0.0}
        self.last_record_tick=None
        self.export_pool=ThreadPoolExecutor(max_workers=1,thread_name_prefix='segment-export')
        self.export_jobs={}
        self.completed_sessions=[]
        if self.results_root.exists():
            for path in sorted(self.results_root.glob('*/metadata.json')):
                try:
                    meta=json.loads(path.read_text(encoding='utf-8'))
                    self.remember_session(meta,path.parent)
                except (OSError,ValueError):pass
        self._running = True
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def set_config(self, data: dict[str, Any]) -> None:
        with self.lock:
            if self.mode != 'idle': raise RuntimeError('기록 중에는 설정을 변경할 수 없습니다')
            old_participant = self.config.participant
            old_mode=self.config.experiment_mode
            old_e4=self.config.require_e4
            mode=str(data.get("experiment_mode",self.config.experiment_mode))
            use_tilo=True if mode=="formal" else bool(data.get("use_tilo",self.config.use_tilo if old_mode=="test" else False))
            condition = str(data.get("condition", self.config.condition))
            if mode=="test" and not use_tilo:condition="Static"
            direction = str(data.get("direction", self.config.direction))
            if condition not in VALID_CONDITIONS:
                raise ValueError("Invalid condition")
            if direction not in {"slower", "faster"}:
                raise ValueError("Direction must be slower or faster")
            min_angle = float(data.get("min_angle", self.config.min_angle))
            max_angle = float(data.get("max_angle", self.config.max_angle))
            if not (-360.0 <= min_angle < max_angle <= 360.0):
                raise ValueError("Angles must satisfy -360 ≤ min < max ≤ 360")
            self.config = ExperimentConfig(
                participant=safe_name(str(data.get("participant", self.config.participant))),
                session_name=safe_name(str(data.get("session_name", self.config.session_name))),
                condition=condition,
                direction=direction,
                percent=float(data.get("percent", self.config.percent)),
                min_angle=min_angle,
                max_angle=max_angle,
                motor_velocity=int(data.get("motor_velocity", self.config.motor_velocity)),
                experiment_mode=str(data.get("experiment_mode",self.config.experiment_mode)),
                baseline_seconds=int(data.get("baseline_seconds",self.config.baseline_seconds)),
                require_e4=bool(data.get("require_e4",self.config.require_e4)),
                use_tilo=use_tilo,
            )
            if self.config.experiment_mode not in {'formal','test'} or self.config.baseline_seconds not in {60,180,300}: raise ValueError('Invalid experiment mode or baseline duration')
            if self.config.experiment_mode=='formal': self.config.require_e4=True
            if self.baseline_rr is not None:
                self.target_rr, self.cycle_duration = target_from_baseline(
                    self.baseline_rr, self.config.direction, self.config.percent
                )
            if self.config.participant != old_participant or self.config.experiment_mode!=old_mode or self.config.require_e4!=old_e4:
                self.baseline_rr = self.target_rr = self.cycle_duration = None
                self.baseline_source = None
                self.baseline_quality = None
                self.baseline_saved_path=None
            self.armed = False

    def device_check(self):
        check=self.monitor.readiness()
        e4=self.monitor.e4_readiness()
        valid=check['valid'] and (e4['valid'] or not self.config.require_e4)
        ready=check['ready'] and (e4['ready'] or not self.config.require_e4)
        return dict(ready=ready,valid=valid,zephyr=check,e4=e4)

    def preparation_check(self):
        failures=[]
        devices=self.device_check()
        paths_ok=self.monitor.recordings_root.is_dir() and Path(self.biosync_exe).is_file()
        formal=self.config.experiment_mode=='formal'
        if not self.config.participant.strip():failures.append('참가자 이름을 입력하세요')
        if not self.monitor.recordings_root.is_dir():failures.append('기록 폴더를 선택하세요')
        if not Path(self.biosync_exe).is_file():failures.append('BioSync 실행 파일을 선택하세요')
        if formal and not devices['zephyr']['ready']:failures.append('Zephyr 심박·호흡 정상 수신을 확인하세요')
        if formal and not devices['e4']['ready']:failures.append('E4 PPG·EDA 정상 수신을 확인하세요')
        if formal and not self.motor.connected:failures.append('U2D2를 연결하세요')
        return dict(ok=not failures,failures=failures,paths_ok=paths_ok,
            recording_ready=devices['ready'],test_mode=not formal,
            motor_required=formal or self.config.use_tilo)

    def require_sensor(self):
        if not self.device_check()['ready']: raise RuntimeError('장비 확인 필요: Zephyr 및 E4 수신 상태를 확인하세요')

    def prepare_task(self):
        with self.lock:
            if self.mode != 'idle': raise RuntimeError('현재 기록을 먼저 종료하세요')
            if self.preview_deadline:raise RuntimeError('모터 동작 시험을 종료하세요')
            if self.config.experiment_mode=='formal' and not self.motor.connected:raise RuntimeError('본실험은 U2D2 연결이 필요합니다')
            self.require_sensor()
            if self.config.experiment_mode=='formal' and not (self.baseline_quality or {}).get('success'): raise RuntimeError('완료된 정상 baseline이 필요합니다')
            temporary=self.config.experiment_mode=='test' and self.baseline_source=='manual_test_value'
            if not temporary and (self.baseline_source != 'measured' or self.baseline_session != str(self.monitor.session_dir) or self.baseline_participant != self.config.participant):
                raise RuntimeError('현재 참가자·측정 세션의 baseline을 먼저 완료하세요')
            if self.config.condition in {'Motion','Light+Motion'} and not self.motor.connected: raise RuntimeError('모터 연결이 필요합니다')
            self.armed = True
            self.notice = '실험 준비 완료. 과제 창에서 START를 누르면 실험 기록이 시작됩니다.'

    def start_task(self, payload):
        with self.lock:
            if self.mode == 'test' and self.task_context and self.task_context.get('session_id') == payload.get('session_id'):
                return {'started_at':self.started_at,'condition':self.config.condition,'biosync_session':str(self.monitor.session_dir)}
            if not self.armed: raise RuntimeError('대시보드에서 과제 연동 준비를 먼저 누르세요')
            if payload.get('participant_id') != self.config.participant: raise RuntimeError('과제와 대시보드 참가자 ID가 다릅니다')
            if payload.get('task_type') not in {'mental','serial','rotation','matrix','constraint','reading'}: raise RuntimeError('과제 유형을 확인하세요')
            self.start_test()
            self.task_context = dict(payload)
            self.task_end_reason=None
            self.task_ended_at=None
            self.answered_trials.clear()
            self.task_events = []
            self.armed = False
            self._event('task_start', payload)
            return {'started_at':self.started_at,'condition':self.config.condition,'biosync_session':str(self.monitor.session_dir)}

    def _event(self, event, payload=None):
        if self.test_dir:
            with (self.test_dir/'events.jsonl').open('a',encoding='utf-8') as f:
                f.write(json.dumps(dict(server_time=time.time(),event=event,payload=payload),ensure_ascii=False)+'\n')

    def task_event(self, payload):
        with self.lock:
            if not self.task_context or payload.get('session_id') != self.task_context.get('session_id'): raise RuntimeError('과제 세션이 일치하지 않습니다')
            if payload.get('type')=='response':self.answered_trials.add(str(payload.get('trial_no')))
            self._event('task_event',payload)

    def finish_task(self, payload):
        with self.lock:
            if not self.task_context or payload.get('session_id') != self.task_context.get('session_id'): raise RuntimeError('과제 세션이 일치하지 않습니다')
            (self.test_dir/'task_results.json').write_text(json.dumps(payload,ensure_ascii=False,indent=2),encoding='utf-8')
            self._event('task_end',dict(client_end=payload.get('end'),reason=payload.get('end_reason')))
            if self.mode=='test':
                self.task_end_reason=payload.get('end_reason','unknown')
                self.stop_test()

    def start_baseline(self) -> None:
        with self.lock:
            if self.mode != "idle":
                raise RuntimeError("Finish the current baseline/test first")
            if not self.monitor.attach_latest():
                raise RuntimeError("No BioSync session found. Start recording in BioSync first.")
            check=self.preparation_check()
            if not check['ok']: raise RuntimeError(' / '.join(check['failures']))
            if self.preview_deadline:raise RuntimeError('모터 동작 시험을 종료하세요')
            self.require_sensor()
            self.monitor.poll()
            self.baseline_session = str(self.monitor.session_dir)
            self.baseline_participant = self.config.participant
            self.mode = "baseline"
            self.signal_lost = False
            self.baseline_source = None
            self.baseline_rr = self.target_rr = self.cycle_duration = None
            self.log_timing={'rows':0,'delayed_intervals':0,'max_interval_s':0.0}
            self.last_record_tick=None
            self.baseline_started_at = time.time()
            self.baseline_deadline=time.monotonic()+self.config.baseline_seconds
            stamp=datetime.now().strftime('%Y-%m-%d_%H-%M-%S-%f')
            self.baseline_dir=self.results_root/f'{stamp}_{self.config.participant}_baseline'
            self.baseline_dir.mkdir(parents=True,exist_ok=False)
            self.baseline_handle=(self.baseline_dir/'baseline_log.csv').open('w',newline='',encoding='utf-8-sig')
            self.baseline_writer=csv.DictWriter(self.baseline_handle,fieldnames=self.LOG_FIELDS);self.baseline_writer.writeheader();self.baseline_handle.flush()
            (self.baseline_dir/'baseline_metadata.json').write_text(json.dumps(dict(participant=self.config.participant,status='recording',start_epoch=self.baseline_started_at,planned_s=self.config.baseline_seconds,source_session=self.baseline_session),ensure_ascii=False,indent=2),encoding='utf-8')
            self.baseline_rows.clear()
            self.baseline_quality=None
            self.baseline_rates.clear()
            self.baseline_wave.clear()
            self.notice = "베이스라인 자동 종료 시간 설정 완료"

    def stop_baseline(self) -> None:
        with self.lock:
            if self.mode != "baseline":
                raise RuntimeError("Baseline is not running")
            duration = time.time() - self.baseline_started_at
            valid_rates = [x for x in self.baseline_rates if 3.0 <= x <= 40.0]
            method = "Zephyr respiration_rate mean"
            rr = float(np.mean(valid_rates)) if valid_rates else estimate_rr_from_waveform(self.baseline_wave)
            if rr is None: self.signal_lost=True
            if not valid_rates:
                method = "breathing waveform peak intervals"
            self.baseline_rr = rr
            self.baseline_source = "measured" if rr is not None and not self.signal_lost else 'signal_interrupted'
            self.target_rr, self.cycle_duration = target_from_baseline(rr, self.config.direction, self.config.percent) if rr is not None else (None,None)
            stamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S-%f")
            out_dir = self.baseline_dir
            self.baseline_handle.flush();self.baseline_handle.close()
            out_dir.mkdir(parents=True, exist_ok=True)
            if self.baseline_rows:
                with (out_dir / "baseline_log.csv").open("w", newline="", encoding="utf-8-sig") as handle:
                    writer = csv.DictWriter(handle, fieldnames=self.LOG_FIELDS)
                    writer.writeheader()
                    writer.writerows(self.baseline_rows)
            completed=duration>=self.config.baseline_seconds-0.5
            valid_count=sum(bool(row['sensor_valid']) for row in self.baseline_rows)
            self.baseline_quality=dict(success=completed and not self.signal_lost and rr is not None,
                duration_s=duration, planned_s=self.config.baseline_seconds, completed=completed,
                valid_log_percent=100*valid_count/max(1,len(self.baseline_rows)),
                signal_interruption=self.signal_lost, packet_loss_verified=False,
                message='수신 중단 감지 없음' if not self.signal_lost else '신호 중단 감지: 재측정이 필요합니다')
            metadata = {
                "start_time":datetime.fromtimestamp(self.baseline_started_at).astimezone().isoformat(),
                "end_time":iso_now(),"quality":self.baseline_quality,"log_timing":dict(self.log_timing),"experiment_mode":self.config.experiment_mode,
                "created_at": iso_now(), "participant": self.config.participant,
                "duration_s": duration, "baseline_rr_bpm": rr, "method": method,"e4_required":self.config.require_e4,"quality_note":"대시보드 로그는 약 10 Hz 상태 기록입니다. 센서 원본 샘플링 주기와 다릅니다.",
                "target_rr_bpm": self.target_rr, "cycle_duration_s": self.cycle_duration,
                "rate_change_definition": "percent is applied to breaths/min",
                "direction": self.config.direction, "percent": self.config.percent,
                "biosync_session": str(self.monitor.session_dir or ""),
                "warning": "Baseline shorter than 180 seconds" if duration < 180 else "",
                "signal_lost":self.signal_lost,
            }
            (out_dir / "baseline_metadata.json").write_text(
                json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            self.queue_interval(out_dir,self.baseline_started_at,time.time(),self.baseline_session)
            self.baseline_saved_path=str(out_dir)
            self.last_saved_path = str(out_dir)
            self.mode = "idle"
            self.notice = f"베이스라인 저장 완료 ({duration:.0f}초)"

    def set_manual_baseline(self, rr: float) -> None:
        """Set a clearly-labelled temporary RR for motor/UI testing only."""
        with self.lock:
            if self.mode != "idle":
                raise RuntimeError("Finish the current baseline/test first")
            if self.config.experiment_mode!='test' and not self.motor.simulation:raise RuntimeError('본실험에는 임시값을 사용할 수 없습니다')
            rr = float(rr)
            if not (6.0 <= rr <= 30.0):
                raise ValueError("Temporary RR must be between 6 and 30 breaths/min")
            self.baseline_rr = rr
            self.baseline_source = "manual_test_value"
            self.baseline_saved_path=None
            self.baseline_quality=None
            self.target_rr, self.cycle_duration = target_from_baseline(
                rr, self.config.direction, self.config.percent
            )
            self.notice = (
                f"Temporary test RR applied: {rr:.2f} breaths/min. "
                "Do not use this as a measured participant baseline."
            )

    def start_test(self) -> None:
        with self.lock:
            if self.mode != "idle":
                raise RuntimeError("Finish the current baseline/test first")
            if self.baseline_rr is None or self.target_rr is None:
                raise RuntimeError("Complete baseline first")
            if self.config.experiment_mode=='formal':
                if not self.motor.connected or not (self.baseline_quality or {}).get('success'):raise RuntimeError('본실험 준비 확인이 필요합니다')
            if self.baseline_source != 'manual_test_value':
                self.require_sensor()
                if self.baseline_session != str(self.monitor.session_dir) or self.baseline_participant != self.config.participant:
                    raise RuntimeError('측정 세션 또는 참가자가 바뀌었습니다. baseline을 다시 측정하세요')
            elif not self.motor.simulation and self.config.experiment_mode!='test':
                raise RuntimeError('임시 baseline은 시뮬레이션에서만 사용할 수 있습니다')
            if not self.monitor.attach_latest() and self.baseline_source != "manual_test_value":
                raise RuntimeError("BioSync session is not available")
            if self.config.condition in {"Motion", "Light+Motion"} and not self.motor.connected:
                raise RuntimeError("Connect the Dynamixel or start the server with --simulate")
            stamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S-%f")
            label = safe_name(self.config.participant+"_"+self.config.condition+"_"+self.config.session_name)
            self.test_dir = self.results_root / f"{stamp}_{label}"
            self.test_dir.mkdir(parents=True, exist_ok=True)
            self.log_handle = (self.test_dir / "test_log.csv").open("w", newline="", encoding="utf-8-sig")
            self.log_writer = csv.DictWriter(self.log_handle, fieldnames=self.LOG_FIELDS)
            self.log_writer.writeheader()
            self.test_recording_session=str(self.monitor.session_dir)
            self.preview_deadline=None
            self.log_timing={'rows':0,'delayed_intervals':0,'max_interval_s':0.0}
            self.last_record_tick=None
            self.task_end_reason=None
            self.task_ended_at=None
            self.started_at = time.time()
            self.cycle = 0
            self.phase = "inspiration" if self.config.condition in {"Motion", "Light+Motion"} else "static"
            self.mode = "test"
            self.signal_lost = False
            self.task_context = None
            self.notice = "TEST running"

    def stop_test(self) -> None:
        with self.lock:
            if self.mode != "test":
                raise RuntimeError("TEST is not running")
            duration = time.time() - self.started_at
            self.task_ended_at=time.time()
            self.mode = "idle"
            self.phase = "returning_home"
            self.motor.return_home()
            if self.log_handle:
                self.log_handle.flush()
                self.log_handle.close()
            metadata = {
                "start_time": datetime.fromtimestamp(self.started_at).astimezone().isoformat(),
                "end_time": iso_now(), "duration_s": duration,
                **asdict(self.config), "baseline_rr_bpm": self.baseline_rr,
                "baseline_source": self.baseline_source,
                "target_rr_bpm": self.target_rr, "cycle_duration_s": self.cycle_duration,
                "rate_change_definition": "percent is applied to breaths/min",
                "blender_trajectory": "Fourier coefficients copied from supplied TILO source",
                "inspiration_fraction": INSPIRATION_FRACTION,
                "biosync_session": str(self.monitor.session_dir or ""),
                "task": self.task_context, "task_end_reason":self.task_end_reason or "operator_stop", "signal_lost": self.signal_lost,"log_timing":dict(self.log_timing),
                "baseline_path":getattr(self,"baseline_saved_path",None),"quality_note":"대시보드 로그는 약 10 Hz 상태 기록입니다. 센서 원본 샘플링 주기와 다릅니다.",
                "light_control": "condition logged only; no light hardware/control code was supplied",
            }
            (self.test_dir / "metadata.json").write_text(
                json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            self.remember_session(metadata,self.test_dir)
            self.queue_interval(self.test_dir,self.started_at,self.task_ended_at,self.test_recording_session)
            self.last_saved_path = str(self.test_dir)
            self.log_handle = self.log_writer = None
            self.notice = f"TEST saved ({duration:.1f}s); TILO returning to initial position"

    def remember_session(self,meta,path):
        task=meta.get('task') or {}
        status='completed' if meta.get('task_end_reason')=='timeout' and not meta.get('signal_lost') else 'review' if meta.get('signal_lost') else 'interrupted'
        item=dict(participant=meta.get('participant'),experiment_mode=meta.get('experiment_mode'),condition=meta.get('condition'),
            status=status,task_type=task.get('task_type'),duration_s=meta.get('duration_s'),end_time=meta.get('end_time'),path=str(path))
        self.completed_sessions=[v for v in self.completed_sessions if v['path']!=str(path)]+[item]
        self.completed_sessions=self.completed_sessions[-200:]

    def task_progress(self):
        task=self.task_context or {}
        planned=task.get('planned_duration_s') or 0
        try:planned=max(0,float(planned))
        except (TypeError,ValueError):planned=0
        elapsed=max(0,(self.task_ended_at or time.time())-(self.started_at or time.time())) if task else 0
        return dict(running=self.mode=='test',task_type=task.get('task_type'),planned_s=planned,elapsed_s=elapsed,
            remaining_s=max(0,planned-elapsed) if planned else None,answered=len(self.answered_trials),
            end_reason=self.task_end_reason,condition=self.config.condition)

    def queue_interval(self,destination,start,end,source):
        key=str(destination);self.export_jobs[key]={'status':'saving','path':key}
        def export():
            try:
                self.save_interval(destination,start,end,Path(source) if source else None)
                with self.lock:self.export_jobs[key]['status']='saved'
            except Exception as exc:
                with self.lock:self.export_jobs[key].update(status='error',error=str(exc))
        self.export_pool.submit(export)

    @staticmethod
    def display_wave(values,limit=300):
        values=list(values)
        if len(values)<=limit:return values
        width=math.ceil(len(values)/(limit//2));result=[]
        for start in range(0,len(values),width):
            part=[(i,v) for i,v in enumerate(values[start:start+width]) if v is not None]
            if part:
                lo=min(part,key=lambda x:x[1]);hi=max(part,key=lambda x:x[1])
                result.extend(v for i,v in sorted({lo,hi}))
        return result

    def observe_log(self):
        now=time.monotonic()
        if self.last_record_tick is not None:
            interval=now-self.last_record_tick
            self.log_timing['max_interval_s']=max(self.log_timing['max_interval_s'],interval)
            if interval>0.25:self.log_timing['delayed_intervals']+=1
        self.last_record_tick=now;self.log_timing['rows']+=1

    def save_interval(self,destination,start,end,source=None):
        selected=self.baseline_session if self.mode=='baseline' else getattr(self,'test_recording_session',None)
        source=source or (Path(selected) if selected else self.monitor.session_dir)
        if source is None:return
        folder=destination/'sensor_segments';folder.mkdir(exist_ok=True)
        manifest={'start_epoch':start,'end_epoch':end,'source_session':str(source),'files':{},
            'e4_note':'E4 실시간 값은 단계 로그에 저장됩니다. 원시 패킷은 BioSync 원본 세션에 보존됩니다.',
            'loss_note':'수신 중단은 검사하지만 패킷 순번이 없어 무손실을 보증하지 않습니다.'}
        for name in ('hr.csv','ecg.csv','breathing.csv'):
            path=source/'zephyr'/name
            if not path.exists():continue
            count=0
            with path.open(encoding='utf-8-sig',newline='') as src,(folder/name).open('w',encoding='utf-8-sig',newline='') as dst:
                reader=csv.DictReader(src);writer=csv.DictWriter(dst,fieldnames=reader.fieldnames);writer.writeheader()
                for row in reader:
                    stamp=first_number(row,('wall_time',))
                    if stamp is not None and start<=stamp<=end:writer.writerow(row);count+=1
            manifest['files'][name]=count
        live=source/'e4'/'live_samples.jsonl'
        if live.exists():
            count=0
            with live.open(encoding='utf-8') as src,(folder/'e4_observations.jsonl').open('w',encoding='utf-8') as dst:
                for line in src:
                    try:record=json.loads(line)
                    except ValueError:continue
                    if start<=record.get('observed_at',0)<=end:dst.write(line);count+=1
            manifest['files']['e4_observations.jsonl']=count
            manifest['e4_note']='E4 수신 관찰 시각과 PPG·EDA 최근 버퍼를 저장합니다. 버퍼는 겹칠 수 있으므로 원시 표본열로 해석하지 마세요. 원시 패킷은 BioSync 원본 세션에 보존됩니다.'
        (folder/'interval.json').write_text(json.dumps(manifest,ensure_ascii=False,indent=2),encoding='utf-8')

    def _row(self, elapsed: float) -> dict[str, Any]:
        latest = self.monitor.latest
        return {
            "timestamp_iso": iso_now(), "elapsed_s": f"{elapsed:.3f}",
            "condition": self.config.condition, "baseline_rr_bpm": self.baseline_rr,
            "target_rr_bpm": self.target_rr, "cycle_duration_s": self.cycle_duration,
            "respiration_raw": latest["respiration"],
            "respiration_rate_bpm": latest["respiration_rate"], "eda_us": latest["eda"],
            "heart_rate_bpm": latest["hr"], "tilo_phase": self.phase,
            "tilo_cycle": self.cycle, "tilo_angle_deg": f"{self.angle_deg:.4f}",
            "tilo_goal_position": self.motor.goal_position,
            "tilo_present_position": self.motor.present_position,
            "biosync_session": str(self.monitor.session_dir or ""),
            "sensor_valid":self.device_check()['valid'],
            "hr_low_quality":latest.get('hr_low_quality'),
            "hr_source_time":self.monitor.signal_times.get('hr'),
            "ecg_source_time":self.monitor.signal_times.get('ecg'),
            "breathing_source_time":self.monitor.signal_times.get('breathing'),
        }

    def _update_motion(self, now: float) -> None:
        motion = self.config.condition in {"Motion", "Light+Motion"}
        if self.mode != "test" or not motion or not self.cycle_duration:
            self.angle_deg = 0.0
            return
        elapsed = now - self.started_at
        cycle_position = (elapsed % self.cycle_duration) / self.cycle_duration
        self.cycle = int(elapsed / self.cycle_duration) + 1
        self.phase = "inspiration" if cycle_position < INSPIRATION_FRACTION else "expiration"
        norm = blender_waveform_normalized(cycle_position)
        self.angle_deg = self.config.min_angle + (self.config.max_angle - self.config.min_angle) * norm
        self.motor.set_angle(self.angle_deg)

    def _loop(self) -> None:
        last_poll = last_log = 0.0
        while self._running:
            now = time.time()
            try:
                with self.lock:
                    if now - last_poll >= 0.2:
                        self.monitor.auto_discover=self.mode=="idle"
                        batches = self.monitor.poll()
                        if self.mode in ('baseline','test') and (not self.device_check()['valid'] or str(self.monitor.session_dir)!=(self.baseline_session if self.mode=='baseline' else self.test_recording_session)):
                            if not self.signal_lost:
                                self.signal_lost=True
                                self._event('signal_lost',self.device_check())
                            self.last_error='장비 신호 또는 품질이 끊겼습니다. 해당 구간을 확인하고 필요하면 기록을 종료하세요.'
                        if self.mode == "baseline":
                            for row in batches["hr"]:
                                rr = first_number(row, ("respiration_rate", "resp_rate", "rr"))
                                if rr is not None and self.device_check()['valid']:
                                    self.baseline_rates.append(rr)
                            for row in batches["breathing"]:
                                t = first_number(row, ("lsl_time", "wall_time"))
                                v = first_number(row, ("breathing",))
                                if t is not None and v is not None:
                                    self.baseline_wave.append((t, v))
                        if now-self.ui_series_at>=1:
                            check=self.device_check();values=self.monitor.latest
                            self.ui_series.append([round(now,2),values['hr'] if check['zephyr']['valid'] else None,
                                values['respiration_rate'] if check['zephyr']['valid'] else None,values['eda'] if check['e4']['valid'] else None])
                            self.ui_series_at=now
                        last_poll = now
                    if self.preview_deadline:
                        if now>=self.preview_deadline:
                            self.motor.return_home();self.preview_deadline=None;self.phase='idle'
                        else:
                            fraction=(now-(self.preview_deadline-5))/5
                            self.motor.set_angle(self.config.min_angle+(self.config.max_angle-self.config.min_angle)*(1+math.cos(2*math.pi*fraction))/2)
                    self._update_motion(now)
                    self.motor.update_present()
                    if now - last_log >= 0.1:
                        if self.mode in ("baseline","test"):self.observe_log()
                        if self.mode == "baseline":
                            elapsed = now - self.baseline_started_at
                            row=self._row(elapsed)
                            self.baseline_rows.append(row)
                            self.baseline_writer.writerow(row);self.baseline_handle.flush()
                        elif self.mode == "test" and self.log_writer:
                            self.log_writer.writerow(self._row(now - self.started_at))
                            self.log_handle.flush()
                        last_log = now
                    if self.mode=='baseline' and time.monotonic()>=self.baseline_deadline:self.stop_baseline()
            except Exception as exc:
                self.last_error = str(exc)
            time.sleep(0.01)

    def state(self) -> dict[str, Any]:
        with self.lock:
            elapsed = 0.0
            if self.mode == "baseline" and self.baseline_started_at:
                elapsed = time.time() - self.baseline_started_at
            elif self.mode == "test" and self.started_at:
                elapsed = time.time() - self.started_at
            return {
                "flow_step":self.flow_step,"mode": self.mode, "elapsed_s": elapsed, "config": asdict(self.config),
                "baseline_rr": self.baseline_rr, "target_rr": self.target_rr,
                "baseline_source": self.baseline_source,
                "cycle_duration": self.cycle_duration, "phase": self.phase,
                "cycle": self.cycle, "angle_deg": self.angle_deg,
                "sensor": self.monitor.latest, "biosync_alive": self.monitor.alive,
                "readiness":self.monitor.readiness(), "devices":self.device_check(),"preparation":self.preparation_check(),"baseline_quality":self.baseline_quality,"preview_active":bool(self.preview_deadline), "armed":self.armed,
                "waveforms":{k:self.display_wave(v) for k,v in self.monitor.waveforms.items()},
                "trends":list(self.ui_series),"task_progress":self.task_progress(),
                "condition_history":[x for x in self.completed_sessions if x['participant']==self.config.participant and x['experiment_mode']==self.config.experiment_mode][-30:],
                "log_timing":dict(self.log_timing),"exports":list(self.export_jobs.values())[-5:],"display_hz":5,
                "task":self.task_context, "signal_lost":self.signal_lost,
                "biosync_exe":self.biosync_exe,
                "biosync_status": self.monitor.status,
                "biosync_root": str(self.monitor.recordings_root),
                "biosync_session": str(self.monitor.session_dir or ""),
                "results_root": str(self.results_root),
                "active_output_path":str(self.baseline_dir) if self.mode=="baseline" else str(self.test_dir or "") if self.mode=="test" else "",
                "last_saved_path": self.last_saved_path,
                "motor": {"connected": self.motor.connected, "status": self.motor.status,
                          "id": self.motor.motor_id, "home": self.motor.home_position,
                          "goal": self.motor.goal_position, "present": self.motor.present_position,
                          "simulation": self.motor.simulation},
                "notice": self.notice, "error": self.last_error,
            }

    def close(self) -> None:
        self._running = False
        if self.mode == "test":
            self.stop_test()
        elif self.mode == "baseline":
            self.stop_baseline()
        self.motor.return_home()
        self.motor.disconnect()
        self.export_pool.shutdown(wait=True)


async def handle_command(controller: ExperimentController, message: str) -> None:
    payload = json.loads(message)
    command = payload.get("command")
    controller.last_error = ""
    if command == 'navigate':
        if controller.mode!='idle':raise RuntimeError('측정 종료 후 이동하세요')
        target=payload.get('target')
        if target not in {'home','setup','baseline','run'}:raise ValueError('Unknown step')
        if target!='home':
            if not str(payload.get('config',{}).get('participant','')).strip():raise RuntimeError('참가자 이름을 입력하세요')
            controller.set_config(payload.get('config',{}))
        if target=='baseline':
            check=controller.preparation_check()
            if not check['ok']:raise RuntimeError(' / '.join(check['failures']))
        if target=='run' and controller.config.experiment_mode=='formal' and not (controller.baseline_quality or {}).get('success'):raise RuntimeError('완료된 정상 baseline이 필요합니다')
        controller.flow_step=target
    elif command == "set_config":
        controller.set_config(payload)
    elif command == 'choose_path':
        if controller.mode!='idle':raise RuntimeError('기록 중에는 경로를 변경할 수 없습니다')
        def choose():
            import tkinter as tk
            from tkinter import filedialog
            root=tk.Tk();root.withdraw();root.attributes('-topmost',True)
            try:
                return filedialog.askdirectory(parent=root,title='BioSync 기록 폴더 선택',initialdir=str(controller.monitor.recordings_root)) if payload.get('kind')=='folder' else filedialog.askopenfilename(parent=root,title='BioSync 실행 파일 선택',filetypes=[('실행 파일','*.exe')],initialdir=str(Path(controller.biosync_exe).parent))
            finally:root.destroy()
        selected=await asyncio.to_thread(choose)
        if selected:
            if payload.get('kind')=='folder':controller.monitor.set_root(selected);controller.monitor.attach_latest()
            else:controller.biosync_exe=selected
            controller.settings_path.write_text(json.dumps(dict(biosync_root=str(controller.monitor.recordings_root),biosync_exe=controller.biosync_exe),ensure_ascii=False),encoding='utf-8')
    elif command == 'motor_preview':
        if controller.mode!='idle' or not controller.motor.connected:raise RuntimeError('대기 상태에서 모터를 먼저 연결하세요')
        controller.preview_deadline=time.time()+5
    elif command == 'preview_stop':
        controller.preview_deadline=None;controller.motor.return_home()
    elif command == "set_biosync_root":
        controller.monitor.set_root(str(payload["path"]))
        controller.monitor.attach_latest()
    elif command == "attach_biosync":
        if not controller.monitor.attach_latest():
            raise RuntimeError(controller.monitor.status)
    elif command == "launch_biosync":
        exe = Path(str(payload["path"])).expanduser().resolve()
        if not exe.exists():
            raise FileNotFoundError(exe)
        subprocess.Popen([str(exe)], cwd=str(exe.parent))
        controller.notice = "BioSync opened. Click Start in BioSync, then Attach newest session here."
    elif command == "connect_motor":
        if controller.mode!='idle':raise RuntimeError('기록 중에는 연결을 변경할 수 없습니다')
        requested = payload.get("id")
        requested_id = None if requested in (None, "", "auto") else int(requested)
        await asyncio.to_thread(
            controller.motor.connect,
            str(payload.get("port", "COM9")), requested_id, controller.config.motor_velocity,
        )
    elif command == "disconnect_motor":
        if controller.mode!='idle':raise RuntimeError('기록 중에는 연결을 해제할 수 없습니다')
        controller.preview_deadline=None
        controller.motor.disconnect()
    elif command == "return_home":
        controller.motor.return_home()
    elif command == "baseline_start":
        controller.start_baseline()
    elif command == "baseline_stop":
        controller.stop_baseline()
    elif command == "manual_baseline":
        controller.set_manual_baseline(float(payload["rr"]))
    elif command == "test_start":
        controller.start_test()
    elif command == "test_stop":
        controller.stop_test()
    elif command == 'check_devices':
        with controller.lock:
            if controller.mode=='idle':controller.monitor.attach_latest()
            controller.monitor.poll()
        check = controller.monitor.readiness()
        controller.notice = '장비 확인 결과를 확인하세요' 
    elif command == 'prepare_task':
        controller.prepare_task()
    else:
        raise ValueError(f"Unknown command: {command}")


async def websocket_main(controller: ExperimentController, host: str, port: int) -> None:
    clients: set[Any] = set()

    async def client_handler(websocket):
        clients.add(websocket)
        try:
            async for message in websocket:
                try:
                    await handle_command(controller, message)
                except Exception as exc:
                    controller.last_error = str(exc)
        finally:
            clients.discard(websocket)

    async def broadcaster():
        while True:
            if clients:
                message = json.dumps(controller.state(), ensure_ascii=False)
                await asyncio.gather(*(client.send(message) for client in list(clients)), return_exceptions=True)
            await asyncio.sleep(0.2)

    async with websockets.serve(client_handler, host, port):
        print(f"WebSocket: ws://{host}:{port}")
        await broadcaster()


def start_static_server(directory: Path, host: str, port: int, controller=None, task_path=None) -> ThreadingHTTPServer:
    class Handler(SimpleHTTPRequestHandler):
        def __init__(self,*args,**kwargs): super().__init__(*args,directory=str(directory),**kwargs)
        def json_response(self,payload,status=200):
            data=json.dumps(payload,ensure_ascii=False,allow_nan=False).encode('utf-8')
            self.send_response(status);self.send_header('Content-Type','application/json; charset=utf-8');self.send_header('Cache-Control','no-store');self.send_header('Content-Length',str(len(data)));self.end_headers();self.wfile.write(data)
        def do_GET(self):
            if urlparse(self.path).path=='/api/task-status' and controller:
                with controller.lock:
                    self.json_response(dict(mode=controller.mode,readiness=controller.monitor.readiness(),task_progress=controller.task_progress()))
                return
            path=urlparse(self.path).path
            if path=='/api/state' and controller:
                self.json_response(dict(app='tilo-dashboard',version='3.2',**controller.state()));return
            if path=='/task':
                if not task_path or not task_path.exists():self.send_error(404,'Task file missing');return
                data=task_path.read_bytes();self.send_response(200);self.send_header('Content-Type','text/html; charset=utf-8');self.send_header('Cache-Control','no-store');self.send_header('Content-Length',str(len(data)));self.end_headers();self.wfile.write(data);return
            super().do_GET()
        def do_POST(self):
            origin=self.headers.get('Origin')
            if origin and origin not in {f'http://127.0.0.1:{port}',f'http://localhost:{port}'}:
                self.json_response({'error':'허용되지 않은 출처입니다'},403);return
            try:
                length=int(self.headers.get('Content-Length','0'))
                if not 0<length<4_000_000:raise ValueError('Invalid payload size')
                data=json.loads(self.rfile.read(length))
                path=urlparse(self.path).path
                if path=='/api/task-start':result=controller.start_task(data)
                elif path=='/api/task-event':controller.task_event(data);result={'ok':True}
                elif path=='/api/task-end':controller.finish_task(data);result={'ok':True}
                else:raise ValueError('Unknown endpoint')
                self.json_response(result)
            except Exception as exc:self.json_response({'error':str(exc)},409)
    handler=Handler
    server = ThreadingHTTPServer((host, port), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def main() -> None:
    base = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser()
    parser.add_argument("--biosync-dir", default=str(Path.home()/'Desktop'/'BioSync'/'BioSync'/'recordings'))
    parser.add_argument("--results-dir", default=str(base / "results"))
    parser.add_argument("--simulate", action="store_true", help="simulate motor; still reads real BioSync CSVs")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--web-port", type=int, default=5173)
    parser.add_argument("--ws-port", type=int, default=8765)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()

    web_dir = base / "web" / "dist"
    if not web_dir.exists():
        raise SystemExit("web/dist is missing. Run the frontend build first.")
    controller = ExperimentController(Path(args.biosync_dir), Path(args.results_dir), args.simulate)
    server = start_static_server(web_dir, args.host, args.web_port,controller,Path.home()/'Desktop'/'TILO_TASK'/'tilo-cognitive-pilot.html')
    url = f"http://{args.host}:{args.web_port}"
    print(f"Dashboard: {url}")
    if not args.no_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        asyncio.run(websocket_main(controller, args.host, args.ws_port))
    except KeyboardInterrupt:
        pass
    finally:
        controller.close()
        server.shutdown()


if __name__ == "__main__":
    main()
