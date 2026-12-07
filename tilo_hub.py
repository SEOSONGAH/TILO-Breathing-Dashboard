"""Session flow, participant API, durable storage and cloud sync for the TILO study.

dashboard_server.py owns the hardware loop (BioSync tail, Dynamixel, light).
This module owns everything around it: the per-participant protocol, the
participant-facing HTTP API, crash-safe local files and the Google Sheets queue.
"""

from __future__ import annotations

import json
import os
import random
import re
import shutil
import socket
import threading
import time
import urllib.request
import uuid
from datetime import datetime
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable

CONDITIONS = ["Static", "Light", "Motion", "Light+Motion"]
PSS_REVERSED = {4, 5, 7, 8}  # positively worded PSS-10 items


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


def safe_id(value: str) -> str:
    cleaned = re.sub(r"[^0-9A-Za-z가-힣_.-]+", "_", str(value).strip())
    return cleaned.strip("._")


def atomic_write_json(path: Path, data: Any) -> None:
    """Write-then-rename so a power cut never leaves a half-written file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with tmp.open("w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)


def append_jsonl(path: Path, obj: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(obj, ensure_ascii=False) + "\n")
        handle.flush()
        os.fsync(handle.fileno())


def list_serial_ports() -> list[dict[str, str]]:
    try:
        from serial.tools import list_ports
    except ImportError:
        return []
    return [{"device": p.device, "description": p.description or ""} for p in list_ports.comports()]


# --------------------------------------------------------------------------- settings

DEFAULTS: dict[str, Any] = {
    "sheets_url": "",
    "target_ratio_percent": 70.0,   # IRB: target = 70 % of the baseline rate
    "min_angle": -40.0,             # maximum expansion (negative = expand); 2026-12 pilot setting
    "max_angle": 0.0,
    "light_base": 60.0,             # steady brightness (%) when the light is not guiding (Static)
    "light_min": 40.0,
    "light_max": 100.0,
    "baseline_seconds": 300,
    "task_seconds": 300,
    "rest_seconds": 60,
    "motor_port": "",
    "motor_id": "1",
    "light_port": "",
    "biosync_root": "",
    "biosync_exe": "",
    # The lab's Zephyr BioHarness. Written into BioSync's biosync.ini when that is blank, so a fresh
    # BioSync connects to this belt instead of scanning (auto-scan was unreliable on 12/6).
    "zephyr_address": "A0:E6:F8:FA:9C:A1",
    "require_eda": False,
    "control_baseline_rr": 12.0,
    # Rehearsal ID: a session under this ID uses random sensor data, lets the researcher skip every
    # step, saves under results/_test/ and uploads to separate "test_*" Sheets tabs.
    "test_participant_id": "0000",
}
LIMITS = {
    "target_ratio_percent": (30, 150), "min_angle": (-90, 0), "max_angle": (-90, 90),
    "light_base": (0, 100), "light_min": (0, 100), "light_max": (0, 100),
    "baseline_seconds": (10, 1800), "task_seconds": (10, 3600), "rest_seconds": (0, 1800),
    "control_baseline_rr": (4, 30),
}


class Config:
    def __init__(self, path: Path | None = None):
        self.path = path
        self.data = dict(DEFAULTS)
        if path and path.exists():
            try:
                self.update(json.loads(path.read_text(encoding="utf-8")), save=False)
            except (OSError, ValueError):
                pass

    def get(self, key: str) -> Any:
        return self.data[key]

    def update(self, values: dict[str, Any], save: bool = True) -> None:
        merged = dict(self.data)
        for key, raw in values.items():
            if key not in DEFAULTS:
                continue
            default = DEFAULTS[key]
            if isinstance(default, bool):
                value: Any = bool(raw)
            elif isinstance(default, (int, float)):
                value = float(raw)
                low, high = LIMITS.get(key, (float("-inf"), float("inf")))
                if not (low <= value <= high):
                    raise ValueError(f"{key}: {low}~{high} 범위로 입력하세요")
                if isinstance(default, int):
                    value = int(round(value))
            else:
                value = str(raw).strip()
            merged[key] = value
        if merged["min_angle"] >= merged["max_angle"]:
            raise ValueError("최대 팽창 각도는 초기 각도보다 작아야 합니다 (음수 = 팽창)")
        if merged["light_min"] > merged["light_max"]:
            raise ValueError("조명 최소 밝기가 최대 밝기보다 큽니다")
        self.data = merged
        if save and self.path:
            atomic_write_json(self.path, self.data)


# --------------------------------------------------------------------------- cloud queue

class CloudSync:
    """Persistent upload queue. Every record is a file until Sheets confirms it."""

    def __init__(self, root: Path, get_url: Callable[[], str]):
        self.outbox = root / "outbox"
        self.sent = root / "sent"
        self.outbox.mkdir(parents=True, exist_ok=True)
        self.sent.mkdir(parents=True, exist_ok=True)
        self.get_url = get_url
        self.last_error = ""
        self.last_ok_at = ""
        self.pending = len(list(self.outbox.glob("*.json")))
        self.uploaded = len(list(self.sent.glob("*.json")))
        self._wake = threading.Event()
        self._running = True
        threading.Thread(target=self._loop, daemon=True).start()

    def enqueue(self, sheet: str, rows: list[dict[str, Any]]) -> None:
        if not rows:
            return
        rid = f"{int(time.time() * 1000)}_{uuid.uuid4().hex[:8]}"
        atomic_write_json(self.outbox / f"{rid}.json",
                          {"id": rid, "sheet": sheet, "rows": rows, "queued_at": now_iso()})
        self.pending += 1
        self._wake.set()

    @staticmethod
    def post(url: str, payload: dict[str, Any], timeout: float = 20.0) -> dict[str, Any]:
        request = urllib.request.Request(
            url, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "text/plain;charset=utf-8"}, method="POST")
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))

    def ping(self) -> None:
        url = self.get_url()
        if not url:
            raise RuntimeError("Google Sheets 주소가 설정되지 않았습니다")
        out = self.post(url, {"id": f"ping_{uuid.uuid4().hex[:8]}", "sheet": "_ping",
                              "rows": [{"checked_at": now_iso()}]})
        if not out.get("ok"):
            raise RuntimeError(f"시트 응답 오류: {out.get('error', out)}")
        self.last_ok_at, self.last_error = now_iso(), ""

    def _loop(self) -> None:
        while self._running:
            files = sorted(self.outbox.glob("*.json"))
            self.pending = len(files)
            url = self.get_url()
            if url:
                for path in files:
                    try:
                        out = self.post(url, json.loads(path.read_text(encoding="utf-8")))
                        if not out.get("ok"):
                            raise RuntimeError(str(out.get("error", out)))
                        shutil.move(str(path), str(self.sent / path.name))
                        self.pending -= 1
                        self.uploaded += 1
                        self.last_ok_at, self.last_error = now_iso(), ""
                    except Exception as exc:  # stay queued, retry later
                        self.last_error = f"{type(exc).__name__}: {exc}"[:200]
                        break
            self._wake.wait(8.0 if self.last_error else 3.0)
            self._wake.clear()

    def status(self) -> dict[str, Any]:
        return {"configured": bool(self.get_url()), "pending": max(self.pending, 0),
                "uploaded": self.uploaded, "last_ok_at": self.last_ok_at, "last_error": self.last_error}

    def close(self) -> None:
        self._running = False
        self._wake.set()


# --------------------------------------------------------------------------- light


class LightController:
    """Arduino light over USB serial (TILO light firmware, 115200 baud).

    The firmware breathes on its own: the PC sends the rhythm once (``D<period s>``, ``M<max %>``,
    ``F<min %>``) and re-sends ``D`` at every cycle start to stay in step with the motor. A steady
    level is the same rhythm with floor = max, and 0 % is ``S``.
    Streaming ``L`` values every frame is avoided on purpose: while the NeoPixel strip updates,
    the board misses serial bytes, so a stream of ``L230`` lines arrives as ``L23`` now and then
    and the light flickers. Every rhythm command is checked against the firmware's echo and
    re-sent if it came back wrong. Brightness percentages are on the firmware's own perceptual
    scale (it applies gamma 2.2 itself)."""

    ECHO_WAIT_S = 0.25
    RETRIES = 12
    IDLE_CHECK_S = 3.0  # how often a steady level is re-verified with "?"

    def __init__(self, simulation: bool = False):
        self.simulation = simulation
        self.serial = None
        self.connected = simulation
        self.status = "Simulation" if simulation else "Disconnected"
        self.level = 0.0  # expected light level (%) for logs and the UI
        self._lock = threading.Lock()
        self._mode = "level"          # "level" or "rhythm"
        self._want_level = 0.0
        self._rhythm: tuple[float, float, float] | None = None  # (period s, min %, max %)
        self._rhythm_gen = self._sync_gen = 0
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()

    # ---- called from the control loop (never blocks) ----
    def set_level(self, percent: float) -> None:
        self.level = max(0.0, min(100.0, float(percent)))
        with self._lock:
            self._mode, self._want_level = "level", self.level

    def start_rhythm(self, period_s: float, min_pct: float, max_pct: float) -> None:
        rhythm = (round(float(period_s), 3), round(max(0.0, min(100.0, min_pct)), 1),
                  round(max(1.0, min(100.0, max_pct)), 1))
        with self._lock:
            if self._mode != "rhythm" or self._rhythm != rhythm:
                self._mode, self._rhythm = "rhythm", rhythm
                self._rhythm_gen += 1

    def sync_cycle(self) -> None:
        """A new breath starts now: restart the firmware's cycle so light and motor stay together."""
        with self._lock:
            if self._mode == "rhythm":
                self._sync_gen += 1

    def note_level(self, percent: float) -> None:
        self.level = max(0.0, min(100.0, float(percent)))

    # ---- serial worker ----
    def connect(self, port_name: str) -> None:
        if self.simulation:
            self.connected, self.status = True, "Simulation connected"
            return
        import serial  # pyserial

        self.disconnect()
        self.serial = serial.Serial(port_name, 115200, timeout=0.05, write_timeout=0.5)
        time.sleep(2.0)  # most Arduinos reboot when the port opens
        self.connected = True
        self.status = f"Connected {port_name}"
        self._stop.clear()
        self._thread = threading.Thread(target=self._worker, name="light", daemon=True)
        self._thread.start()

    def _readline(self) -> str:
        try:
            return self.serial.readline().decode("ascii", errors="replace").strip()
        except Exception:
            return ""

    def _write(self, cmd: str) -> None:
        # One byte at a time, ~2 ms apart: the board's UART holds a single byte while strip.show()
        # blocks interrupts (~0.75 ms for 24 LEDs), so spaced bytes survive where a burst loses some.
        for ch in f"{cmd}\n":
            self.serial.write(ch.encode("ascii"))
            self.serial.flush()
            time.sleep(0.002)
        time.sleep(0.02)  # let the firmware take the line before the next one

    def _query(self) -> tuple[float, float, float] | None:
        """Ask the firmware for its state ('?'): (period s, max %, floor %), or None if the reply was lost."""
        self.serial.reset_input_buffer()
        self._write("?")
        period = mx = fl = None
        end = time.time() + self.ECHO_WAIT_S
        while time.time() < end and None in (period, mx, fl):
            line = self._readline()
            if m := re.search(r"period\s+([\d.]+)\s*s", line):
                period = float(m.group(1))
            if (m := re.search(r"max\s+([\d.]+)%", line)) and (n := re.search(r"floor\s+([\d.]+)%", line)):
                mx, fl = float(m.group(1)), float(n.group(1))
        return None if None in (period, mx, fl) else (period, mx, fl)

    def _ensure(self, period: float, lo: float, hi: float, restart: bool = False) -> bool:
        """Bring the firmware to (period, floor lo, max hi), checking with '?' and re-sending whatever
        did not arrive intact. period 0 means stopped (S). restart re-sends D once to restart the cycle."""
        for _ in range(self.RETRIES):
            if self._stop.is_set():
                return False
            if restart and period > 0:
                self._write(f"D{period:.3f}")
                restart = False
            state = self._query()
            if state is None:
                continue
            p, mx, fl = state
            if period <= 0:
                if p > 0:
                    self._write("S")
                    continue
                return True
            if abs(p - period) > 0.02:
                self._write(f"D{period:.3f}")
                continue
            if abs(mx - hi) > 0.6:
                self._write(f"M{hi:g}")
                continue
            if abs(fl - lo) > 0.6:
                self._write(f"F{lo:g}")
                continue
            return True
        return False

    def _worker(self) -> None:
        sent_rhythm_gen = sent_sync_gen = -1
        last_level = None
        last_check = 0.0
        while not self._stop.is_set() and self.serial is not None:
            try:
                with self._lock:
                    mode, want, rhythm = self._mode, self._want_level, self._rhythm
                    rgen, sgen = self._rhythm_gen, self._sync_gen
                ok = True
                # Anything not confirmed is tried again on the next pass until it is (or the target changes).
                if mode == "rhythm" and rhythm is not None:
                    if rgen != sent_rhythm_gen:
                        ok = self._ensure(*rhythm, restart=True)
                        if ok:
                            sent_rhythm_gen, sent_sync_gen, last_level = rgen, sgen, None
                    elif sgen != sent_sync_gen:
                        ok = self._ensure(*rhythm, restart=True)
                        sent_sync_gen = sgen  # a missed re-sync is not repeated: the next breath re-syncs
                else:
                    # A steady level is a rhythm whose floor equals its max (checked with '?', and it
                    # never times out, unlike L<value>, which the firmware drops after 3 s). 0 % is S.
                    value = round(want, 1)
                    # Re-check every few seconds: if the board resets (power dip, another program
                    # opening the port) the firmware auto-starts breathing; this brings it back.
                    if value == last_level and time.time() - last_check > self.IDLE_CHECK_S:
                        last_level = None
                    if value != last_level:
                        ok = self._ensure(0.0, 0, 0) if value <= 0 else self._ensure(5.0, value, value)
                        last_check = time.time()
                        if ok:
                            last_level = value
                    sent_rhythm_gen = -1  # a later rhythm must be sent again in full
                if not ok:
                    self.status = "조명 명령 확인 실패 · 연결을 확인하세요"
                elif self.status.startswith("조명 명령"):
                    self.status = "Connected"
                time.sleep(0.02)
            except Exception as exc:
                self.connected = False
                self.status = f"조명 연결 끊김: {exc}"
                return

    def disconnect(self) -> None:
        self._stop.set()
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(timeout=2.0)
        self._thread = None
        if self.serial is not None:
            try:  # stop the firmware's own breathing; it would otherwise keep going without the PC
                self.serial.write(b"S\n")
                self.serial.flush()
            except Exception:
                pass
            try:
                self.serial.close()
            except Exception:
                pass
        self.serial = None
        if not self.simulation:
            self.connected, self.status = False, "Disconnected"


# --------------------------------------------------------------------------- session

class Session:
    """One participant's run: pre-survey → baseline → 4 × (task → survey → rest) → post-survey.

    kind "tasktest" (과제 테스트) compares the tasks themselves: no pre/post survey, baseline, then one
    block per set in tasks/task_test_sets.json (TILO Static, order shuffled) with the block survey after each.
    """

    def __init__(self, controller: Any, results_root: Path, cloud: CloudSync, tasks_path: Path):
        self.c = controller
        self.root = results_root
        self.cloud = cloud
        self.sets = self._load_tasks(tasks_path)
        self.test_sets = self._load_tasks(tasks_path.with_name("task_test_sets.json"))
        self.d: dict[str, Any] | None = None
        self.answers: dict[str, dict[str, Any]] = {}

    @staticmethod
    def _load_tasks(path: Path) -> dict[str, dict[str, Any]]:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return {str(s["id"]): s for s in data["sets"]}
        except (OSError, ValueError, KeyError):
            return {}

    # -- helpers
    @property
    def active(self) -> bool:
        return self.d is not None and not self.d.get("ended")

    @property
    def dir(self) -> Path:
        return self.root / self.d.get("dir_name", self.d["participant"])

    @property
    def is_test(self) -> bool:
        return bool(self.d and self.d.get("test"))

    @property
    def kind(self) -> str:
        return (self.d or {}).get("kind", "main")

    def _set(self, set_id: str) -> dict[str, Any]:
        return self.sets.get(set_id) or self.test_sets.get(set_id) or {}

    def _send(self, sheet: str, rows: list[dict[str, Any]]) -> None:
        """Queue rows for Google Sheets; a rehearsal session goes to its own "test_*" tabs."""
        if self.kind == "tasktest":
            sheet, rows = f"tasktest_{sheet}", [{**r, "kind": "tasktest"} for r in rows]
        if self.is_test:
            sheet, rows = f"test_{sheet}", [{**r, "test": True} for r in rows]
        self.cloud.enqueue(sheet, rows)

    def _need(self) -> dict[str, Any]:
        if not self.active:
            raise RuntimeError("먼저 참가자 ID로 세션을 시작하세요")
        return self.d

    def _save(self) -> None:
        atomic_write_json(self.dir / "session.json", self.d)

    def _event(self, name: str, **payload: Any) -> None:
        append_jsonl(self.dir / "events.jsonl", {"t": time.time(), "iso": now_iso(), "event": name, **payload})

    def _stage(self, stage: str) -> None:
        self.d["stage"] = stage
        self.d["stage_started"] = time.time()
        self._save()
        self._event("stage", stage=stage, block=self.d["block_index"] + 1)

    def _block(self) -> dict[str, Any]:
        return self.d["blocks"][self.d["block_index"]]

    # -- lifecycle
    def start(self, participant: str, order: list[str] | None = None, kind: str = "main") -> None:
        pid = safe_id(participant)
        if not pid:
            raise ValueError("참가자 ID를 입력하세요 (예: P01)")
        if self.active:
            raise RuntimeError(f"{self.d['participant']} 세션이 진행 중입니다. 먼저 종료하세요")
        if self.c.mode != "idle":
            raise RuntimeError("진행 중인 측정/제어를 먼저 끝내세요")
        if kind not in {"main", "tasktest"}:
            raise ValueError("알 수 없는 세션 종류입니다")
        if kind == "tasktest" and not self.test_sets:
            raise RuntimeError("tasks/task_test_sets.json에 과제가 없습니다")
        test_id = safe_id(self.c.settings.get("test_participant_id"))
        is_test = bool(test_id) and pid.upper() == test_id.upper()
        path = self.root / pid / "session.json"
        if path.exists() and not is_test and kind == "main":
            old = json.loads(path.read_text(encoding="utf-8"))
            if old.get("ended"):
                raise RuntimeError(f"{pid}은(는) 이미 종료된 ID입니다. 다른 ID를 쓰세요")
            self.d = old
            # an interrupted measurement cannot be continued; go back to the step before it
            if old["stage"] == "baseline":
                old["stage"] = "setup"
            elif old["stage"] == "task_ready":
                old["stage"] = "block_ready"
            elif old["stage"] == "task":
                self._block().update(status="aborted", end_reason="server_restart")
                old["stage"] = "block_ready"
            self.c.adopt_session(self.dir, pid, old.get("baseline_rr"))
            self._stage(old["stage"])
            self.c.notice = f"{pid} 세션을 이어서 진행합니다"
            return
        stage0, task_sets = "pre_survey", None
        if kind == "tasktest":  # one block per test set, shuffled; TILO stays Static
            task_sets = list(self.test_sets)
            random.shuffle(task_sets)
            order, order_source, stage0 = ["Static"] * len(task_sets), "random", "setup"
        elif order:
            if sorted(order) != sorted(CONDITIONS):
                raise ValueError("조건 순서는 네 조건을 한 번씩 포함해야 합니다")
            order_source = "manual"
        else:
            order, order_source = random.sample(CONDITIONS, 4), "random"
        if task_sets is None:
            set_ids = list(self.sets) or ["none"]
            random.shuffle(set_ids)
            task_sets = [set_ids[i % len(set_ids)] for i in range(len(order))]
        self.d = {
            "participant": pid, "created_at": now_iso(), "ended": "", "kind": kind,
            "order": order, "order_source": order_source, "task_sets": task_sets,
            "block_index": 0, "stage": stage0, "stage_started": time.time(),
            "blocks": [{"condition": c, "status": "pending"} for c in order],
            "surveys": {"pre": kind == "tasktest", "block": [False] * len(order), "post": kind == "tasktest"},
            "submissions": [], "baseline_rr": None, "target_rr": None,
            "simulated": bool(self.c.simulated) or is_test,
        }
        stamp = datetime.now().strftime('%Y-%m-%d_%H-%M-%S')
        if is_test:  # every rehearsal gets a fresh folder; it never resumes or touches real IDs
            self.d.update(test=True, dir_name=f"_test/{pid}_{stamp}")
        if kind == "tasktest":  # task comparison runs never mix with the main study's folders
            self.d["dir_name"] = f"{'_test/' if is_test else ''}_tasktest/{pid}_{stamp}"
        self.answers = {}
        self.c.set_test_mode(is_test)
        self.c.adopt_session(self.dir, pid, None)
        self._stage(stage0)
        if kind == "tasktest":
            names = " → ".join(self._set(s).get("title", s) for s in task_sets)
            self.c.notice = f"과제 테스트 시작 ({pid}) · {names} · 사전 설문 없이 장치 연결로 넘어갑니다"
        else:
            self.c.notice = (f"테스트 세션 시작 ({pid}) · 임의 데이터로 측정하고 시트의 test_ 탭에 기록합니다" if is_test
                             else f"{pid} 세션 시작 · 참가자 화면에 사전 설문이 표시됩니다")

    def end(self, reason: str = "completed") -> None:
        d = self._need()
        if self.c.mode == "test":
            self.end_block("aborted")
        elif self.c.mode == "baseline":
            self.c.cancel_baseline()
        d["ended"], d["end_reason"] = now_iso(), reason
        self._stage("done")
        self._send("sessions", [{
            "participant": d["participant"], "kind": self.kind, "created_at": d["created_at"], "ended_at": d["ended"],
            "end_reason": reason, "order": " > ".join(d["order"]), "order_source": d["order_source"],
            "task_sets": " > ".join(d["task_sets"]), "baseline_rr": d["baseline_rr"],
            "target_rr": d["target_rr"], "blocks_completed": sum(b["status"] == "completed" for b in d["blocks"]),
            "simulated": d["simulated"],
        }])
        self.c.release_session()

    def goto(self, stage: str) -> None:
        d = self._need()
        if self.c.mode != "idle":
            raise RuntimeError("측정 중에는 단계를 바꿀 수 없습니다")
        if d["stage"] in {"rest", "task_ready"}:
            raise RuntimeError("휴식 중에는 '대기 종료'를, 과제 대기 중에는 '취소'를 먼저 눌러 주세요")
        if stage not in {"pre_survey", "setup", "block_ready", "block_survey", "rest", "post_survey"}:
            raise ValueError("이동할 수 없는 단계입니다")
        if stage in {"block_ready", "rest", "block_survey"} and d["baseline_rr"] is None:
            raise RuntimeError("베이스라인을 먼저 측정하세요")
        self._stage(stage)

    # -- baseline
    def begin_baseline(self) -> None:
        d = self._need()
        if d["stage"] not in {"pre_survey", "setup", "baseline_done"}:
            raise RuntimeError("본실험이 시작된 뒤에는 베이스라인을 다시 잴 수 없습니다")
        self.c.start_baseline()
        self._stage("baseline")

    def finish_baseline(self) -> None:
        d = self._need()
        try:
            self.c.stop_baseline()
        except Exception as exc:
            self.c.cancel_baseline()
            self.c.last_error = f"베이스라인 계산 실패: {exc}"
            self._stage("setup")
            return
        d["baseline_rr"], d["target_rr"] = self.c.baseline_rr, self.c.target_rr
        d["baseline_dir"] = self.c.last_saved_path
        self._stage("baseline_done")
        self._send("baseline", [{
            "participant": d["participant"], "saved_at": now_iso(), "baseline_rr_bpm": self.c.baseline_rr,
            "target_ratio_percent": self.c.settings.get("target_ratio_percent"),
            "target_rr_bpm": self.c.target_rr, "cycle_duration_s": self.c.cycle_duration,
            **self.c.last_summary, "simulated": d["simulated"],
        }])

    # -- blocks
    def begin_block(self) -> None:
        d = self._need()
        if d["stage"] not in {"baseline_done", "block_ready"}:
            raise RuntimeError("지금은 과제를 시작할 수 없는 단계입니다")
        if d["block_index"] >= len(d["order"]):
            raise RuntimeError("모든 과제를 마쳤습니다")
        idx, condition = d["block_index"], d["order"][d["block_index"]]
        self.c.prepare_block(condition, f"{d['participant']}_b{idx + 1}_{condition.replace('+', '')}")
        self.c.check_test_ready()  # devices / BioSync problems show up on the admin screen, not the participant's
        self._stage("task_ready")

    def start_task(self) -> None:
        """The participant pressed 과제 시작: recording, TILO and the task timer begin together."""
        d = self._need()
        if d["stage"] == "task":
            return  # double click / retry
        if d["stage"] != "task_ready":
            raise RuntimeError("아직 과제를 시작할 수 없습니다. 연구자에게 알려 주세요")
        idx = d["block_index"]
        try:
            self.c.start_test()
        except Exception as exc:
            self.c.last_error = f"과제를 시작하지 못했습니다: {exc}"
            self._stage("block_ready")
            raise RuntimeError("과제를 시작하지 못했습니다. 연구자에게 알려 주세요") from exc
        self.answers = {}
        self._block().update(status="running", started_at=now_iso(), task_set=d["task_sets"][idx],
                             dir=str(self.c.test_dir))
        self._stage("task")

    def cancel_ready(self) -> None:
        d = self._need()
        if d["stage"] != "task_ready":
            raise RuntimeError("참가자 시작 대기 중이 아닙니다")
        self._stage("block_ready")

    def end_rest(self) -> None:
        d = self._need()
        if d["stage"] != "rest":
            raise RuntimeError("휴식 중이 아닙니다")
        rested = round(time.time() - d["stage_started"], 1)
        prev = d["blocks"][d["block_index"] - 1]
        prev["rest_after_s"] = rested
        self._event("rest_end", seconds=rested, minimum=self.c.settings.get("rest_seconds"))
        self._stage("block_ready")

    def end_block(self, reason: str) -> None:
        d = self._need()
        idx, block = d["block_index"], self._block()
        task = self._task_summary(d["task_sets"][idx])
        self.c.stop_test(extra={"block": idx + 1, "task_set": d["task_sets"][idx],
                                "end_reason": reason, "task": task})
        physio = dict(self.c.last_summary)
        aborted = reason == "aborted"
        block.update(status="aborted" if aborted else "completed", ended_at=now_iso(),
                     end_reason=reason, task=task, physio=physio)
        base = {"participant": d["participant"], "block": idx + 1, "condition": block["condition"],
                "task_set": d["task_sets"][idx], "simulated": d["simulated"]}
        self._send("blocks", [{
            **base, "started_at": block.get("started_at"), "ended_at": block["ended_at"],
            "end_reason": reason, "baseline_rr_bpm": d["baseline_rr"], "target_rr_bpm": d["target_rr"],
            **physio, **{f"task_{k}": v for k, v in task.items()},
        }])
        self._send("physio_1hz", [{**base, **row} for row in self.c.last_seconds])
        self._send("task_answers", [{**base, **a} for a in self.answers.values()])
        self._stage("block_ready" if aborted else "block_survey")

    def _questions(self, set_id: str) -> dict[str, dict[str, Any]]:
        out = {}
        task_set = self._set(set_id)
        for passage in task_set.get("passages", []):
            for q in passage.get("questions", []):
                out[str(q["id"])] = q
        for item in task_set.get("items", []):  # arithmetic: one problem per item
            out[str(item["id"])] = item
        return out

    def _task_summary(self, set_id: str) -> dict[str, Any]:
        answered = len(self.answers)
        correct = sum(1 for a in self.answers.values() if a["correct"])
        return {"total_questions": len(self._questions(set_id)), "answered": answered, "correct": correct,
                "accuracy": round(correct / answered, 4) if answered else None}

    def answer(self, payload: dict[str, Any]) -> None:
        d = self._need()
        if d["stage"] != "task":
            raise RuntimeError("과제 시간이 종료되었습니다")
        qid = str(payload.get("question_id", ""))
        question = self._questions(d["task_sets"][d["block_index"]]).get(qid)
        if question is None:
            raise ValueError("알 수 없는 문항")
        choice = int(payload["choice"])
        record = {"question_id": qid, "choice": choice, "correct": choice == int(question["answer"]),
                  "rt_ms": payload.get("rt_ms"), "passage_id": payload.get("passage_id"),
                  "client_iso": payload.get("client_iso"), "server_iso": now_iso(),
                  "elapsed_s": round(time.time() - d["stage_started"], 3)}
        if payload.get("auto_filled"):
            record["auto_filled"] = True
        if payload.get("timeout"):  # arithmetic item not answered within its limit (choice 0)
            record["timeout"] = True
        if payload.get("limit_s") is not None:
            record["limit_s"] = payload.get("limit_s")
        self.answers[qid] = record
        append_jsonl(Path(self._block()["dir"]) / "task_answers.jsonl", record)

    # -- surveys
    def submit_survey(self, payload: dict[str, Any]) -> None:
        d = self._need() if self.d is None or not self.d.get("ended") else self.d
        kind = str(payload.get("kind"))
        sid = str(payload.get("submission_id") or uuid.uuid4().hex)
        if sid in d["submissions"]:
            return  # retry of something already stored
        answers = dict(payload.get("answers") or {})
        if kind not in {"pre", "block", "post"} or not answers:
            raise ValueError("설문 응답이 비어 있습니다")
        record: dict[str, Any] = {"record_id": sid, "saved_at": now_iso(), "participant": d["participant"],
                                  "kind": kind, "simulated": d["simulated"]}
        if kind == "block":
            idx = d["block_index"]
            if d["stage"] != "block_survey":
                raise RuntimeError("지금은 조건 설문 단계가 아닙니다")
            record.update(block=idx + 1, condition=d["order"][idx], task_set=d["task_sets"][idx])
        if kind == "pre":
            try:
                record["pss_total"] = sum(
                    (4 - int(answers[f"pss{i}"])) if i in PSS_REVERSED else int(answers[f"pss{i}"])
                    for i in range(1, 11))
            except (KeyError, ValueError):
                record["pss_total"] = None
        record.update(answers)
        append_jsonl(self.dir / "surveys.jsonl", record)  # fsync'ed before we acknowledge
        d["submissions"].append(sid)
        self._send(f"{kind}_survey", [record])
        if kind == "pre":
            d["surveys"]["pre"] = True
            self._stage("setup") if d["stage"] == "pre_survey" else self._save()
        elif kind == "block":
            d["surveys"]["block"][idx] = True
            if idx >= len(d["order"]) - 1:
                self._stage("finished" if self.kind == "tasktest" else "post_survey")
            else:
                d["block_index"] = idx + 1
                self._stage("rest")
        else:
            d["surveys"]["post"] = True
            self._stage("finished") if d["stage"] == "post_survey" else self._save()

    # -- rehearsal: move on without devices, sensors or a participant (test ID only, lock held)
    def skip(self) -> str:
        d = self._need()
        if not self.is_test:
            raise RuntimeError("건너뛰기는 테스트 ID 세션에서만 쓸 수 있습니다")
        stage, rnd = d["stage"], random.Random()
        if stage in {"pre_survey", "block_survey", "post_survey"}:
            kind = stage.split("_")[0]
            self.submit_survey({"kind": kind, "submission_id": uuid.uuid4().hex,
                                "answers": {**self._random_survey(kind, rnd), "auto_filled": True}})
            name = {"pre": "사전", "block": "조건별", "post": "사후"}[kind]
            return f"{name} 설문을 임의 응답으로 저장했습니다"
        if stage == "setup":
            self.begin_baseline()
            return "베이스라인 측정 시작 (임의 데이터)"
        if stage == "baseline":
            if len(self.c.baseline_rates) < 2:
                raise RuntimeError("임의 데이터가 2초 이상 쌓인 뒤 다시 누르세요")
            self.finish_baseline()
            return "베이스라인을 지금까지의 임의 데이터로 끝냈습니다"
        if stage in {"baseline_done", "block_ready"}:
            self.begin_block()
            return f"{d['block_index'] + 1}번째 조건 준비 · 참가자 화면에 '과제 시작' 버튼"
        if stage == "task_ready":
            self.start_task()
            return f"{d['block_index'] + 1}번째 조건 과제 시작 (임의 데이터)"
        if stage == "task":
            if not self.answers:  # so the task_answers tab is exercised even if nobody answered
                for q in list(self._questions(d["task_sets"][d["block_index"]]).values())[:5]:
                    self.answer({"question_id": q["id"], "choice": rnd.randint(1, len(q.get("options") or [1, 2, 3, 4])),
                                 "auto_filled": True})
            self.end_block("skipped_by_admin")
            return f"{d['block_index'] + 1}번째 조건 과제를 끝냈습니다"
        if stage == "rest":
            self.end_rest()
            return "대기를 종료했습니다"
        if stage == "finished":
            self.end("completed")
            return "테스트 세션을 종료했습니다"
        raise RuntimeError("지금 단계에서는 건너뛸 수 없습니다")

    @staticmethod
    def _random_survey(kind: str, rnd: random.Random) -> dict[str, Any]:
        if kind == "pre":
            return {"age": rnd.randint(20, 35), "gender": rnd.choice(["female", "male"]),
                    **{f"pss{i}": rnd.randint(0, 4) for i in range(1, 11)}}
        if kind == "block":
            keys = ["stress", "tlx_mental", "tlx_physical", "tlx_temporal", "tlx_performance", "tlx_effort",
                    "tlx_frustration"]
            return {k: rnd.randint(1, 7) for k in keys}
        ranks = rnd.sample([1, 2, 3], 3)
        return {**{f"u{i}_{g}": rnd.randint(1, 7) for i in range(1, 7) for g in ("light", "motion", "both")},
                "e1": rnd.randint(1, 7), "rank_light": ranks[0], "rank_motion": ranks[1], "rank_both": ranks[2]}

    # -- timers (called from the controller loop, lock held)
    def tick(self, now: float) -> None:
        if not self.active:
            return
        d, cfg = self.d, self.c.settings
        stage = d["stage"]
        if stage == "baseline" and self.c.mode == "baseline":
            if now - self.c.baseline_started_at >= cfg.get("baseline_seconds"):
                self.finish_baseline()
        elif stage == "task" and self.c.mode == "test":
            if now - self.c.started_at >= cfg.get("task_seconds"):
                self.end_block("timeout")

    def _remaining(self) -> float | None:
        d, cfg, now = self.d, self.c.settings, time.time()
        if d["stage"] == "baseline" and self.c.baseline_started_at:
            return max(0.0, cfg.get("baseline_seconds") - (now - self.c.baseline_started_at))
        if d["stage"] == "task" and self.c.started_at:
            return max(0.0, cfg.get("task_seconds") - (now - self.c.started_at))
        if d["stage"] == "rest":
            return max(0.0, cfg.get("rest_seconds") - (now - d["stage_started"]))
        return None

    # -- views
    def admin_view(self) -> dict[str, Any]:
        d = self.d
        if d is None:
            return {"active": False, "task_sets_available": len(self.sets), "test_sets": self._test_set_list()}
        n = len(d["order"])
        return {"kind": self.kind, "n_blocks": n, "test_sets": self._test_set_list(),
            "labels": [self._set(s).get("title", s) for s in d["task_sets"]] if self.kind == "tasktest" else None,
            "active": self.active, "participant": d["participant"], "stage": d["stage"], "test": self.is_test,
            "stage_elapsed": time.time() - d["stage_started"], "remaining_s": self._remaining(),
            "order": d["order"], "order_source": d["order_source"], "block_index": d["block_index"],
            "blocks": [{"condition": b["condition"], "status": b["status"], "task": b.get("task"),
                        "physio": b.get("physio")} for b in d["blocks"]],
            "surveys": d["surveys"], "baseline_rr": d["baseline_rr"], "target_rr": d["target_rr"],
            "task": self._task_summary(d["task_sets"][min(d["block_index"], n - 1)]) if d["stage"] == "task" else None,
            "dir": str(self.dir), "ended": d.get("ended", ""), "task_sets_available": len(self.sets),
            "rest_after_s": [b.get("rest_after_s") for b in d["blocks"]],
        }

    def _test_set_list(self) -> list[dict[str, Any]]:
        return [{"id": k, "title": s.get("title", k), "type": s.get("type", "reading"),
                 "questions": len(self._questions(k))} for k, s in self.test_sets.items()]

    def participant_view(self) -> dict[str, Any]:
        d = self.d
        if d is None:
            return {"ok": True, "stage": "waiting"}
        cur = self._set(d["task_sets"][min(d["block_index"], len(d["order"]) - 1)])
        view: dict[str, Any] = {
            "ok": True, "stage": d["stage"], "participant": d["participant"], "kind": self.kind,
            "task_type": cur.get("type", "reading"), "task_intro": cur.get("intro", ""),
            "block": d["block_index"] + 1, "n_blocks": len(d["order"]), "remaining_s": self._remaining(),
            "stage_id": f"{d['participant']}:{d['stage']}:{d['block_index']}:{int(d['stage_started'])}",
            "task_minutes": round(self.c.settings.get("task_seconds") / 60, 1),
        }
        if d["stage"] == "task":
            task_set = self._set(d["task_sets"][d["block_index"]])
            if task_set.get("type") == "arith":  # untimed, no feedback: the answer key stays on the server
                view["task"] = {"type": "arith", "answered": list(self.answers),
                                "items": [{"id": it["id"], "q": it["q"], "options": it["options"]}
                                          for it in task_set.get("items", [])]}
                return view
            view["task"] = {
                "passages": [{"id": p["id"], "title": p.get("title", ""), "text": p["text"],
                              "questions": [{"id": q["id"], "q": q["q"], "options": q["options"]}
                                            for q in p.get("questions", [])]}
                             for p in task_set.get("passages", [])],
                "answered": list(self.answers),
            }
        return view


# --------------------------------------------------------------------------- HTTP

class ExclusiveHTTPServer(ThreadingHTTPServer):
    """Owns its port alone: a second copy of the dashboard fails to bind instead of silently sharing it."""
    allow_reuse_address = False

    def server_bind(self) -> None:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):  # Windows
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def port_taken(host: str, port: int) -> bool:
    """True if anything is already listening on host:port (checked with an exclusive bind)."""
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        probe.bind((host, port))
        return False
    except OSError:
        return True
    finally:
        probe.close()


def make_http_server(directory: Path, host: str, port: int, controller: Any) -> ThreadingHTTPServer:
    class Handler(SimpleHTTPRequestHandler):
        def __init__(self, *args: Any, **kwargs: Any):
            super().__init__(*args, directory=str(directory), **kwargs)

        def log_message(self, *args: Any) -> None:  # keep the console readable
            pass

        def end_headers(self) -> None:
            self.send_header("Cache-Control", "no-store")
            super().end_headers()

        def _json(self, obj: dict[str, Any], code: int = 200) -> None:
            body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            path = self.path.split("?")[0]
            if path == "/api/p/state":
                with controller.lock:
                    view = controller.session.participant_view()
                view["server_time"] = time.time()
                return self._json(view)
            if path in ("/", "/admin"):
                self.path = "/admin.html"
            elif path in ("/p", "/participant"):
                self.path = "/participant.html"
            return super().do_GET()

        def do_POST(self) -> None:
            path = self.path.split("?")[0]
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 1_000_000:
                    raise ValueError("bad request size")
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                with controller.lock:
                    if path == "/api/p/survey":
                        controller.session.submit_survey(payload)
                    elif path == "/api/p/start_task":
                        controller.session.start_task()
                    elif path == "/api/p/answer":
                        controller.session.answer(payload)
                    elif path == "/api/p/arith":
                        # Mental-arithmetic pilot task: every response is appended the moment it is given.
                        pilot = getattr(controller, "pilot", {}) or {}
                        folder = Path(pilot.get("dir") or Path(controller.results_root) / "arith")
                        trial = pilot.get("trial") or {}
                        record = {**payload, "participant": pilot.get("participant") or "",
                                  "pilot_trial": trial.get("trial_id", ""), "server_iso": now_iso(),
                                  "server_t": time.time()}
                        append_jsonl(folder / "arith_responses.jsonl", record)
                        # "시작" on the arithmetic screen also starts the 5-min physiological recording,
                        # with TILO only showing its steady base light (no motion, no breathing light).
                        if payload.get("event") == "start" and pilot.get("participant") and controller.mode == "idle":
                            controller.pilot_trial_start({
                                "trial_id": "ARITH", "label": "암산 5분 (TILO 기본 밝기)", "kind": "static",
                                "viewing": "arith", "seconds": float(payload.get("duration_s") or 300),
                                "baseline_rr": controller.baseline_rr or 12.0, "ratio_percent": 70,
                                "light_min": controller.settings.get("light_base"),
                                "light_max": controller.settings.get("light_base")})
                    else:
                        return self._json({"ok": False, "error": "not found"}, 404)
                self._json({"ok": True})
            except Exception as exc:
                self._json({"ok": False, "error": str(exc)}, 400)

    server = ExclusiveHTTPServer((host, port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server
