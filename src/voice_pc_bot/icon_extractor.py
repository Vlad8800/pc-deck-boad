from __future__ import annotations

import ctypes
import io
import logging
import os
import re
import urllib.request
from ctypes import POINTER, Structure, byref, c_int, c_void_p, wintypes
from functools import lru_cache
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse

import comtypes
from comtypes import COMMETHOD, GUID, HRESULT, IUnknown
from PIL import Image

logger = logging.getLogger(__name__)

ICONS_DIR = Path(__file__).resolve().parent / "icons"

SHGFI_ICON = 0x000000100
SHGFI_LARGEICON = 0x000000000
DIB_RGB_COLORS = 0
BI_RGB = 0
ICON_SIZE = 128


class _SIZE(Structure):
    _fields_ = [("cx", wintypes.LONG), ("cy", wintypes.LONG)]


class _IShellItemImageFactory(IUnknown):
    _iid_ = GUID("{BCC18B79-BA16-442F-80C4-8A59C30C463B}")
    _methods_ = [
        COMMETHOD(
            [],
            HRESULT,
            "GetImage",
            (["in"], _SIZE, "size"),
            (["in"], c_int, "flags"),
            (["out"], POINTER(wintypes.HBITMAP), "phbm"),
        ),
    ]


class _SHFILEINFOW(Structure):
    _fields_ = [
        ("hIcon", wintypes.HICON),
        ("iIcon", ctypes.c_int),
        ("dwAttributes", wintypes.DWORD),
        ("szDisplayName", wintypes.WCHAR * 260),
        ("szTypeName", wintypes.WCHAR * 80),
    ]


class _ICONINFO(Structure):
    _fields_ = [
        ("fIcon", wintypes.BOOL),
        ("xHotspot", wintypes.DWORD),
        ("yHotspot", wintypes.DWORD),
        ("hbmMask", wintypes.HBITMAP),
        ("hbmColor", wintypes.HBITMAP),
    ]


class _BITMAP(Structure):
    _fields_ = [
        ("bmType", wintypes.LONG),
        ("bmWidth", wintypes.LONG),
        ("bmHeight", wintypes.LONG),
        ("bmWidthBytes", wintypes.LONG),
        ("bmPlanes", wintypes.WORD),
        ("bmBitsPixel", wintypes.WORD),
        ("bmBits", ctypes.c_void_p),
    ]


class _BITMAPINFOHEADER(Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


def icon_slug(name: str) -> str:
    """Return a filesystem-safe deterministic filename stem for an app name."""
    cleaned = re.sub(r"[^a-zа-яіїєґ0-9]+", "_", name.strip().lower()).strip("_")
    return cleaned or "app"


def cached_icon_path(name: str) -> Path:
    return ICONS_DIR / f"{icon_slug(name)}.png"


def _configure_gdi_signatures() -> tuple[object, object, object]:
    shell32 = ctypes.windll.shell32
    user32 = ctypes.windll.user32
    gdi32 = ctypes.windll.gdi32
    gdi32.GetObjectW.argtypes = [wintypes.HGDIOBJ, ctypes.c_int, c_void_p]
    gdi32.GetObjectW.restype = ctypes.c_int
    gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    gdi32.DeleteObject.restype = wintypes.BOOL
    gdi32.GetDIBits.argtypes = [
        wintypes.HDC,
        wintypes.HBITMAP,
        wintypes.UINT,
        wintypes.UINT,
        c_void_p,
        c_void_p,
        wintypes.UINT,
    ]
    gdi32.GetDIBits.restype = ctypes.c_int
    user32.GetDC.argtypes = [wintypes.HWND]
    user32.GetDC.restype = wintypes.HDC
    user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    user32.ReleaseDC.restype = ctypes.c_int
    user32.GetIconInfo.argtypes = [wintypes.HICON, POINTER(_ICONINFO)]
    user32.GetIconInfo.restype = wintypes.BOOL
    user32.DestroyIcon.argtypes = [wintypes.HICON]
    user32.DestroyIcon.restype = wintypes.BOOL
    return shell32, user32, gdi32


def _hbitmap_to_png(hbmp: int, force_height: Optional[int] = None) -> Optional[bytes]:
    _, user32, gdi32 = _configure_gdi_signatures()

    bmp = _BITMAP()
    if not gdi32.GetObjectW(hbmp, ctypes.sizeof(bmp), byref(bmp)):
        return None
    width = bmp.bmWidth
    height = force_height if force_height else abs(bmp.bmHeight)
    if width <= 0 or height <= 0:
        return None

    bmi = _BITMAPINFOHEADER()
    bmi.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
    bmi.biWidth = width
    bmi.biHeight = -height  # top-down DIB
    bmi.biPlanes = 1
    bmi.biBitCount = 32
    bmi.biCompression = BI_RGB

    buf = ctypes.create_string_buffer(width * height * 4)
    hdc = user32.GetDC(0)
    try:
        lines = gdi32.GetDIBits(hdc, hbmp, 0, height, buf, byref(bmi), DIB_RGB_COLORS)
    finally:
        user32.ReleaseDC(0, hdc)
    if not lines:
        return None

    raw = bytearray(buf.raw)
    # Check if alpha channel is completely zero (legacy opaque icons)
    has_alpha = any(raw[i] != 0 for i in range(3, len(raw), 4))
    if not has_alpha:
        for i in range(3, len(raw), 4):
            raw[i] = 255

    img = Image.frombuffer("RGBA", (width, height), bytes(raw), "raw", "BGRA", 0, 1)
    bbox = img.getbbox()
    if bbox is None:
        return None
    # Trim excess transparent margin while preserving aspect ratio inside square ICON_SIZE
    if img.width > ICON_SIZE or img.height > ICON_SIZE:
        img = img.resize((ICON_SIZE, ICON_SIZE), Image.Resampling.LANCZOS)

    out = io.BytesIO()
    img.save(out, format="PNG")
    return out.getvalue()


def _extract_via_shell_item(parsing_name: str, size: int = ICON_SIZE) -> Optional[bytes]:
    """Extract a crisp PNG icon from any Windows shell parsing name (.exe, .lnk, shell:AppsFolder\\...)."""
    if os.name != "nt":
        return None
    shell32, _, gdi32 = _configure_gdi_signatures()
    shell32.SHCreateItemFromParsingName.argtypes = [
        wintypes.LPCWSTR,
        c_void_p,
        POINTER(GUID),
        POINTER(POINTER(_IShellItemImageFactory)),
    ]
    shell32.SHCreateItemFromParsingName.restype = HRESULT

    comtypes.CoInitialize()
    try:
        factory = POINTER(_IShellItemImageFactory)()
        hr = shell32.SHCreateItemFromParsingName(
            parsing_name,
            None,
            byref(_IShellItemImageFactory._iid_),
            byref(factory),
        )
        if hr != 0 or not factory:
            return None
        # flags=0x04 (SIIGBF_ICONONLY) avoids blank rectangular thumbnail frames on desktop apps
        for flags in (0x04, 0x00):
            try:
                hbmp = factory.GetImage(_SIZE(size, size), flags)
                if hbmp:
                    try:
                        png = _hbitmap_to_png(hbmp)
                        if png:
                            return png
                    finally:
                        gdi32.DeleteObject(hbmp)
            except Exception:
                continue
        return None
    except Exception:
        return None
    finally:
        comtypes.CoUninitialize()


@lru_cache(maxsize=256)
def extract_icon_png(target_path: str) -> Optional[bytes]:
    """Extract a high-resolution RGBA PNG icon from a Windows .exe, .lnk, .ico, or shell:AppsFolder path."""
    if os.name != "nt":
        return None
    cleaned = target_path.strip().strip('"')
    if not cleaned:
        return None
    if not cleaned.lower().startswith("shell:") and (
        "://" in cleaned or not Path(cleaned).exists()
    ):
        return None

    png = _extract_via_shell_item(cleaned, ICON_SIZE)
    if png:
        return png

    if cleaned.lower().startswith("shell:") or not Path(cleaned).exists():
        return None

    shell32, user32, gdi32 = _configure_gdi_signatures()

    shfi = _SHFILEINFOW()
    res = shell32.SHGetFileInfoW(
        cleaned,
        0,
        byref(shfi),
        ctypes.sizeof(shfi),
        SHGFI_ICON | SHGFI_LARGEICON,
    )
    if not res or not shfi.hIcon:
        return None

    hicon = shfi.hIcon
    info = _ICONINFO()
    try:
        if not user32.GetIconInfo(hicon, byref(info)):
            return None
        hbmp = info.hbmColor or info.hbmMask
        if not hbmp:
            return None
        bmp = _BITMAP()
        if not gdi32.GetObjectW(hbmp, ctypes.sizeof(bmp), byref(bmp)):
            return None
        height = bmp.bmHeight if info.hbmColor else bmp.bmHeight // 2
        return _hbitmap_to_png(hbmp, force_height=height)
    except Exception:
        return None
    finally:
        if info.hbmColor:
            gdi32.DeleteObject(info.hbmColor)
        if info.hbmMask:
            gdi32.DeleteObject(info.hbmMask)
        user32.DestroyIcon(hicon)


def _find_steam_game_icon(app_id: str) -> Optional[bytes]:
    """Try finding the real icon for a Steam game from Start Menu .url, local cache, or Steam CDN."""
    # 1. Start Menu .url shortcuts often specify IconFile=...\steam\games\*.ico
    for env_var in ("APPDATA", "ProgramData"):
        base = os.getenv(env_var)
        if not base:
            continue
        menu = Path(base) / "Microsoft" / "Windows" / "Start Menu" / "Programs"
        if not menu.is_dir():
            continue
        for url_file in menu.rglob("*.url"):
            try:
                content = url_file.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            if f"steam://rungameid/{app_id}" in content.lower():
                m = re.search(r"(?im)^IconFile=(.+)$", content)
                if m:
                    icon_file = m.group(1).strip()
                    if Path(icon_file).exists():
                        try:
                            with Image.open(icon_file) as img:
                                img = img.convert("RGBA").resize((ICON_SIZE, ICON_SIZE), Image.Resampling.LANCZOS)
                                buf = io.BytesIO()
                                img.save(buf, format="PNG")
                                return buf.getvalue()
                        except Exception:
                            png = extract_icon_png(icon_file)
                            if png:
                                return png

    # 2. Local Steam librarycache artwork
    steam_dirs = [
        Path(r"C:\Program Files (x86)\Steam\appcache\librarycache") / app_id,
        Path(r"C:\Program Files\Steam\appcache\librarycache") / app_id,
    ]
    for cache_dir in steam_dirs:
        if not cache_dir.is_dir():
            continue
        for candidate in sorted(cache_dir.rglob("*.jpg")) + sorted(cache_dir.rglob("*.png")):
            low = candidate.name.lower()
            if "hero" in low or "blur" in low:
                continue
            try:
                with Image.open(candidate) as img:
                    img = img.convert("RGBA")
                    # Crop to centered square for clean deck tiles
                    side = min(img.width, img.height)
                    left = (img.width - side) // 2
                    top = (img.height - side) // 2
                    img = img.crop((left, top, left + side, top + side)).resize(
                        (ICON_SIZE, ICON_SIZE), Image.Resampling.LANCZOS
                    )
                    buf = io.BytesIO()
                    img.save(buf, format="PNG")
                    return buf.getvalue()
            except Exception:
                continue

    # 3. Steam CDN fallback (icon/header)
    for cdn_url in (
        f"https://cdn.cloudflare.steamstatic.com/steam/apps/{app_id}/capsule_231x87.jpg",
        f"https://cdn.cloudflare.steamstatic.com/steam/apps/{app_id}/header.jpg",
    ):
        try:
            req = urllib.request.Request(cdn_url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=8) as resp:
                raw = resp.read()
            with Image.open(io.BytesIO(raw)) as img:
                img = img.convert("RGBA")
                side = min(img.width, img.height)
                left = (img.width - side) // 2
                top = (img.height - side) // 2
                img = img.crop((left, top, left + side, top + side)).resize(
                    (ICON_SIZE, ICON_SIZE), Image.Resampling.LANCZOS
                )
                buf = io.BytesIO()
                img.save(buf, format="PNG")
                return buf.getvalue()
        except Exception:
            continue
    return None


def _download_favicon_png(url: str) -> Optional[bytes]:
    """Download a crisp 128x128 PNG favicon for a web shortcut."""
    host = urlparse(url).hostname
    if not host:
        return None
    favicon_url = f"https://www.google.com/s2/favicons?domain={host}&sz=128"
    try:
        req = urllib.request.Request(favicon_url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=8) as resp:
            raw = resp.read()
        with Image.open(io.BytesIO(raw)) as img:
            img = img.convert("RGBA")
            if img.width < ICON_SIZE or img.height < ICON_SIZE:
                img = img.resize((ICON_SIZE, ICON_SIZE), Image.Resampling.LANCZOS)
            buf = io.BytesIO()
            img.save(buf, format="PNG")
            return buf.getvalue()
    except Exception:
        return None


def fetch_and_cache_icon(
    name: str,
    launch_type: str,
    target: str,
    kind: str = "app",
    force: bool = False,
) -> Optional[bytes]:
    """Return a real PNG icon for any app/game/website, caching it in `icons/`."""
    out_path = cached_icon_path(name)
    if not force and out_path.exists():
        try:
            data = out_path.read_bytes()
            if data[:4] == b"\x89PNG":
                return data
        except OSError:
            pass

    png: Optional[bytes] = None
    low_target = target.strip().lower()

    if kind == "url" or low_target.startswith(("http://", "https://")):
        png = _download_favicon_png(target)
    elif low_target.startswith("steam://rungameid/"):
        app_id = target.rstrip("/").split("/")[-1]
        png = _find_steam_game_icon(app_id)
    elif low_target.startswith("ms-settings:"):
        png = extract_icon_png(
            r"shell:AppsFolder\windows.immersivecontrolpanel_cw5n1h2txyewy!microsoft.windows.immersivecontrolpanel"
        )
    elif launch_type == "apps_folder":
        png = extract_icon_png(f"shell:AppsFolder\\{target}")
    else:
        png = extract_icon_png(target)

    if png:
        try:
            ICONS_DIR.mkdir(parents=True, exist_ok=True)
            out_path.write_bytes(png)
        except OSError as exc:
            logger.debug("Could not cache icon %s: %s", out_path, exc)
    return png
