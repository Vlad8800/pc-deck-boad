from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import queue
import re
import shutil
import socket
import ssl
import subprocess
import threading
import time
import urllib.request
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import parse_qsl, urlparse

import psutil

from .app_discovery import AppCatalog, AppEntry, resolve_executable_target
from .icon_extractor import cached_icon_path, fetch_and_cache_icon
from .local_parser import _PROCESS_ALIASES
from .schemas import CommandParser
from .system_controls import (
    close_app_by_name,
    execute_system_control,
    get_brightness,
    get_volume,
    open_url,
)

logger = logging.getLogger(__name__)

_UI_HTML_PATH = Path(__file__).resolve().parent / "mini_app_ui.html"

_PRIORITY_ORDER = [
    "google chrome",
    "firefox",
    "unigram",
    "telegram",
    "visual studio code",
    "visual studio",
    "steam",
    "discord",
    "windhawk",
    "hearts of iron iv",
    "supermarket simulator",
    "obs studio",
    "obsidian",
    "notion",
    "claude",
    "chatgpt",
    "antigravity",
    "youtube",
    "youtube music",
]

_GAME_KEYWORDS = (
    "steam",
    "game",
    "simulator",
    "craft",
    "hearts of iron",
    "paradox",
    "epic",
    "riot",
    "roblox",
    "minecraft",
    "dota",
    "counter-strike",
    "valorant",
    "artcraft",
    "nvidia",
    "metaxr",
)

_WORK_KEYWORDS = (
    "visual studio",
    "code",
    "antigravity",
    "opencode",
    "git",
    "docker",
    "minikube",
    "unity",
    "obs",
    "notion",
    "obsidian",
    "chatgpt",
    "claude",
    "staruml",
    "node",
    "powershell",
    "wsl",
    "docs",
    "sheets",
    "slides",
    "classroom",
    "google drive",
    "word",
    "excel",
    "powerpoint",
    "figma",
    "python",
)

_SOCIAL_KEYWORDS = (
    "chrome",
    "firefox",
    "edge",
    "unigram",
    "telegram",
    "discord",
    "whatsapp",
    "zoom",
    "youtube",
    "gmail",
    "google",
    "телеграм",
    "смартфоном",
)

_SYSTEM_DECK_ACTIONS: list[dict[str, str]] = [
    {"id": "volume_down", "name": "Звук -", "icon": "vol_down", "kind": "system_control"},
    {"id": "volume_up", "name": "Звук +", "icon": "vol_up", "kind": "system_control"},
    {"id": "volume_mute", "name": "Без звуку", "icon": "mute", "kind": "system_control"},
    {"id": "brightness_down", "name": "Яскравість -", "icon": "bright_down", "kind": "system_control"},
    {"id": "brightness_up", "name": "Яскравість +", "icon": "bright_up", "kind": "system_control"},
    {"id": "close_tab", "name": "Закрити вкладку", "icon": "close_tab", "kind": "system_control"},
    {"id": "close_all_tabs", "name": "Усі вкладки", "icon": "close_all_tabs", "kind": "system_control"},
    {"id": "new_tab", "name": "Нова вкладка", "icon": "new_tab", "kind": "system_control"},
    {"id": "minimize_all", "name": "Робочий стіл", "icon": "desktop", "kind": "system_control"},
    {"id": "close_window", "name": "Закрити вікно", "icon": "close_win", "kind": "system_control"},
    {"id": "media_play_pause", "name": "Пауза / Плей", "icon": "play_pause", "kind": "system_control"},
    {"id": "media_next", "name": "Наступний трек", "icon": "next_track", "kind": "system_control"},
    {"id": "lock_screen", "name": "Заблокувати", "icon": "lock", "kind": "system_control"},
    {"id": "sleep", "name": "Сплячий режим", "icon": "sleep", "kind": "system_control"},
]


def verify_telegram_init_data(
    init_data: str,
    bot_token: str,
    allowed_user_ids: set[int],
    max_age_seconds: int = 86400,
) -> Optional[int]:
    """Validate Telegram Mini App `initData` HMAC-SHA256 signature and user whitelist."""
    if not init_data or not bot_token or not allowed_user_ids:
        return None

    pairs = parse_qsl(init_data, keep_blank_values=True)
    data = dict(pairs)
    received_hash = data.pop("hash", None)
    if not received_hash:
        return None

    auth_date_raw = data.get("auth_date")
    if auth_date_raw and auth_date_raw.isdigit():
        if time.time() - int(auth_date_raw) > max_age_seconds:
            return None

    check_string = "\n".join(f"{k}={v}" for k, v in sorted(data.items()))
    secret_key = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
    computed = hmac.new(secret_key, check_string.encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(computed, received_hash):
        return None

    try:
        user_obj = json.loads(data.get("user") or "{}")
        uid = int(user_obj["id"])
    except (ValueError, KeyError, TypeError, json.JSONDecodeError):
        return None

    return uid if uid in allowed_user_ids else None


def categorize_app(entry: AppEntry) -> str:
    """Classify an AppEntry into 'games', 'work', 'social', or 'system'."""
    low = entry.name.lower()
    target_low = entry.target.lower()
    if target_low.startswith("steam://") or any(k in low for k in _GAME_KEYWORDS):
        return "games"
    if any(k in low for k in _SOCIAL_KEYWORDS):
        return "social"
    if any(k in low for k in _WORK_KEYWORDS):
        return "work"
    return "system"


def _get_running_process_stems() -> set[str]:
    stems: set[str] = set()
    for proc in psutil.process_iter(["name"]):
        try:
            name = (proc.info.get("name") or "").strip().lower()
            if name:
                stems.add(re.sub(r"[^a-z0-9]+", "", name.removesuffix(".exe")))
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return stems


def _is_entry_running(entry: AppEntry, running_stems: set[str]) -> bool:
    if entry.kind == "url":
        return False
    low = entry.name.lower()
    alias = _PROCESS_ALIASES.get(low)
    if alias and re.sub(r"[^a-z0-9]+", "", alias.lower()) in running_stems:
        return True
    name_norm = re.sub(r"[^a-z0-9]+", "", low)
    if name_norm and name_norm in running_stems:
        return True
    if entry.target.lower().endswith(".exe"):
        exe_stem = re.sub(r"[^a-z0-9]+", "", Path(entry.target).stem.lower())
        if exe_stem and exe_stem in running_stems:
            return True
    if "visual studio code" in low and "code" in running_stems:
        return True
    if "visual studio" == low and "devenv" in running_stems:
        return True
    return False


def _priority_rank(name: str) -> tuple[int, str]:
    low = name.lower()
    for idx, p in enumerate(_PRIORITY_ORDER):
        if low == p:
            return (0, f"{idx:03d}")
    return (1, low)


def _normalize_str_list(raw: Any, max_items: int = 500) -> list[str]:
    if not isinstance(raw, list):
        return []
    result: list[str] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, str):
            continue
        cleaned = item.strip()
        if not cleaned or cleaned in seen:
            continue
        seen.add(cleaned)
        result.append(cleaned)
        if len(result) >= max_items:
            break
    return result


def load_mini_app_prefs(path: Optional[Path]) -> dict[str, list[str]]:
    """Load persisted favorites and custom tile order for the Mini App."""
    empty: dict[str, list[str]] = {"favorites": [], "order": []}
    if path is None or not path.exists():
        return empty
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return empty
    if not isinstance(data, dict):
        return empty
    return {
        "favorites": _normalize_str_list(data.get("favorites")),
        "order": _normalize_str_list(data.get("order")),
    }


def save_mini_app_prefs(path: Optional[Path], prefs: dict[str, list[str]]) -> dict[str, list[str]]:
    """Persist Mini App favorites and custom tile order atomically."""
    normalized = {
        "favorites": _normalize_str_list(prefs.get("favorites")),
        "order": _normalize_str_list(prefs.get("order")),
    }
    if path is not None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(normalized, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)
    return normalized


def build_state_payload(
    catalog: AppCatalog,
    prefs: Optional[dict[str, list[str]]] = None,
) -> dict[str, Any]:
    """Build categorized app/action payload for the Stream Deck Mini App."""
    catalog.ensure_loaded()
    running_stems = _get_running_process_stems()

    items: list[dict[str, Any]] = []
    for entry in sorted(catalog.entries, key=lambda e: _priority_rank(e.name)):
        category = categorize_app(entry)
        items.append(
            {
                "id": entry.name,
                "name": entry.name,
                "category": category,
                "kind": "open_url" if entry.kind == "url" else "open_app",
                "running": _is_entry_running(entry, running_stems),
                "has_icon": bool(
                    cached_icon_path(entry.name).exists()
                    or entry.launch_type == "apps_folder"
                    or entry.kind == "url"
                    or resolve_executable_target(entry.target)
                ),
            }
        )

    vol = None
    bright = None
    try:
        vol = get_volume()
    except Exception:
        pass
    try:
        bright = get_brightness()
    except Exception:
        pass

    current_prefs = prefs or {"favorites": [], "order": []}
    return {
        "apps": items,
        "system_actions": _SYSTEM_DECK_ACTIONS,
        "favorites": current_prefs.get("favorites", []),
        "order": current_prefs.get("order", []),
        "volume": vol,
        "brightness": bright,
    }


def execute_mini_app_action(
    payload: dict[str, Any],
    catalog: AppCatalog,
) -> tuple[bool, str]:
    """Execute a button tap or slider change from the Telegram Mini App."""
    action_type = str(payload.get("type") or "").strip()
    target = str(payload.get("target") or "").strip()
    raw_value = payload.get("value")
    value = int(raw_value) if isinstance(raw_value, (int, float)) else None

    if action_type == "open_app":
        return catalog.launch(target)
    if action_type == "open_url":
        entry = catalog.find(target)
        url = entry.target if entry and entry.kind == "url" else target
        return open_url(url)
    if action_type == "close_app":
        entry = catalog.find(target)
        proc_target = _PROCESS_ALIASES.get(target.lower(), target)
        if entry and entry.target.lower().endswith(".exe"):
            proc_target = Path(entry.target).stem
        return close_app_by_name(proc_target)
    if action_type == "system_control":
        return execute_system_control(target, value)
    if action_type == "refresh_apps":
        count = catalog.refresh()
        return True, f"Оновлено каталог: {count} програм"

    return False, f"Невідома дія: {action_type}"


def execute_mini_app_voice(
    audio_bytes: bytes,
    mime_type: str,
    catalog: AppCatalog,
    parser: CommandParser,
) -> tuple[bool, dict[str, Any]]:
    """Recognize voice audio from Mini App and execute the resulting laptop actions."""
    catalog.ensure_loaded()
    plan = parser.parse_voice(audio_bytes, mime_type, catalog.prompt_catalog_text())
    if not plan.actions:
        return False, {
            "ok": False,
            "transcript": plan.transcript,
            "message": plan.reply or "Команда не розпізнана",
            "results": [],
        }

    results: list[str] = []
    any_ok = False
    for action in plan.actions:
        if action.type == "open_app" and action.target:
            ok, msg = execute_mini_app_action({"type": "open_app", "target": action.target}, catalog)
        elif action.type == "open_url" and action.target:
            ok, msg = execute_mini_app_action({"type": "open_url", "target": action.target}, catalog)
        elif action.type == "close_app" and action.target:
            ok, msg = execute_mini_app_action({"type": "close_app", "target": action.target}, catalog)
        elif action.type == "system_control" and action.system_command:
            ok, msg = execute_mini_app_action(
                {"type": "system_control", "target": action.system_command, "value": action.value},
                catalog,
            )
        elif action.type == "refresh_apps":
            ok, msg = execute_mini_app_action({"type": "refresh_apps"}, catalog)
        elif action.type == "screenshot":
            ok, msg = False, "Скріншот доступний через чат Telegram"
        else:
            ok, msg = False, plan.reply or "Не вдалося визначити програму або дію"
        any_ok = any_ok or ok
        results.append(msg)

    return any_ok, {
        "ok": any_ok,
        "transcript": plan.transcript,
        "message": " • ".join(results),
        "results": results,
    }


class MiniAppServer:
    """Embedded HTTP server serving the Stream Deck Mini App UI and control API."""

    def __init__(
        self,
        catalog: AppCatalog,
        bot_token: str,
        allowed_user_ids: set[int],
        parser: Optional[CommandParser] = None,
        prefs_path: Optional[Path] = None,
        host: str = "127.0.0.1",
        port: int = 0,
    ) -> None:
        self.catalog = catalog
        self.bot_token = bot_token
        self.allowed_user_ids = allowed_user_ids
        self.parser = parser
        self.prefs_path = prefs_path
        self._prefs_lock = threading.Lock()
        self._prefs = load_mini_app_prefs(prefs_path)
        self.host = host
        self.requested_port = port
        self._server: Optional[ThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None

    @property
    def port(self) -> int:
        if self._server is None:
            return 0
        return int(self._server.server_address[1])

    def start(self) -> int:
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                logger.debug("MiniApp HTTP: " + format, *args)

            def _send_json(self, status: int, body: dict[str, Any]) -> None:
                raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _authorize(self) -> Optional[int]:
                init_data = self.headers.get("X-Telegram-Init-Data", "")
                return verify_telegram_init_data(
                    init_data, outer.bot_token, outer.allowed_user_ids
                )

            def do_GET(self) -> None:
                parsed = urlparse(self.path)
                if parsed.path in ("/", "/index.html"):
                    html_bytes = _UI_HTML_PATH.read_bytes()
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Content-Length", str(len(html_bytes)))
                    self.end_headers()
                    self.wfile.write(html_bytes)
                    return

                if parsed.path == "/api/state":
                    if self._authorize() is None:
                        self._send_json(HTTPStatus.UNAUTHORIZED, {"ok": False, "error": "Unauthorized"})
                        return
                    with outer._prefs_lock:
                        prefs_copy = {
                            "favorites": list(outer._prefs["favorites"]),
                            "order": list(outer._prefs["order"]),
                        }
                    self._send_json(
                        HTTPStatus.OK,
                        {"ok": True, **build_state_payload(outer.catalog, prefs_copy)},
                    )
                    return

                if parsed.path == "/api/icon":
                    params = dict(parse_qsl(parsed.query))
                    name = params.get("name", "")
                    entry = outer.catalog.find(name) if name else None
                    png = None
                    if entry is not None:
                        tgt = entry.target
                        if (
                            entry.launch_type == "path_or_uri"
                            and entry.kind == "app"
                            and not tgt.startswith(("steam://", "ms-settings:"))
                        ):
                            tgt = resolve_executable_target(tgt) or tgt
                        png = fetch_and_cache_icon(entry.name, entry.launch_type, tgt, entry.kind)
                    if not png:
                        self.send_response(HTTPStatus.NOT_FOUND)
                        self.end_headers()
                        return
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", "image/png")
                    self.send_header("Cache-Control", "public, max-age=86400")
                    self.send_header("Content-Length", str(len(png)))
                    self.end_headers()
                    self.wfile.write(png)
                    return

                self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Not found"})

            def do_POST(self) -> None:
                parsed = urlparse(self.path)
                if parsed.path not in ("/api/action", "/api/voice", "/api/prefs"):
                    self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Not found"})
                    return

                if self._authorize() is None:
                    self._send_json(HTTPStatus.UNAUTHORIZED, {"ok": False, "error": "Unauthorized"})
                    return

                if parsed.path == "/api/prefs":
                    length = int(self.headers.get("Content-Length") or "0")
                    if length <= 0 or length > 131072:
                        self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Invalid payload size"})
                        return
                    raw = self.rfile.read(length)
                    try:
                        body = json.loads(raw.decode("utf-8"))
                    except (UnicodeDecodeError, json.JSONDecodeError):
                        self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Invalid JSON"})
                        return
                    if not isinstance(body, dict):
                        self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Expected JSON object"})
                        return
                    with outer._prefs_lock:
                        updated = {
                            "favorites": list(outer._prefs["favorites"]),
                            "order": list(outer._prefs["order"]),
                        }
                        if "favorites" in body:
                            updated["favorites"] = _normalize_str_list(body["favorites"])
                        if "order" in body:
                            updated["order"] = _normalize_str_list(body["order"])
                        outer._prefs = save_mini_app_prefs(outer.prefs_path, updated)
                        resp_prefs = {
                            "favorites": list(outer._prefs["favorites"]),
                            "order": list(outer._prefs["order"]),
                        }
                    self._send_json(HTTPStatus.OK, {"ok": True, **resp_prefs})
                    return

                if parsed.path == "/api/voice":
                    if outer.parser is None:
                        self._send_json(
                            HTTPStatus.SERVICE_UNAVAILABLE,
                            {"ok": False, "message": "Розпізнавання голосу не налаштоване"},
                        )
                        return
                    length = int(self.headers.get("Content-Length") or "0")
                    if length <= 0 or length > 10_000_000:
                        self._send_json(
                            HTTPStatus.BAD_REQUEST,
                            {"ok": False, "message": "Порожній або занадто великий аудіофайл"},
                        )
                        return
                    audio_bytes = self.rfile.read(length)
                    mime_type = (self.headers.get("Content-Type") or "audio/webm").split(";")[0].strip()
                    logger.info("Mini App voice request: %d bytes, mime=%s", length, mime_type)
                    try:
                        ok, result_body = execute_mini_app_voice(
                            audio_bytes, mime_type, outer.catalog, outer.parser
                        )
                        logger.info(
                            "Mini App voice result: ok=%s, transcript=%r, message=%r",
                            ok,
                            result_body.get("transcript"),
                            result_body.get("message"),
                        )
                        self._send_json(HTTPStatus.OK if ok else HTTPStatus.BAD_REQUEST, result_body)
                    except Exception as exc:
                        logger.exception("Mini App voice error")
                        self._send_json(
                            HTTPStatus.INTERNAL_SERVER_ERROR,
                            {"ok": False, "message": f"Помилка голосу: {exc}"},
                        )
                    return

                length = int(self.headers.get("Content-Length") or "0")
                raw = self.rfile.read(min(length, 65536))
                try:
                    body = json.loads(raw.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Invalid JSON"})
                    return

                ok, msg = execute_mini_app_action(body, outer.catalog)
                self._send_json(
                    HTTPStatus.OK if ok else HTTPStatus.BAD_REQUEST,
                    {"ok": ok, "message": msg},
                )

        class _ReusableServer(ThreadingHTTPServer):
            allow_reuse_address = True

        try:
            self._server = _ReusableServer((self.host, self.requested_port), Handler)
        except OSError as exc:
            if self.requested_port == 0:
                raise
            logger.warning(
                "Mini App port %d is busy (%s); falling back to ephemeral port",
                self.requested_port,
                exc,
            )
            self._server = _ReusableServer((self.host, 0), Handler)
        self._thread = threading.Thread(
            target=self._server.serve_forever,
            name="miniapp-http",
            daemon=True,
        )
        self._thread.start()
        logger.info("Mini App HTTP server listening on http://%s:%d", self.host, self.port)
        return self.port

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None


def find_cloudflared_binary() -> Optional[str]:
    found = shutil.which("cloudflared")
    if found:
        return found
    for candidate in (
        r"C:\Program Files (x86)\cloudflared\cloudflared.exe",
        r"C:\Program Files\cloudflared\cloudflared.exe",
    ):
        if Path(candidate).exists():
            return candidate
    return None


class CloudflareTunnelManager:
    """Manages a free `cloudflared` quick HTTPS tunnel for the Telegram Mini App."""

    _URL_RE = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com", re.IGNORECASE)
    _IGNORED_HOSTS = {"https://api.trycloudflare.com", "https://www.trycloudflare.com"}
    _HEALTH_INTERVAL = 45.0
    _HEALTH_TIMEOUT = 15.0
    _HEALTH_GRACE = 60.0
    _HEALTH_FAILURES_TO_RESTART = 8
    # New trycloudflare hostnames can take 6-15+ minutes to show up in DNS (known CF issue)
    _PUBLISH_WAIT_SECONDS = 1200.0
    _PROBE_INTERVAL = 5.0
    _INITIAL_BACKOFF = 5.0
    _MAX_BACKOFF = 120.0
    _RATE_LIMIT_BACKOFF = 300.0
    _MAX_RATE_LIMIT_BACKOFF = 1800.0
    # HTTP/2 runs over TCP and is far more reliable than QUIC/UDP on flaky Wi-Fi
    _PROTOCOL = "http2"

    @classmethod
    def extract_tunnel_url(cls, line: str) -> Optional[str]:
        for match in cls._URL_RE.finditer(line):
            url = match.group(0)
            if url.lower() not in cls._IGNORED_HOSTS:
                return url
        return None

    def __init__(
        self,
        local_port: int,
        on_url: Callable[[str], None],
        on_down: Optional[Callable[[], None]] = None,
    ) -> None:
        self.local_port = local_port
        self.on_url = on_url
        self.on_down = on_down
        self._stop_event = threading.Event()
        self._proc: Optional[subprocess.Popen[str]] = None
        self._thread: Optional[threading.Thread] = None
        self._watchdog_thread: Optional[threading.Thread] = None
        self.current_url: Optional[str] = None
        self._ready_at: float = 0.0

    def start(self) -> bool:
        if find_cloudflared_binary() is None:
            logger.warning("cloudflared.exe not found; Telegram Mini App HTTPS tunnel disabled.")
            return False
        self._thread = threading.Thread(
            target=self._run_loop,
            name="cloudflared-tunnel",
            daemon=True,
        )
        self._thread.start()
        self._watchdog_thread = threading.Thread(
            target=self._watchdog_loop,
            name="cloudflared-watchdog",
            daemon=True,
        )
        self._watchdog_thread.start()
        return True

    def _resolve_host(self, host: str) -> Optional[str]:
        # Ask Google DNS-over-HTTPS first: the local resolver may cache NXDOMAIN
        # for a fresh quick-tunnel hostname and hide the published record.
        try:
            request = urllib.request.Request(
                f"https://8.8.8.8/resolve?name={host}&type=A",
                headers={"Host": "dns.google", "Accept": "application/json"},
            )
            with urllib.request.urlopen(request, timeout=5) as response:
                payload = json.loads(response.read().decode("utf-8", "replace"))
            for answer in payload.get("Answer", []):
                if answer.get("type") == 1 and answer.get("data"):
                    return answer["data"]
        except Exception:
            pass
        try:
            return socket.gethostbyname(host)
        except OSError:
            return None

    def _probe_tunnel(self, url: str) -> bool:
        """Return True if the public tunnel URL actually reaches our local server."""
        parsed = urlparse(url)
        host = parsed.hostname
        if not host:
            return False
        ip = self._resolve_host(host)
        if not ip:
            return False
        path = parsed.path or "/"
        try:
            with socket.create_connection((ip, 443), timeout=self._HEALTH_TIMEOUT) as raw:
                context = ssl.create_default_context()
                with context.wrap_socket(raw, server_hostname=host) as tls:
                    tls.settimeout(self._HEALTH_TIMEOUT)
                    request = (
                        f"GET {path} HTTP/1.1\r\n"
                        f"Host: {host}\r\n"
                        "User-Agent: VoicePCBot-healthcheck\r\n"
                        "Connection: close\r\n\r\n"
                    )
                    tls.sendall(request.encode("ascii"))
                    status_line = tls.recv(64).split(b"\r\n", 1)[0].decode("ascii", "replace")
            parts = status_line.split()
            if len(parts) >= 2 and parts[0].startswith("HTTP/"):
                try:
                    code = int(parts[1])
                except ValueError:
                    return False
                return 200 <= code < 400
        except Exception:
            return False
        return False

    def _notify_down(self) -> None:
        if self.on_down is None:
            return
        try:
            self.on_down()
        except Exception:
            logger.exception("Failed to notify Mini App tunnel down")

    def _restart_process(self) -> None:
        """Kill the current cloudflared process so the run loop starts a fresh tunnel."""
        proc = self._proc
        had_url = self.current_url is not None
        self.current_url = None
        self._ready_at = 0.0
        if had_url:
            self._notify_down()
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
            except OSError:
                pass

    def _watchdog_loop(self) -> None:
        """Detect dead trycloudflare tunnels (process alive, connection dead) and restart."""
        consecutive_failures = 0
        while not self._stop_event.is_set():
            if self._stop_event.wait(self._HEALTH_INTERVAL):
                break
            url = self.current_url
            if not url:
                consecutive_failures = 0
                continue
            if time.time() - self._ready_at < self._HEALTH_GRACE:
                # Give a freshly created tunnel time to finish DNS propagation
                continue
            if self._probe_tunnel(url):
                consecutive_failures = 0
                continue
            consecutive_failures += 1
            logger.warning(
                "Mini App tunnel health check failed (%d/%d): %s",
                consecutive_failures,
                self._HEALTH_FAILURES_TO_RESTART,
                url,
            )
            if consecutive_failures >= self._HEALTH_FAILURES_TO_RESTART:
                logger.warning(
                    "Restarting cloudflared tunnel after repeated health check failures"
                )
                consecutive_failures = 0
                self._restart_process()

    def _run_loop(self) -> None:
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        backoff = self._INITIAL_BACKOFF
        while not self._stop_event.is_set():
            binary = find_cloudflared_binary()
            if not binary:
                return
            saw_rate_limit = False
            started_at = time.time()
            try:
                self._proc = subprocess.Popen(
                    [
                        binary,
                        "tunnel",
                        "--url",
                        f"http://127.0.0.1:{self.local_port}",
                        "--no-autoupdate",
                        "--protocol",
                        self._PROTOCOL,
                        "--retries",
                        "1000",
                    ],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    creationflags=creationflags,
                )
                assert self._proc.stdout is not None
                lines: "queue.Queue[Optional[str]]" = queue.Queue()

                def _pump(stream=self._proc.stdout) -> None:
                    try:
                        for raw_line in stream:
                            lines.put(raw_line)
                    except Exception:
                        pass
                    finally:
                        lines.put(None)

                threading.Thread(
                    target=_pump, name="cloudflared-stdout", daemon=True
                ).start()

                url: Optional[str] = None
                publish_deadline = 0.0
                next_probe_at = 0.0
                published = False
                eof = False
                while not self._stop_event.is_set() and not eof:
                    try:
                        item = lines.get(timeout=0.5)
                    except queue.Empty:
                        item = ""
                    if item is None:
                        eof = True
                        break
                    stripped = item.strip()
                    if stripped:
                        lowered = stripped.lower()
                        if (
                            "provisioning failed" in lowered
                            or "status 429" in lowered
                            or "429 too many" in lowered
                        ):
                            saw_rate_limit = True
                            logger.warning(
                                "Cloudflare quick tunnel rate limit hit: %s",
                                stripped[:200],
                            )
                            try:
                                self._proc.kill()
                            except OSError:
                                pass
                            break
                        if "err " in lowered or "failed" in lowered:
                            logger.warning("cloudflared: %s", stripped[:240])
                        candidate = self.extract_tunnel_url(item)
                        if candidate and candidate != url:
                            url = candidate
                            publish_deadline = time.time() + self._PUBLISH_WAIT_SECONDS
                            next_probe_at = 0.0
                            logger.info(
                                "Mini App HTTPS tunnel created: %s (waiting until publicly reachable)",
                                url,
                            )
                    if url and not published:
                        now = time.time()
                        if now >= publish_deadline:
                            logger.warning(
                                "Mini App tunnel %s did not become publicly reachable in %.0f s; restarting cloudflared",
                                url,
                                self._PUBLISH_WAIT_SECONDS,
                            )
                            try:
                                self._proc.kill()
                            except OSError:
                                pass
                            break
                        if now >= next_probe_at:
                            next_probe_at = now + self._PROBE_INTERVAL
                            if self._probe_tunnel(url):
                                published = True
                                self.current_url = url
                                self._ready_at = time.time()
                                logger.info("Mini App tunnel is publicly reachable: %s", url)
                                try:
                                    self.on_url(url)
                                except Exception:
                                    logger.exception("Failed to notify Mini App tunnel URL")
                self._proc.wait()
                had_url = self.current_url is not None
                self.current_url = None
                self._ready_at = 0.0
                if had_url and not self._stop_event.is_set():
                    self._notify_down()
            except Exception:
                logger.exception("cloudflared tunnel process failed")
            if self._stop_event.is_set():
                break
            lifetime = time.time() - started_at
            if saw_rate_limit:
                backoff = min(
                    max(backoff * 2, self._RATE_LIMIT_BACKOFF),
                    self._MAX_RATE_LIMIT_BACKOFF,
                )
                logger.warning(
                    "Cloudflare quick tunnel is rate-limited (HTTP 429); retrying in %.0f s",
                    backoff,
                )
            elif lifetime > 180.0:
                backoff = self._INITIAL_BACKOFF
            else:
                backoff = min(backoff * 2, self._MAX_BACKOFF)
                logger.info("Restarting cloudflared tunnel in %.0f s", backoff)
            self._stop_event.wait(backoff)

    def stop(self) -> None:
        self._stop_event.set()
        if self._proc is not None and self._proc.poll() is None:
            try:
                self._proc.terminate()
            except OSError:
                pass
