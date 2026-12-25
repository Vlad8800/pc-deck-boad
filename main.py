from __future__ import annotations

import ctypes
import logging
import os
import sys
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path

# Allow running directly without editable install
ROOT_DIR = Path(__file__).resolve().parent
SRC_DIR = ROOT_DIR / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from voice_pc_bot.bot import run_bot
from voice_pc_bot.config import load_settings


def _configure_logging() -> None:
    handlers: list[logging.Handler] = [
        RotatingFileHandler(
            ROOT_DIR / "bot.log",
            maxBytes=1_000_000,
            backupCount=2,
            encoding="utf-8",
        )
    ]
    if sys.stderr is not None:
        handlers.append(logging.StreamHandler(sys.stderr))

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        handlers=handlers,
    )


def _acquire_single_instance_mutex():
    """Ensure only one bot instance polls Telegram at a time on Windows."""
    if os.name != "nt":
        return None
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    handle = kernel32.CreateMutexW(None, False, "Local\\VoicePCBot_SingleInstance")
    err = ctypes.get_last_error()
    if err == 183:  # ERROR_ALREADY_EXISTS
        if handle:
            kernel32.CloseHandle(handle)
        return False
    return handle


def main() -> None:
    os.chdir(ROOT_DIR)
    _configure_logging()
    mutex = _acquire_single_instance_mutex()
    if mutex is False:
        logging.info("Another instance of Voice PC Bot is already running. Exiting.")
        return

    settings = load_settings(base_dir=ROOT_DIR)
    while True:
        try:
            run_bot(settings)
            break
        except (KeyboardInterrupt, SystemExit):
            logging.info("Бот зупинений.")
            break
        except Exception:
            logging.exception("Bot crashed or failed to connect; retrying in 5 seconds...")
            time.sleep(5)


if __name__ == "__main__":
    main()
