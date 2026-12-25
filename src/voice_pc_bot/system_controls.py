from __future__ import annotations

import ctypes
import io
import logging
import os
import re
import subprocess
import time
import webbrowser
from contextlib import contextmanager
from ctypes import wintypes
from typing import Iterator, Optional

import psutil
from PIL import ImageGrab

logger = logging.getLogger(__name__)

# Virtual-Key codes for SendInput
VK_CONTROL = 0x11
VK_SHIFT = 0x10
VK_MENU = 0x12  # Alt
VK_LWIN = 0x5B
VK_TAB = 0x09
VK_F4 = 0x73
VK_VOLUME_MUTE = 0xAD
VK_VOLUME_DOWN = 0xAE
VK_VOLUME_UP = 0xAF
VK_MEDIA_NEXT_TRACK = 0xB0
VK_MEDIA_PREV_TRACK = 0xB1
VK_MEDIA_PLAY_PAUSE = 0xB3

INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x0002

_BROWSER_PROCESSES = (
    "firefox.exe",
    "chrome.exe",
    "msedge.exe",
    "brave.exe",
    "opera.exe",
    "vivaldi.exe",
)
_BOT_HOST_PROCESSES = {
    "telegram.exe",
    "windowsterminal.exe",
    "cmd.exe",
    "powershell.exe",
    "python.exe",
    "pythonw.exe",
}

_PROTECTED_PROCESSES = {
    "system",
    "system idle process",
    "registry",
    "smss.exe",
    "csrss.exe",
    "wininit.exe",
    "services.exe",
    "lsass.exe",
    "svchost.exe",
    "winlogon.exe",
    "dwm.exe",
    "explorer.exe",
    "taskmgr.exe",
    "conhost.exe",
    "sihost.exe",
}


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [
        ("ki", _KEYBDINPUT),
        ("mi", _MOUSEINPUT),
        ("hi", _HARDWAREINPUT),
    ]


class _INPUT(ctypes.Structure):
    _fields_ = [
        ("type", wintypes.DWORD),
        ("union", _INPUT_UNION),
    ]


def clamp_percent(value: int) -> int:
    return max(0, min(100, int(value)))


def send_hotkey(*vk_codes: int) -> None:
    """Press and release a key combination using Win32 SendInput with hardware scan codes."""
    if not vk_codes:
        return
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    sent_down: list[tuple[int, int]] = []
    try:
        for vk in vk_codes:
            scan = user32.MapVirtualKeyW(vk, 0)
            inp = _INPUT(type=INPUT_KEYBOARD)
            inp.union.ki = _KEYBDINPUT(wVk=vk, wScan=scan, dwFlags=0, time=0, dwExtraInfo=0)
            sent = user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT))
            if sent == 0:
                err = ctypes.get_last_error()
                raise PermissionError(
                    f"Windows заблокував натискання клавіш (код {err}). "
                    "Запустіть бота напряму через run_bot.bat на Робочому столі / у Провіднику."
                )
            sent_down.append((vk, scan))
            time.sleep(0.02)
        time.sleep(0.03)
    finally:
        for vk, scan in reversed(sent_down):
            inp = _INPUT(type=INPUT_KEYBOARD)
            inp.union.ki = _KEYBDINPUT(
                wVk=vk, wScan=scan, dwFlags=KEYEVENTF_KEYUP, time=0, dwExtraInfo=0
            )
            user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT))
            time.sleep(0.01)


def _get_window_process_name(hwnd: int) -> str:
    if not hwnd:
        return ""
    user32 = ctypes.windll.user32
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    if not pid.value:
        return ""
    try:
        return psutil.Process(pid.value).name().lower()
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return ""


def _bring_window_to_front(hwnd: int) -> bool:
    user32 = ctypes.windll.user32
    k32 = ctypes.windll.kernel32
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    fg = user32.GetForegroundWindow()
    cur_tid = k32.GetCurrentThreadId()
    fg_tid = user32.GetWindowThreadProcessId(fg, None) if fg else 0
    attached = False
    if fg_tid and fg_tid != cur_tid:
        attached = bool(user32.AttachThreadInput(cur_tid, fg_tid, True))
    try:
        user32.BringWindowToTop(hwnd)
        ok = bool(user32.SetForegroundWindow(hwnd))
    finally:
        if attached:
            user32.AttachThreadInput(cur_tid, fg_tid, False)
    if ok:
        time.sleep(0.08)
    return ok


def _focus_browser_if_needed() -> tuple[bool, Optional[str]]:
    """Ensure a browser window is focused when sending tab shortcuts from Telegram/terminal."""
    user32 = ctypes.windll.user32
    fg = user32.GetForegroundWindow()
    fg_proc = _get_window_process_name(fg)
    if fg_proc in _BROWSER_PROCESSES:
        return True, fg_proc.removesuffix(".exe").capitalize()

    if fg_proc and fg_proc not in _BOT_HOST_PROCESSES:
        # Another non-bot app (e.g. VS Code / Explorer) is active; send shortcut directly
        return True, fg_proc.removesuffix(".exe").capitalize()

    # EnumWindows visits top-level windows in Z-order (front-to-back)
    found: list[tuple[int, str]] = []
    EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def _callback(hwnd: int, _lparam: int) -> bool:
        if not user32.IsWindowVisible(hwnd):
            return True
        if user32.GetWindowTextLengthW(hwnd) == 0:
            return True
        pname = _get_window_process_name(hwnd)
        if pname in _BROWSER_PROCESSES:
            found.append((hwnd, pname))
            return False
        return True

    user32.EnumWindows(EnumWindowsProc(_callback), 0)
    if not found:
        return False, None

    hwnd, pname = found[0]
    _bring_window_to_front(hwnd)
    return True, pname.removesuffix(".exe").capitalize()


@contextmanager
def _com_context() -> Iterator[None]:
    import comtypes

    comtypes.CoInitialize()
    try:
        yield
    finally:
        comtypes.CoUninitialize()


def _get_volume_interface():
    from comtypes import CLSCTX_ALL
    from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume

    devices = AudioUtilities.GetSpeakers()
    endpoint = getattr(devices, "EndpointVolume", None)
    if endpoint is not None:
        return endpoint
    interface = devices.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
    return interface.QueryInterface(IAudioEndpointVolume)


def get_volume() -> int:
    with _com_context():
        volume = _get_volume_interface()
        return round(volume.GetMasterVolumeLevelScalar() * 100)


def set_volume(level: int) -> tuple[bool, str]:
    target = clamp_percent(level)
    try:
        with _com_context():
            volume = _get_volume_interface()
            volume.SetMasterVolumeLevelScalar(target / 100.0, None)
            if target > 0:
                volume.SetMute(0, None)
        return True, f"Гучність встановлено на {target}%"
    except Exception as exc:
        logger.warning("pycaw set_volume failed: %s", exc)
        return False, f"Не вдалося змінити гучність: {exc}"


def change_volume(delta: int) -> tuple[bool, str]:
    try:
        with _com_context():
            volume = _get_volume_interface()
            current = round(volume.GetMasterVolumeLevelScalar() * 100)
            target = clamp_percent(current + delta)
            volume.SetMasterVolumeLevelScalar(target / 100.0, None)
            if delta > 0 and target > 0:
                volume.SetMute(0, None)
        return True, f"Гучність: {target}%"
    except Exception as exc:
        logger.warning("pycaw change_volume failed, falling back to media keys: %s", exc)
        vk = VK_VOLUME_UP if delta >= 0 else VK_VOLUME_DOWN
        steps = max(1, min(15, abs(delta) // 2 or 1))
        for _ in range(steps):
            send_hotkey(vk)
        return True, "Гучність змінено"


def set_mute(muted: bool) -> tuple[bool, str]:
    try:
        with _com_context():
            volume = _get_volume_interface()
            volume.SetMute(1 if muted else 0, None)
        return True, "Звук вимкнено" if muted else "Звук увімкнено"
    except Exception as exc:
        logger.warning("pycaw set_mute failed, falling back to VK_VOLUME_MUTE: %s", exc)
        send_hotkey(VK_VOLUME_MUTE)
        return True, "Перемкнуто режим без звуку"


def _run_powershell(script: str, timeout: int = 10) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=timeout,
        check=False,
    )


def _get_wmi_service():
    import comtypes.client

    locator = comtypes.client.CreateObject("WbemScripting.SWbemLocator")
    return locator.ConnectServer(".", r"root\WMI")


def get_brightness() -> int | None:
    try:
        with _com_context():
            svc = _get_wmi_service()
            items = list(svc.ExecQuery("SELECT CurrentBrightness FROM WmiMonitorBrightness"))
            if items:
                val = items[0].Properties_("CurrentBrightness").Value
                return int(val)
    except Exception as exc:
        logger.debug("COM WMI get_brightness fallback to PowerShell: %s", exc)

    res = _run_powershell(
        "(Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightness | "
        "Select-Object -First 1 -ExpandProperty CurrentBrightness)"
    )
    if res.returncode != 0:
        return None
    out = res.stdout.strip()
    return int(out) if out.isdigit() else None


def set_brightness(level: int) -> tuple[bool, str]:
    target = clamp_percent(level)
    try:
        with _com_context():
            svc = _get_wmi_service()
            methods = list(svc.ExecQuery("SELECT * FROM WmiMonitorBrightnessMethods"))
            if not methods:
                return (
                    False,
                    "Не вдалося змінити яскравість (можливо, зовнішній монітор не підтримує WMI)",
                )
            m = methods[0]
            in_params = m.Methods_("WmiSetBrightness").InParameters.SpawnInstance_()
            in_params.Properties_("Timeout").Value = 1
            in_params.Properties_("Brightness").Value = target
            m.ExecMethod_("WmiSetBrightness", in_params)
            return True, f"Яскравість встановлено на {target}%"
    except Exception as exc:
        logger.debug("COM WMI set_brightness fallback to PowerShell: %s", exc)

    script = (
        "$m = Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightnessMethods "
        "| Select-Object -First 1; "
        "if (-not $m) { exit 1 }; "
        f"Invoke-CimMethod -InputObject $m -MethodName WmiSetBrightness -Arguments @{{Timeout=1; Brightness={target}}} | Out-Null"
    )
    res = _run_powershell(script)
    if res.returncode == 0:
        return True, f"Яскравість встановлено на {target}%"
    logger.warning("Failed to set brightness: %s", res.stderr)
    return False, "Не вдалося змінити яскравість (можливо, зовнішній монітор не підтримує WMI)"


def change_brightness(delta: int) -> tuple[bool, str]:
    current = get_brightness()
    if current is None:
        return False, "Не вдалося прочитати поточну яскравість екрана"
    return set_brightness(current + delta)


def lock_screen() -> tuple[bool, str]:
    ok = bool(ctypes.windll.user32.LockWorkStation())
    return (True, "Ноутбук заблоковано") if ok else (False, "Не вдалося заблокувати ноутбук")


def sleep_pc() -> tuple[bool, str]:
    try:
        subprocess.Popen(
            ["rundll32.exe", "powrprof.dll,SetSuspendState", "0,1,0"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return True, "Ноутбук переводиться в сплячий режим"
    except OSError as exc:
        return False, f"Не вдалося перевести в сплячий режим: {exc}"


def open_url(url: str) -> tuple[bool, str]:
    cleaned = url.strip()
    if not cleaned.startswith(("http://", "https://")):
        return False, f"Недопустимий URL (потрібен http:// або https://): {cleaned}"
    webbrowser.open(cleaned)
    return True, f"Відкрито посилання: {cleaned}"


def _norm_proc(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", text.lower())


def close_app_by_name(app_name: str) -> tuple[bool, str]:
    query = _norm_proc(app_name)
    if not query:
        return False, "Не вказано назву програми для закриття"

    current_pid = os.getpid()
    terminated: list[psutil.Process] = []
    matched_names: set[str] = set()
    denied_names: set[str] = set()

    for proc in psutil.process_iter(["pid", "name", "exe"]):
        try:
            pid = proc.info["pid"]
            pname = (proc.info.get("name") or "").strip()
            exe_path = proc.info.get("exe") or ""
            if not pname or pid == current_pid:
                continue
            if pname.lower() in _PROTECTED_PROCESSES:
                continue

            stem = pname.removesuffix(".exe").removesuffix(".EXE")
            stem_norm = _norm_proc(stem)
            exe_norm = _norm_proc(exe_path)

            is_browser_match = query == "browser" and pname.lower() in _BROWSER_PROCESSES
            is_name_match = query == stem_norm or (
                len(query) >= 3 and (query in stem_norm or query in exe_norm)
            )
            if is_browser_match or is_name_match:
                try:
                    proc.terminate()
                    terminated.append(proc)
                    matched_names.add(pname)
                except psutil.AccessDenied:
                    denied_names.add(pname)
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue

    if not terminated:
        if denied_names:
            denied_str = ", ".join(sorted(denied_names))
            return False, f"Немає прав для закриття {denied_str} (запущено від адміністратора)"
        return False, f"Активний процес «{app_name}» не знайдено"

    gone, alive = psutil.wait_procs(terminated, timeout=1.5)
    for proc in alive:
        try:
            proc.kill()
            gone.append(proc)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass

    if not gone:
        return False, f"Процес «{app_name}» не вдалося завершити (можливо, потрібні права адміністратора)"
    names_str = ", ".join(sorted(matched_names))
    return True, f"Закрито ({names_str})"


def take_screenshot() -> bytes:
    try:
        image = ImageGrab.grab(all_screens=True)
    except OSError:
        try:
            image = ImageGrab.grab()
        except OSError as exc:
            raise RuntimeError(
                "Windows заблокував захоплення екрана. "
                "Запустіть бота напряму подвійним кліком по run_bot.bat."
            ) from exc
    buf = io.BytesIO()
    image.save(buf, format="PNG")
    return buf.getvalue()


def execute_system_control(command: str, value: int | None = None) -> tuple[bool, str]:
    """Dispatch a system control command."""
    if command == "lock_screen":
        return lock_screen()
    if command == "sleep":
        return sleep_pc()
    try:
        if command in ("close_tab", "close_all_tabs", "new_tab", "reopen_tab"):
            ok_focus, target_app = _focus_browser_if_needed()
            if not ok_focus:
                return False, "Відкритий браузер не знайдено"
            suffix = f" у {target_app}" if target_app else ""
            if command == "close_tab":
                send_hotkey(VK_CONTROL, ord("W"))
                return True, f"Закрито активну вкладку{suffix} (Ctrl+W)"
            if command == "close_all_tabs":
                send_hotkey(VK_CONTROL, VK_SHIFT, ord("W"))
                return True, f"Закрито всі вкладки вікна{suffix} (Ctrl+Shift+W)"
            if command == "new_tab":
                send_hotkey(VK_CONTROL, ord("T"))
                return True, f"Відкрито нову вкладку{suffix} (Ctrl+T)"
            send_hotkey(VK_CONTROL, VK_SHIFT, ord("T"))
            return True, f"Відновлено закриту вкладку{suffix} (Ctrl+Shift+T)"
        if command == "close_window":
            fg_proc = _get_window_process_name(ctypes.windll.user32.GetForegroundWindow())
            if fg_proc in ("cmd.exe", "python.exe", "pythonw.exe"):
                return False, "Активне вікно належить самому боту — перемкніться на потрібну програму"
            send_hotkey(VK_MENU, VK_F4)
            return True, "Закрито активне вікно (Alt+F4)"
        if command == "minimize_all":
            send_hotkey(VK_LWIN, ord("D"))
            return True, "Згорнуто всі вікна (Win+D)"
        if command == "switch_window":
            send_hotkey(VK_MENU, VK_TAB)
            return True, "Перемкнуто вікно (Alt+Tab)"
        if command == "media_play_pause":
            send_hotkey(VK_MEDIA_PLAY_PAUSE)
            return True, "Відтворення / Пауза"
        if command == "media_next":
            send_hotkey(VK_MEDIA_NEXT_TRACK)
            return True, "Наступний трек"
        if command == "media_prev":
            send_hotkey(VK_MEDIA_PREV_TRACK)
            return True, "Попередній трек"
    except PermissionError as exc:
        return False, str(exc)
    if command == "volume_up":
        return change_volume(abs(value) if value is not None else 10)
    if command == "volume_down":
        return change_volume(-(abs(value) if value is not None else 10))
    if command == "volume_set":
        if value is None:
            return False, "Не вказано рівень гучності"
        return set_volume(value)
    if command == "volume_mute":
        return set_mute(True)
    if command == "volume_unmute":
        return set_mute(False)
    if command == "brightness_up":
        return change_brightness(abs(value) if value is not None else 15)
    if command == "brightness_down":
        return change_brightness(-(abs(value) if value is not None else 15))
    if command == "brightness_set":
        if value is None:
            return False, "Не вказано рівень яскравості"
        return set_brightness(value)

    return False, f"Невідома системна команда: {command}"
