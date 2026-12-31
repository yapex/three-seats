"""M3 pluggable drill helpers: 13x13 preflop sticker atlas, parallel branch simulation, turbo blinds."""

from __future__ import annotations

import random
from typing import Any

from threeseats.engine.hand_engine import fork_hand_from_action
from threeseats.engine.models import ActionType, HandEventLog

from .bot_ai import decide_bot_action
from .catalog import get_character

RANKS: str = "AKQJT98765432"
_RANK_INDEX: dict[str, int] = {r: i for i, r in enumerate(RANKS)}

STICKER_TYPES: dict[str, str] = {
    "ace_star": "⭐ 我的王牌",
    "trap_bomb": "💣 坑过我",
    "fox_bluff": "🦊 狐狸爱唬人",
    "careful": "🛡️ 慎玩",
}

def _all_combos() -> list[str]:
    combos: list[str] = []
    for r_idx, r1 in enumerate(RANKS):
        for c_idx, r2 in enumerate(RANKS):
            if r_idx == c_idx:
                combos.append(f"{r1}{r2}")
            elif r_idx < c_idx:
                combos.append(f"{r1}{r2}s")
            else:
                combos.append(f"{r2}{r1}o")
    return combos


VALID_COMBOS: frozenset[str] = frozenset(_all_combos())


def hole_cards_to_combo(c1: str, c2: str) -> str:
    """Convert two hole cards (e.g. 'Kh', 'As') into canonical 169-grid combo ('AKo')."""
    if len(c1) < 2 or len(c2) < 2:
        raise ValueError(f"Invalid hole cards: {c1}, {c2}")
    r1, s1 = c1[0].upper(), c1[1].lower()
    r2, s2 = c2[0].upper(), c2[1].lower()
    if r1 not in _RANK_INDEX or r2 not in _RANK_INDEX:
        raise ValueError(f"Unknown ranks in hole cards: {c1}, {c2}")
    if r1 == r2:
        return f"{r1}{r2}"
    if _RANK_INDEX[r1] < _RANK_INDEX[r2]:
        hi, lo = r1, r2
    else:
        hi, lo = r2, r1
    suffix = "s" if s1 == s2 else "o"
    return f"{hi}{lo}{suffix}"


def combo_strength_tier(combo: str) -> str:
    """Return kid-friendly 4-color starting-hand strength tier for the 13x13 matrix."""
    if combo in {
        "AA", "KK", "QQ", "JJ", "TT",
        "AKs", "AQs", "AJs", "AKo",
    }:
        return "gold"
    if combo in {
        "99", "88", "77",
        "ATs", "KQs", "KJs", "KTs", "QJs", "QTs", "JTs",
        "AQo", "AJo", "KQo",
    }:
        return "emerald"
    if (
        combo in {"66", "55", "44", "33", "22", "ATo", "KJo", "KTo", "QJo", "QTo", "JTo"}
        or (len(combo) == 3 and combo[2] == "s" and (
            combo[0] == "A"
            or combo[0] == "K"
            or abs(_RANK_INDEX[combo[0]] - _RANK_INDEX[combo[1]]) <= 2
        ))
    ):
        return "sky"
    return "slate"


def build_preflop_atlas(saved_stickers: dict[str, dict[str, str]]) -> dict[str, Any]:
    """Build the 169-cell 13x13 preflop sticker atlas payload."""
    cells: list[dict[str, Any]] = []
    for r_idx, r1 in enumerate(RANKS):
        for c_idx, r2 in enumerate(RANKS):
            if r_idx == c_idx:
                combo = f"{r1}{r2}"
            elif r_idx < c_idx:
                combo = f"{r1}{r2}s"
            else:
                combo = f"{r2}{r1}o"
            saved = saved_stickers.get(combo) or {}
            cells.append(
                {
                    "row": r_idx,
                    "col": c_idx,
                    "combo": combo,
                    "tier": combo_strength_tier(combo),
                    "sticker": str(saved.get("sticker") or ""),
                    "note": str(saved.get("note") or ""),
                }
            )
    return {
        "ranks": list(RANKS),
        "stickers_legend": dict(STICKER_TYPES),
        "cells": cells,
    }


def run_branch_simulation(
    log: HandEventLog,
    *,
    fork_hand_id: str,
    up_to_action_index: int,
    override_action: tuple[int, ActionType, int | None],
) -> tuple[HandEventLog, dict[str, Any]]:
    """Fork a recorded hand and deterministically simulate the parallel timeline to showdown."""
    eng = fork_hand_from_action(
        log,
        fork_hand_id=fork_hand_id,
        up_to_action_index=up_to_action_index,
        override_action=override_action,
    )

    baseline_char = get_character("bot_iron_turtle")
    step = 0
    while not eng.is_hand_ended and step < 60:
        actor = eng.current_actor_seat
        if actor is None:
            break
        player_id = eng.config.players[actor].player_id
        try:
            char = get_character(player_id)
            if char.kind != "sparring_bot" or char.bot_policy is None:
                char = baseline_char
        except KeyError:
            char = baseline_char
        dec = decide_bot_action(
            eng,
            actor,
            char,
            rng=random.Random(log.seed + 997 + step * 13 + actor),
        )
        eng.apply_action(actor, dec.action, dec.amount, think_ms=0)
        step += 1

    forked_log = eng.export_event_log()
    actor_seat, act_type, act_amount = override_action
    start_info = next(p for p in log.players if p.seat_index == actor_seat)
    orig_delta = int(log.final_stacks[actor_seat]) - start_info.starting_stack
    fork_delta = int(forked_log.final_stacks[actor_seat]) - start_info.starting_stack
    delta_diff = fork_delta - orig_delta

    if delta_diff > 0:
        summary_text = f"平行宇宙改打 {act_type.value} 后，这一手多赚（或少亏）了 {delta_diff} 颗能量豆！"
    elif delta_diff < 0:
        summary_text = f"平行宇宙改打 {act_type.value} 后，这一手少了 {abs(delta_diff)} 颗能量豆，原打法其实更划算。"
    else:
        summary_text = f"平行宇宙改打 {act_type.value} 后，这一手的能量豆结果与原来打平！"

    comparison: dict[str, Any] = {
        "parent_hand_id": log.hand_id,
        "fork_hand_id": fork_hand_id,
        "up_to_action_index": up_to_action_index,
        "actor_seat": actor_seat,
        "actor_player_id": start_info.player_id,
        "override_action": act_type.value,
        "override_amount": act_amount,
        "original_delta": orig_delta,
        "forked_delta": fork_delta,
        "delta_diff": delta_diff,
        "original_board": list(log.board),
        "forked_board": list(forked_log.board),
        "original_action_count": len(log.actions),
        "forked_action_count": len(forked_log.actions),
        "summary_text": summary_text,
    }
    return forked_log, comparison


def resolve_tournament_level(hand_number: int, blind_schedule: list[dict[str, int]]) -> dict[str, int]:
    """Deterministically resolve blinds, ante, and hands remaining before next blind hike."""
    if not blind_schedule:
        return {"level": 1, "sb": 5, "bb": 10, "ante": 0, "next_level_in_hands": 0}
    idx_hand = max(1, hand_number)
    cumulative = 0
    for entry in blind_schedule:
        span = max(1, int(entry.get("hands_per_level", 99)))
        cumulative += span
        if idx_hand <= cumulative:
            return {
                "level": int(entry["level"]),
                "sb": int(entry["sb"]),
                "bb": int(entry["bb"]),
                "ante": int(entry.get("ante", 0)),
                "next_level_in_hands": max(0, cumulative - idx_hand + 1),
            }
    last = blind_schedule[-1]
    return {
        "level": int(last["level"]),
        "sb": int(last["sb"]),
        "bb": int(last["bb"]),
        "ante": int(last.get("ante", 0)),
        "next_level_in_hands": 0,
    }
