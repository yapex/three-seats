"""Tests for glossary dictionary, L1/L2 jargon guard, roster characters, and style bots."""

from __future__ import annotations

import random

from threeseats.engine.hand_engine import HandConfig, HandEngine, PlayerSeat
from threeseats.roster.bot_ai import decide_bot_action
from threeseats.roster.catalog import get_character, list_roster
from threeseats.roster.glossary import GlossaryGuard, load_glossary


def test_glossary_has_minimum_terms_and_valid_schema() -> None:
    entries = load_glossary()
    assert len(entries) >= 25
    term_ids = {e.term_id for e in entries}
    for required in ("cbet", "spr", "blocker", "pot_odds", "outs", "all_in", "bluff"):
        assert required in term_ids
    for e in entries:
        assert e.zh_plain and e.zh_pro and e.en_term and e.one_line_example
        assert 1 <= e.min_level <= 4


def test_glossary_guard_blocks_untranslated_jargon_in_l1_l2() -> None:
    guard = GlossaryGuard.default()
    # L1 must flag C-bet, SPR, 3-bet, Blocker
    hits_l1 = guard.find_violations("这手牌翻牌圈应该做个 C-bet，因为你有 Blocker 且 SPR 很低。", level=1)
    assert len(hits_l1) >= 3

    # Plain language version passes with 0 violations
    hits_clean = guard.find_violations("这一圈你可以先试探着下注看看，省下能量豆也很聪明！", level=1)
    assert hits_clean == []

    # L4 allows advanced terms
    hits_l4 = guard.find_violations("翻牌做 C-bet 且考虑 SPR。", level=4)
    assert hits_l4 == []


def test_roster_contains_initial_coaches_bots_and_advanced_slots() -> None:
    roster = list_roster()
    ids = {c.id for c in roster}
    # Starter coach + 3 style bots
    assert "coach_warm_guide" in ids
    assert {"bot_iron_turtle", "bot_bluff_fox", "bot_calling_bear"}.issubset(ids)
    # Advanced hireable coach slots
    assert {"coach_preflop_detective", "coach_time_replayer", "coach_tournament_boss"}.issubset(ids)

    for c in roster:
        assert len(c.fallback_lines) >= 2
        if c.kind == "sparring_bot":
            assert c.bot_policy is not None
            assert 0.0 <= c.bot_policy.vpip <= 1.0


def test_style_bots_exhibit_distinct_vpip_and_aggression_over_100_hands() -> None:
    turtle = get_character("bot_iron_turtle")
    fox = get_character("bot_bluff_fox")
    bear = get_character("bot_calling_bear")
    assert turtle.bot_policy and fox.bot_policy and bear.bot_policy

    stats: dict[str, dict[str, int]] = {
        "bot_iron_turtle": {"entered": 0, "raised": 0, "hands": 0},
        "bot_bluff_fox": {"entered": 0, "raised": 0, "hands": 0},
        "bot_calling_bear": {"entered": 0, "raised": 0, "hands": 0},
    }

    for h in range(150):
        cfg = HandConfig(
            hand_id=f"bot-stat-{h}",
            seed=9000 + h,
            small_blind=5,
            big_blind=10,
            button_seat=h % 3,
            players=[
                PlayerSeat(seat_index=0, player_id="bot_iron_turtle", stack=200),
                PlayerSeat(seat_index=1, player_id="bot_bluff_fox", stack=200),
                PlayerSeat(seat_index=2, player_id="bot_calling_bear", stack=200),
            ],
            compute_action_equity=False,
        )
        eng = HandEngine(cfg)
        acted_preflop: set[str] = set()
        for pid in stats:
            stats[pid]["hands"] += 1
        while not eng.is_hand_ended and eng.street.value == "preflop":
            seat = eng.current_actor_seat
            assert seat is not None
            pid = cfg.players[seat].player_id
            char = get_character(pid)
            decision = decide_bot_action(eng, seat, char, rng=random.Random(h * 100 + seat))
            if pid not in acted_preflop:
                acted_preflop.add(pid)
                if decision.action.value != "fold":
                    stats[pid]["entered"] += 1
                if decision.action.value in ("raise_to", "bet", "all_in"):
                    stats[pid]["raised"] += 1
            eng.apply_action(seat, decision.action, decision.amount)

    vpip_turtle = stats["bot_iron_turtle"]["entered"] / stats["bot_iron_turtle"]["hands"]
    vpip_bear = stats["bot_calling_bear"]["entered"] / stats["bot_calling_bear"]["hands"]
    pfr_fox = stats["bot_bluff_fox"]["raised"] / stats["bot_bluff_fox"]["hands"]
    pfr_bear = stats["bot_calling_bear"]["raised"] / stats["bot_calling_bear"]["hands"]

    # Calling bear enters significantly more pots than iron turtle
    assert vpip_bear > vpip_turtle + 0.20
    # Bluff fox raises significantly more than calling bear
    assert pfr_fox > pfr_bear + 0.15
