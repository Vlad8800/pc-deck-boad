from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from voice_pc_bot.bot import create_parser  # noqa: E402
from voice_pc_bot.config import Settings  # noqa: E402
from voice_pc_bot.local_parser import (  # noqa: E402
    LocalCommandParser,
    extract_number,
    ogg_to_flac_bytes,
    ogg_to_wav_bytes,
    resolve_target_name,
    transliterate_cyrillic,
)

SAMPLE_CATALOG = (
    "Встановлені програми та ігри: Antigravity, ChatGPT, Claude, Discord, Firefox, "
    "Hearts of Iron IV, Microsoft Edge, Notion, OBS Studio, Obsidian, Steam, Telegram, "
    "Visual Studio, Калькулятор, Блокнот\n"
    "Збережені сайти/посилання: YouTube (https://www.youtube.com), Google (https://www.google.com)"
)


def test_extract_number_digits_and_ukrainian_words() -> None:
    assert extract_number("зроби гучність 40%") == 40
    assert extract_number("звук на тридцять п'ять") == 35
    assert extract_number("яскравість сорок") == 40
    assert extract_number("на половину") == 50
    assert extract_number("на максимум") == 100
    assert extract_number("без чисел") is None


def test_transliterate_and_resolve_aliases() -> None:
    assert "blender" in transliterate_cyrillic("блендер")
    assert resolve_target_name("хойку", ["Hearts of Iron IV", "Steam"]) == "Hearts of Iron IV"
    assert resolve_target_name("фаєрфокс", ["Firefox", "Microsoft Edge"]) == "Firefox"
    assert resolve_target_name("обсідіан", ["Obsidian", "Notion"]) == "Obsidian"
    assert resolve_target_name("ноушн", ["Obsidian", "Notion"]) == "Notion"


def test_local_parser_compound_voice_and_text_commands() -> None:
    parser = LocalCommandParser(
        transcribe_fn=lambda _b: "Відкрий хойку і зроби гучність сорок"
    )
    plan = parser.parse_voice(b"fake-ogg", "audio/ogg", SAMPLE_CATALOG)

    assert plan.transcript == "Відкрий хойку і зроби гучність сорок"
    assert len(plan.actions) == 2
    assert plan.actions[0].type == "open_app"
    assert plan.actions[0].target == "Hearts of Iron IV"
    assert plan.actions[1].type == "system_control"
    assert plan.actions[1].system_command == "volume_set"
    assert plan.actions[1].value == 40


def test_local_parser_laptop_controls_and_search() -> None:
    parser = LocalCommandParser()

    p1 = parser.parse_text("заблокуй ноутбук", SAMPLE_CATALOG)
    assert p1.actions[0].system_command == "lock_screen"

    p2 = parser.parse_text("закрий вкладку", SAMPLE_CATALOG)
    assert p2.actions[0].system_command == "close_tab"

    p2_all = parser.parse_text("закрий всі вкладки", SAMPLE_CATALOG)
    assert p2_all.actions[0].system_command == "close_all_tabs"

    p3 = parser.parse_text("закрий вікно", SAMPLE_CATALOG)
    assert p3.actions[0].system_command == "close_window"

    p4 = parser.parse_text("закрий діскорд", SAMPLE_CATALOG)
    assert p4.actions[0].type == "close_app"
    assert p4.actions[0].target == "discord"

    p5 = parser.parse_text("зменш яскравість", SAMPLE_CATALOG)
    assert p5.actions[0].system_command == "brightness_down"

    p6 = parser.parse_text("вимкни звук", SAMPLE_CATALOG)
    assert p6.actions[0].system_command == "volume_mute"

    p7 = parser.parse_text("зроби скріншот", SAMPLE_CATALOG)
    assert p7.actions[0].type == "screenshot"

    p8 = parser.parse_text("знайди на ютубі lo-fi музика", SAMPLE_CATALOG)
    assert p8.actions[0].type == "open_url"
    assert "youtube.com/results" in (p8.actions[0].target or "")


def test_ogg_to_wav_bytes_and_default_parser() -> None:
    import io

    import av
    import numpy as np

    ogg_buf = io.BytesIO()
    with av.open(ogg_buf, mode="w", format="ogg") as out_c:
        stream = out_c.add_stream("libopus", rate=48000)
        stream.layout = "mono"
        samples = (np.zeros(4800, dtype=np.int16)).reshape(1, -1)
        frame = av.AudioFrame.from_ndarray(samples, format="s16", layout="mono")
        frame.sample_rate = 48000
        for pkt in stream.encode(frame):
            out_c.mux(pkt)
        for pkt in stream.encode(None):
            out_c.mux(pkt)

    wav_bytes = ogg_to_wav_bytes(ogg_buf.getvalue())
    assert wav_bytes[:4] == b"RIFF"
    assert len(wav_bytes) > 44

    flac_bytes = ogg_to_flac_bytes(ogg_buf.getvalue())
    assert flac_bytes[:4] == b"fLaC"
    assert len(flac_bytes) > 32

    parser = create_parser(Settings(telegram_bot_token="t"))
    assert isinstance(parser, LocalCommandParser)
    assert parser.speech_backend == "google_speech"


def test_google_speech_retries_on_ssl_timeout(monkeypatch) -> None:
    import httpx
    from voice_pc_bot.local_parser import GoogleWebSpeechRecognizer

    calls = 0

    class FakeResponse:
        text = '{"result":[{"alternative":[{"transcript":"відкрий steam"}],"final":true}]}'

        def raise_for_status(self) -> None:
            pass

    class FakeClient:
        def post(self, *_args, **_kwargs):
            nonlocal calls
            calls += 1
            if calls == 1:
                raise httpx.ConnectTimeout("_ssl.c:994: The handshake operation timed out")
            return FakeResponse()

        def close(self) -> None:
            pass

    monkeypatch.setattr("voice_pc_bot.local_parser.ogg_to_flac_bytes", lambda _b: b"fLaC")
    monkeypatch.setattr("time.sleep", lambda _s: None)
    rec = GoogleWebSpeechRecognizer()
    monkeypatch.setattr(rec, "_get_client", lambda: FakeClient())
    assert rec.transcribe(b"fake") == "відкрий steam"
    assert calls == 2
