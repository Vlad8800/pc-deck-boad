from __future__ import annotations

import difflib
import json
import logging
import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Optional

from .config import load_custom_commands

logger = logging.getLogger(__name__)

LaunchType = Literal["apps_folder", "path_or_uri"]

_SKIP_PREFIXES = (
    "uninstall ",
    "видалити ",
    "remove ",
    "report a problem",
    "install additional tools",
    "developer command prompt",
    "developer powershell",
    "x64 native tools",
    "x86 native tools",
    "x64_x86 cross tools",
    "x86_x64 cross tools",
    "odbc data sources",
    "hyper-v",
    "новости в последней",
    "руководство по ",
    "справка ",
    "служба windows для ",
    "відомості про систему",
    "діагностика пам",
    "оптимізувати диски",
)
_SKIP_SUFFIXES = (
    " documentation",
    " release notes",
    " faqs",
    " website",
    " help",
    " command prompt",
    " installer",
    " support center",
    " updater",
)
_SKIP_TARGET_EXTS = (".msc", ".txt", ".chm", ".hlp")
_SKIP_TARGET_TOKENS = (
    "configsecuritypolicy.exe",
    "mssense.exe",
    "getcurrentrollback.exe",
    "imagingdevices.exe",
    "wab.exe",
    "iscsicpl.exe",
    "msconfig.exe",
    "regedit.exe",
    "msinfo32.exe",
    "mdsched.exe",
    "dfrgui.exe",
    "cleanmgr.exe",
    "recoverydrive.exe",
    "charmap.exe",
    "voiceaccess.exe",
    "livecaptions.exe",
    "osk.exe",
    "magnify.exe",
    "narrator.exe",
    "gitforwindows.updater",
    "bootstrapper-v2.exe",
    "cloudflared.exe",
    "dotnet.exe",
    "minikube.exe",
    "kubectl-argo-rollouts.exe",
    "node.exe",
    "opencode-cli.exe",
    "clicktodoapp",
    "webexperiencehost",
    "rundialog",
    "windowsbackup",
    "administrativetools",
    "commandpalette",
)
_SKIP_EXACT_NAMES = {
    "component services",
    "debuggable package manager",
    "event viewer",
    "local security policy",
    "performance monitor",
    "print management",
    "resource monitor",
    "services",
    "system configuration",
    "task scheduler",
    "git cmd",
    "git gui",
    "git for windows",
    "git faqs (frequently asked questions)",
    "git",
    "microsoft vs code",
    "ai.opencode.desktop",
    "windows powershell (x86)",
    "windows powershell",
    "wsl settings",
    "devopstools",
    "kubectl-plugins",
    "dotnet",
    "cloudflared",
    "minikube",
    "node.js",
    "paradox launcher v2",
    "visual studio installer",
    "windows defender",
    "windows defender advanced threat protection",
    "windows defender firewall with advanced security",
    "windows mail",
    "windows photo viewer",
    "windowsinstallationassistant",
    "виконати",
    "керування комп’ютером",
    "керування комп'ютером",
    "основи",
    "очищення диска",
    "налаштування",
    "файловий провідник",
    "інструменти windows",
    "палітра команд",
    "дія клацанням",
    "таблиця символів",
    "диск відновлення",
    "динамічні субтитри",
    "голосовий доступ",
    "екранна клавіатура",
    "екранна лупа",
    "екранний диктор",
    "dts audio processing",
    "intel® rapid storage technology application",
    "центр керування графікою intel®",
    "realtek audio console",
    "metaxrsimulator",
}


@dataclass(slots=True)
class AppEntry:
    name: str
    launch_type: LaunchType
    target: str
    source: str
    kind: Literal["app", "url"] = "app"


def _normalize(text: str) -> str:
    return re.sub(r"[^a-zа-яіїєґ0-9]+", "", text.lower())


def _should_skip_name(name: str) -> bool:
    lowered = name.strip().lower()
    if not lowered or lowered.startswith(".") or "prestage" in lowered:
        return True
    if lowered in _SKIP_EXACT_NAMES:
        return True
    if any(lowered.startswith(prefix) for prefix in _SKIP_PREFIXES):
        return True
    if any(lowered.endswith(suffix) for suffix in _SKIP_SUFFIXES):
        return True
    return False


def _should_skip_entry(name: str, target: str) -> bool:
    if _should_skip_name(name):
        return True
    t_low = target.strip().lower()
    if any(t_low.endswith(ext) for ext in _SKIP_TARGET_EXTS):
        return True
    if any(tok in t_low for tok in _SKIP_TARGET_TOKENS):
        return True
    return False


def parse_start_apps_json(raw_json: str) -> list[AppEntry]:
    """Parse JSON output of PowerShell `Get-StartApps` into AppEntry objects."""
    if not raw_json.strip():
        return []
    data = json.loads(raw_json)
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list):
        return []

    entries: list[AppEntry] = []
    seen: set[str] = set()
    for item in data:
        if not isinstance(item, dict):
            continue
        name = str(item.get("Name") or "").strip()
        app_id = str(item.get("AppID") or "").strip()
        if not name or not app_id or _should_skip_entry(name, app_id):
            continue

        norm = _normalize(name)
        if not norm or norm in seen:
            continue
        seen.add(norm)

        is_uri = "://" in app_id or app_id.startswith("ms-settings:")
        launch_type: LaunchType = "path_or_uri" if is_uri else "apps_folder"
        kind: Literal["app", "url"] = (
            "url" if app_id.startswith(("http://", "https://")) else "app"
        )
        entries.append(
            AppEntry(
                name=name,
                launch_type=launch_type,
                target=app_id,
                source="start_apps",
                kind=kind,
            )
        )
    return entries


def _scan_desktop_shortcuts() -> list[AppEntry]:
    """Scan user and public Desktop folders (top-level only) for .lnk and .url files."""
    candidates: list[Path] = []
    for env_var in ("USERPROFILE", "PUBLIC", "OneDrive", "OneDriveConsumer"):
        base = os.getenv(env_var)
        if base:
            candidates.append(Path(base) / "Desktop")

    entries: list[AppEntry] = []
    seen_paths: set[Path] = set()
    for folder in candidates:
        try:
            resolved = folder.resolve()
        except OSError:
            continue
        if resolved in seen_paths or not resolved.is_dir():
            continue
        seen_paths.add(resolved)

        try:
            for item in resolved.iterdir():
                if not item.is_file():
                    continue
                if item.suffix.lower() not in {".lnk", ".url"}:
                    continue
                name = item.stem.strip()
                if not name or _should_skip_name(name):
                    continue
                entries.append(
                    AppEntry(
                        name=name,
                        launch_type="path_or_uri",
                        target=str(item),
                        source="desktop",
                        kind="app",
                    )
                )
        except OSError as exc:
            logger.debug("Could not scan desktop folder %s: %s", resolved, exc)
    return entries


def _scan_start_apps() -> list[AppEntry]:
    """Query Windows Start Menu apps via PowerShell Get-StartApps."""
    ps_script = (
        "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
        "Get-StartApps | Select-Object Name, AppID | ConvertTo-Json -Compress"
    )
    try:
        result = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_script],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=15,
            check=False,
        )
        if result.returncode != 0:
            logger.warning("Get-StartApps exited with %s: %s", result.returncode, result.stderr)
            return []
        return parse_start_apps_json(result.stdout)
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError) as exc:
        logger.warning("Failed to run Get-StartApps: %s", exc)
        return []


def resolve_executable_target(target: str) -> Optional[str]:
    """Resolve an executable, shortcut, URI, or Windows App Paths entry to a launchable target."""
    cleaned = target.strip().strip('"')
    if not cleaned:
        return None
    if "://" in cleaned or cleaned.startswith("ms-settings:"):
        return cleaned
    if Path(cleaned).exists():
        return cleaned

    which_hit = shutil.which(cleaned)
    if which_hit:
        return which_hit

    if os.name == "nt":
        try:
            import winreg

            candidates = [cleaned]
            if not cleaned.lower().endswith(".exe"):
                candidates.append(f"{cleaned}.exe")
            for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
                for sub_name in candidates:
                    key_path = rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{sub_name}"
                    try:
                        with winreg.OpenKey(root, key_path) as key:
                            val, _ = winreg.QueryValueEx(key, "")
                            resolved = os.path.expandvars(str(val).strip().strip('"'))
                            if resolved and Path(resolved).exists():
                                return resolved
                    except OSError:
                        continue
        except OSError:
            pass
    return None


def _scan_program_files() -> list[AppEntry]:
    """Scan Program Files and AppData\\Local\\Programs folders for top-level app .exe files."""
    bases: list[Path] = []
    for env_var in ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432"):
        base = os.getenv(env_var)
        if base:
            bases.append(Path(base))
    local_app_data = os.getenv("LOCALAPPDATA")
    if local_app_data:
        bases.append(Path(local_app_data) / "Programs")
    for fallback in (r"C:\Program Files", r"C:\Program Files (x86)"):
        bases.append(Path(fallback))

    _SKIP_DIRS = {
        "windows", "win32", "syswow64", "common files", "common files (x86)",
        "internet explorer", "microsoft edge", "microsoft", "windows nt",
        "accessories", "system32", "driver store", "windowsapps", "common",
        "cloudflared", "devopstools", "dotnet", "kubectl-plugins", "hyper-v",
        "git", "gitportable", "microsoft vs code", "ai.opencode.desktop",
        "windows defender", "windows defender advanced threat protection",
        "windows mail", "windows photo viewer", "windowsinstallationassistant",
        "paradox interactive", "dockerdesktop",
    }
    _SKIP_EXE_TOKENS = ("uninstall", "unins000", "uninst", "setup")

    entries: list[AppEntry] = []
    seen_paths: set[Path] = set()

    for base in bases:
        try:
            resolved = base.resolve()
        except OSError:
            continue
        if resolved in seen_paths or not resolved.is_dir():
            continue
        seen_paths.add(resolved)

        try:
            for item in resolved.iterdir():
                if not item.is_dir():
                    continue
                if item.name.lower() in _SKIP_DIRS or item.name.startswith("."):
                    continue
                exe_files = sorted(item.glob("*.exe"))
                if not exe_files:
                    continue
                # Prefer an exe whose name matches the folder name.
                target_exe = None
                for exe in exe_files:
                    if exe.stem.lower() == item.name.lower():
                        target_exe = exe
                        break
                if target_exe is None:
                    reasonable = [
                        e
                        for e in exe_files
                        if not any(tok in e.stem.lower() for tok in _SKIP_EXE_TOKENS)
                    ]
                    if not reasonable:
                        continue  # Skip folders that only contain uninstall/setup exes
                    target_exe = reasonable[0]

                name = item.name.strip()
                if not name or _should_skip_entry(name, str(target_exe)):
                    continue

                entries.append(
                    AppEntry(
                        name=name,
                        launch_type="path_or_uri",
                        target=str(target_exe),
                        source="program_files",
                        kind="app",
                    )
                )
        except OSError as exc:
            logger.debug("Could not scan %s: %s", resolved, exc)

    return entries


def discover_windows_apps(custom_commands_path: Path | None = None) -> list[AppEntry]:
    """Discover installed Windows apps, desktop shortcuts, and custom commands."""
    by_norm: dict[str, AppEntry] = {}

    for entry in _scan_start_apps():
        by_norm.setdefault(_normalize(entry.name), entry)

    for entry in _scan_desktop_shortcuts():
        by_norm.setdefault(_normalize(entry.name), entry)

    for entry in _scan_program_files():
        by_norm.setdefault(_normalize(entry.name), entry)

    if custom_commands_path is not None:
        custom_apps, custom_urls = load_custom_commands(custom_commands_path)
        for name, target in custom_apps.items():
            norm = _normalize(name)
            resolved = resolve_executable_target(target)
            if resolved is None and norm in by_norm:
                # Keep working Start Menu / Program Files entry instead of an unresolvable bare name.
                continue
            by_norm[norm] = AppEntry(
                name=name,
                launch_type="path_or_uri",
                target=resolved or target,
                source="custom",
                kind="app",
            )
        for name, url in custom_urls.items():
            by_norm[_normalize(name)] = AppEntry(
                name=name,
                launch_type="path_or_uri",
                target=url,
                source="custom",
                kind="url",
            )

    return sorted(by_norm.values(), key=lambda e: e.name.lower())


class AppCatalog:
    """In-memory catalog of installed Windows applications and custom shortcuts."""

    def __init__(self, custom_commands_path: Path | None = None) -> None:
        self.custom_commands_path = custom_commands_path
        self.entries: list[AppEntry] = []

    def refresh(self) -> int:
        self.entries = discover_windows_apps(self.custom_commands_path)
        return len(self.entries)

    def ensure_loaded(self) -> None:
        if not self.entries:
            self.refresh()

    def find(self, query: str) -> AppEntry | None:
        self.ensure_loaded()
        cleaned = query.strip()
        if not cleaned:
            return None

        q_lower = cleaned.lower()
        q_norm = _normalize(cleaned)

        # 1. Exact case-insensitive match
        for entry in self.entries:
            if entry.name.lower() == q_lower:
                return entry

        # 2. Exact normalized match
        for entry in self.entries:
            if _normalize(entry.name) == q_norm:
                return entry

        # 3. Substring match (prefer shortest matching name)
        substring_matches = [
            entry
            for entry in self.entries
            if q_norm and (q_norm in _normalize(entry.name) or _normalize(entry.name) in q_norm)
        ]
        if substring_matches:
            return min(substring_matches, key=lambda e: len(e.name))

        # 4. Fuzzy match
        names_by_lower = {entry.name.lower(): entry for entry in self.entries}
        close = difflib.get_close_matches(q_lower, list(names_by_lower.keys()), n=1, cutoff=0.6)
        if close:
            return names_by_lower[close[0]]

        return None

    def launch(self, query: str) -> tuple[bool, str]:
        entry = self.find(query)
        if entry is None:
            return False, f"Програму «{query}» не знайдено серед встановлених."

        return self.launch_entry(entry)

    @staticmethod
    def launch_entry(entry: AppEntry) -> tuple[bool, str]:
        try:
            if entry.launch_type == "apps_folder":
                subprocess.Popen(
                    ["explorer.exe", f"shell:AppsFolder\\{entry.target}"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            else:
                target = resolve_executable_target(entry.target) or entry.target
                os.startfile(target)  # type: ignore[attr-defined]
            return True, f"Запущено: {entry.name}"
        except OSError as exc:
            logger.exception("Failed to launch %s (%s)", entry.name, entry.target)
            return False, f"Не вдалося запустити «{entry.name}»: {exc}"

    def prompt_catalog_text(self) -> str:
        """Build a concise catalog string for the LLM prompt."""
        self.ensure_loaded()
        apps = [e.name for e in self.entries if e.kind == "app"]
        urls = [f"{e.name} ({e.target})" for e in self.entries if e.kind == "url"]
        lines = ["Встановлені програми та ігри: " + ", ".join(apps)]
        if urls:
            lines.append("Збережені сайти/посилання: " + ", ".join(urls))
        return "\n".join(lines)
