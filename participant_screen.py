"""Open the participant screen (/p) full screen on the participant monitor.

Uses Microsoft Edge (or Chrome) kiosk mode with its own profile folder, so the
participant sees no address bar or tabs and cannot navigate away. The window is
placed on the first non-primary monitor. With only one monitor it opens as a
normal window instead, so the admin screen stays usable (laptop rehearsal).

Researcher shortcuts: Alt+F4 closes the kiosk window; Win+Shift+Left/Right
moves it to the other monitor if Windows put it on the wrong one.
"""
from __future__ import annotations

import ctypes
import os
import shutil
import subprocess
from pathlib import Path

BROWSERS = [
    r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe",
    r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe",
    r"%ProgramFiles%\Google\Chrome\Application\chrome.exe",
    r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe",
    r"%LocalAppData%\Google\Chrome\Application\chrome.exe",
]


def find_browser() -> str | None:
    for raw in BROWSERS:
        path = os.path.expandvars(raw)
        if os.path.isfile(path):
            return path
    return shutil.which("msedge") or shutil.which("chrome")


def monitors() -> list[tuple[int, int, int, int, bool]]:
    """(left, top, width, height, is_primary) for each monitor; empty if not on Windows."""
    if os.name != "nt":
        return []
    from ctypes import wintypes

    class MONITORINFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT),
                    ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD)]

    found: list[tuple[int, int, int, int, bool]] = []
    user32 = ctypes.windll.user32
    proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC,
                              ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)

    def collect(handle, _hdc, _rect, _data):
        info = MONITORINFO()
        info.cbSize = ctypes.sizeof(info)
        user32.GetMonitorInfoW(handle, ctypes.byref(info))
        r = info.rcMonitor
        found.append((r.left, r.top, r.right - r.left, r.bottom - r.top, bool(info.dwFlags & 1)))
        return True

    user32.EnumDisplayMonitors(None, None, proc(collect), 0)
    return found


def open_participant_screen(url: str, profile_dir: Path) -> None:
    browser = find_browser()
    if not browser:
        print(f"[참가자 화면] Edge/Chrome을 찾지 못했습니다. 참가자 모니터에서 직접 여세요: {url}")
        return
    others = [m for m in monitors() if not m[4]]
    args = [browser, f"--user-data-dir={profile_dir}", "--no-first-run",
            "--no-default-browser-check", "--disable-features=Translate", "--new-window"]
    if others:
        left, top, width, height, _ = others[0]
        args += [f"--window-position={left + 40},{top + 40}", f"--window-size={max(800, width - 80)},{max(600, height - 80)}",
                 "--kiosk", url, "--edge-kiosk-type=fullscreen"]
        print(f"[참가자 화면] 두 번째 모니터에 전체 화면으로 엽니다: {url}  (닫기: Alt+F4)")
    else:
        args += [url]
        print(f"[참가자 화면] 모니터가 하나라 일반 창으로 엽니다: {url}")
    global _process, _profile
    _profile = profile_dir
    try:
        _process = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError as exc:
        print(f"[참가자 화면] 브라우저를 열지 못했습니다 ({exc}). 직접 여세요: {url}")


_process: subprocess.Popen | None = None
_profile: Path | None = None


def close_participant_screen() -> None:
    """Close the window opened above (used when the program shuts down).

    Edge splits into several processes, so close every one that uses our own profile folder.
    """
    if _process and _process.poll() is None:
        _process.terminate()
    if os.name == "nt" and _profile:
        script = ("Get-CimInstance Win32_Process -Filter \"Name='msedge.exe' or Name='chrome.exe'\" | "
                  f"Where-Object {{ $_.CommandLine -like '*{_profile.name}*' }} | "
                  "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }")
        try:
            subprocess.run(["powershell", "-NoProfile", "-Command", script], timeout=15,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except (OSError, subprocess.TimeoutExpired):
            pass
