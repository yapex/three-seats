"""Pydantic models for hireable coaches, style sparring bots, and glossary entries."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class BotPolicy(BaseModel):
    vpip: float = Field(..., ge=0.0, le=1.0)
    pfr: float = Field(..., ge=0.0, le=1.0)
    af: float = Field(..., ge=0.1, le=5.0)
    fold_to_cbet: float = Field(..., ge=0.0, le=1.0)


class DrillTemplate(BaseModel):
    mode: Literal["preflop_flop_sprint", "branch_replay", "blind_turbo", "heads_up"]
    hands_per_session: int = Field(..., ge=1, le=50)
    description: str
    stop_after_street: str | None = None
    starting_stack: int = Field(default=200, ge=20, le=5000)
    allow_rebuy: bool = True
    default_bots: list[str] = Field(default_factory=list)
    blind_schedule: list[dict[str, int]] = Field(default_factory=list)


class RosterCharacter(BaseModel):
    id: str
    kind: Literal["coach", "sparring_bot"]
    name: str
    title: str
    min_level: int = Field(..., ge=1, le=4)
    unlock_cost_beans: int = Field(default=0, ge=0)
    persona_prompt: str
    bot_policy: BotPolicy | None = None
    drill_template: DrillTemplate | None = None
    fallback_lines: dict[str, list[str]]


class GlossaryEntry(BaseModel):
    term_id: str
    zh_plain: str
    zh_pro: str
    en_term: str
    one_line_example: str
    min_level: int = Field(..., ge=1, le=4)
    aliases: list[str] = Field(default_factory=list)
