from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv


def _parse_allowed_ids(raw: str) -> set[int]:
    ids: set[int] = set()
    for part in raw.split(","):
        cleaned = part.strip()
        if cleaned and cleaned.lstrip("-").isdigit():
            ids.add(int(cleaned))
    return ids


@dataclass(slots=True)
class Settings:
    telegram_bot_token: str
    gemini_api_key: str = ""
    allowed_user_ids: set[int] = field(default_factory=set)
    voice_backend: str = "local"  # "local" (free offline faster-whisper) or "gemini"
    whisper_model: str = "small"
    whisper_device: str = "auto"  # "auto" | "cpu" | "cuda"
    whisper_compute_type: str = "auto"  # "auto" | "int8" | "float16" | "float32"
    gemini_model: str = "gemini-4-hydrogen"
    custom_commands_path: Path = Path("custom_commands.json")
    web_app_url: str = ""
    mini_app_port: int = 8765


def load_custom_commands(path: Path) -> tuple[dict[str, str], dict[str, str]]:
    """Load custom app aliases and URL shortcuts from a JSON file."""
    if not path.exists():
        return {}, {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}, {}

    if not isinstance(data, dict):
        return {}, {}

    apps = {
        str(k).strip(): str(v).strip()
        for k, v in (data.get("apps") or {}).items()
        if str(k).strip() and str(v).strip()
    }
    urls = {
        str(k).strip(): str(v).strip()
        for k, v in (data.get("urls") or {}).items()
        if str(k).strip() and str(v).strip()
    }
    return apps, urls


def load_custom_aliases(path: Path) -> dict[str, str]:
    """Load optional voice nickname -> app name mappings from custom_commands.json."""
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {
        str(k).strip().lower(): str(v).strip()
        for k, v in (data.get("aliases") or {}).items()
        if str(k).strip() and str(v).strip()
    }


def load_settings(
    base_dir: Path | None = None,
    custom_commands_path: Path | None = None,
) -> Settings:
    """Load configuration from .env and environment variables."""
    root = base_dir or Path.cwd()
    env_file = root / ".env"
    if env_file.exists():
        load_dotenv(env_file, override=False)

    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    gemini_key = os.getenv("GEMINI_API_KEY", "").strip()
    allowed_raw = os.getenv("ALLOWED_USER_IDS", "")
    backend = os.getenv("VOICE_BACKEND", "local").strip().lower() or "local"
    if backend not in {"local", "whisper", "gemini"}:
        backend = "local"
    whisper_model = os.getenv("WHISPER_MODEL", "small").strip() or "small"
    whisper_device = os.getenv("WHISPER_DEVICE", "auto").strip().lower() or "auto"
    if whisper_device not in {"auto", "cpu", "cuda"}:
        whisper_device = "auto"
    whisper_compute_type = os.getenv("WHISPER_COMPUTE_TYPE", "auto").strip().lower() or "auto"
    if whisper_compute_type not in {"auto", "int8", "float16", "float32"}:
        whisper_compute_type = "auto"
    model = os.getenv("GEMINI_MODEL", "gemini-4-hydrogen").strip() or "gemini-4-hydrogen"
    cmd_path = custom_commands_path or (root / "custom_commands.json")
    web_app_url = os.getenv("WEB_APP_URL", "").strip()
    raw_port = os.getenv("MINI_APP_PORT", "8765").strip()
    mini_app_port = int(raw_port) if raw_port.isdigit() and 0 <= int(raw_port) <= 65535 else 8765

    return Settings(
        telegram_bot_token=token,
        gemini_api_key=gemini_key,
        allowed_user_ids=_parse_allowed_ids(allowed_raw),
        voice_backend=backend,
        whisper_model=whisper_model,
        whisper_device=whisper_device,
        whisper_compute_type=whisper_compute_type,
        gemini_model=model,
        custom_commands_path=cmd_path,
        web_app_url=web_app_url,
        mini_app_port=mini_app_port,
    )
