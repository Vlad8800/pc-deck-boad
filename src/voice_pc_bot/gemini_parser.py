from __future__ import annotations

import base64

from google import genai

from .schemas import ActionType, SystemCommand, VoiceAction, VoiceCommandPlan

__all__ = [
    "ActionType",
    "GeminiCommandParser",
    "SystemCommand",
    "VoiceAction",
    "VoiceCommandPlan",
]

_SYSTEM_INSTRUCTION_TEMPLATE = """Ти — розумний голосовий асистент для керування Windows-ноутбуком через Telegram.
Твоє завдання — розпізнати голосове повідомлення (або текст) користувача і перетворити його на точний список дій у JSON.

Користувач може говорити українською, суржиком, російською або англійською, використовуючи розмовні скорочення, сленг або назви ігор/програм (наприклад: «хойка» = «Hearts of Iron IV», «діс» = «Discord», «тг / телега» = «Telegram», «вс код» = «Visual Studio Code», «обс» = «OBS Studio», «едж» = «Microsoft Edge», «ютуб» = https://www.youtube.com).

Доступний каталог на цьому ноутбуці:
{catalog}

Правила вибору дій:
1. open_app — запуск програми, гри або збереженого посилання. Вкажи в target ТОЧНУ назву з каталогу вище, якщо вона там є.
2. close_app — закриття конкретної програми за назвою (вкажи в target коротку англійську назву процесу/програми, наприклад "firefox", "chrome", "discord", "telegram", "obs64", "hoi4", "notepad").
3. open_url — відкриття сайту в браузері (вкажи повний URL з https:// у target), якщо просять відкрити сайт або пошук, якого немає в каталозі програм.
4. system_control — системні дії (вкажи system_command):
   - lock_screen: заблокувати ноутбук / екран / поставити на пароль
   - sleep: сплячий режим / приспати ноутбук
   - close_tab: закрити активну вкладку в браузері
   - close_all_tabs: закрити всі вкладки / поточне вікно браузера (Ctrl+Shift+W)
   - new_tab: відкрити нову вкладку
   - reopen_tab: повернути / відновити закриту вкладку
   - close_window: закрити активне вікно / поточну програму (Alt+F4), коли не названо конкретну програму
   - minimize_all: згорнути всі вікна / показати робочий стіл
   - switch_window: перемкнути вікно (Alt+Tab)
   - volume_up / volume_down: зробити звук голосніше / тихіше (можна вказати крок у value, напр. 10 або 20)
   - volume_set: встановити гучність на конкретний відсоток 0..100 у value
   - volume_mute / volume_unmute: вимкнути звук / увімкнути звук
   - brightness_up / brightness_down: збільшити / зменшити яскравість екрана (крок у value)
   - brightness_set: встановити яскравість на конкретний відсоток 0..100 у value
   - media_play_pause / media_next / media_prev: пауза/відтворення, наступний/попередній трек або відео
5. screenshot — зробити скріншот екрана і надіслати в Telegram.
6. refresh_apps — оновити список встановлених програм.
7. list_apps — показати список доступних програм.
8. unknown — якщо команда незрозуміла або не стосується керування ноутбуком (поясни українською в reply).

Якщо користувач просить кілька речей одразу (наприклад «відкрий Firefox і зроби гучність 40 відсотків»), поверни кілька елементів у actions у правильному порядку.
"""


class GeminiCommandParser:
    """Parses voice audio or text commands into structured laptop actions using Gemini."""

    def __init__(self, api_key: str, model: str = "gemini-4-hydrogen") -> None:
        self.client = genai.Client(api_key=api_key)
        self.model = model

    def parse_voice(
        self,
        audio_bytes: bytes,
        mime_type: str,
        catalog_text: str,
    ) -> VoiceCommandPlan:
        b64_audio = base64.b64encode(audio_bytes).decode("utf-8")
        interaction = self.client.interactions.create(
            model=self.model,
            store=False,
            system_instruction=_SYSTEM_INSTRUCTION_TEMPLATE.format(catalog=catalog_text),
            input=[
                {
                    "type": "text",
                    "text": "Розпізнай голосову команду користувача і сформуй JSON-план дій.",
                },
                {
                    "type": "audio",
                    "data": b64_audio,
                    "mime_type": mime_type,
                },
            ],
            response_format={
                "type": "text",
                "mime_type": "application/json",
                "schema": VoiceCommandPlan.model_json_schema(),
            },
        )
        return VoiceCommandPlan.model_validate_json(interaction.output_text or "{}")

    def parse_text(self, text: str, catalog_text: str) -> VoiceCommandPlan:
        interaction = self.client.interactions.create(
            model=self.model,
            store=False,
            system_instruction=_SYSTEM_INSTRUCTION_TEMPLATE.format(catalog=catalog_text),
            input=text,
            response_format={
                "type": "text",
                "mime_type": "application/json",
                "schema": VoiceCommandPlan.model_json_schema(),
            },
        )
        return VoiceCommandPlan.model_validate_json(interaction.output_text or "{}")
