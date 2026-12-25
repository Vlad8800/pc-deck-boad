from __future__ import annotations

import hashlib
import hmac
import json
import sys
import urllib.request
from pathlib import Path
from urllib.parse import urlencode

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from voice_pc_bot.app_discovery import AppCatalog, AppEntry  # noqa: E402
from voice_pc_bot.icon_extractor import extract_icon_png  # noqa: E402
from voice_pc_bot.mini_app import (  # noqa: E402
    CloudflareTunnelManager,
    MiniAppServer,
    categorize_app,
    execute_mini_app_voice,
    load_mini_app_prefs,
    verify_telegram_init_data,
)
from voice_pc_bot.schemas import VoiceAction, VoiceCommandPlan  # noqa: E402


def _sign_init_data(user_id: int, bot_token: str, auth_date: int = 9999999999) -> str:
    payload = {
        "auth_date": str(auth_date),
        "query_id": "AAHdF6IQAAAAAN0XohDhrOrc",
        "user": json.dumps({"id": user_id, "first_name": "TestUser"}, separators=(",", ":")),
    }
    check_string = "\n".join(f"{k}={v}" for k, v in sorted(payload.items()))
    secret = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
    payload["hash"] = hmac.new(secret, check_string.encode("utf-8"), hashlib.sha256).hexdigest()
    return urlencode(payload)


def test_verify_telegram_init_data() -> None:
    token = "123456:ABCDEF"
    allowed = {123456789}
    valid = _sign_init_data(123456789, token)
    assert verify_telegram_init_data(valid, token, allowed) == 123456789

    # Wrong user
    other_user = _sign_init_data(999999, token)
    assert verify_telegram_init_data(other_user, token, allowed) is None

    # Tampered signature
    tampered = valid[:-4] + "0000"
    assert verify_telegram_init_data(tampered, token, allowed) is None

    # Expired auth_date
    expired = _sign_init_data(123456789, token, auth_date=1000)
    assert verify_telegram_init_data(expired, token, allowed, max_age_seconds=60) is None


def test_categorize_app() -> None:
    assert categorize_app(AppEntry("Supermarket Simulator", "path_or_uri", "steam://rungameid/2670630", "start_apps")) == "games"
    assert categorize_app(AppEntry("Visual Studio Code", "apps_folder", "Microsoft.VisualStudioCode", "start_apps")) == "work"
    assert categorize_app(AppEntry("Unigram", "apps_folder", "Unigram", "start_apps")) == "social"
    assert categorize_app(AppEntry("Калькулятор", "path_or_uri", "calc.exe", "custom")) == "system"


def test_mini_app_http_server_and_icon_extractor(monkeypatch, tmp_path: Path) -> None:
    import voice_pc_bot.icon_extractor as icon_mod

    monkeypatch.setattr(icon_mod, "ICONS_DIR", tmp_path)
    catalog = AppCatalog()
    catalog.entries = [
        AppEntry("Steam", "path_or_uri", r"C:\Windows\System32\notepad.exe", "start_apps"),
        AppEntry("Visual Studio Code", "apps_folder", "Microsoft.VisualStudioCode", "start_apps"),
    ]
    launched = []
    monkeypatch.setattr(catalog, "launch", lambda name: (launched.append(name) or True, f"Запущено: {name}"))

    token = "123456:ABCDEF"
    allowed = {42}
    server = MiniAppServer(catalog=catalog, bot_token=token, allowed_user_ids=allowed)
    port = server.start()
    try:
        # 1. HTML UI
        html_body = urllib.request.urlopen(f"http://127.0.0.1:{port}/").read().decode("utf-8")
        assert "PC Deck" in html_body
        assert "Ігри" in html_body

        # 2. Unauthorized /api/state -> 401
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/api/state")
            raise AssertionError("Expected 401")
        except urllib.error.HTTPError as exc:
            assert exc.code == 401

        # 3. Authorized /api/state -> 200
        init_data = _sign_init_data(42, token)
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/state",
            headers={"X-Telegram-Init-Data": init_data},
        )
        state = json.loads(urllib.request.urlopen(req).read().decode("utf-8"))
        assert state["ok"] is True
        assert [a["name"] for a in state["apps"]] == ["Visual Studio Code", "Steam"]

        # 4. Authorized POST /api/action -> launches app
        act_req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/action",
            data=json.dumps({"type": "open_app", "target": "Steam"}).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "X-Telegram-Init-Data": init_data,
            },
            method="POST",
        )
        act_resp = json.loads(urllib.request.urlopen(act_req).read().decode("utf-8"))
        assert act_resp["ok"] is True
        assert launched == ["Steam"]

        # 5. Real PNG icon served from /api/icon
        icon_resp = urllib.request.urlopen(f"http://127.0.0.1:{port}/api/icon?name=Steam")
        assert icon_resp.status == 200
        assert icon_resp.headers.get("Content-Type") == "image/png"
        assert icon_resp.read(4) == b"\x89PNG"
    finally:
        server.stop()

    # Check icon extraction on a standard Windows exe
    png = extract_icon_png(r"C:\Windows\System32\notepad.exe")
    assert png is not None and png[:4] == b"\x89PNG"

    # Tunnel URL parser must ignore api.trycloudflare.com and extract real tunnel URL
    assert CloudflareTunnelManager.extract_tunnel_url("POST https://api.trycloudflare.com") is None
    assert (
        CloudflareTunnelManager.extract_tunnel_url("INF | https://nice-blue-deck.trycloudflare.com |")
        == "https://nice-blue-deck.trycloudflare.com"
    )


def test_mini_app_voice_endpoint_and_ui(monkeypatch) -> None:
    catalog = AppCatalog()
    catalog.entries = [
        AppEntry("Steam", "apps_folder", "{7C5A}\\Steam\\Steam.exe", "start_apps"),
    ]
    launched = []
    monkeypatch.setattr(catalog, "launch", lambda name: (launched.append(name) or True, f"Запущено: {name}"))

    class FakeParser:
        def __init__(self, plan: VoiceCommandPlan) -> None:
            self.plan = plan
            self.last_mime: str = ""
            self.last_audio: bytes = b""

        def parse_voice(self, audio_bytes: bytes, mime_type: str, catalog_text: str) -> VoiceCommandPlan:
            self.last_audio = audio_bytes
            self.last_mime = mime_type
            return self.plan

        def parse_text(self, text: str, catalog_text: str) -> VoiceCommandPlan:
            return self.plan

    parser = FakeParser(
        VoiceCommandPlan(
            transcript="Steam",
            actions=[VoiceAction(type="open_app", target="Steam")],
            reply="Відкриваю Steam",
        )
    )
    token = "123456:ABCDEF"
    allowed = {42}
    server = MiniAppServer(catalog=catalog, bot_token=token, allowed_user_ids=allowed, parser=parser)
    port = server.start()
    try:
        # UI includes mic button right above gear and calls /api/voice
        html_body = urllib.request.urlopen(f"http://127.0.0.1:{port}/").read().decode("utf-8")
        assert 'id="micBtn"' in html_body
        assert 'id="gearBtn"' in html_body
        assert html_body.index('id="micBtn"') < html_body.index('id="gearBtn"')
        assert "/api/voice" in html_body
        assert "ensureMicStream" in html_body
        assert "pauseMicStream" in html_body

        # Unauthorized POST /api/voice -> 401
        unauth_req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/voice",
            data=b"fake-audio-bytes" * 30,
            headers={"Content-Type": "audio/webm"},
            method="POST",
        )
        try:
            urllib.request.urlopen(unauth_req)
            raise AssertionError("Expected 401")
        except urllib.error.HTTPError as exc:
            assert exc.code == 401

        # Authorized POST /api/voice -> parses voice and launches Steam
        init_data = _sign_init_data(42, token)
        audio_payload = b"fake-webm-audio" * 30
        voice_req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/voice",
            data=audio_payload,
            headers={
                "Content-Type": "audio/webm;codecs=opus",
                "X-Telegram-Init-Data": init_data,
            },
            method="POST",
        )
        voice_resp = json.loads(urllib.request.urlopen(voice_req).read().decode("utf-8"))
        assert voice_resp["ok"] is True
        assert voice_resp["transcript"] == "Steam"
        assert launched == ["Steam"]
        assert parser.last_mime == "audio/webm"
        assert parser.last_audio == audio_payload
    finally:
        server.stop()

    # Empty / unknown actions return ok=False
    empty_parser = FakeParser(VoiceCommandPlan(transcript="???", actions=[], reply="Не зрозумів"))
    ok_empty, body_empty = execute_mini_app_voice(b"abc", "audio/webm", catalog, empty_parser)
    assert ok_empty is False
    assert body_empty["ok"] is False
    assert body_empty["transcript"] == "???"
    assert "Не зрозумів" in body_empty["message"]

    # Screenshot action returns ok=False with Telegram chat hint
    shot_parser = FakeParser(
        VoiceCommandPlan(transcript="скріншот", actions=[VoiceAction(type="screenshot")], reply="")
    )
    ok_shot, body_shot = execute_mini_app_voice(b"abc", "audio/webm", catalog, shot_parser)
    assert ok_shot is False
    assert body_shot["ok"] is False
    assert "Telegram" in body_shot["message"]


def test_mini_app_favorites_and_prefs_persistence(tmp_path: Path) -> None:
    prefs_path = tmp_path / "mini_app_prefs.json"
    catalog = AppCatalog()
    catalog.entries = [
        AppEntry("Steam", "apps_folder", "{7C5A}\\Steam\\Steam.exe", "start_apps"),
        AppEntry("Firefox", "apps_folder", "Mozilla.Firefox", "start_apps"),
    ]
    token = "123456:ABCDEF"
    allowed = {42}
    init_data = _sign_init_data(42, token)

    server = MiniAppServer(
        catalog=catalog,
        bot_token=token,
        allowed_user_ids=allowed,
        prefs_path=prefs_path,
    )
    port = server.start()
    try:
        # UI includes Favorites tab, star toggle button, tile star badge, and /api/prefs
        html_body = urllib.request.urlopen(f"http://127.0.0.1:{port}/").read().decode("utf-8")
        assert 'data-cat="favorites"' in html_body
        assert 'id="favModeBtn"' in html_body
        assert 'id="topSearchInput"' in html_body
        assert 'id="edgePrev"' in html_body
        assert 'id="edgeNext"' in html_body
        assert "tile-star-badge" in html_body
        assert "/api/prefs" in html_body

        # Unauthorized POST /api/prefs -> 401
        unauth_req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/prefs",
            data=json.dumps({"favorites": ["Steam"]}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            urllib.request.urlopen(unauth_req)
            raise AssertionError("Expected 401")
        except urllib.error.HTTPError as exc:
            assert exc.code == 401

        # Save favorites & custom order (with duplicate to verify deduplication)
        save_req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/prefs",
            data=json.dumps(
                {
                    "favorites": ["Firefox", "Steam", "Firefox", "sys:volume_mute"],
                    "order": ["Steam", "Firefox", "sys:volume_mute"],
                }
            ).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "X-Telegram-Init-Data": init_data,
            },
            method="POST",
        )
        save_resp = json.loads(urllib.request.urlopen(save_req).read().decode("utf-8"))
        assert save_resp["ok"] is True
        assert save_resp["favorites"] == ["Firefox", "Steam", "sys:volume_mute"]
        assert save_resp["order"] == ["Steam", "Firefox", "sys:volume_mute"]

        # GET /api/state reflects saved prefs
        state_req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/state",
            headers={"X-Telegram-Init-Data": init_data},
        )
        state = json.loads(urllib.request.urlopen(state_req).read().decode("utf-8"))
        assert state["favorites"] == ["Firefox", "Steam", "sys:volume_mute"]
        assert state["order"] == ["Steam", "Firefox", "sys:volume_mute"]

        # Partial update (order only) preserves favorites
        partial_req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/prefs",
            data=json.dumps({"order": ["Firefox", "Steam"]}).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "X-Telegram-Init-Data": init_data,
            },
            method="POST",
        )
        partial_resp = json.loads(urllib.request.urlopen(partial_req).read().decode("utf-8"))
        assert partial_resp["favorites"] == ["Firefox", "Steam", "sys:volume_mute"]
        assert partial_resp["order"] == ["Firefox", "Steam"]
    finally:
        server.stop()

    # Reloaded from disk simulates bot restart
    reloaded = load_mini_app_prefs(prefs_path)
    assert reloaded["favorites"] == ["Firefox", "Steam", "sys:volume_mute"]
    assert reloaded["order"] == ["Firefox", "Steam"]
