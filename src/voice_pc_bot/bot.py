from __future__ import annotations

import asyncio
import html
import io
import logging
import threading
from typing import Optional

from telegram import (
    Bot,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    MenuButtonDefault,
    MenuButtonWebApp,
    Update,
    WebAppInfo,
)
from telegram.constants import ParseMode
from telegram.ext import (
    Application,
    ApplicationBuilder,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from .app_discovery import AppCatalog, AppEntry
from .config import Settings, load_custom_aliases
from .gemini_parser import GeminiCommandParser
from .local_parser import LocalCommandParser
from .mini_app import CloudflareTunnelManager, MiniAppServer
from .schemas import CommandParser, VoiceAction, VoiceCommandPlan
from .system_controls import (
    close_app_by_name,
    execute_system_control,
    open_url,
    take_screenshot,
)

logger = logging.getLogger(__name__)


def is_user_authorized(user_id: Optional[int], allowed_ids: set[int]) -> tuple[bool, str]:
    """Check whether a Telegram user is authorized to control the laptop."""
    if user_id is None:
        return False, "⛔ Не вдалося визначити ваш Telegram ID."
    if not allowed_ids:
        return (
            False,
            "🔒 Бот ще не налаштований для безпеки.\n"
            f"Ваш Telegram ID: <code>{user_id}</code>\n"
            f"Додайте <code>ALLOWED_USER_IDS={user_id}</code> у файл <code>.env</code> і перезапустіть бота.",
        )
    if user_id not in allowed_ids:
        return False, "⛔ Доступ заборонено. Ваш Telegram ID відсутній у білому списку."
    return True, ""


def _quick_keyboard(web_app_url: str = "", catalog=None) -> InlineKeyboardMarkup:
    """Будівельник клавіатури-пульта: керування системою + ярлики програм.
    Работає без зовнішнього хостингу — лише через Telegram inline-кнопки."""
    rows = [
        # Ряд 1: Гучність
        [
            InlineKeyboardButton("🔉 Звук −", callback_data="sys:volume_down"),
            InlineKeyboardButton("🔊 Звук +", callback_data="sys:volume_up"),
            InlineKeyboardButton("🔇 Без звуку", callback_data="sys:volume_mute"),
        ],
        # Ряд 2: Яскравість
        [
            InlineKeyboardButton("🔅 Яскравість −", callback_data="sys:brightness_down"),
            InlineKeyboardButton("🔆 Яскравість +", callback_data="sys:brightness_up"),
        ],
        # Ряд 3: Система
        [
            InlineKeyboardButton("✖️ Закрити вкладку", callback_data="sys:close_tab"),
            InlineKeyboardButton("📸 Скріншот", callback_data="sys:screenshot"),
        ],
        # Ряд 4: Стільниця та блокування
        [
            InlineKeyboardButton("🖥 Робочий стіл", callback_data="sys:minimize_all"),
            InlineKeyboardButton("🔒 Заблокувати", callback_data="sys:lock_screen"),
        ],
    ]

    # Ряд 5: Web App (перехресне посилання через Cloudflare тунель) або список програм
    if web_app_url.startswith("https://"):
        rows.append([InlineKeyboardButton("🎛 PC Deck (Пульт)", web_app=WebAppInfo(url=web_app_url))])
    else:
        rows.append([InlineKeyboardButton("📱 Програми", callback_data="cmd:apps")])

    # Ряди 6+: ярлики топ-програм (якщо каталог завантажено)
    if catalog is not None:
        try:
            catalog.ensure_loaded()
            top_entries = catalog.entries[:9]
            if top_entries:
                app_buttons = []
                for entry in top_entries:
                    icon = _app_icon(entry.name, entry.kind)
                    safe_name = entry.name[:28]
                    callback_data = f"app:open:{safe_name}"
                    app_buttons.append(
                        InlineKeyboardButton(f"{icon} {entry.name}", callback_data=callback_data)
                    )
                # 3 кнопки в ряду
                for i in range(0, len(app_buttons), 3):
                    rows.append(app_buttons[i:i + 3])
        except Exception:
            pass

    return InlineKeyboardMarkup(rows)


def _app_icon(name: str, kind: str = "app") -> str:
    """Return an emoji icon for an app based on its name."""
    n = name.lower()
    if kind == "url":
        return "🌐"
    if any(k in n for k in (
        "steam", "epic", "origin", "uplay", "battle", "riot", "league", "valorant",
        "dota", "minecraft", "hearts", "cs2", "counter-strike", "supermarket",
        "unity", "fortnite", "roblox", "pubg", "hoi", "halls of iron",
    )):
        return "🎮"
    if any(k in n for k in (
        "code", "visual studio", "notion", "obsidian", "github", "git ",
        "slack", "discord", "telegram", "unigram", "claude", "firefox",
        "chrome", "edge", "browser", "word", "excel", "powerpoint", "outlook",
        "teams", "obs", "spotify", "zoom",
    )):
        return "💻"
    if any(k in n for k in (
        "калькулятор", "блокнот", "провідник", "диспетчер", "завдань",
        "командний", "cmd", "powershell", "термінал", "налаштування",
        "параметри", "taskmgr", "calc", "notepad", "explorer",
    )):
        return "🛠"
    return "📱"


def _group_for_app(name: str, kind: str) -> str:
    """Return the group name for an app."""
    n = name.lower()
    if kind == "url":
        return "🌐 Інтернет"
    if any(k in n for k in (
        "steam", "epic", "origin", "uplay", "battle", "riot", "league", "valorant",
        "dota", "minecraft", "hearts", "cs2", "counter-strike", "supermarket",
        "unity", "fortnite", "roblox", "pubg", "hoi", "halls of iron",
    )):
        return "🎮 Ігри"
    if any(k in n for k in (
        "код", "code", "visual studio", "notion", "obsidian", "github", "git ",
        "slack", "discord", "telegram", "unigram", "claude", "firefox",
        "chrome", "edge", "browser", "word", "excel", "powerpoint", "outlook",
        "teams", "obs", "spotify", "zoom",
    )):
        return "💻 Робота"
    if any(k in n for k in (
        "калькулятор", "блокнот", "провідник", "диспетчер", "завдань",
        "командний", "cmd", "powershell", "термінал", "налаштування",
        "параметри", "taskmgr", "calc", "notepad", "explorer",
    )):
        return "🛠 Система"
    return "📱 Інше"


def _build_apps_keyboard(catalog: AppCatalog) -> InlineKeyboardMarkup:
    """Build an inline keyboard with apps grouped by category."""
    catalog.ensure_loaded()
    if not catalog.entries:
        return InlineKeyboardMarkup(
            [[InlineKeyboardButton("Програм не знайдено", callback_data="noop")]]
        )

    groups: dict[str, list[tuple[AppEntry, str]]] = {
        "🎮 Ігри": [],
        "💻 Робота": [],
        "🛠 Система": [],
        "🌐 Інтернет": [],
        "📱 Інше": [],
    }

    for entry in catalog.entries:
        group = _group_for_app(entry.name, entry.kind)
        icon = _app_icon(entry.name, entry.kind)
        groups[group].append((entry, icon))

    keyboard: list[list[InlineKeyboardButton]] = []

    for group_name in ("🎮 Ігри", "💻 Робота", "🛠 Система", "🌐 Інтернет", "📱 Інше"):
        items = groups[group_name]
        if not items:
            continue
        # Group header as section title
        keyboard.append([InlineKeyboardButton(group_name, callback_data="noop")])
        # Grid: 2 apps per row (tile layout like Start Menu)
        for i in range(0, len(items[:10]), 2):
            row_items = items[i : i + 2]
            row_buttons: list[InlineKeyboardButton] = []
            for entry, icon in row_items:
                safe_name = entry.name[:35]
                callback_data = f"app:open:{safe_name}"
                row_buttons.append(
                    InlineKeyboardButton(f"{icon} {entry.name}", callback_data=callback_data)
                )
            keyboard.append(row_buttons)

    keyboard.append([InlineKeyboardButton("🔄 Оновити список", callback_data="sys:refresh_apps")])
    return InlineKeyboardMarkup(keyboard)


async def execute_plan(
    plan: VoiceCommandPlan,
    catalog: AppCatalog,
) -> tuple[list[str], list[bytes]]:
    """Execute parsed actions sequentially and collect status lines + screenshots."""
    results: list[str] = []
    screenshots: list[bytes] = []

    if not plan.actions:
        return [plan.reply or "Не вдалося визначити команду."], screenshots

    for action in plan.actions:
        line, shot = await _execute_single_action(action, catalog, plan.reply)
        if line:
            results.append(line)
        if shot is not None:
            screenshots.append(shot)

    return results, screenshots


async def _execute_single_action(
    action: VoiceAction,
    catalog: AppCatalog,
    fallback_reply: str,
) -> tuple[str, Optional[bytes]]:
    if action.type == "open_app":
        if not action.target:
            return "❌ Не вказано, яку програму відкрити.", None
        ok, msg = await asyncio.to_thread(catalog.launch, action.target)
        return f"{'✅' if ok else '❌'} {msg}", None

    if action.type == "close_app":
        if not action.target:
            return "❌ Не вказано, яку програму закрити.", None
        ok, msg = await asyncio.to_thread(close_app_by_name, action.target)
        return f"{'✅' if ok else '❌'} {msg}", None

    if action.type == "open_url":
        if not action.target:
            return "❌ Не вказано посилання.", None
        ok, msg = await asyncio.to_thread(open_url, action.target)
        return f"{'🌐' if ok else '❌'} {msg}", None

    if action.type == "system_control":
        if not action.system_command:
            return "❌ Не вказано системну команду.", None
        ok, msg = await asyncio.to_thread(
            execute_system_control, action.system_command, action.value
        )
        return f"{'⚙️' if ok else '❌'} {msg}", None

    if action.type == "screenshot":
        try:
            shot = await asyncio.to_thread(take_screenshot)
            return "📸 Зроблено скріншот екрана.", shot
        except Exception as exc:
            return f"❌ Не вдалося зробити скріншот: {exc}", None

    if action.type == "refresh_apps":
        count = await asyncio.to_thread(catalog.refresh)
        return f"🔄 Список програм оновлено: знайдено {count}.", None

    if action.type == "list_apps":
        return _format_apps_list(catalog), None

    return f"ℹ️ {fallback_reply or 'Команда не розпізнана.'}", None


def build_application(
    settings: Settings,
    catalog: AppCatalog,
    parser: CommandParser,
    web_app_url_holder: Optional[list[str]] = None,
    post_init_callback=None,
) -> Application:
    builder = (
        ApplicationBuilder()
        .token(settings.telegram_bot_token)
        .connect_timeout(15.0)
        .read_timeout(20.0)
        .write_timeout(20.0)
        .pool_timeout(10.0)
    )
    if post_init_callback is not None:
        builder = builder.post_init(post_init_callback)
    app = builder.build()
    url_holder = web_app_url_holder if web_app_url_holder is not None else [settings.web_app_url]

    async def _guard(update: Update) -> bool:
        message = update.effective_message
        user = update.effective_user
        uid = user.id if user else None
        ok, err_msg = is_user_authorized(uid, settings.allowed_user_ids)
        if not ok and message is not None:
            await message.reply_text(err_msg, parse_mode=ParseMode.HTML)
        return ok

    async def cmd_myid(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if update.effective_message is None:
            return
        uid = update.effective_user.id if update.effective_user else "невідомо"
        await update.effective_message.reply_text(
            f"Ваш Telegram User ID: <code>{uid}</code>",
            parse_mode=ParseMode.HTML,
        )

    async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await _guard(update) or update.effective_message is None:
            return
        await asyncio.to_thread(catalog.ensure_loaded)
        await update.effective_message.reply_text(
            "👋 <b>Голосовий пульт для ноутбука готовий!</b>\n\n"
            "Надішліть голосове повідомлення (або текст), наприклад:\n"
            "• <i>«Відкрий Firefox та YouTube»</i>\n"
            "• <i>«Запусти Hearts of Iron 4»</i>\n"
            "• <i>«Зроби гучність 35 відсотків»</i>\n"
            "• <i>«Зменш яскравість»</i>\n"
            "• <i>«Закрий вкладку»</i> або <i>«Закрий Discord»</i>\n"
            "• <i>«Згорни всі вікна»</i> / <i>«Заблокуй ноутбук»</i>\n"
            "• <i>«Зроби скріншот»</i>\n\n"
            "Команди: /apps — список програм, /refresh — оновити список, /myid — ваш ID.",
            parse_mode=ParseMode.HTML,
            reply_markup=_quick_keyboard(url_holder[0], catalog),
        )

    async def cmd_apps(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await _guard(update) or update.effective_message is None:
            return
        await asyncio.to_thread(catalog.ensure_loaded)
        keyboard = _build_apps_keyboard(catalog)
        await update.effective_message.reply_text(
            "📱 <b>Оберіть програму для відкриття:</b>",
            parse_mode=ParseMode.HTML,
            reply_markup=keyboard,
        )

    async def cmd_refresh(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await _guard(update) or update.effective_message is None:
            return
        count = await asyncio.to_thread(catalog.refresh)
        await update.effective_message.reply_text(
            f"🔄 Каталог оновлено: знайдено <b>{count}</b> програм і посилань.",
            parse_mode=ParseMode.HTML,
        )

    async def on_quick_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        query = update.callback_query
        if query is None:
            return
        uid = update.effective_user.id if update.effective_user else None
        ok, err_msg = is_user_authorized(uid, settings.allowed_user_ids)
        if not ok:
            await query.answer("Доступ заборонено", show_alert=True)
            if query.message is not None:
                await query.message.reply_text(err_msg, parse_mode=ParseMode.HTML)
            return

        raw = query.data or ""
        if raw.startswith("cmd:"):
            cmd = raw.removeprefix("cmd:")
            if cmd == "apps":
                await query.answer()
                if query.message is not None:
                    keyboard = _build_apps_keyboard(catalog)
                    await query.message.edit_text(
                        "📱 <b>Оберіть програму для відкриття:</b>",
                        parse_mode=ParseMode.HTML,
                        reply_markup=keyboard,
                    )
                return
        cmd = raw.removeprefix("sys:")
        if cmd == "screenshot":
            try:
                shot = await asyncio.to_thread(take_screenshot)
                await query.answer("Скріншот готовий")
                if query.message is not None:
                    await query.message.reply_photo(
                        photo=io.BytesIO(shot),
                        caption="📸 Поточний екран",
                    )
            except Exception as exc:
                await query.answer(f"Помилка: {exc}", show_alert=True)
            return

        if cmd == "refresh_apps":
            count = await asyncio.to_thread(catalog.refresh)
            await query.answer(f"🔄 Каталог оновлено: {count} програм")
            return

        success, msg = await asyncio.to_thread(execute_system_control, cmd, None)
        await query.answer(msg, show_alert=not success)

    async def on_open_app_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        query = update.callback_query
        if query is None:
            return
        uid = update.effective_user.id if update.effective_user else None
        ok, err_msg = is_user_authorized(uid, settings.allowed_user_ids)
        if not ok:
            await query.answer("Доступ заборонено", show_alert=True)
            if query.message is not None:
                await query.message.reply_text(err_msg, parse_mode=ParseMode.HTML)
            return

        app_name = (query.data or "").removeprefix("app:open:")
        if not app_name:
            await query.answer("Не вказано назву програми", show_alert=True)
            return

        ok, msg = await asyncio.to_thread(catalog.launch, app_name)
        await query.answer(("✅ " if ok else "❌ ") + msg, show_alert=not ok)

    async def on_voice_or_audio(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        message = update.effective_message
        if message is None or not await _guard(update):
            return

        media = message.voice or message.audio
        if media is None:
            return

        mime_type = getattr(media, "mime_type", None) or "audio/ogg"
        if mime_type == "audio/oga":
            mime_type = "audio/ogg"

        status_msg, tg_file = await asyncio.gather(
            message.reply_text("🎧 Слухаю та розпізнаю команду..."),
            context.bot.get_file(media.file_id),
        )

        try:
            buf = io.BytesIO()
            await tg_file.download_to_memory(buf)
            audio_bytes = buf.getvalue()

            await asyncio.to_thread(catalog.ensure_loaded)
            catalog_text = catalog.prompt_catalog_text()
            timeout_s = 120.0 if (
                isinstance(parser, LocalCommandParser) and parser.speech_backend == "whisper"
            ) else 35.0
            plan = await asyncio.wait_for(
                asyncio.to_thread(parser.parse_voice, audio_bytes, mime_type, catalog_text),
                timeout=timeout_s,
            )
            results, screenshots = await execute_plan(plan, catalog)

            response_text = (
                f"🎙 <b>Розпізнано:</b> {html.escape(plan.transcript)}\n\n"
                + "\n".join(results)
            )
            await status_msg.edit_text(response_text, parse_mode=ParseMode.HTML)

            for shot in screenshots:
                await message.reply_photo(
                    photo=io.BytesIO(shot),
                    caption="📸 Скріншот екрана",
                )
        except asyncio.TimeoutError:
            await status_msg.edit_text(
                "⏱ Перевищено час очікування розпізнавання голосу. Спробуйте ще раз або надішліть текстом."
            )
        except Exception as exc:
            logger.exception("Error processing voice message")
            await status_msg.edit_text(f"❌ Помилка обробки голосу: {html.escape(str(exc))}")

    async def on_text_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        message = update.effective_message
        if message is None or not await _guard(update):
            return

        text = (message.text or "").strip()
        if not text:
            return

        status_msg = await message.reply_text("🤔 Обробляю команду...")
        try:
            await asyncio.to_thread(catalog.ensure_loaded)
            catalog_text = catalog.prompt_catalog_text()
            plan = await asyncio.to_thread(parser.parse_text, text, catalog_text)
            results, screenshots = await execute_plan(plan, catalog)

            await status_msg.edit_text("\n".join(results), parse_mode=ParseMode.HTML)

            for shot in screenshots:
                await message.reply_photo(
                    photo=io.BytesIO(shot),
                    caption="📸 Скріншот екрана",
                )
        except Exception as exc:
            logger.exception("Error processing text command")
            await status_msg.edit_text(f"❌ Помилка обробки команди: {html.escape(str(exc))}")

    async def on_web_app_data(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        message = update.effective_message
        if message is None or not await _guard(update):
            return
        web_app_data = message.web_app_data
        if not web_app_data:
            return
        data = web_app_data.data
        if not data or not data.startswith("open_app:"):
            return

        app_name = data.removeprefix("open_app:")
        status_msg = await message.reply_text("🚀 Запускаю програму…")
        try:
            ok, msg = await asyncio.to_thread(catalog.launch, app_name)
            await status_msg.edit_text(f"{'✅' if ok else '❌'} {msg}", parse_mode=ParseMode.HTML)
        except Exception as exc:
            logger.exception("Error launching app from web app")
            await status_msg.edit_text(f"❌ Помилка запуску програми: {html.escape(str(exc))}")

    app.add_handler(CommandHandler("myid", cmd_myid))
    app.add_handler(CommandHandler(["start", "help"], cmd_start))
    app.add_handler(CommandHandler("apps", cmd_apps))
    app.add_handler(CommandHandler("refresh", cmd_refresh))
    app.add_handler(CallbackQueryHandler(on_quick_button, pattern=r"^(sys:|cmd:)"))
    app.add_handler(CallbackQueryHandler(on_open_app_button, pattern=r"^app:open:"))
    app.add_handler(MessageHandler(filters.VOICE | filters.AUDIO, on_voice_or_audio))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text_command))
    app.add_handler(MessageHandler(filters.StatusUpdate.WEB_APP_DATA, on_web_app_data))
    return app


def create_parser(settings: Settings) -> CommandParser:
    if settings.voice_backend == "gemini":
        if not settings.gemini_api_key:
            raise RuntimeError("Для VOICE_BACKEND=gemini потрібен GEMINI_API_KEY у файлі .env")
        logger.info("Using Gemini backend (%s)", settings.gemini_model)
        return GeminiCommandParser(api_key=settings.gemini_api_key, model=settings.gemini_model)

    aliases = load_custom_aliases(settings.custom_commands_path)
    if settings.voice_backend == "whisper":
        logger.info(
            "Using offline faster-whisper backend (%s, device=%s, compute_type=%s)",
            settings.whisper_model,
            settings.whisper_device,
            settings.whisper_compute_type,
        )
        return LocalCommandParser(
            speech_backend="whisper",
            whisper_model=settings.whisper_model,
            device=settings.whisper_device,
            compute_type=settings.whisper_compute_type,
            extra_aliases=aliases,
        )

    logger.info("Using free Google Web Speech + local command parser")
    return LocalCommandParser(
        speech_backend="google_speech",
        extra_aliases=aliases,
    )


async def _reset_menu_button(bot, allowed_user_ids: set[int]) -> None:
    """Remove any stale/expired Web App URL from the Telegram menu button."""
    default_btn = MenuButtonDefault()
    try:
        await bot.set_chat_menu_button(menu_button=default_btn)
        for uid in allowed_user_ids:
            try:
                await bot.set_chat_menu_button(chat_id=uid, menu_button=default_btn)
            except Exception:
                pass
        logger.info("Telegram Menu Button reset to default")
    except Exception:
        logger.exception("Failed to reset Telegram Menu Button")


async def _sync_menu_button(bot, url: str, allowed_user_ids: set[int]) -> None:
    if not url.startswith("https://"):
        return
    menu_btn = MenuButtonWebApp(text="Пульт", web_app=WebAppInfo(url=url))
    last_error = None
    max_attempts = 5
    for attempt in range(max_attempts):
        try:
            await bot.set_chat_menu_button(menu_button=menu_btn)
            for uid in allowed_user_ids:
                try:
                    await bot.set_chat_menu_button(chat_id=uid, menu_button=menu_btn)
                except Exception:
                    pass
            logger.info("Telegram Menu Button updated to %s", url)
            return
        except Exception as exc:
            last_error = exc
            logger.warning(
                "Menu Button attempt %d/%d failed for %s: %s",
                attempt + 1,
                max_attempts,
                url,
                exc,
            )
            if attempt < max_attempts - 1:
                await asyncio.sleep(2 * (attempt + 1))
    logger.error("Failed to set Telegram Menu Button after %d attempts: %s", max_attempts, last_error)


def run_bot(settings: Settings) -> None:
    if not settings.telegram_bot_token:
        raise RuntimeError("Не задано TELEGRAM_BOT_TOKEN у файлі .env")

    catalog = AppCatalog(settings.custom_commands_path)
    count = catalog.refresh()
    logger.info("Discovered %d apps and shortcuts", count)

    parser = create_parser(settings)
    if isinstance(parser, LocalCommandParser):
        # Warm up speech recognizer (HTTP keep-alive pool or Whisper model) in background
        threading.Thread(
            target=parser.warmup,
            name="speech-warmup",
            daemon=True,
        ).start()

    url_holder = [settings.web_app_url]
    mini_server = MiniAppServer(
        catalog=catalog,
        bot_token=settings.telegram_bot_token,
        allowed_user_ids=settings.allowed_user_ids,
        parser=parser,
        prefs_path=settings.custom_commands_path.parent / "mini_app_prefs.json",
        port=settings.mini_app_port,
    )
    local_port = mini_server.start()

    loop_holder: list[asyncio.AbstractEventLoop] = []
    app_holder: list[Application] = []

    def _on_tunnel_url(url: str) -> None:
        url_holder[0] = url
        if loop_holder and app_holder:
            asyncio.run_coroutine_threadsafe(
                _sync_menu_button(app_holder[0].bot, url, settings.allowed_user_ids),
                loop_holder[0],
            )

    def _on_tunnel_down() -> None:
        # The public URL is dead: fall back to inline buttons and clear the stale Menu Button
        url_holder[0] = ""
        if loop_holder and app_holder:
            asyncio.run_coroutine_threadsafe(
                _reset_menu_button(app_holder[0].bot, settings.allowed_user_ids),
                loop_holder[0],
            )

    tunnel = CloudflareTunnelManager(
        local_port=local_port,
        on_url=_on_tunnel_url,
        on_down=_on_tunnel_down,
    )

    async def _post_init(application: Application) -> None:
        loop_holder.append(asyncio.get_running_loop())
        app_holder.append(application)
        if url_holder[0].startswith("https://"):
            await _sync_menu_button(application.bot, url_holder[0], settings.allowed_user_ids)
        else:
            # Clear any stale/expired tunnel URL before waiting for a fresh one
            await _reset_menu_button(application.bot, settings.allowed_user_ids)
            if not settings.web_app_url:
                tunnel.start()

    app = build_application(
        settings,
        catalog,
        parser,
        web_app_url_holder=url_holder,
        post_init_callback=_post_init,
    )

    try:
        logger.info("Starting Telegram voice bot polling...")
        app.run_polling(
            allowed_updates=Update.ALL_TYPES,
            bootstrap_retries=-1,
            drop_pending_updates=True,
        )
    finally:
        tunnel.stop()
        mini_server.stop()
        # Do not leave Telegram pointing at a dead trycloudflare URL while the bot is off
        try:
            async def _final_menu_reset() -> None:
                from telegram.request import HTTPXRequest

                cleanup_bot = Bot(
                    token=settings.telegram_bot_token,
                    request=HTTPXRequest(connect_timeout=10.0, read_timeout=10.0),
                )
                try:
                    await _reset_menu_button(cleanup_bot, settings.allowed_user_ids)
                finally:
                    await cleanup_bot.close()

            asyncio.run(_final_menu_reset())
        except Exception:
            logger.exception("Failed to reset Menu Button on shutdown")
