# PC Deck Bot

A voice-controlled Windows laptop assistant and Stream Deck–style **Telegram Mini App** powered by Python. Open apps, launch websites, adjust volume/brightness, take screenshots, close tabs or processes, and organize your favorite shortcuts from your phone — by voice or tap.

---

## Features

- **Telegram Mini App ("PC Deck")**
  - Dark Stream Deck–inspired tile grid with **real app icons** extracted directly from Windows (`.exe`, UWP/Store apps, `.lnk`, Steam shortcuts).
  - Live green status dot on tiles for currently running applications.
  - Categories: **All**, **Games**, **Work**, **Social**, **Controls**, and **Favorites**.
  - **Star / Favorites mode**: tap the star button next to Launch, pick your favorite apps or system controls, and they appear in **Favorites**.
  - **Phone-style drag-and-drop reordering**: long-press any tile to drag and reorder items, including dragging to the top/bottom edge (or `▲`/`▼` buttons) to move tiles across pages.
  - **Inline top search bar** (landscape) and search row (portrait).
  - **Built-in microphone button** above the settings gear (tap once to record, tap again to send).
  - **Launch / Close mode** toggle and settings modal with live volume & brightness sliders.
  - Preferences (favorites & custom order) persist locally in `mini_app_prefs.json` so they survive tunnel URL changes.
- **Voice & Text Commands in Telegram**
  - Supports **Ukrainian & English** commands, aliases, numbers as words, and compound commands (e.g., *"open Firefox and set volume to 40"*).
  - Three selectable speech backends:
    - `local` *(default, free)* — Google Web Speech API + fast in-memory PyAV decoding + local NLU parser.
    - `whisper` *(offline)* — `faster-whisper` running locally on CPU/GPU.
    - `gemini` *(optional)* — Google Gemini API (`GEMINI_API_KEY`).
- **Windows System Controls**
  - Volume (`pycaw`), brightness (in-process COM WMI), media keys, close tab / close all tabs / new tab, minimize all (`Win+D`), close active window (`Alt+F4`), kill app by name (`psutil`), screenshot (`Pillow`), lock screen, sleep.
- **Automatic App Discovery**
  - Scans Windows Start Apps (`Get-StartApps`), Desktop shortcuts, `Program Files`, `%LOCALAPPDATA%\Programs`, `App Paths` registry, and `custom_commands.json`.
- **Automatic HTTPS Tunneling & Security**
  - Embedded local HTTP server (`127.0.0.1:8765`) exposed via **Cloudflare Quick Tunnel** (`cloudflared`) and automatically synced to Telegram's blue Menu Button (`Пульт`).
  - Every API request verifies Telegram's HMAC-SHA256 `initData` signature and your `ALLOWED_USER_IDS` whitelist.
- **Silent Windows Autostart**
  - Single clean `HKCU\SOFTWARE\Microsoft\Windows\CurrentVersion\Run\VoicePCBot` entry running `pythonw.exe` with no console window, plus a single-instance mutex and rotating `bot.log`.

---

## Requirements

- **Windows 10 / 11**
- **Python 3.12+** (make sure to check **`Add python.exe to PATH`** during installation)
- **A Telegram bot token** from [@BotFather](https://t.me/BotFather)
- **`cloudflared`** (installed automatically by `setup_new_pc.bat` via `winget`, or manually from [Cloudflare Downloads](https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/downloads/))

---

## Quick Start (Windows)

### 1. Create a Telegram Bot
1. Open [@BotFather](https://t.me/BotFather) in Telegram and send `/newbot`.
2. Choose a name and username.
3. Copy the **HTTP API token** (keep it private!).

### 2. Clone or Download This Repository
```powershell
git clone https://github.com/<your-username>/pc-deck-bot.git
cd pc-deck-bot
```
*(Or download the ZIP and extract it to a permanent folder such as `C:\Bots\pc-deck-bot`.)*

### 3. Run One-Click Setup
Double-click **`setup_new_pc.bat`** (or run it from PowerShell). It will:
1. Create a `.venv` virtual environment and install all dependencies from `requirements.txt`.
2. Copy `.env.example` to `.env` (if `.env` does not exist yet).
3. Install `cloudflared` via `winget` if it is missing.
4. Register silent Windows autostart (`HKCU\Run\VoicePCBot`) via `setup_autostart.ps1`.

> If you prefer manual setup:
> ```powershell
> python -m venv .venv
> .\.venv\Scripts\python.exe -m pip install -r requirements.txt
> copy .env.example .env
> winget install --id Cloudflare.cloudflared -e
> ```

### 4. Configure `.env`
Open `.env` in any text editor and set your bot token:
```env
TELEGRAM_BOT_TOKEN=123456789:your_real_token_here
ALLOWED_USER_IDS=
VOICE_BACKEND=local
MINI_APP_PORT=8765
WEB_APP_URL=
```

### 5. Find Your Telegram User ID & Lock Down Access
1. Run **`run_bot.bat`** to start the bot in the background.
2. Open your bot in Telegram and send **`/myid`**.
3. Copy the numeric ID it replies with and paste it into `.env`:
   ```env
   ALLOWED_USER_IDS=your_numeric_id
   ```
4. Run **`run_bot.bat`** again (it automatically stops the previous process and starts the updated one).

> **Security note:** Never commit `.env`, `bot.log`, or `mini_app_prefs.json` to GitHub. They are already listed in `.gitignore`.

### 6. Open the Mini App ("PC Deck")
- Wait ~15–40 seconds after starting the bot for `cloudflared` to establish an HTTPS tunnel and propagate DNS.
- Reopen your chat with the bot — the blue **Menu Button** next to the message box will open **PC Deck**.
- Send **`/start`** anytime to see quick inline buttons and usage tips.

---

## Port Forwarding / HTTPS Tunneling

Telegram Mini Apps require a public **HTTPS** URL. You have two options:

1. **Automatic Cloudflare Quick Tunnel (default, zero setup)**
   - Leave `WEB_APP_URL=` empty in `.env`.
   - The bot automatically runs `cloudflared tunnel --url http://127.0.0.1:8765 --protocol http2 --retries 1000`, waits until the generated `*.trycloudflare.com` URL is publicly reachable, and updates your Telegram Menu Button.
   - A background watchdog restarts the tunnel if your connection drops.
   - Note: each restart generates a new random `*.trycloudflare.com` hostname.

2. **Permanent HTTPS URL (optional)**
   - Set up a Cloudflare Named Tunnel, Tailscale Funnel, or reverse proxy pointing to `http://127.0.0.1:8765`.
   - Put your fixed URL in `.env`:
     ```env
     WEB_APP_URL=https://pcdeck.yourdomain.com
     ```
   - With a fixed URL, Telegram remembers microphone permissions across restarts and never needs to wait for new tunnel DNS propagation.

---

## Autostart & Maintenance Scripts

| File | Purpose |
|------|---------|
| `setup_new_pc.bat` | Full first-time setup (`.venv`, dependencies, `.env`, `cloudflared`, autostart) |
| `setup_autostart.bat` / `setup_autostart.ps1` | Registers (or updates) silent autostart in `HKCU\Run\VoicePCBot` and enables it in `StartupApproved` |
| `run_bot.bat` | Stops any running instance and starts the bot silently in the background (`pythonw.exe`) |
| `stop_bot.bat` | Stops the bot and its `cloudflared` tunnel process |

If you ever move the project folder to another path, simply run **`setup_autostart.bat`** again so the registry entry points to the new location.

---

## Custom Apps, URLs & Voice Aliases

Edit **`custom_commands.json`** to add custom programs, websites, or spoken nicknames:
```json
{
  "apps": {
    "Calculator": "calc.exe"
  },
  "urls": {
    "YouTube Music": "https://music.youtube.com"
  },
  "aliases": {
    "music": "YouTube Music"
  }
}
```
After editing, tap **Settings (`⚙`) → Refresh List** in PC Deck or send `/refresh` to the bot.

---

## Running Tests

```powershell
.\.venv\Scripts\python.exe -m pytest -v
```

---

## Troubleshooting

- **Menu Button ("Пульт") doesn't appear right away:** After startup, the bot clears any stale URL and waits until the new Cloudflare quick tunnel is publicly reachable (typically 15–45 seconds, occasionally longer if DNS is slow). Exit and re-enter the chat to refresh the button. Check `bot.log` for details.
- **Screenshots or hotkeys fail:** Make sure the bot runs in your normal Windows user session (via `run_bot.bat` or autostart), not inside a restricted sandbox/service.
- **Telegram Android asks for microphone permission again:** Telegram's Android WebView re-prompts on new `getUserMedia` requests. PC Deck reuses the microphone stream for the entire open session so it only asks once per session (and releases the mic when you close/minimize the Mini App). Using a fixed `WEB_APP_URL` also prevents domain changes between restarts.
- **Check logs:** Open `bot.log` in the project folder. *(Do not share `bot.log` publicly — `httpx` logs may include your Telegram bot API URL!)*

---

## License

MIT License — see [LICENSE](LICENSE).
