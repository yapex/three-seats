"""Deterministic policy-driven sparring bot AI emitting (action, amount, intent_tag)."""

from __future__ import annotations

import random
from dataclasses import dataclass

from threeseats.engine.equity import evaluate_hand
from threeseats.engine.hand_engine import HandEngine
from threeseats.engine.models import ActionType, Street

from .models import RosterCharacter

_RANK_ORDER = {r: idx for idx, r in enumerate("23456789TJQKA", start=2)}


@dataclass(frozen=True)
class BotDecision:
    action: ActionType
    amount: int | None
    intent_tag: str  # "fold" | "call" | "value" | "bluff"


def _preflop_hand_score(hole: tuple[str, str]) -> float:
    """Normalized 0..1 heuristic preflop hand strength for style bot policy gating."""
    r1, s1 = _RANK_ORDER[hole[0][0]], hole[0][1]
    r2, s2 = _RANK_ORDER[hole[1][0]], hole[1][1]
    hi, lo = max(r1, r2), min(r1, r2)
    suited = s1 == s2
    pair = hi == lo
    gap = hi - lo

    if pair:
        # 22 -> 0.62, AA -> 1.00
        return min(1.0, 0.56 + (hi / 14.0) * 0.44)

    base = (hi * 1.4 + lo * 0.8) / (14 * 2.2)  # ~0.18..0.95
    if suited:
        base += 0.08
    if gap <= 2:
        base += 0.05
    elif gap >= 5:
        base -= 0.07
    return max(0.05, min(0.95, base))


def decide_bot_action(
    engine: HandEngine,
    seat_index: int,
    character: RosterCharacter,
    *,
    rng: random.Random | None = None,
) -> BotDecision:
    """Choose a legal action matching character.bot_policy (VPIP / PFR / AF / fold_to_cbet)."""
    if character.bot_policy is None:
        raise ValueError(f"Character {character.id} has no bot_policy")

    policy = character.bot_policy
    gen = rng or random.Random(engine.config.seed + len(engine.board) * 17 + seat_index)
    legal = engine.legal_actions()
    hole = engine.hole_cards[seat_index]

    if engine.street == Street.PREFLOP:
        strength = _preflop_hand_score(hole)
        # Convert VPIP/PFR targets into quantile-like thresholds with slight organic noise
        noise = gen.uniform(-0.08, 0.08)
        eff_strength = max(0.0, min(1.0, strength + noise))
        enter_cutoff = 1.0 - policy.vpip
        raise_cutoff = 1.0 - policy.pfr

        # Free check in BB if not raising
        if legal.can_check:
            if eff_strength >= raise_cutoff and (legal.can_raise or legal.can_bet) and legal.min_raise_to is not None:
                target = min(legal.max_raise_to or legal.min_raise_to, legal.min_raise_to + engine.config.big_blind)
                intent = "value" if strength >= 0.72 else "bluff"
                return BotDecision(ActionType.RAISE_TO, target, intent)
            return BotDecision(ActionType.CHECK, 0, "call")

        # Facing a bet preflop
        if eff_strength >= raise_cutoff and legal.can_raise and legal.min_raise_to is not None:
            target = min(
                legal.max_raise_to or legal.min_raise_to,
                max(legal.min_raise_to, int(legal.min_raise_to * 1.2)),
            )
            intent = "value" if strength >= 0.70 else "bluff"
            return BotDecision(ActionType.RAISE_TO, target, intent)

        if eff_strength >= enter_cutoff and legal.can_call:
            return BotDecision(ActionType.CALL, None, "call")

        if legal.can_fold:
            return BotDecision(ActionType.FOLD, None, "fold")
        return BotDecision(ActionType.CALL, None, "call")

    # Postflop policy driven by evaluated hand strength + AF + fold_to_cbet
    ev = evaluate_hand(hole, engine.board)
    strong_hand = ev.zh_name not in ("高牌",)
    monster = ev.zh_name in ("两对", "三条", "顺子", "同花", "葫芦", "四条", "同花顺", "皇家同花顺")

    if legal.can_check:
        bet_prob = min(0.85, 0.15 * policy.af)
        if (monster or (strong_hand and gen.random() < bet_prob) or gen.random() < bet_prob * 0.45) and legal.can_bet and legal.min_raise_to is not None:
            size = max(legal.min_raise_to, int(engine.pot_total * 0.5))
            size = min(size, legal.max_raise_to or size)
            intent = "value" if strong_hand else "bluff"
            return BotDecision(ActionType.BET, size, intent)
        return BotDecision(ActionType.CHECK, 0, "call")

    # Facing a bet postflop
    if monster and legal.can_raise and legal.min_raise_to is not None and gen.random() < min(0.8, 0.25 * policy.af):
        size = min(legal.max_raise_to or legal.min_raise_to, max(legal.min_raise_to, engine.pot_total))
        return BotDecision(ActionType.RAISE_TO, size, "value")

    if strong_hand and legal.can_call:
        return BotDecision(ActionType.CALL, None, "call")

    if gen.random() < policy.fold_to_cbet and legal.can_fold:
        return BotDecision(ActionType.FOLD, None, "fold")

    if legal.can_call:
        return BotDecision(ActionType.CALL, None, "call")
    return BotDecision(ActionType.FOLD, None, "fold")
