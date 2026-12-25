from __future__ import annotations

import os
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from voice_pc_bot import system_controls as sc  # noqa: E402


def test_clamp_percent() -> None:
    assert sc.clamp_percent(-10) == 0
    assert sc.clamp_percent(42) == 42
    assert sc.clamp_percent(150) == 100


def test_open_url_validates_scheme(monkeypatch) -> None:
    opened = []
    monkeypatch.setattr(sc.webbrowser, "open", lambda u: opened.append(u))

    ok_bad, _ = sc.open_url("file:///C:/Windows/System32/cmd.exe")
    assert ok_bad is False
    assert opened == []

    ok_good, _ = sc.open_url("https://www.youtube.com")
    assert ok_good is True
    assert opened == ["https://www.youtube.com"]


def test_close_app_by_name_skips_protected_and_self(monkeypatch) -> None:
    terminated = []

    class FakeProc:
        def __init__(self, pid: int, name: str, exe: str) -> None:
            self.info = {"pid": pid, "name": name, "exe": exe}

        def terminate(self) -> None:
            terminated.append(self.info["pid"])

    procs = [
        FakeProc(os.getpid(), "Discord.exe", "C:\\Discord\\Discord.exe"),
        FakeProc(100, "explorer.exe", "C:\\Windows\\explorer.exe"),
        FakeProc(200, "Discord.exe", "C:\\Users\\DemoUser\\AppData\\Local\\Discord\\Discord.exe"),
    ]
    monkeypatch.setattr(sc.psutil, "process_iter", lambda attrs: procs)
    monkeypatch.setattr(sc.psutil, "wait_procs", lambda p_list, timeout=1.5: (list(p_list), []))

    ok, msg = sc.close_app_by_name("discord")
    assert ok is True
    assert terminated == [200]
    assert "Discord.exe" in msg

    ok_sys, _ = sc.close_app_by_name("explorer")
    assert ok_sys is False


def test_execute_system_control_dispatch(monkeypatch) -> None:
    hotkeys = []
    monkeypatch.setattr(sc, "send_hotkey", lambda *codes: hotkeys.append(codes))
    monkeypatch.setattr(sc, "_focus_browser_if_needed", lambda: (True, "Firefox"))
    monkeypatch.setattr(sc, "_get_window_process_name", lambda _hwnd: "notepad.exe")
    monkeypatch.setattr(sc, "lock_screen", lambda: (True, "Ноутбук заблоковано"))
    monkeypatch.setattr(sc, "set_volume", lambda v: (True, f"Гучність {sc.clamp_percent(v)}%"))
    monkeypatch.setattr(sc, "set_brightness", lambda v: (True, f"Яскравість {sc.clamp_percent(v)}%"))

    ok1, _ = sc.execute_system_control("close_tab")
    ok1_all, _ = sc.execute_system_control("close_all_tabs")
    ok2, _ = sc.execute_system_control("close_window")
    ok3, _ = sc.execute_system_control("minimize_all")
    ok4, _ = sc.execute_system_control("lock_screen")
    ok5, msg5 = sc.execute_system_control("volume_set", 55)
    ok6, msg6 = sc.execute_system_control("brightness_set", 80)
    ok7, _ = sc.execute_system_control("invalid_cmd")

    assert all([ok1, ok1_all, ok2, ok3, ok4, ok5, ok6])
    assert not ok7
    assert msg5 == "Гучність 55%"
    assert msg6 == "Яскравість 80%"
    assert hotkeys == [
        (sc.VK_CONTROL, ord("W")),
        (sc.VK_CONTROL, sc.VK_SHIFT, ord("W")),
        (sc.VK_MENU, sc.VK_F4),
        (sc.VK_LWIN, ord("D")),
    ]

    def _deny(*_codes):
        raise PermissionError("blocked")

    monkeypatch.setattr(sc, "send_hotkey", _deny)
    ok_denied, msg_denied = sc.execute_system_control("close_tab")
    assert ok_denied is False
    assert "blocked" in msg_denied
