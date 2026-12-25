from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from voice_pc_bot.app_discovery import (  # noqa: E402
    AppCatalog,
    AppEntry,
    discover_windows_apps,
    parse_start_apps_json,
)


def test_parse_start_apps_json_filters_and_classifies() -> None:
    raw = json.dumps(
        [
            {"Name": "Hearts of Iron IV", "AppID": "steam://rungameid/394360"},
            {"Name": "Notion", "AppID": "com.electron.notion"},
            {"Name": "Uninstall Node.js", "AppID": "{1234}"},
            {"Name": "Node.js documentation", "AppID": "https://nodejs.org/docs"},
        ]
    )
    entries = parse_start_apps_json(raw)
    names = [e.name for e in entries]
    assert names == ["Hearts of Iron IV", "Notion"]
    assert entries[0].launch_type == "path_or_uri"
    assert entries[1].launch_type == "apps_folder"


def test_catalog_find_matching_and_launch(monkeypatch, tmp_path: Path) -> None:
    custom = tmp_path / "custom.json"
    custom.write_text(
        json.dumps(
            {
                "apps": {"Калькулятор": "calc.exe"},
                "urls": {"YouTube": "https://www.youtube.com"},
            }
        ),
        encoding="utf-8",
    )

    monkeypatch.setattr(
        "voice_pc_bot.app_discovery._scan_start_apps",
        lambda: [
            AppEntry("OBS Studio", "apps_folder", "OBS.AppID", "start_apps"),
            AppEntry("Hearts of Iron IV", "path_or_uri", "steam://rungameid/394360", "start_apps"),
            AppEntry("Notion", "apps_folder", "com.electron.notion", "start_apps"),
        ],
    )
    monkeypatch.setattr("voice_pc_bot.app_discovery._scan_desktop_shortcuts", lambda: [])
    monkeypatch.setattr("voice_pc_bot.app_discovery._scan_program_files", lambda: [])

    catalog = AppCatalog(custom)
    count = catalog.refresh()
    assert count == 5

    assert catalog.find("hearts of iron") is not None
    assert catalog.find("hearts of iron").name == "Hearts of Iron IV"
    assert catalog.find("obs").name == "OBS Studio"
    assert catalog.find("Noton").name == "Notion"
    assert catalog.find("youtube").kind == "url"

    launched_popen = []
    launched_startfile = []

    monkeypatch.setattr(
        "voice_pc_bot.app_discovery.subprocess.Popen",
        lambda args, **kw: launched_popen.append(args),
    )
    monkeypatch.setattr(
        "voice_pc_bot.app_discovery.os.startfile",
        lambda target: launched_startfile.append(target),
        raising=False,
    )

    ok1, _ = catalog.launch("OBS Studio")
    ok2, _ = catalog.launch("Hearts of Iron IV")
    ok3, _ = catalog.launch("NonExistentApp12345")

    assert ok1 is True
    assert launched_popen == [["explorer.exe", r"shell:AppsFolder\OBS.AppID"]]
    assert ok2 is True
    assert launched_startfile == ["steam://rungameid/394360"]
    assert ok3 is False


def test_discover_windows_apps_custom_overrides(monkeypatch, tmp_path: Path) -> None:
    real_exe = tmp_path / "Notion.exe"
    real_exe.write_text("stub", encoding="utf-8")
    custom = tmp_path / "custom.json"
    custom.write_text(
        json.dumps(
            {
                "apps": {
                    "Notion": str(real_exe),
                    "Steam": "missing_bare_steam.exe",
                }
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "voice_pc_bot.app_discovery._scan_start_apps",
        lambda: [
            AppEntry("Notion", "apps_folder", "com.electron.notion", "start_apps"),
            AppEntry("Steam", "apps_folder", "{7C5A}\\Steam\\Steam.exe", "start_apps"),
        ],
    )
    monkeypatch.setattr("voice_pc_bot.app_discovery._scan_desktop_shortcuts", lambda: [])
    monkeypatch.setattr("voice_pc_bot.app_discovery._scan_program_files", lambda: [])

    entries = {e.name: e for e in discover_windows_apps(custom)}
    assert len(entries) == 2
    assert entries["Notion"].target == str(real_exe)
    assert entries["Notion"].source == "custom"
    # Unresolvable bare .exe in custom_commands.json must NOT overwrite working StartApps entry
    assert entries["Steam"].launch_type == "apps_folder"
    assert entries["Steam"].source == "start_apps"
