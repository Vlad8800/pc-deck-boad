from __future__ import annotations

import difflib
import io
import logging
import re
import threading
import wave
from pathlib import Path
from typing import Callable, Iterable, Optional
from urllib.parse import quote_plus

from .schemas import VoiceAction, VoiceCommandPlan

logger = logging.getLogger(__name__)

_CYR_TO_LAT = {
    "а": "a",
    "б": "b",
    "в": "v",
    "г": "g",
    "ґ": "g",
    "д": "d",
    "е": "e",
    "є": "ye",
    "ж": "zh",
    "з": "z",
    "и": "i",
    "і": "i",
    "ї": "yi",
    "й": "y",
    "к": "k",
    "л": "l",
    "м": "m",
    "н": "n",
    "о": "o",
    "п": "p",
    "р": "r",
    "с": "s",
    "т": "t",
    "у": "u",
    "ф": "f",
    "х": "h",
    "ц": "ts",
    "ч": "ch",
    "ш": "sh",
    "щ": "shch",
    "ь": "",
    "ю": "yu",
    "я": "ya",
    "ы": "y",
    "э": "e",
    "ё": "yo",
    "ъ": "",
}

_NUMBER_WORDS = {
    "нуль": 0,
    "ноль": 0,
    "один": 1,
    "одна": 1,
    "два": 2,
    "три": 3,
    "чотири": 4,
    "пять": 5,
    "п'ять": 5,
    "шість": 6,
    "сім": 7,
    "вісім": 8,
    "девять": 9,
    "дев'ять": 9,
    "десять": 10,
    "одинадцять": 11,
    "дванадцять": 12,
    "тринадцять": 13,
    "чотирнадцять": 14,
    "пятнадцять": 15,
    "п'ятнадцять": 15,
    "шістнадцять": 16,
    "сімнадцять": 17,
    "вісімнадцять": 18,
    "девятнадцять": 19,
    "дев'ятнадцять": 19,
    "двадцять": 20,
    "тридцять": 30,
    "сорок": 40,
    "пятдесят": 50,
    "п'ятдесят": 50,
    "шістдесят": 60,
    "сімдесят": 70,
    "вісімдесят": 80,
    "девяносто": 90,
    "дев'яносто": 90,
    "сто": 100,
    "половина": 50,
    "половину": 50,
    "максимум": 100,
    "мінімум": 0,
}

# Common Ukrainian/colloquial voice aliases -> canonical app/process/URL target
DEFAULT_APP_ALIASES: dict[str, str] = {
    "хойка": "Hearts of Iron IV",
    "хойку": "Hearts of Iron IV",
    "хої": "Hearts of Iron IV",
    "хоі": "Hearts of Iron IV",
    "серця заліза": "Hearts of Iron IV",
    "фаєрфокс": "Firefox",
    "файрфокс": "Firefox",
    "фокс": "Firefox",
    "ліса": "Firefox",
    "лисиця": "Firefox",
    "мозіла": "Firefox",
    "хром": "Google Chrome",
    "гугл хром": "Google Chrome",
    "едж": "Microsoft Edge",
    "ейдж": "Microsoft Edge",
    "браузер": "Firefox",
    "обс": "OBS Studio",
    "обс студіо": "OBS Studio",
    "діс": "Discord",
    "діскорд": "Discord",
    "дискорд": "Discord",
    "тг": "Telegram",
    "телега": "Telegram",
    "телегу": "Telegram",
    "телеграм": "Telegram",
    "телеграм веб": "Telegram Web",
    "стім": "Steam",
    "стим": "Steam",
    "ноушн": "Notion",
    "нотіон": "Notion",
    "обсідіан": "Obsidian",
    "обсидіан": "Obsidian",
    "чат гпт": "ChatGPT",
    "чатгпт": "ChatGPT",
    "гпт": "ChatGPT",
    "клод": "Claude",
    "антигравіті": "Antigravity",
    "вс код": "Visual Studio Code",
    "віжуал студіо": "Visual Studio",
    "студія": "Visual Studio",
    "докер": "Docker Desktop",
    "юніті": "Unity",
    "гіт": "Git Bash",
    "гіт баш": "Git Bash",
    "павершел": "PowerShell",
    "термінал": "PowerShell",
    "блокнот": "Блокнот",
    "калькулятор": "Калькулятор",
    "провідник": "Провідник",
    "диспетчер завдань": "Диспетчер завдань",
    "налаштування": "Налаштування Windows",
    "параметри": "Налаштування Windows",
    "ютуб": "YouTube",
    "ютьюб": "YouTube",
    "гугл": "Google",
    "класрум": "Google Classroom",
    "пошта": "Gmail",
    "джимейл": "Gmail",
    "ворд": "Word",
    "ексель": "Excel",
    "паверпоінт": "PowerPoint",
    "спотіфай": "Spotify",
    "зум": "Zoom",
}

_PROCESS_ALIASES: dict[str, str] = {
    "google chrome": "chrome",
    "firefox": "firefox",
    "microsoft edge": "msedge",
    "discord": "discord",
    "telegram": "telegram",
    "steam": "steam",
    "obs studio": "obs64",
    "hearts of iron iv": "hoi4",
    "notion": "notion",
    "obsidian": "obsidian",
    "visual studio code": "code",
    "spotify": "spotify",
    "блокнот": "notepad",
    "калькулятор": "calculator",
}

_OPEN_VERBS = (
    "відкрий",
    "відкрити",
    "запусти",
    "запустити",
    "включи",
    "включити",
    "увімкни",
    "увімкнути",
    "вруби",
    "зайди в",
    "зайди на",
    "перейди на",
    "старт",
    "open",
    "launch",
    "start",
    "run",
)

_CLOSE_VERBS = (
    "закрий",
    "закрити",
    "вимкни",
    "вимкнути",
    "виключи",
    "вируби",
    "заверши",
    "вбий",
    "close",
    "kill",
    "quit",
    "exit",
)


def transliterate_cyrillic(text: str) -> str:
    return "".join(_CYR_TO_LAT.get(ch, ch) for ch in text.lower())


def _normalize(text: str) -> str:
    return re.sub(r"[^a-zа-яіїєґ0-9]+", "", text.lower())


def _normalize_latin(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", transliterate_cyrillic(text))


def extract_number(text: str) -> Optional[int]:
    """Extract a 0..100 number from digits or Ukrainian spoken words."""
    digits = re.search(r"\b(\d{1,3})\b", text)
    if digits:
        return max(0, min(100, int(digits.group(1))))

    cleaned = re.sub(r"[^\w\s']", " ", text.lower())
    tokens = cleaned.split()
    total = 0
    found = False
    for tok in tokens:
        if tok in _NUMBER_WORDS:
            val = _NUMBER_WORDS[tok]
            if val in (0, 50, 100) and not found:
                return val
            total += val
            found = True
    if found:
        return max(0, min(100, total))
    return None


def _strip_leading_verbs(text: str, verbs: tuple[str, ...]) -> tuple[bool, str]:
    lowered = text.strip().lower()
    for verb in sorted(verbs, key=len, reverse=True):
        if lowered == verb:
            return True, ""
        if lowered.startswith(verb + " "):
            rest = text.strip()[len(verb) :].strip(" :,-")
            return True, rest
    return False, text.strip()


def _split_compound_commands(text: str) -> list[str]:
    parts = re.split(
        r"\s*(?:,|;|\bі\b|\bта\b|\bа також\b|\bпотім\b|\band\b)\s*",
        text.strip(),
        flags=re.IGNORECASE,
    )
    return [p.strip() for p in parts if p.strip()]


def _extract_catalog_names(catalog_text: str) -> list[str]:
    names: list[str] = []
    for line in catalog_text.splitlines():
        if ":" not in line:
            continue
        _, body = line.split(":", 1)
        for item in body.split(","):
            cleaned = re.sub(r"\s*\(https?://[^)]+\)\s*$", "", item.strip())
            if cleaned:
                names.append(cleaned)
    return names


def resolve_target_name(
    query: str,
    catalog_names: Iterable[str],
    extra_aliases: Optional[dict[str, str]] = None,
) -> Optional[str]:
    """Match a spoken Ukrainian/English app query to the best catalog name."""
    cleaned = re.sub(r"\b(програму|гру|додаток|сайт|будь ласка)\b", "", query.lower()).strip()
    if not cleaned:
        return None

    aliases = {**DEFAULT_APP_ALIASES}
    if extra_aliases:
        for k, v in extra_aliases.items():
            aliases[k.lower().strip()] = v.strip()

    # Check exact or normalized alias hit first
    q_norm = _normalize(cleaned)
    for alias_key, canonical in aliases.items():
        if cleaned == alias_key or q_norm == _normalize(alias_key):
            cleaned = canonical
            break

    names_list = list(catalog_names)
    if not names_list:
        return cleaned

    c_lower = cleaned.lower()
    c_norm = _normalize(cleaned)
    c_lat = _normalize_latin(cleaned)

    # 1. Exact case-insensitive / normalized match
    for name in names_list:
        if name.lower() == c_lower or _normalize(name) == c_norm:
            return name

    # 2. Substring match on original or transliterated Latin
    sub_matches = [
        name
        for name in names_list
        if (c_norm and len(c_norm) >= 2 and c_norm in _normalize(name))
        or (c_lat and len(c_lat) >= 3 and c_lat in _normalize_latin(name))
    ]
    if sub_matches:
        return min(sub_matches, key=len)

    # 3. Fuzzy match in transliterated Latin space
    lat_map = {_normalize_latin(name): name for name in names_list if _normalize_latin(name)}
    if c_lat and lat_map:
        close = difflib.get_close_matches(c_lat, list(lat_map.keys()), n=1, cutoff=0.62)
        if close:
            return lat_map[close[0]]

    return None


def _resolve_process_target(query: str, catalog_names: Iterable[str]) -> str:
    low_q = query.lower().strip()
    if low_q in ("браузер", "браузеру", "browser"):
        return "browser"
    resolved = resolve_target_name(query, catalog_names) or query.strip()
    lowered = resolved.lower()
    if lowered in _PROCESS_ALIASES:
        return _PROCESS_ALIASES[lowered]
    # If the resolved target is a direct .exe path, use its stem as the process name.
    if resolved.lower().endswith(".exe"):
        return Path(resolved).name[:-4].lower()
    return transliterate_cyrillic(resolved).strip()


def ogg_to_flac_bytes(audio_bytes: bytes) -> bytes:
    """Decode Telegram audio (OGG/Opus/MP3/WAV) into 16 kHz mono FLAC in memory using PyAV."""
    import av

    flac_buf = io.BytesIO()
    resampler = av.AudioResampler(format="s16", layout="mono", rate=16000)
    with av.open(io.BytesIO(audio_bytes)) as container, av.open(
        flac_buf, mode="w", format="flac"
    ) as out_container:
        stream = out_container.add_stream("flac", rate=16000)
        stream.layout = "mono"
        for frame in container.decode(audio=0):
            for resampled in resampler.resample(frame):
                resampled.pts = None
                for packet in stream.encode(resampled):
                    out_container.mux(packet)
        for packet in stream.encode(None):
            out_container.mux(packet)
    return flac_buf.getvalue()


def ogg_to_wav_bytes(audio_bytes: bytes) -> bytes:
    """Decode Telegram audio (OGG/Opus/MP3/WAV) into 16 kHz mono 16-bit WAV using PyAV."""
    import av

    wav_buf = io.BytesIO()
    resampler = av.AudioResampler(format="s16", layout="mono", rate=16000)
    with av.open(io.BytesIO(audio_bytes)) as container, wave.open(wav_buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16000)
        for frame in container.decode(audio=0):
            for resampled in resampler.resample(frame):
                wf.writeframes(resampled.to_ndarray().tobytes())
    return wav_buf.getvalue()


class GoogleWebSpeechRecognizer:
    """Fast free Speech-to-Text using in-memory FLAC + persistent HTTP keep-alive pool."""

    _ENDPOINT = "https://www.google.com/speech-api/v2/recognize"
    _MAX_RETRIES = 3

    def __init__(self, language: str = "uk-UA") -> None:
        self.language = language
        self._client = None
        self._lock = threading.Lock()

    def _get_client(self):
        with self._lock:
            if self._client is None:
                import httpx

                self._client = httpx.Client(
                    http2=False,
                    timeout=httpx.Timeout(15.0, connect=10.0),
                )
        return self._client

    def _reset_client(self) -> None:
        with self._lock:
            client = self._client
            self._client = None
        if client is not None:
            try:
                client.close()
            except Exception:
                pass

    def warmup(self) -> None:
        """Pre-initialize HTTP client and DNS/TLS connection pool to Google Web Speech."""
        try:
            client = self._get_client()
            client.head("https://www.google.com/generate_204")
        except Exception:
            self._reset_client()

    def transcribe(self, audio_bytes: bytes) -> str:
        import time

        import httpx
        from speech_recognition.exceptions import UnknownValueError
        from speech_recognition.recognizers import google as sr_google

        flac_bytes = ogg_to_flac_bytes(audio_bytes)
        key = sr_google.create_request_builder(
            endpoint=self._ENDPOINT,
            language=self.language,
        ).key
        parser = sr_google.OutputParser(show_all=False, with_confidence=False)
        params = {
            "client": "chromium",
            "lang": self.language,
            "key": key,
            "pFilter": 0,
        }
        headers = {"Content-Type": "audio/x-flac; rate=16000"}

        last_exc: Optional[Exception] = None
        for attempt in range(1, self._MAX_RETRIES + 1):
            client = self._get_client()
            try:
                resp = client.post(
                    self._ENDPOINT,
                    params=params,
                    content=flac_bytes,
                    headers=headers,
                )
                resp.raise_for_status()
                try:
                    return str(parser.parse(resp.text)).strip()
                except UnknownValueError:
                    return ""
            except (httpx.TimeoutException, httpx.ConnectError, httpx.RemoteProtocolError) as exc:
                last_exc = exc
                logger.warning(
                    "Google Speech attempt %d/%d failed (%s: %s); resetting HTTP client",
                    attempt,
                    self._MAX_RETRIES,
                    type(exc).__name__,
                    exc,
                )
                self._reset_client()
                if attempt < self._MAX_RETRIES:
                    time.sleep(0.8 * attempt)

        raise RuntimeError(
            "Не вдалося підключитися до сервісу розпізнавання мовлення "
            f"(перевірте стабільність інтернету): {last_exc}"
        ) from last_exc


class LocalVoiceRecognizer:
    """Offline Speech-to-Text using faster-whisper (no API key or ffmpeg CLI required)."""

    def __init__(
        self,
        model_size: str = "small",
        device: str = "auto",
        compute_type: str = "auto",
    ) -> None:
        self.model_size = model_size
        self.device = device  # "auto" | "cpu" | "cuda"
        self.compute_type = compute_type  # "auto" | "int8" | "float16" | "float32"
        self._model = None
        self._lock = threading.Lock()

    def warmup(self) -> None:
        """Load the Whisper model into memory (safe to call from a background thread)."""
        self._get_model()

    def _get_model(self):
        with self._lock:
            if self._model is None:
                from faster_whisper import WhisperModel

                # Prefer CUDA when available (auto mode), fall back to CPU.
                device = self.device if self.device != "auto" else "cuda"
                compute_type = self.compute_type
                if compute_type == "auto":
                    compute_type = "float16" if device == "cuda" else "int8"

                try:
                    logger.info(
                        "Loading local faster-whisper model '%s' on %s (compute_type=%s)...",
                        self.model_size,
                        device,
                        compute_type,
                    )
                    self._model = WhisperModel(
                        self.model_size,
                        device=device,
                        compute_type=compute_type,
                    )
                except Exception as exc:
                    logger.warning(
                        "Could not load model on %s (%s), falling back to CPU/int8",
                        device,
                        exc,
                    )
                    self._model = WhisperModel(
                        self.model_size,
                        device="cpu",
                        compute_type="int8",
                    )
                logger.info("Local faster-whisper model '%s' is ready.", self.model_size)
        return self._model

    def transcribe(self, audio_bytes: bytes) -> str:
        model = self._get_model()
        segments, _ = model.transcribe(
            io.BytesIO(audio_bytes),
            language="uk",
            beam_size=5,
            vad_filter=True,
            vad_parameters=dict(min_silence_duration_ms=500, speech_pad_ms=200),
            condition_on_previous_text=True,
            initial_prompt=(
                "Голосові команди для керування ноутбуком Windows. "
                "Програми: Firefox, Chrome, Edge, Discord, Telegram, Steam, OBS Studio, "
                "Notion, Obsidian, Visual Studio Code, Spotify, Zoom, Калькулятор, Блокнот, "
                "Провідник, Диспетчер завдань, Налаштування. Ігри: Hearts of Iron IV. "
                "Сайти: YouTube, Google, Gmail, ChatGPT, Telegram Web."
            ),
        )
        return " ".join(seg.text.strip() for seg in segments).strip()


class LocalCommandParser:
    """Parses voice audio (Google Web Speech or faster-whisper) or text into laptop actions."""

    def __init__(
        self,
        speech_backend: str = "google_speech",
        whisper_model: str = "small",
        device: str = "auto",
        compute_type: str = "auto",
        extra_aliases: Optional[dict[str, str]] = None,
        transcribe_fn: Optional[Callable[[bytes], str]] = None,
    ) -> None:
        self.speech_backend = speech_backend
        if speech_backend == "whisper":
            self._recognizer: GoogleWebSpeechRecognizer | LocalVoiceRecognizer = (
                LocalVoiceRecognizer(
                    model_size=whisper_model, device=device, compute_type=compute_type
                )
            )
        else:
            self._recognizer = GoogleWebSpeechRecognizer(language="uk-UA")
        self.extra_aliases = extra_aliases or {}
        self._transcribe_fn = transcribe_fn
        self._cached_catalog_text: Optional[str] = None
        self._cached_catalog_names: list[str] = []

    def warmup(self) -> None:
        """Pre-warm speech recognizer (model or HTTP connection pool) in background."""
        self._recognizer.warmup()

    def parse_voice(
        self,
        audio_bytes: bytes,
        mime_type: str,
        catalog_text: str,
    ) -> VoiceCommandPlan:
        del mime_type  # PyAV inside faster-whisper auto-detects OGG/Opus/MP3/WAV
        transcript = (
            self._transcribe_fn(audio_bytes)
            if self._transcribe_fn is not None
            else self._recognizer.transcribe(audio_bytes)
        )
        if not transcript:
            return VoiceCommandPlan(
                transcript="(тиша або нерозбірливий звук)",
                actions=[VoiceAction(type="unknown")],
                reply="Не вдалося розчути слова. Спробуйте ще раз ближче до мікрофона.",
            )
        return self.parse_text(transcript, catalog_text)

    def parse_text(self, text: str, catalog_text: str) -> VoiceCommandPlan:
        if catalog_text != self._cached_catalog_text:
            self._cached_catalog_names = _extract_catalog_names(catalog_text)
            self._cached_catalog_text = catalog_text
        catalog_names = self._cached_catalog_names
        clauses = _split_compound_commands(text)
        actions: list[VoiceAction] = []

        for clause in clauses:
            action = self._parse_clause(clause, catalog_names)
            if action is not None:
                actions.append(action)

        if not actions:
            actions.append(VoiceAction(type="unknown"))
            return VoiceCommandPlan(
                transcript=text,
                actions=actions,
                reply="Не вдалося зіставити команду з дією чи програмою. Спробуйте перефразувати.",
            )

        return VoiceCommandPlan(
            transcript=text,
            actions=actions,
            reply="Виконую команду.",
        )

    def _parse_clause(
        self, clause: str, catalog_names: list[str]
    ) -> Optional[VoiceAction]:
        low = clause.lower().strip()
        if not low:
            return None

        # 1. Web search shortcuts ("погугли ...", "знайди в ютубі ...")
        google_match = re.match(
            r"^(?:погугли|загугли|знайди в гуглі|пошукай в гуглі|пошук)\s+(.+)$", low
        )
        if google_match:
            q = google_match.group(1).strip()
            return VoiceAction(
                type="open_url",
                target=f"https://www.google.com/search?q={quote_plus(q)}",
            )

        yt_match = re.match(
            r"^(?:знайди на ютубі|знайди в ютубі|пошукай на ютубі|увімкни на ютубі)\s+(.+)$",
            low,
        )
        if yt_match:
            q = yt_match.group(1).strip()
            return VoiceAction(
                type="open_url",
                target=f"https://www.youtube.com/results?search_query={quote_plus(q)}",
            )

        # 2. Screen, lock, sleep, screenshot, catalog commands
        if any(k in low for k in ("заблок", "блокуй", "на пароль", "lock")):
            return VoiceAction(type="system_control", system_command="lock_screen")

        if any(k in low for k in ("спляч", "приспи", "у сон", "в сон", "sleep")):
            return VoiceAction(type="system_control", system_command="sleep")

        if any(k in low for k in ("скрін", "скрин", "знімок екран", "screenshot")):
            return VoiceAction(type="screenshot")

        if "онов" in low and any(k in low for k in ("список", "програм", "каталог")):
            return VoiceAction(type="refresh_apps")

        if any(k in low for k in ("список програм", "які програми", "що встановлено")):
            return VoiceAction(type="list_apps")

        # 3. Tabs & windows
        if any(k in low for k in ("вклад", "таб", "tab")):
            if any(k in low for k in ("поверн", "віднов")):
                return VoiceAction(type="system_control", system_command="reopen_tab")
            if any(k in low for k in ("нов", "відкри", "open", "додай")):
                return VoiceAction(type="system_control", system_command="new_tab")
            if any(k in low for k in ("закри", "прибер", "видал", "close")):
                if any(w in low for w in ("всі", "усі", "все", "all")):
                    return VoiceAction(type="system_control", system_command="close_all_tabs")
                return VoiceAction(type="system_control", system_command="close_tab")

        if any(k in low for k in ("згорн", "сверн", "робоч", "минимизир", "minimize", "покаж", "show")):
            if "вікн" in low or "стіл" in low or "все" in low or "всі" in low or "робочий" in low:
                return VoiceAction(type="system_control", system_command="minimize_all")

        if any(k in low for k in ("перемкн", "переключ", "альт таб", "alt tab")):
            return VoiceAction(type="system_control", system_command="switch_window")

        if "вікн" in low and any(k in low for k in _CLOSE_VERBS):
            return VoiceAction(type="system_control", system_command="close_window")

        # 4. Media
        if any(k in low for k in ("пауз", "плей", "play", "pause")):
            return VoiceAction(type="system_control", system_command="media_play_pause")
        if any(k in low for k in ("наступн", "слідуюч")) and any(
            k in low for k in ("трек", "пісн", "відео", "музик")
        ):
            return VoiceAction(type="system_control", system_command="media_next")
        if any(k in low for k in ("попередн",)) and any(
            k in low for k in ("трек", "пісн", "відео", "музик")
        ):
            return VoiceAction(type="system_control", system_command="media_prev")

        # 5. Volume
        if any(
            k in low
            for k in (
                "звук",
                "гучн",
                "громк",
                "тихіш",
                "голосніш",
                "громче",
                "тише",
                "мут",
                "замуть",
                "volume",
                "mute",
            )
        ):
            if any(k in low for k in ("без звук", "вимкн", "виключ", "прибер", "мут", "mute")):
                return VoiceAction(type="system_control", system_command="volume_mute")
            if any(k in low for k in ("увімкн", "включ", "верни", "поверн", "unmute")):
                return VoiceAction(type="system_control", system_command="volume_unmute")
            num = extract_number(low)
            if any(k in low for k in ("голосніш", "більш", "збільш", "підвищ", "додай", "плюс", "громче", "up")):
                return VoiceAction(type="system_control", system_command="volume_up", value=num)
            if any(k in low for k in ("тихіш", "менш", "зменш", "знизь", "притиш", "мінус", "тише", "down")):
                return VoiceAction(type="system_control", system_command="volume_down", value=num)
            if num is not None:
                return VoiceAction(type="system_control", system_command="volume_set", value=num)

        # 6. Brightness
        if any(k in low for k in ("яскрав", "яркост", "підсвіт", "темніш", "світліш", "brightness")):
            num = extract_number(low)
            if any(k in low for k in ("більш", "збільш", "світліш", "підвищ", "додай", "плюс", "up")):
                return VoiceAction(type="system_control", system_command="brightness_up", value=num)
            if any(k in low for k in ("менш", "зменш", "темніш", "знизь", "прикрут", "мінус", "down")):
                return VoiceAction(type="system_control", system_command="brightness_down", value=num)
            if num is not None:
                return VoiceAction(type="system_control", system_command="brightness_set", value=num)

        # 7. Close specific app
        is_close, close_target = _strip_leading_verbs(clause, _CLOSE_VERBS)
        if is_close:
            if not close_target or close_target.lower() in ("це", "програму", "вікно", "цю програму"):
                return VoiceAction(type="system_control", system_command="close_window")
            proc = _resolve_process_target(close_target, catalog_names)
            return VoiceAction(type="close_app", target=proc)

        # 8. Open URL explicitly
        url_match = re.search(r"(https?://\S+)", clause)
        if url_match:
            return VoiceAction(type="open_url", target=url_match.group(1))

        # 9. Open app / game / saved site
        is_open, open_target = _strip_leading_verbs(clause, _OPEN_VERBS)
        query = open_target if is_open else clause
        if not query:
            return None

        # Domain like "youtube.com" or "rozetka.com.ua"
        domain_match = re.fullmatch(r"[a-z0-9.-]+\.[a-z]{2,}", query.strip().lower())
        if domain_match:
            return VoiceAction(type="open_url", target=f"https://{query.strip().lower()}")

        matched = resolve_target_name(query, catalog_names, self.extra_aliases)
        if matched is not None:
            return VoiceAction(type="open_app", target=matched)

        return None
