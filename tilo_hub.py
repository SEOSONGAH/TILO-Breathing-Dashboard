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
    "min_angle": -10.0,             # maximum expansion (negative = expand)
    "max_angle": 0.0,
    "light_base": 40.0,             # steady brightness (%) when the light is not guiding
    "light_min": 10.0,
    "light_max": 100.0,
    "baseline_seconds": 300,
    "task_seconds": 300,
    "rest_seconds": 60,
    "motor_port": "",
    "motor_id": "1",
    "light_port": "",
    "biosync_root": "",
    "biosync_exe": "",
    "require_eda": False,
    "control_baseline_rr": 12.0,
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
    """Arduino light over USB serial. Protocol: one line per update, ``L<0-255>\\n``."""

    def __init__(self, simulation: bool = False):
        self.simulation = simulation
        self.serial = None
        self.connected = simulation
        self.status = "Simulation" if simulation else "Disconnected"
        self.level = 0.0
        self._last_value = -1
        self._last_write = 0.0

    def connect(self, port_name: str) -> None:
        if self.simulation:
            self.connected, self.status = True, "Simulation connected"
            return
        import serial  # pyserial

        self.disconnect()
        self.serial = serial.Serial(port_name, 115200, timeout=0.2, write_timeout=0.2)
        time.sleep(2.0)  # most Arduinos reboot when the port opens
        self.connected = True
        self.status = f"Connected {port_name}"
        self._last_value = -1

    def set_level(self, percent: float) -> None:
        self.level = max(0.0, min(100.0, float(percent)))
        if not self.connected or self.simulation:
            return
        value = int(round(self.level * 2.55))
        now = time.time()
        if value == self._last_value or now - self._last_write < 0.04:
            return
        try:
            self.serial.write(f"L{value}\n".encode("ascii"))
            self._last_value, self._last_write = value, now
        except Exception as exc:
            self.connected = False
            self.status = f"조명 연결 끊김: {exc}"

    def disconnect(self) -> None:
        if self.serial is not None:
            try:
                self.serial.close()
            except Exception:
                pass
        self.serial = None
        if not self.simulation:
            self.connected, self.status = False, "Disconnected"


# --------------------------------------------------------------------------- session

class Session:
    """One participant's run: pre-survey → baseline → 4 × (task → survey → rest) → post-survey."""

    def __init__(self, controller: Any, results_root: Path, cloud: CloudSync, tasks_path: Path):
        self.c = controller
        self.root = results_root
        self.cloud = cloud
        self.sets = self._load_tasks(tasks_path)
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
        return self.root / self.d["participant"]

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
    def start(self, participant: str, order: list[str] | None = None) -> None:
        pid = safe_id(participant)
        if not pid:
            raise ValueError("참가자 ID를 입력하세요 (예: P01)")
        if self.active:
            raise RuntimeError(f"{self.d['participant']} 세션이 진행 중입니다. 먼저 종료하세요")
        if self.c.mode != "idle":
            raise RuntimeError("진행 중인 측정/제어를 먼저 끝내세요")
        path = self.root / pid / "session.json"
        if path.exists():
            old = json.loads(path.read_text(encoding="utf-8"))
            if old.get("ended"):
                raise RuntimeError(f"{pid}은(는) 이미 종료된 ID입니다. 다른 ID를 쓰세요")
            self.d = old
            # an interrupted measurement cannot be continued; go back to the step before it
            if old["stage"] == "baseline":
                old["stage"] = "setup"
            elif old["stage"] == "task":
                self._block().update(status="aborted", end_reason="server_restart")
                old["stage"] = "block_ready"
            self.c.adopt_session(self.dir, pid, old.get("baseline_rr"))
            self._stage(old["stage"])
            self.c.notice = f"{pid} 세션을 이어서 진행합니다"
            return
        if order:
            if sorted(order) != sorted(CONDITIONS):
                raise ValueError("조건 순서는 네 조건을 한 번씩 포함해야 합니다")
            order_source = "manual"
        else:
            order, order_source = random.sample(CONDITIONS, 4), "random"
        set_ids = list(self.sets) or ["none"]
        random.shuffle(set_ids)
        self.d = {
            "participant": pid, "created_at": now_iso(), "ended": "",
            "order": order, "order_source": order_source,
            "task_sets": [set_ids[i % len(set_ids)] for i in range(4)],
            "block_index": 0, "stage": "pre_survey", "stage_started": time.time(),
            "blocks": [{"condition": c, "status": "pending"} for c in order],
            "surveys": {"pre": False, "block": [False] * 4, "post": False},
            "submissions": [], "baseline_rr": None, "target_rr": None,
            "simulated": bool(self.c.simulated),
        }
        self.answers = {}
        self.c.adopt_session(self.dir, pid, None)
        self._stage("pre_survey")
        self.c.notice = f"{pid} 세션 시작 · 참가자 화면에 사전 설문이 표시됩니다"

    def end(self, reason: str = "completed") -> None:
        d = self._need()
        if self.c.mode == "test":
            self.end_block("aborted")
        elif self.c.mode == "baseline":
            self.c.cancel_baseline()
        d["ended"], d["end_reason"] = now_iso(), reason
        self._stage("done")
        self.cloud.enqueue("sessions", [{
            "participant": d["participant"], "created_at": d["created_at"], "ended_at": d["ended"],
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
        if d["stage"] == "rest":
            raise RuntimeError("최소 휴식 시간이 끝날 때까지 기다려 주세요")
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
        self.cloud.enqueue("baseline", [{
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
        if d["block_index"] > 3:
            raise RuntimeError("네 조건을 모두 마쳤습니다")
        idx, condition = d["block_index"], d["order"][d["block_index"]]
        self.c.prepare_block(condition, f"{d['participant']}_b{idx + 1}_{condition.replace('+', '')}")
        self.c.start_test()
        self.answers = {}
        self._block().update(status="running", started_at=now_iso(), task_set=d["task_sets"][idx],
                             dir=str(self.c.test_dir))
        self._stage("task")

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
        self.cloud.enqueue("blocks", [{
            **base, "started_at": block.get("started_at"), "ended_at": block["ended_at"],
            "end_reason": reason, "baseline_rr_bpm": d["baseline_rr"], "target_rr_bpm": d["target_rr"],
            **physio, **{f"task_{k}": v for k, v in task.items()},
        }])
        self.cloud.enqueue("physio_1hz", [{**base, **row} for row in self.c.last_seconds])
        self.cloud.enqueue("task_answers", [{**base, **a} for a in self.answers.values()])
        self._stage("block_ready" if aborted else "block_survey")

    def _questions(self, set_id: str) -> dict[str, dict[str, Any]]:
        out = {}
        for passage in self.sets.get(set_id, {}).get("passages", []):
            for q in passage.get("questions", []):
                out[str(q["id"])] = q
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
            record.update(block=idx + 1, condition=d["order"][idx])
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
        self.cloud.enqueue(f"{kind}_survey", [record])
        if kind == "pre":
            d["surveys"]["pre"] = True
            self._stage("setup") if d["stage"] == "pre_survey" else self._save()
        elif kind == "block":
            d["surveys"]["block"][idx] = True
            if idx >= 3:
                self._stage("post_survey")
            else:
                d["block_index"] = idx + 1
                self._stage("rest")
        else:
            d["surveys"]["post"] = True
            self._stage("finished") if d["stage"] == "post_survey" else self._save()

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
        elif stage == "rest" and now - d["stage_started"] >= cfg.get("rest_seconds"):
            self._stage("block_ready")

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
            return {"active": False, "task_sets_available": len(self.sets)}
        return {
            "active": self.active, "participant": d["participant"], "stage": d["stage"],
            "stage_elapsed": time.time() - d["stage_started"], "remaining_s": self._remaining(),
            "order": d["order"], "order_source": d["order_source"], "block_index": d["block_index"],
            "blocks": [{"condition": b["condition"], "status": b["status"], "task": b.get("task"),
                        "physio": b.get("physio")} for b in d["blocks"]],
            "surveys": d["surveys"], "baseline_rr": d["baseline_rr"], "target_rr": d["target_rr"],
            "task": self._task_summary(d["task_sets"][min(d["block_index"], 3)]) if d["stage"] == "task" else None,
            "dir": str(self.dir), "ended": d.get("ended", ""), "task_sets_available": len(self.sets),
        }

    def participant_view(self) -> dict[str, Any]:
        d = self.d
        if d is None:
            return {"ok": True, "stage": "waiting"}
        view: dict[str, Any] = {
            "ok": True, "stage": d["stage"], "participant": d["participant"],
            "block": d["block_index"] + 1, "n_blocks": 4, "remaining_s": self._remaining(),
            "stage_id": f"{d['participant']}:{d['stage']}:{d['block_index']}:{int(d['stage_started'])}",
        }
        if d["stage"] == "task":
            task_set = self.sets.get(d["task_sets"][d["block_index"]], {})
            view["task"] = {
                "passages": [{"id": p["id"], "title": p.get("title", ""), "text": p["text"],
                              "questions": [{"id": q["id"], "q": q["q"], "options": q["options"]}
                                            for q in p.get("questions", [])]}
                             for p in task_set.get("passages", [])],
                "answered": list(self.answers),
            }
        return view


# --------------------------------------------------------------------------- HTTP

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
                    elif path == "/api/p/answer":
                        controller.session.answer(payload)
                    else:
                        return self._json({"ok": False, "error": "not found"}, 404)
                self._json({"ok": True})
            except Exception as exc:
                self._json({"ok": False, "error": str(exc)}, 400)

    server = ThreadingHTTPServer((host, port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server
