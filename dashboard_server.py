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
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np
from scipy.signal import butter, filtfilt, find_peaks
import websockets

from tilo_hub import CloudSync, Config, LightController, Session, list_serial_ports, make_http_server, safe_id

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
PILOT_MIN_ANGLE = -60.0  # TILO mechanism limit: 0° (contracted) to -60° (fully expanded)
CONTROL_INSPIRATION_FRACTION = 1.0 / 2.2  # original controller timing: inspiration : expiration = 1 : 1.2
VALID_CONDITIONS = {"Static", "Light", "Motion", "Light+Motion"}


def iso_now() -> str:
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


def safe_name(value: str) -> str:
    cleaned = re.sub(r"[^0-9A-Za-z가-힣_.-]+", "_", value.strip())
    return cleaned.strip("._") or "participant"


def choose_directory(initial: str = "") -> str:
    """Open a native Windows folder picker and return the selected path."""
    import tkinter as tk
    from tkinter import filedialog

    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    try:
        return filedialog.askdirectory(
            parent=root,
            title="BioSync recordings 폴더 선택",
            initialdir=initial if Path(initial).exists() else None,
            mustexist=True,
        )
    finally:
        root.destroy()


def find_biosync(base: Path) -> Path | None:
    """BioSync.exe placed with the system: <system>/BioSync/ (install.bat puts it there), or a sibling folder."""
    candidates = [base / "BioSync" / "BioSync.exe", *sorted((base / "BioSync").glob("*/BioSync.exe")),
                  base.parent / "BioSync_E4live" / "app" / "BioSync_E4live" / "BioSync.exe",
                  base.parent / "BioSync_E4live" / "BioSync.exe", base.parent / "BioSync" / "BioSync.exe"]
    return next((p.resolve() for p in candidates if p.is_file()), None)


def biosync_recordings(exe: Path) -> Path:
    """Where that BioSync writes: output_dir in its biosync.ini, else recordings/ beside the exe."""
    ini = exe.parent / "biosync.ini"
    try:
        for line in ini.read_text(encoding="utf-8", errors="ignore").splitlines():
            key, _, value = line.partition("=")
            if key.strip().lower() == "output_dir" and value.strip():
                out = Path(value.strip()).expanduser()
                return out if out.is_absolute() else exe.parent / out
    except OSError:
        pass
    return exe.parent / "recordings"


def ensure_zephyr_address(exe: Path, address: str) -> bool:
    """Fill zephyr_address in BioSync's biosync.ini if it is blank. Never overwrites an address already set."""
    address = (address or "").strip()
    if not address:
        return False
    ini = exe.parent / "biosync.ini"
    lines = ini.read_text(encoding="utf-8", errors="ignore").splitlines() if ini.exists() else []
    for i, line in enumerate(lines):
        key, _, value = line.partition("=")
        if key.strip().lower() == "zephyr_address":
            if value.strip():
                return False
            lines[i] = f"zephyr_address = {address}"
            break
    else:
        if not any(l.strip().lower() == "[biosync]" for l in lines):
            lines.insert(0, "[biosync]")
        idx = next(i for i, l in enumerate(lines) if l.strip().lower() == "[biosync]")
        lines.insert(idx + 1, f"zephyr_address = {address}")
    ini.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return True


def choose_executable(initial: str = "") -> str:
    """Open a native Windows file picker for the optional BioSync executable."""
    import tkinter as tk
    from tkinter import filedialog

    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    try:
        initial_path = Path(initial) if initial else None
        return filedialog.askopenfilename(
            parent=root,
            title="BioSync 실행 파일 선택",
            initialdir=str(initial_path.parent) if initial_path and initial_path.parent.exists() else None,
            initialfile=initial_path.name if initial_path and initial_path.exists() else None,
            filetypes=(("Windows application", "*.exe"), ("All files", "*.*")),
        )
    finally:
        root.destroy()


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


def target_from_ratio(baseline_rr: float, ratio_percent: float) -> tuple[float, float]:
    """Return target rate and period for a direct percentage of baseline RR."""
    if not (1.0 <= baseline_rr <= 60.0):
        raise ValueError("baseline RR must be between 1 and 60 breaths/min")
    if not (10.0 <= ratio_percent <= 300.0):
        raise ValueError("target ratio must be between 10 and 300 percent")
    target_rr = baseline_rr * ratio_percent / 100.0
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


SESSION_NAME = re.compile(r"^\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}")


class BioSyncMonitor:
    """Tails a BioSync recording session.

    Zephyr CSVs (breathing/hr/ecg) are written while recording. E4 CSVs are only
    decoded on Stop, so live EDA comes from e4/live_status.json, which the
    modified BioSync build (release biosync-e4live) writes every 0.25 s.
    """

    def __init__(self, recordings_root: Path):
        self.recordings_root = recordings_root
        self.session_dir: Path | None = None
        self.readers: dict[str, TailCSV] = {}
        self.latest = {"respiration": None, "respiration_rate": None, "eda": None, "hr": None, "ecg": None}
        self.seen: dict[str, float | None] = {k: None for k in self.latest}
        # Sample timestamps as written by BioSync (wall_time / observed_at), not read time.
        self.source_times: dict[str, float | None] = {k: None for k in ("breathing", "hr", "ecg", "eda")}
        self.hr_low_quality: float | None = None
        self.e4_live: dict[str, Any] = {}
        self.e4_source = "none"  # live_status | gsr_csv | none
        self.auto_discover = True
        self._next_discovery = 0.0
        self.last_seen = None
        self.status = "BioSync session not attached"

    def set_root(self, root: str) -> None:
        self.recordings_root = Path(root).expanduser().resolve()
        self.session_dir = None
        self.readers.clear()
        self.status = f"Waiting for BioSync in {self.recordings_root}"

    def _find_latest(self) -> Path | None:
        if not self.recordings_root.exists():
            return None
        candidates = [p for p in self.recordings_root.iterdir() if p.is_dir()]
        # Prefer BioSync's timestamped folder name: an older session's mtime changes
        # when BioSync decodes E4 CSVs on Stop, which must not pull us back to it.
        candidates.sort(key=lambda p: (p.name if SESSION_NAME.match(p.name) else "", p.stat().st_mtime),
                        reverse=True)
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
            self.latest = dict.fromkeys(self.latest)
            self.seen = dict.fromkeys(self.seen)
            self.source_times = dict.fromkeys(self.source_times)
            self.hr_low_quality = None
            self.e4_live, self.e4_source = {}, "none"
            self.status = f"Attached: {session.name}"
        return True

    def _read_e4_live(self) -> None:
        if self.session_dir is None:
            return
        try:
            snapshot = json.loads((self.session_dir / "e4" / "live_status.json").read_text(encoding="utf-8"))
            if isinstance(snapshot, dict):
                self.e4_live = snapshot
        except (OSError, ValueError):
            return  # file absent (original BioSync) or mid-replace; keep last snapshot
        now = time.time()
        gsr_seen = (self.e4_live.get("seen") or {}).get("gsr") or 0
        eda = self.e4_live.get("eda_us")
        if isinstance(eda, (int, float)) and math.isfinite(eda) and eda > 0 and 0 <= now - gsr_seen < 3.0:
            self.latest["eda"] = float(eda)
            self.seen["eda"] = now
            self.source_times["eda"] = self.e4_live.get("observed_at")
            self.e4_source = "live_status"

    def poll(self) -> dict[str, list[dict[str, str]]]:
        if self.auto_discover and time.monotonic() >= self._next_discovery:
            self._next_discovery = time.monotonic() + 1.0
            self.attach_latest()  # follows a new BioSync Start automatically
        if self.session_dir is None:
            self.attach_latest()
        if self.session_dir is None:
            return {"breathing": [], "hr": [], "eda": [], "ecg": []}
        result = {name: reader.read_new() for name, reader in self.readers.items()}
        for row in result["breathing"]:
            self.latest["respiration"] = first_number(row, ("breathing",))
            self.source_times["breathing"] = first_number(row, ("wall_time",))
            self.last_seen = self.seen["respiration"] = time.time()
        for row in result["hr"]:
            hr = first_number(row, ("heart_rate", "hr", "hr_bpm"))
            rr = first_number(row, ("respiration_rate", "resp_rate", "rr"))
            if hr is not None:
                self.latest["hr"] = hr
                self.seen["hr"] = time.time()
            if rr is not None:
                self.latest["respiration_rate"] = rr
                self.seen["respiration_rate"] = time.time()
            quality = row.get("hr_low_quality")
            try:
                self.hr_low_quality = float(quality) if quality not in (None, "") else None
            except ValueError:
                self.hr_low_quality = None
            self.source_times["hr"] = first_number(row, ("wall_time",))
            self.last_seen = time.time()
        for row in result["ecg"]:
            self.latest["ecg"] = first_number(row, ("ecg_mv", "ecg"), ("wall_time", "lsl_time"))
            self.source_times["ecg"] = first_number(row, ("wall_time",))
            self.last_seen = self.seen["ecg"] = time.time()
        for row in result["eda"]:  # only after BioSync Stop; live values below take over while recording
            self.latest["eda"] = first_number(
                row,
                ("eda_us", "gsr_us", "eda", "gsr", "conductance_us", "value"),
                ("wall_time", "lsl_time"),
            )
            self.source_times["eda"] = first_number(row, ("wall_time",))
            self.e4_source = "gsr_csv"
            self.last_seen = self.seen["eda"] = time.time()
        self._read_e4_live()
        return result

    def fresh(self, max_age: float = 5.0) -> dict[str, bool]:
        now = time.time()
        return {k: t is not None and now - t < max_age and self.latest[k] is not None
                for k, t in self.seen.items()}

    @property
    def alive(self) -> bool:
        return self.last_seen is not None and time.time() - self.last_seen < 3.0


class SimulatedSensors(BioSyncMonitor):
    """Synthetic sensor stream for rehearsals without BioSync. Never use for real data."""

    def __init__(self, recordings_root: Path):
        super().__init__(recordings_root)
        self.status = "시뮬레이션 센서 (가짜 값)"
        self.session_dir = Path("SIMULATED")
        self._t0 = time.time()
        self._last_rate = 0.0
        self._rr = 13.0

    def set_root(self, root: str) -> None:
        pass

    def attach_latest(self) -> bool:
        return True

    def poll(self) -> dict[str, list[dict[str, str]]]:
        now = time.time()
        t = now - self._t0
        wave = 60.0 * math.sin(2 * math.pi * (self._rr / 60.0) * t)
        self.latest["respiration"] = wave
        self.seen["respiration"] = self.last_seen = now
        batches: dict[str, list[dict[str, str]]] = {
            "breathing": [{"lsl_time": f"{t:.3f}", "breathing": f"{wave:.2f}"}], "hr": [], "eda": []}
        self.latest["ecg"] = 0.5 * math.sin(2 * math.pi * 1.2 * t)
        self.seen["ecg"] = now
        self.source_times.update(breathing=now, ecg=now)
        if now - self._last_rate >= 1.0:
            self._last_rate = now
            self._rr = 13.0 + 1.2 * math.sin(t / 37.0) + float(np.random.normal(0, 0.15))
            hr = 72.0 + 4.0 * math.sin(t / 23.0) + float(np.random.normal(0, 0.8))
            self.latest.update(respiration_rate=self._rr, hr=hr, eda=1.2 + 0.1 * math.sin(t / 51.0))
            self.seen.update(respiration_rate=now, hr=now, eda=now)
            self.source_times.update(hr=now, eda=now)
            self.hr_low_quality, self.e4_source = 0.0, "simulated"
            batches["hr"].append({"heart_rate": f"{hr:.1f}", "respiration_rate": f"{self._rr:.2f}"})
        return batches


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
    condition: str = "Motion"
    direction: str = "slower"
    percent: float = 30.0
    min_angle: float = -65.0
    max_angle: float = 0.0
    motor_velocity: int = 65


class ExperimentController:
    LOG_FIELDS = [
        "timestamp_iso", "elapsed_s", "condition", "baseline_rr_bpm", "target_rr_bpm",
        "cycle_duration_s", "respiration_raw", "respiration_rate_bpm", "eda_us", "heart_rate_bpm",
        "tilo_phase", "tilo_cycle", "tilo_angle_deg", "tilo_goal_position", "tilo_present_position",
        "biosync_session", "light_level_pct", "sensor_valid", "participant",
        "hr_low_quality", "eda_source", "breathing_source_time", "hr_source_time",
        "ecg_source_time", "eda_source_time",
    ]

    def __init__(self, biosync_root: Path, results_root: Path, simulation: bool = False,
                 simulate_sensors: bool = False, config_path: Path | None = None,
                 tasks_path: Path | None = None):
        self.lock = threading.RLock()
        self.settings = Config(config_path)
        exe = self.settings.get("biosync_exe")
        found = Path(exe) if exe and Path(exe).is_file() else find_biosync(Path(__file__).resolve().parent)
        self.biosync_exe = str(found) if found else ""
        if found:
            try:
                ensure_zephyr_address(found, self.settings.get("zephyr_address"))
            except OSError:
                pass
        if self.settings.get("biosync_root") and not simulate_sensors:
            biosync_root = Path(self.settings.get("biosync_root"))
        elif found and not Path(biosync_root).exists():
            biosync_root = biosync_recordings(found)  # the folder the BioSync beside us records into
        self.monitor = SimulatedSensors(biosync_root) if simulate_sensors else BioSyncMonitor(biosync_root)
        self.simulated = simulation or simulate_sensors
        self.motor = DynamixelMotor(simulation)
        self.light = LightController(simulation)
        self.results_root = results_root
        self.output_parent = results_root
        self.cloud = CloudSync(results_root / "_cloud", lambda: self.settings.get("sheets_url"))
        self.session = Session(self, results_root, self.cloud,
                               tasks_path or Path(__file__).resolve().parent / "tasks" / "arith_sets.json")
        self.signal_lost = False
        self.seconds: list[dict[str, Any]] = []
        self.last_seconds: list[dict[str, Any]] = []
        self.last_summary: dict[str, Any] = {}
        self.control_motion = True
        self.control_light = False
        self.control_light_min = 10.0
        self.control_light_max = 100.0
        self._ports: list[dict[str, str]] = []
        self._ports_at = 0.0
        self.config = ExperimentConfig(min_angle=self.settings.get("min_angle"),
                                       max_angle=self.settings.get("max_angle"))
        self._apply_ratio()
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
        self.notice = ""
        self.test_dir: Path | None = None
        self.segment_source: Path | None = None
        self.last_saved_path: str = ""
        self.log_handle = None
        self.log_writer = None
        self.control_baseline_rr: float | None = None
        self.control_ratio_percent: float = 100.0
        self.control_target_rr: float | None = None
        self.control_cycle_duration: float | None = None
        self.control_min_angle: float = -10.0
        self.control_max_angle: float = 0.0
        # pilot: play one candidate setting (motion angle / light range) at a time and log it
        self.pilot: dict[str, Any] = {"participant": "", "dir": "", "trial": None, "done": []}
        self.pilot_handle = None
        self.pilot_writer = None
        self.pilot_rates: list[float] = []
        # rehearsal (test participant ID): random sensor data, device checks skipped
        self.test_mode = False
        self._real_monitor: BioSyncMonitor | None = None
        self._running = True
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    # ---- settings / session plumbing
    def _apply_ratio(self) -> None:
        ratio = float(self.settings.get("target_ratio_percent"))
        self.config.direction = "slower" if ratio <= 100 else "faster"
        self.config.percent = abs(100.0 - ratio)

    def update_settings(self, values: dict[str, Any]) -> None:
        with self.lock:
            if self.mode in {"baseline", "test"}:
                raise RuntimeError("측정 중에는 파라미터를 바꿀 수 없습니다")
            self.settings.update(values)
            self.config.min_angle = self.settings.get("min_angle")
            self.config.max_angle = self.settings.get("max_angle")
            self._apply_ratio()
            if self.baseline_rr is not None:
                self.target_rr, self.cycle_duration = target_from_baseline(
                    self.baseline_rr, self.config.direction, self.config.percent)
            self.notice = "파라미터를 저장했습니다"

    def adopt_session(self, directory: Path, participant: str, baseline_rr: float | None) -> None:
        directory.mkdir(parents=True, exist_ok=True)
        self.output_parent = directory
        self.config.participant = participant
        self.baseline_rr = self.target_rr = self.cycle_duration = self.baseline_source = None
        if baseline_rr is not None:
            self.baseline_rr, self.baseline_source = float(baseline_rr), "measured"
            self.target_rr, self.cycle_duration = target_from_baseline(
                self.baseline_rr, self.config.direction, self.config.percent)

    def set_test_mode(self, on: bool) -> None:
        """Swap in random sensor data for a rehearsal session and put the real source back after."""
        with self.lock:
            if on and not self.test_mode:
                self._real_monitor, self.monitor = self.monitor, SimulatedSensors(self.results_root)
            elif not on and self.test_mode and self._real_monitor is not None:
                self.monitor, self._real_monitor = self._real_monitor, None
            self.test_mode = on

    def release_session(self) -> None:
        self.set_test_mode(False)
        self.output_parent = self.results_root
        self.baseline_rr = self.target_rr = self.cycle_duration = self.baseline_source = None

    def prepare_block(self, condition: str, session_name: str) -> None:
        if condition not in VALID_CONDITIONS:
            raise ValueError("Invalid condition")
        # every condition needs the light: Static holds it at light_base; unconnected, the board runs on its own
        if not self.light.connected and not self.test_mode:
            raise RuntimeError("조명(Arduino)을 먼저 연결하세요")
        self.config.condition = condition
        self.config.session_name = safe_name(session_name)

    def cancel_baseline(self) -> None:
        with self.lock:
            if self.mode == "baseline":
                self.mode = "idle"
                self.notice = "베이스라인을 취소했습니다"

    def _sensors_ok(self) -> bool:
        fresh = self.monitor.fresh()
        ok = fresh["respiration"] and fresh["respiration_rate"] and fresh["hr"] and fresh["ecg"]
        return bool(ok and (fresh["eda"] or not self.settings.get("require_eda")))

    def _export_segments(self, destination: Path, start: float, end: float, source: Path | None) -> None:
        """Copy this interval's raw BioSync rows next to the dashboard log (background)."""
        if source is None or not source.is_dir():
            return

        def run() -> None:
            time.sleep(2.0)  # let BioSync flush the last rows of the interval
            folder = destination / "sensor_segments"
            manifest: dict[str, Any] = {
                "start_epoch": start, "end_epoch": end, "source_session": str(source), "files": {},
                "note": "BioSync 원본에서 이 구간(wall_time 기준)만 잘라 복사했습니다. 원본은 BioSync 세션에 그대로 있습니다.",
            }
            try:
                folder.mkdir(exist_ok=True)
                for name in ("hr.csv", "ecg.csv", "breathing.csv"):
                    path = source / "zephyr" / name
                    if not path.exists():
                        continue
                    count = 0
                    with path.open(encoding="utf-8-sig", newline="") as src, \
                            (folder / name).open("w", encoding="utf-8-sig", newline="") as dst:
                        reader = csv.DictReader(src)
                        writer = csv.DictWriter(dst, fieldnames=reader.fieldnames or [])
                        writer.writeheader()
                        for row in reader:
                            stamp = first_number(row, ("wall_time",))
                            if stamp is not None and start <= stamp <= end:
                                writer.writerow(row)
                                count += 1
                    manifest["files"][name] = count
                live = source / "e4" / "live_samples.jsonl"
                if live.exists():
                    count = 0
                    with live.open(encoding="utf-8") as src, \
                            (folder / "e4_observations.jsonl").open("w", encoding="utf-8") as dst:
                        for line in src:
                            try:
                                record = json.loads(line)
                            except ValueError:
                                continue
                            if start <= (record.get("observed_at") or 0) <= end:
                                dst.write(line)
                                count += 1
                    manifest["files"]["e4_observations.jsonl"] = count
                    manifest["e4_note"] = ("E4 수신 시각과 최근 PPG·EDA 버퍼입니다. 버퍼가 겹칠 수 있어 원시 표본열로 "
                                           "해석하면 안 됩니다. E4 원시 패킷은 BioSync 세션의 raw.sqlite에 있습니다.")
                else:
                    manifest["e4_note"] = "live_samples.jsonl 없음: 수정 BioSync(biosync-e4live)가 아닙니다."
            except Exception as exc:  # never break the experiment over a copy
                manifest["error"] = str(exc)
            try:
                (folder / "interval.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2),
                                                      encoding="utf-8")
            except OSError:
                pass  # results folder removed meanwhile (e.g. test cleanup)

        threading.Thread(target=run, daemon=True).start()

    def _summarize(self) -> dict[str, Any]:
        def mean(key: str) -> float | None:
            values = [r[key] for r in self.seconds if isinstance(r.get(key), (int, float))]
            return round(float(np.mean(values)), 4) if values else None
        n = len(self.seconds)
        valid = sum(1 for r in self.seconds if r["sensor_valid"])
        return {"seconds_logged": n, "valid_percent": round(100.0 * valid / n, 1) if n else None,
                "mean_rr_bpm": mean("respiration_rate_bpm"), "mean_hr_bpm": mean("heart_rate_bpm"),
                "mean_eda_us": mean("eda_us"), "signal_lost": self.signal_lost}

    def set_config(self, data: dict[str, Any]) -> None:
        with self.lock:
            condition = str(data.get("condition", self.config.condition))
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
            )
            if self.baseline_rr is not None:
                self.target_rr, self.cycle_duration = target_from_baseline(
                    self.baseline_rr, self.config.direction, self.config.percent
                )

    def start_baseline(self) -> None:
        with self.lock:
            if self.mode != "idle":
                raise RuntimeError("Finish the current baseline/test first")
            if not self.monitor.attach_latest():
                raise RuntimeError("No BioSync session found. Start recording in BioSync first.")
            self.mode = "baseline"
            self.baseline_started_at = time.time()
            self.segment_source = self.monitor.session_dir
            self.baseline_rows.clear()
            self.baseline_rates.clear()
            self.baseline_wave.clear()
            self.seconds, self.signal_lost = [], False
            self.notice = "베이스라인 측정 중입니다"

    def stop_baseline(self) -> None:
        with self.lock:
            if self.mode != "baseline":
                raise RuntimeError("Baseline is not running")
            duration = time.time() - self.baseline_started_at
            valid_rates = [x for x in self.baseline_rates if 3.0 <= x <= 40.0]
            method = "Zephyr respiration_rate mean"
            rr = float(np.mean(valid_rates)) if valid_rates else estimate_rr_from_waveform(self.baseline_wave)
            if rr is None:
                raise RuntimeError("Could not calculate RR: no valid respiration_rate or breathing waveform")
            if not valid_rates:
                method = "breathing waveform peak intervals"
            self.baseline_rr = rr
            self.baseline_source = "measured"
            self.target_rr, self.cycle_duration = target_from_baseline(
                rr, self.config.direction, self.config.percent
            )
            stamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
            out_dir = self.output_parent / f"{stamp}_{self.config.participant}_baseline"
            out_dir.mkdir(parents=True, exist_ok=True)
            if self.baseline_rows:
                with (out_dir / "baseline_log.csv").open("w", newline="", encoding="utf-8-sig") as handle:
                    writer = csv.DictWriter(handle, fieldnames=self.LOG_FIELDS)
                    writer.writeheader()
                    writer.writerows(self.baseline_rows)
            metadata = {
                "created_at": iso_now(), "participant": self.config.participant,
                "duration_s": duration, "baseline_rr_bpm": rr, "method": method,
                "target_rr_bpm": self.target_rr, "cycle_duration_s": self.cycle_duration,
                "rate_change_definition": "percent is applied to breaths/min",
                "direction": self.config.direction, "percent": self.config.percent,
                "biosync_session": str(self.monitor.session_dir or ""),
                "warning": "Baseline shorter than 180 seconds" if duration < 180 else "",
                "simulated_sensors": isinstance(self.monitor, SimulatedSensors),
            }
            self.last_seconds, self.last_summary = self.seconds, self._summarize()
            metadata["quality"] = self.last_summary
            (out_dir / "baseline_metadata.json").write_text(
                json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            if isinstance(self.monitor, BioSyncMonitor) and not isinstance(self.monitor, SimulatedSensors):
                self._export_segments(out_dir, self.baseline_started_at, time.time(), self.segment_source)
            self.last_saved_path = str(out_dir)
            self.mode = "idle"
            self.notice = f"베이스라인 저장 완료 · 평균 {rr:.2f}회/분 ({duration:.0f}초)"

    def set_manual_baseline(self, rr: float) -> None:
        """Set a clearly-labelled temporary RR for motor/UI testing only."""
        with self.lock:
            if self.mode != "idle":
                raise RuntimeError("Finish the current baseline/test first")
            rr = float(rr)
            if not (6.0 <= rr <= 30.0):
                raise ValueError("Temporary RR must be between 6 and 30 breaths/min")
            self.baseline_rr = rr
            self.baseline_source = "manual_test_value"
            self.target_rr, self.cycle_duration = target_from_baseline(
                rr, self.config.direction, self.config.percent
            )
            self.notice = (
                f"Temporary test RR applied: {rr:.2f} breaths/min. "
                "Do not use this as a measured participant baseline."
            )

    def check_test_ready(self) -> None:
        """Everything start_test needs, checked without starting (so START fails on the admin side)."""
        with self.lock:
            if self.mode != "idle":
                raise RuntimeError("Finish the current baseline/test first")
            if self.baseline_rr is None or self.target_rr is None:
                raise RuntimeError("Complete baseline first")
            if not self.monitor.attach_latest() and self.baseline_source != "manual_test_value":
                raise RuntimeError("BioSync session is not available")
            if self.config.condition in {"Motion", "Light+Motion"} and not self.motor.connected and not self.test_mode:
                raise RuntimeError("Connect the Dynamixel or start the server with --simulate")

    def start_test(self) -> None:
        with self.lock:
            self.check_test_ready()
            stamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S-%f")
            label = safe_name(self.config.session_name)
            self.seconds, self.signal_lost = [], False
            self.test_dir = self.output_parent / f"{stamp}_{label}"
            self.test_dir.mkdir(parents=True, exist_ok=False)
            self.log_handle = (self.test_dir / "test_log.csv").open("w", newline="", encoding="utf-8-sig")
            self.log_writer = csv.DictWriter(self.log_handle, fieldnames=self.LOG_FIELDS)
            self.log_writer.writeheader()
            self.started_at = time.time()
            self.segment_source = self.monitor.session_dir
            self.cycle = 0
            self.phase = "inspiration" if self.config.condition in {"Motion", "Light+Motion"} else "static"
            self.mode = "test"
            self.notice = "과제 구간 기록을 시작했습니다"

    def stop_test(self, extra: dict[str, Any] | None = None) -> None:
        with self.lock:
            if self.mode != "test":
                raise RuntimeError("TEST is not running")
            duration = time.time() - self.started_at
            self.mode = "idle"
            self.phase = "returning_home"
            self.motor.return_home()
            if self.log_handle:
                self.log_handle.flush()
                os.fsync(self.log_handle.fileno())
                self.log_handle.close()
            self.last_seconds, self.last_summary = self.seconds, self._summarize()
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
                "light": {"connected": self.light.connected, "base_pct": self.settings.get("light_base"),
                          "min_pct": self.settings.get("light_min"), "max_pct": self.settings.get("light_max"),
                          "simulation": self.light.simulation},
                "quality": self.last_summary,
                "simulated_sensors": isinstance(self.monitor, SimulatedSensors),
                **(extra or {}),
            }
            (self.test_dir / "metadata.json").write_text(
                json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            if not isinstance(self.monitor, SimulatedSensors):
                self._export_segments(self.test_dir, self.started_at, time.time(), self.segment_source)
            self.last_saved_path = str(self.test_dir)
            self.log_handle = self.log_writer = None
            self.notice = f"기록 저장 완료 ({duration:.0f}초) · TILO가 초기 위치로 돌아갑니다"

    def start_tilo_control(
        self,
        baseline_rr: float,
        ratio_percent: float,
        min_angle: float,
        max_angle: float,
        cycle_duration: float | None = None,
        motion: bool = True,
        light: bool = False,
        light_min: float | None = None,
        light_max: float | None = None,
    ) -> None:
        """Run the existing TILO trajectory without BioSync or experiment logging."""
        with self.lock:
            if self.mode != "idle":
                raise RuntimeError("Finish the current baseline/test/control first")
            if not motion and not light:
                raise ValueError("Motion 또는 Lighting 중 하나는 켜야 합니다")
            if motion and not self.motor.connected:
                raise RuntimeError("Connect the Dynamixel or start the server with --simulate")
            if light and not self.light.connected:
                raise RuntimeError("조명(Arduino)을 먼저 연결하세요")
            self.control_motion, self.control_light = bool(motion), bool(light)
            self.control_light_min = float(self.settings.get("light_min") if light_min is None else light_min)
            self.control_light_max = float(self.settings.get("light_max") if light_max is None else light_max)
            if not (0 <= self.control_light_min <= self.control_light_max <= 100):
                raise ValueError("조명 밝기는 0 ≤ 최소 ≤ 최대 ≤ 100 이어야 합니다")
            baseline_rr = float(baseline_rr)
            ratio_percent = float(ratio_percent)
            min_angle = float(min_angle)
            max_angle = float(max_angle)
            if not (-360.0 <= min_angle < max_angle <= 360.0):
                raise ValueError("Angles must satisfy -360 ≤ min < max ≤ 360")
            target_rr, calculated_cycle = target_from_ratio(baseline_rr, ratio_percent)
            if cycle_duration is None:
                cycle_duration = calculated_cycle
            cycle_duration = float(cycle_duration)
            if not (1.0 <= cycle_duration <= 60.0):
                raise ValueError("Cycle duration must be between 1 and 60 seconds")
            self.control_baseline_rr = baseline_rr
            self.control_ratio_percent = ratio_percent
            self.control_target_rr = 60.0 / cycle_duration
            self.control_cycle_duration = cycle_duration
            self.control_min_angle = min_angle
            self.control_max_angle = max_angle
            self.started_at = time.time()
            self.cycle = 0
            self.phase = "inspiration"
            self.mode = "control"
            self.notice = (
                f"TILO control running: {self.control_target_rr:.2f} breaths/min, "
                f"{cycle_duration:.2f}s/cycle, {min_angle:g}° to {max_angle:g}°"
            )

    def stop_tilo_control(self) -> None:
        with self.lock:
            if self.mode != "control":
                raise RuntimeError("TILO control is not running")
            self.mode = "idle"
            self.phase = "returning_home"
            self.motor.return_home()
            self.notice = "TILO control stopped; returning to the stored initial position"

    # ---- pilot (parameter comparison)
    def pilot_begin(self, participant: str) -> None:
        with self.lock:
            if self.mode != "idle":
                raise RuntimeError("진행 중인 측정/재생을 먼저 끝내세요")
            if self.session.active:
                raise RuntimeError("User Eval 세션이 진행 중입니다. 먼저 종료하세요")
            pid = safe_id(participant)
            if not pid:
                raise ValueError("파일럿 참가자 ID를 입력하세요 (예: PL01)")
            folder = self.results_root / "pilot" / pid
            folder.mkdir(parents=True, exist_ok=True)
            done = []
            summary = folder / "trials.jsonl"
            if summary.exists():
                done = [json.loads(line) for line in summary.read_text(encoding="utf-8").splitlines() if line.strip()]
            self.pilot = {"participant": pid, "dir": str(folder), "trial": None, "done": done}
            self.config.participant = pid
            self.output_parent = folder  # the pilot baseline is saved here too
            self.notice = f"{pid} 파일럿 시작 · 저장 위치 results/pilot/{pid}"

    def pilot_trial_start(self, p: dict[str, Any]) -> None:
        with self.lock:
            if not self.pilot["participant"]:
                raise RuntimeError("먼저 파일럿 참가자 ID로 시작하세요")
            if self.mode != "idle":
                raise RuntimeError("재생 중인 설정을 먼저 멈추세요")
            kind = str(p.get("kind", "motion"))
            motion, light = kind in {"motion", "both"}, kind in {"light", "both", "static"}  # static: floor = max, steady light
            if motion and not PILOT_MIN_ANGLE <= float(p.get("min_angle", 0)) < 0:
                raise ValueError(f"팽창 각도는 {PILOT_MIN_ANGLE:g}° ~ 0° 사이(음수)로 정하세요")
            seconds = float(p.get("seconds") or 60)
            if not 5 <= seconds <= 1800:
                raise ValueError("재생 시간은 5~1800초로 정하세요")
            self.start_tilo_control(
                baseline_rr=float(p["baseline_rr"]), ratio_percent=float(p.get("ratio_percent", 70)),
                min_angle=float(p.get("min_angle", self.settings.get("min_angle"))),
                max_angle=float(p.get("max_angle", self.settings.get("max_angle"))),
                motion=motion, light=light,
                light_min=float(p.get("light_min", self.settings.get("light_min"))),
                light_max=float(p.get("light_max", self.settings.get("light_max"))))
            trial = {
                "participant": self.pilot["participant"], "trial_id": safe_id(str(p.get("trial_id") or "trial")),
                "label": str(p.get("label") or ""), "kind": kind, "viewing": str(p.get("viewing") or "direct"),
                "tone": str(p.get("tone") or ""),
                "min_angle": self.control_min_angle if motion else None,
                "max_angle": self.control_max_angle if motion else None,
                "light_min": self.control_light_min if light else None,
                "light_max": self.control_light_max if light else None,
                "baseline_rr": self.control_baseline_rr, "ratio_percent": self.control_ratio_percent,
                "target_rr": self.control_target_rr, "cycle_duration_s": self.control_cycle_duration,
                "seconds": seconds, "started_at": iso_now(), "simulated": self.simulated,
            }
            if not self.monitor.alive:
                self.monitor.attach_latest()
            stamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
            path = Path(self.pilot["dir"]) / f"{stamp}_{trial['trial_id']}.csv"
            self.pilot_handle = path.open("w", newline="", encoding="utf-8-sig")
            self.pilot_writer = csv.DictWriter(self.pilot_handle, fieldnames=list(self._row(0).keys()) + ["pilot_trial"],
                                               extrasaction="ignore")
            self.pilot_writer.writeheader()
            self.pilot_rates = []
            trial["log_file"] = path.name
            self.pilot["trial"] = trial
            self.notice = f"재생 중: {trial['label'] or trial['trial_id']} ({seconds:.0f}초)"

    def pilot_finish(self, reason: str = "stopped") -> None:
        with self.lock:
            trial = self.pilot["trial"]
            if not trial:
                raise RuntimeError("재생 중인 설정이 없습니다")
            if self.mode == "control":
                self.stop_tilo_control()
            if self.pilot_handle:
                self.pilot_handle.close()
            self.pilot_handle = self.pilot_writer = None
            rates = self.pilot_rates
            trial.update(ended_at=iso_now(), end_reason=reason,
                         mean_rr_bpm=round(float(np.mean(rates)), 3) if rates else None,
                         rr_samples=len(rates), rating=None)
            self.pilot["trial"] = None
            self.pilot["done"].append(trial)
            self._pilot_save()
            self.notice = f"{trial['label'] or trial['trial_id']} 끝 · 평가를 입력하세요"

    def pilot_rate(self, index: int, rating: dict[str, Any]) -> None:
        with self.lock:
            done = self.pilot["done"]
            if not 0 <= index < len(done):
                raise ValueError("평가할 재생 기록을 찾지 못했습니다")
            done[index]["rating"] = {**rating, "rated_at": iso_now()}
            self._pilot_save()
            self.notice = "평가 저장 완료"

    def _pilot_save(self) -> None:
        folder = Path(self.pilot["dir"])
        lines = "".join(json.dumps(t, ensure_ascii=False) + "\n" for t in self.pilot["done"])
        (folder / "trials.jsonl").write_text(lines, encoding="utf-8")
        keys = ["participant", "trial_id", "label", "kind", "viewing", "tone", "min_angle", "max_angle",
                "light_min", "light_max", "baseline_rr", "ratio_percent", "target_rr", "cycle_duration_s",
                "seconds", "started_at", "ended_at", "end_reason", "mean_rr_bpm", "rr_samples", "log_file", "simulated"]
        rating_keys = sorted({k for t in self.pilot["done"] for k in (t.get("rating") or {})})
        with (folder / "trials.csv").open("w", newline="", encoding="utf-8-sig") as handle:
            writer = csv.writer(handle)
            writer.writerow(keys + [f"rating_{k}" for k in rating_keys])
            for t in self.pilot["done"]:
                r = t.get("rating") or {}
                writer.writerow([t.get(k) for k in keys] + [r.get(k) for k in rating_keys])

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
            "light_level_pct": f"{self.light.level:.1f}", "sensor_valid": self._sensors_ok(),
            "participant": self.config.participant,
            "hr_low_quality": self.monitor.hr_low_quality, "eda_source": self.monitor.e4_source,
            **{f"{k}_source_time": v for k, v in self.monitor.source_times.items()},
        }

    def _update_motion(self, now: float) -> None:
        testing, control_motion = self.mode == "test", self.mode == "control"
        motion_on = (testing and self.config.condition in {"Motion", "Light+Motion"}) or (
            control_motion and self.control_motion)
        light_on = (testing and self.config.condition in {"Light", "Light+Motion"}) or (
            control_motion and self.control_light)
        if not motion_on and not light_on:
            self.angle_deg = 0.0
            self._light_cycle = None
            # during a pilot the light rests fully off, so every candidate starts from darkness
            self.light.set_level(0 if self.pilot["participant"] else self.settings.get("light_base"))
            return
        cycle_duration = self.control_cycle_duration if control_motion else self.cycle_duration
        min_angle = self.control_min_angle if control_motion else self.config.min_angle
        max_angle = self.control_max_angle if control_motion else self.config.max_angle
        if not cycle_duration:
            self.angle_deg = 0.0
            return
        elapsed = now - self.started_at
        cycle_position = (elapsed % cycle_duration) / cycle_duration
        self.cycle = int(elapsed / cycle_duration) + 1
        legacy_timing = control_motion and not self.pilot["trial"]
        phase_split = CONTROL_INSPIRATION_FRACTION if legacy_timing else INSPIRATION_FRACTION
        self.phase = "inspiration" if cycle_position < phase_split else "expiration"
        if legacy_timing and cycle_position < phase_split:
            trajectory_position = (cycle_position / phase_split) * INSPIRATION_FRACTION
        elif legacy_timing:
            trajectory_position = INSPIRATION_FRACTION + (
                (cycle_position - phase_split) / (1.0 - phase_split)
            ) * (1.0 - INSPIRATION_FRACTION)
        else:
            trajectory_position = cycle_position
        norm = blender_waveform_normalized(trajectory_position)  # 1 = contracted, 0 = fully expanded
        if motion_on:
            self.angle_deg = min_angle + (max_angle - min_angle) * norm
            self.motor.set_angle(self.angle_deg)
        else:
            self.angle_deg = 0.0
        if light_on:  # brightest at full expansion, in phase with the motion
            low = self.control_light_min if control_motion else self.settings.get("light_min")
            high = self.control_light_max if control_motion else self.settings.get("light_max")
            # The firmware draws the same waveform itself: send the rhythm once, re-sync each breath.
            self.light.start_rhythm(cycle_duration, low, high)
            if self.cycle != getattr(self, "_light_cycle", None):
                if getattr(self, "_light_cycle", None) is not None:
                    self.light.sync_cycle()
                self._light_cycle = self.cycle
            self.light.note_level(low + (high - low) * (1.0 - norm))
        else:
            self._light_cycle = None
            self.light.set_level(self.settings.get("light_base"))

    def _loop(self) -> None:
        last_poll = last_log = 0.0
        while self._running:
            now = time.time()
            try:
                with self.lock:
                    if now - last_poll >= 0.2:
                        batches = self.monitor.poll()
                        if self.mode == "baseline":
                            for row in batches["hr"]:
                                rr = first_number(row, ("respiration_rate", "resp_rate", "rr"))
                                if rr is not None:
                                    self.baseline_rates.append(rr)
                            for row in batches["breathing"]:
                                t = first_number(row, ("lsl_time", "wall_time"))
                                v = first_number(row, ("breathing",))
                                if t is not None and v is not None:
                                    self.baseline_wave.append((t, v))
                        last_poll = now
                        self.session.tick(now)
                        if self.mode in {"baseline", "test"}:
                            start = self.baseline_started_at if self.mode == "baseline" else self.started_at
                            second = int(now - start)
                            ok = self._sensors_ok()
                            if not ok and not self.signal_lost and second >= 3:
                                self.signal_lost = True
                                self.last_error = "센서 신호가 끊겼습니다. BioSync와 센서 착용 상태를 확인하세요"
                            if second >= len(self.seconds):
                                latest = self.monitor.latest
                                self.seconds.append({
                                    "elapsed_s": second, "timestamp_iso": iso_now(),
                                    "respiration_rate_bpm": latest["respiration_rate"],
                                    "heart_rate_bpm": latest["hr"], "eda_us": latest["eda"],
                                    "tilo_angle_deg": round(self.angle_deg, 2),
                                    "light_level_pct": round(self.light.level, 1), "sensor_valid": ok,
                                })
                    self._update_motion(now)
                    self.motor.update_present()
                    if now - last_log >= 0.1:
                        if self.mode == "baseline":
                            elapsed = now - self.baseline_started_at
                            self.baseline_rows.append(self._row(elapsed))
                        elif self.mode == "test" and self.log_writer:
                            self.log_writer.writerow(self._row(now - self.started_at))
                            self.log_handle.flush()
                        elif self.mode == "control" and self.pilot_writer:
                            row = self._row(now - self.started_at)
                            row["pilot_trial"] = self.pilot["trial"]["trial_id"] if self.pilot["trial"] else ""
                            self.pilot_writer.writerow(row)
                            self.pilot_handle.flush()
                            rr = row.get("respiration_rate_bpm")
                            if isinstance(rr, (int, float)) and 3.0 <= rr <= 40.0:
                                self.pilot_rates.append(float(rr))
                        last_log = now
                    trial = self.pilot["trial"]
                    if trial and self.mode == "control" and now - self.started_at >= trial["seconds"]:
                        self.pilot_finish("completed")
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
            elif self.mode == "control" and self.started_at:
                elapsed = time.time() - self.started_at
            if time.time() - self._ports_at > 3.0:
                self._ports, self._ports_at = list_serial_ports(), time.time()
            fresh = self.monitor.fresh()
            return {
                "session": self.session.admin_view(), "cloud": self.cloud.status(),
                "settings": dict(self.settings.data), "ports": self._ports,
                "checks": {**fresh, "sensors_ok": self._sensors_ok()},
                "signal_lost": self.signal_lost, "simulated": self.simulated, "test_mode": self.test_mode,
                "simulated_sensors": isinstance(self.monitor, SimulatedSensors),
                "light": {"connected": self.light.connected, "status": self.light.status,
                          "level": self.light.level, "simulation": self.light.simulation},
                "mode": self.mode, "elapsed_s": elapsed, "config": asdict(self.config),
                "baseline_rr": self.baseline_rr, "target_rr": self.target_rr,
                "baseline_source": self.baseline_source,
                "cycle_duration": self.cycle_duration, "phase": self.phase,
                "cycle": self.cycle, "angle_deg": self.angle_deg,
                "sensor": self.monitor.latest, "biosync_alive": self.monitor.alive,
                "e4": {"source": self.monitor.e4_source, "status": self.monitor.e4_live.get("status"),
                       "live_file": bool(self.monitor.e4_live)},
                "sensor_source_times": self.monitor.source_times,
                "biosync_status": self.monitor.status,
                "biosync_root": str(self.monitor.recordings_root),
                "biosync_exe": self.biosync_exe,
                "biosync_session": str(self.monitor.session_dir or ""),
                "results_root": str(self.results_root),
                "active_output_path": str(self.test_dir or "") if self.mode == "test" else "",
                "last_saved_path": self.last_saved_path,
                "control": {
                    "running": self.mode == "control",
                    "motion": self.control_motion, "light": self.control_light,
                    "light_min": self.control_light_min, "light_max": self.control_light_max,
                    "baseline_rr": self.control_baseline_rr,
                    "ratio_percent": self.control_ratio_percent,
                    "target_rr": self.control_target_rr,
                    "cycle_duration": self.control_cycle_duration,
                    "min_angle": self.control_min_angle,
                    "max_angle": self.control_max_angle,
                    "inspiration_fraction": CONTROL_INSPIRATION_FRACTION,
                    "inspiration_expiration_ratio": "1:1.2",
                    "trajectory_split": INSPIRATION_FRACTION,
                },
                "motor": {"connected": self.motor.connected, "status": self.motor.status,
                          "id": self.motor.motor_id, "home": self.motor.home_position,
                          "goal": self.motor.goal_position, "present": self.motor.present_position,
                          "simulation": self.motor.simulation},
                "pilot": {**self.pilot, "remaining_s": (
                    max(0.0, self.pilot["trial"]["seconds"] - (time.time() - self.started_at))
                    if self.pilot["trial"] and self.mode == "control" else None)},
                "notice": self.notice, "error": self.last_error,
            }

    def close(self) -> None:
        self._running = False
        if self.mode == "test":
            if self.session.active:
                self.session.end_block("aborted")
            else:
                self.stop_test()
        elif self.mode == "control":
            self.stop_tilo_control()
        self.motor.return_home()
        self.motor.disconnect()
        self.light.set_level(0)
        self.light.disconnect()
        self.cloud.close()


async def handle_command(controller: ExperimentController, message: str) -> None:
    payload = json.loads(message)
    command = payload.get("command")
    controller.last_error = ""
    if command == "set_config":
        controller.set_config(payload)
    elif command == "set_biosync_root":
        controller.monitor.set_root(str(payload["path"]))
        controller.monitor.attach_latest()
    elif command == "choose_biosync_root":
        selected = await asyncio.to_thread(choose_directory, str(controller.monitor.recordings_root))
        if selected:
            controller.settings.update({"biosync_root": selected})
            controller.monitor.set_root(selected)
            controller.monitor.attach_latest()
            controller.notice = "BioSync recordings 폴더가 선택되었습니다."
    elif command == "choose_biosync_exe":
        selected = await asyncio.to_thread(choose_executable, controller.biosync_exe)
        if selected:
            controller.settings.update({"biosync_exe": selected})
            controller.biosync_exe = selected
            controller.notice = "BioSync 실행 파일이 선택되었습니다."
    elif command == "attach_biosync":
        if not controller.monitor.attach_latest():
            raise RuntimeError(controller.monitor.status)
    elif command == "launch_biosync":
        exe = Path(str(payload["path"])).expanduser().resolve()
        if not exe.exists():
            raise FileNotFoundError(exe)
        try:
            ensure_zephyr_address(exe, controller.settings.get("zephyr_address"))
        except OSError:
            pass  # BioSync still opens; the address can be typed in its window
        subprocess.Popen([str(exe)], cwd=str(exe.parent))
        controller.biosync_exe = str(exe)
        controller.notice = "BioSync opened. Click Start in BioSync, then Attach newest session here."
    elif command == "connect_motor":
        requested = payload.get("id")
        requested_id = None if requested in (None, "", "auto") else int(requested)
        controller.settings.update({"motor_port": str(payload.get("port", "")), "motor_id": str(requested or "auto")})
        await asyncio.to_thread(
            controller.motor.connect,
            str(payload.get("port", "COM9")), requested_id, controller.config.motor_velocity,
        )
    elif command == "disconnect_motor":
        controller.motor.disconnect()
    elif command == "return_home":
        controller.motor.return_home()
    elif command == "connect_light":
        controller.settings.update({"light_port": str(payload.get("port", ""))})
        await asyncio.to_thread(controller.light.connect, str(payload.get("port", "")))
    elif command == "disconnect_light":
        controller.light.disconnect()
    elif command == "set_settings":
        controller.update_settings(dict(payload.get("values") or {}))
    elif command == "cloud_test":
        await asyncio.to_thread(controller.cloud.ping)
        controller.notice = "Google Sheets 연결 확인 완료"
    elif command == "session_start":
        with controller.lock:
            controller.session.start(str(payload.get("participant", "")), payload.get("order") or None,
                                     str(payload.get("kind") or "main"))
    elif command == "session_end":
        with controller.lock:
            controller.session.end(str(payload.get("reason", "completed")))
    elif command == "test_skip":
        with controller.lock:
            controller.notice = controller.session.skip()
    elif command == "open_results":
        folder = controller.session.dir if controller.session.d else controller.results_root
        if hasattr(os, "startfile") and folder.exists():
            os.startfile(folder)  # type: ignore[attr-defined]
    elif command == "shutdown":
        if controller.session.active:
            raise RuntimeError("진행 중인 세션을 먼저 종료하세요")
        controller.notice = "프로그램을 종료합니다"
        from participant_screen import close_participant_screen
        await asyncio.to_thread(close_participant_screen)
        loop = asyncio.get_running_loop()
        loop.call_later(0.6, lambda: [task.cancel() for task in asyncio.all_tasks(loop)])
    elif command == "session_goto":
        with controller.lock:
            controller.session.goto(str(payload.get("stage")))
    elif command == "block_start":
        with controller.lock:
            controller.session.begin_block()
    elif command == "block_cancel_ready":
        with controller.lock:
            controller.session.cancel_ready()
    elif command == "rest_end":
        with controller.lock:
            controller.session.end_rest()
    elif command == "block_abort":
        with controller.lock:
            controller.session.end_block("aborted")
    elif command == "baseline_start":
        with controller.lock:
            controller.session.begin_baseline() if controller.session.active else controller.start_baseline()
    elif command == "baseline_stop":
        with controller.lock:
            controller.session.finish_baseline() if controller.session.active else controller.stop_baseline()
    elif command == "baseline_cancel":
        with controller.lock:
            controller.cancel_baseline()
            if controller.session.active:
                controller.session.goto("setup")
    elif command == "manual_baseline":
        controller.set_manual_baseline(float(payload["rr"]))
    elif command == "session_apply_baseline":
        # Use a baseline measured earlier (e.g. in pilot mode) for the session instead of re-measuring.
        with controller.lock:
            d = controller.session._need()
            if d["stage"] not in {"pre_survey", "setup", "baseline_done"}:
                raise RuntimeError("본실험이 시작된 뒤에는 베이스라인을 바꿀 수 없습니다")
            controller.set_manual_baseline(float(payload["rr"]))
            controller.baseline_source = str(payload.get("source") or "applied_earlier_measurement")
            d["baseline_rr"], d["target_rr"] = controller.baseline_rr, controller.target_rr
            d["baseline_source"] = controller.baseline_source
            d["baseline_dir"] = str(payload.get("source_dir") or "")
            controller.session._stage("baseline_done")
            controller.notice = f"베이스라인 {controller.baseline_rr:.2f}회/분 적용 · 목표 {controller.target_rr:.2f}회/분"
    elif command == "test_start":
        controller.start_test()
    elif command == "test_stop":
        controller.stop_test()
    elif command == "tilo_control_start":
        controller.start_tilo_control(
            baseline_rr=float(payload["baseline_rr"]),
            ratio_percent=float(payload["ratio_percent"]),
            min_angle=float(payload["min_angle"]),
            max_angle=float(payload["max_angle"]),
            cycle_duration=(
                None if payload.get("cycle_duration") in (None, "")
                else float(payload["cycle_duration"])
            ),
            motion=bool(payload.get("motion", True)),
            light=bool(payload.get("light", False)),
            light_min=payload.get("light_min"),
            light_max=payload.get("light_max"),
        )
    elif command == "tilo_control_stop":
        if controller.pilot["trial"]:
            controller.pilot_finish("stopped")
        else:
            controller.stop_tilo_control()
    elif command == "pilot_begin":
        controller.pilot_begin(str(payload.get("participant", "")))
    elif command == "pilot_trial_start":
        controller.pilot_trial_start(payload)
    elif command == "pilot_trial_stop":
        controller.pilot_finish("stopped")
    elif command == "pilot_rate":
        controller.pilot_rate(int(payload.get("index", -1)), dict(payload.get("rating") or {}))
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
            await asyncio.sleep(0.1)

    async with websockets.serve(client_handler, host, port):
        print(f"WebSocket: ws://{host}:{port}")
        await broadcaster()


def main() -> None:
    base = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser()
    parser.add_argument("--biosync-dir", default=str(base / "BioSync" / "recordings"))
    parser.add_argument("--results-dir", default=str(base / "results"))
    parser.add_argument("--simulate", action="store_true", help="simulate motor and light; still reads real BioSync CSVs")
    parser.add_argument("--simulate-sensors", action="store_true", help="also generate fake sensor values (rehearsal only)")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--web-port", type=int, default=5173)
    parser.add_argument("--ws-port", type=int, default=8765)
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--participant-screen", action="store_true",
                        help="also open /p full screen (kiosk) on the second monitor")
    args = parser.parse_args()

    # Second launch (e.g. run_dashboard.bat double-clicked twice): don't start another server that
    # would share the port and the outbox. Show the running one instead.
    from tilo_hub import port_taken
    busy = [p for p in (args.web_port, args.ws_port) if port_taken(args.host, p)]
    if busy:
        url = f"http://{args.host}:{args.web_port}"
        print("=" * 60)
        print(" TILO 대시보드가 이미 실행 중입니다. 새로 켜지 않았습니다.")
        print(f" 사용 중인 포트: {', '.join(map(str, busy))}")
        print(f" 관리자 화면: {url}   참가자 화면: {url}/p")
        print(" 열려 있는 창을 쓰거나, 기존 서버를 '프로그램 종료'로 끈 뒤 다시 실행하세요.")
        print("=" * 60)
        if not args.no_browser and args.web_port in busy:
            webbrowser.open(url)
        raise SystemExit(1)

    web_dir = base / "ui"
    controller = ExperimentController(
        Path(args.biosync_dir), Path(args.results_dir), args.simulate,
        simulate_sensors=args.simulate_sensors, config_path=base / "tilo_config.json")
    server = make_http_server(web_dir, args.host, args.web_port, controller)
    url = f"http://{args.host}:{args.web_port}"
    print(f"관리자 화면:  {url}")
    print(f"참가자 화면:  {url}/p")
    if not args.no_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    if args.participant_screen:
        from participant_screen import open_participant_screen
        threading.Timer(1.5, open_participant_screen, (f"{url}/p", base / ".participant_profile")).start()
    try:
        asyncio.run(websocket_main(controller, args.host, args.ws_port))
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
    finally:
        controller.close()
        server.shutdown()


if __name__ == "__main__":
    main()
