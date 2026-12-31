"""Pydantic v2 schemas for deterministic hand states, PHH-compatible logs, and snapshots."""

from __future__ import annotations

from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


class ActionType(str, Enum):
    FOLD = "fold"
    CHECK = "check"
    CALL = "call"
    BET = "bet"
    RAISE_TO = "raise_to"
    ALL_IN = "all_in"


class Street(str, Enum):
    PREFLOP = "preflop"
    FLOP = "flop"
    TURN = "turn"
    RIVER = "river"
    SHOWDOWN = "showdown"


class HandActionRecord(BaseModel):
    seq: int
    street: Street
    seat_index: int
    player_id: str
    action: ActionType
    amount: int | None = None
    think_ms: int = 0
    pot_before: int = 0
    to_call_before: int = 0
    equity_pct: float | None = None
    call_odds_pct: float | None = None
    is_bad_call: bool = False


class HandNote(BaseModel):
    player_id: str
    reason_tag: str
    comment: str = Field(default="", max_length=60)
    feynman_explanation: str = Field(default="", max_length=200)


class PotSummary(BaseModel):
    amount: int
    eligible_seats: list[int]


class PlayerStartInfo(BaseModel):
    seat_index: int
    player_id: str
    starting_stack: int


class HandEventLog(BaseModel):
    hand_id: str
    seed: int
    small_blind: int
    big_blind: int
    ante: int = 0
    button_seat: int
    players: list[PlayerStartInfo]
    hole_cards: dict[int, tuple[str, str]]
    board: list[str]
    actions: list[HandActionRecord]
    pots: list[PotSummary]
    final_stacks: dict[int, int]
    tags: list[str] = Field(default_factory=list)
    notes: list[HandNote] = Field(default_factory=list)
    branch_parent_id: str | None = None
    tournament_meta: dict[str, Any] | None = None
    phh_toml: str = ""


class TablePlayerView(BaseModel):
    seat_index: int
    player_id: str
    stack: int
    current_bet: int
    folded: bool
    all_in: bool
    hole_cards: tuple[str, str] | None = None


class TableSnapshot(BaseModel):
    hand_id: str
    street: Street
    button_seat: int
    board: list[str]
    pot_total: int
    current_actor_seat: int | None
    is_hand_ended: bool
    players: list[TablePlayerView]
