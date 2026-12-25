from __future__ import annotations

from typing import List, Literal, Optional, Protocol

from pydantic import BaseModel, Field

ActionType = Literal[
    "open_app",
    "close_app",
    "open_url",
    "system_control",
    "screenshot",
    "refresh_apps",
    "list_apps",
    "unknown",
]

SystemCommand = Literal[
    "lock_screen",
    "sleep",
    "close_tab",
    "close_all_tabs",
    "new_tab",
    "reopen_tab",
    "close_window",
    "minimize_all",
    "switch_window",
    "volume_up",
    "volume_down",
    "volume_set",
    "volume_mute",
    "volume_unmute",
    "brightness_up",
    "brightness_down",
    "brightness_set",
    "media_play_pause",
    "media_next",
    "media_prev",
]


class VoiceAction(BaseModel):
    type: ActionType = Field(description="Action category to perform.")
    target: Optional[str] = Field(
        default=None,
        description=(
            "Exact app name from catalog for open_app; short English process/app name for close_app; "
            "or full https:// URL for open_url."
        ),
    )
    system_command: Optional[SystemCommand] = Field(
        default=None,
        description="Required when type is 'system_control'.",
    )
    value: Optional[int] = Field(
        default=None,
        description=(
            "Target percentage 0..100 for volume_set or brightness_set, "
            "or optional step delta for volume_up/volume_down/brightness_up/brightness_down."
        ),
    )


class VoiceCommandPlan(BaseModel):
    transcript: str = Field(
        description="Accurate transcription of the user's voice message (or original text)."
    )
    actions: List[VoiceAction] = Field(
        default_factory=list,
        description="Ordered list of actions extracted from the user's request.",
    )
    reply: str = Field(
        description="Short friendly response in Ukrainian explaining what is being done."
    )


class CommandParser(Protocol):
    def parse_voice(
        self,
        audio_bytes: bytes,
        mime_type: str,
        catalog_text: str,
    ) -> VoiceCommandPlan: ...

    def parse_text(self, text: str, catalog_text: str) -> VoiceCommandPlan: ...
