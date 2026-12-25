from __future__ import annotations

import base64
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from voice_pc_bot.app_discovery import AppCatalog, AppEntry  # noqa: E402
from voice_pc_bot.bot import execute_plan, is_user_authorized  # noqa: E402
from voice_pc_bot.gemini_parser import (  # noqa: E402
    GeminiCommandParser,
    VoiceAction,
    VoiceCommandPlan,
)


def test_is_user_authorized() -> None:
    ok_empty, msg_empty = is_user_authorized(12345, set())
    assert ok_empty is False
    assert "ALLOWED_USER_IDS=12345" in msg_empty

    ok_denied, _ = is_user_authorized(999, {12345})
    assert ok_denied is False

    ok_allowed, _ = is_user_authorized(12345, {12345})
    assert ok_allowed is True


def test_gemini_parser_calls_interactions_api(monkeypatch) -> None:
    captured_kwargs = {}

    class FakeInteractions:
        def create(self, **kwargs):
            captured_kwargs.update(kwargs)
            payload = {
                "transcript": "Відкрий Firefox і зроби гучність 40",
                "actions": [
                    {"type": "open_app", "target": "Firefox"},
                    {"type": "system_control", "system_command": "volume_set", "value": 40},
                ],
                "reply": "Запускаю Firefox та ставлю гучність на 40%.",
            }
            return SimpleNamespace(output_text=json.dumps(payload))

    class FakeClient:
        def __init__(self, api_key: str) -> None:
            self.api_key = api_key
            self.interactions = FakeInteractions()

    monkeypatch.setattr("voice_pc_bot.gemini_parser.genai.Client", FakeClient)

    parser = GeminiCommandParser(api_key="test-key", model="gemini-4-hydrogen")
    raw_audio = b"OggS-fake-audio"
    plan = parser.parse_voice(raw_audio, "audio/ogg", "Firefox, Discord")

    assert captured_kwargs["model"] == "gemini-4-hydrogen"
    assert captured_kwargs["store"] is False
    assert captured_kwargs["response_format"]["mime_type"] == "application/json"
    audio_block = captured_kwargs["input"][1]
    assert audio_block["type"] == "audio"
    assert audio_block["mime_type"] == "audio/ogg"
    assert base64.b64decode(audio_block["data"]) == raw_audio

    assert plan.transcript == "Відкрий Firefox і зроби гучність 40"
    assert len(plan.actions) == 2
    assert plan.actions[0].type == "open_app"
    assert plan.actions[1].system_command == "volume_set"
    assert plan.actions[1].value == 40


@pytest.mark.asyncio
async def test_execute_plan_runs_actions_and_screenshot(monkeypatch) -> None:
    catalog = AppCatalog()
    catalog.entries = [AppEntry("Firefox", "apps_folder", "Mozilla.Firefox", "start_apps")]

    monkeypatch.setattr(catalog, "launch", lambda q: (True, f"Запущено: {q}"))
    monkeypatch.setattr("voice_pc_bot.bot.take_screenshot", lambda: b"PNGDATA")

    plan = VoiceCommandPlan(
        transcript="Відкрий Firefox і зроби скріншот",
        actions=[
            VoiceAction(type="open_app", target="Firefox"),
            VoiceAction(type="screenshot"),
        ],
        reply="Виконую.",
    )

    lines, shots = await execute_plan(plan, catalog)
    assert lines == ["✅ Запущено: Firefox", "📸 Зроблено скріншот екрана."]
    assert shots == [b"PNGDATA"]
