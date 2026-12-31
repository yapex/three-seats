"""Pydantic models for coach event packets, validated replies, recaps, and parent briefs."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

CoachEventKind = Literal[
    "micro_goal",
    "bot_line",
    "ask_coach",
    "bad_call_warn",
    "good_fold_praise",
    "highlight_commentary",
    "kid_recap",
    "parent_brief",
    "consult_chat",
]


class CoachEventPacket(BaseModel):
    event_kind: CoachEventKind
    level: int = Field(default=1, ge=1, le=4)
    coach_id: str = "coach_warm_guide"
    coach_name: str = "暖心领航员"
    persona_prompt: str = ""
    player_id: str = ""
    player_name: str = ""
    player_context: dict[str, Any] = Field(default_factory=dict)
    hand_facts: dict[str, Any] = Field(default_factory=dict)
    fallback_text: str = ""
    fallback_question: str = ""


class CoachReply(BaseModel):
    text: str
    question: str = ""
    provider_used: str
    fallback_triggered: bool = False
    guard_violations: list[str] = Field(default_factory=list)
    elapsed_ms: int = 0


class KidRecap(BaseModel):
    verdict: str
    question: str


class ParentBrief(BaseModel):
    user_id: str
    user_name: str
    progress_line: str
    leak_line: str
    leak_hand_id: str | None = None
    leak_replay_url: str = ""
    next_session_tip: str
    provider_used: str = "local_fallback"


class CoachChatTurn(BaseModel):
    id: int | None = None
    user_id: str
    coach_id: str
    role: Literal["user", "assistant"]
    content: str
    provider_used: str = ""
    context_ref: str = ""
    created_at: int = 0
