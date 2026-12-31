"""Determinism, equity, bad-call detection, privacy lock, replay, fork, and 10k stress tests."""

from __future__ import annotations

import random

import pytest

from threeseats.engine.equity import (
    build_probability_breakdown,
    calculate_deterministic_equity,
    check_bad_call,
    evaluate_hand,
)
from threeseats.engine.hand_engine import (
    HandConfig,
    HandEngine,
    PlayerSeat,
    fork_hand_from_action,
    replay_hand_log,
)
from threeseats.engine.models import ActionType


def test_evaluate_hand_names_and_ordering() -> None:
    rf = evaluate_hand(("As", "Ks"), ["Qs", "Js", "Ts", "2c", "3d"])
    pair = evaluate_hand(("Ah", "Ad"), ["2c", "5h", "8d", "Jc", "3s"])
    high = evaluate_hand(("Kh", "Qd"), ["2c", "5h", "8d", "Jc", "3s"])
    assert rf.rank_value > pair.rank_value > high.rank_value
    assert "同花" in rf.zh_name
    assert pair.zh_name == "一对"
    assert high.zh_name == "高牌"


def test_equity_river_and_turn_are_exact_and_deterministic() -> None:
    # River: AA vs KK on dry board -> 100% vs 0%
    eq_river = calculate_deterministic_equity(
        [("As", "Ad"), ("Ks", "Kd")], ["2c", "5h", "8d", "Jc", "3s"], seed=1
    )
    assert eq_river == [1.0, 0.0]

    # Turn: nut flush draw (Ah Kh) vs top pair (Qs Qd) on 2h 7h 9c 3d
    # 44 unseen cards; 9 hearts win + 3 Aces + 3 Kings = 15 outs -> 15/44
    eq_turn_a = calculate_deterministic_equity(
        [("Ah", "Kh"), ("Qs", "Qd")], ["2h", "7h", "9c", "3d"], seed=1
    )
    eq_turn_b = calculate_deterministic_equity(
        [("Ah", "Kh"), ("Qs", "Qd")], ["2h", "7h", "9c", "3d"], seed=999
    )
    assert eq_turn_a == eq_turn_b
    assert abs(eq_turn_a[0] - (15 / 44)) < 1e-6


def test_equity_preflop_same_seed_is_identical() -> None:
    eq1 = calculate_deterministic_equity([("As", "Ad"), ("Ks", "Kd")], [], seed=777, samples=2000)
    eq2 = calculate_deterministic_equity([("As", "Ad"), ("Ks", "Kd")], [], seed=777, samples=2000)
    assert eq1 == eq2
    assert 0.78 <= eq1[0] <= 0.86


def test_bad_call_formula_matches_prd_threshold() -> None:
    # call 50 into pot 50 -> call_odds = 50 / 100 = 0.50
    # equity = 0.30 -> 0.50 > 0.30 + 0.15 => True
    is_bad, odds = check_bad_call(call_amount=50, pot_before=50, equity_pct=0.30)
    assert abs(odds - 0.50) < 1e-6
    assert is_bad is True

    # equity = 0.40 -> 0.50 <= 0.40 + 0.15 => False
    is_bad2, _ = check_bad_call(call_amount=50, pot_before=50, equity_pct=0.40)
    assert is_bad2 is False


def test_probability_breakdown_for_socratic_and_feynman_teaching() -> None:
    # Turn scenario: hero Ah Kh vs opponent Qs Qd on 2h 7h 9c 3d
    # Hero needs 10 beans to win pot_before=20 (total 30 -> 33.3% pot odds)
    # Outs: 9 hearts + 3 non-heart Aces + 3 non-heart Kings = 15 outs out of 44 unseen (or 46 unknown-opponent)
    bd = build_probability_breakdown(
        hero_hole=("Ah", "Kh"),
        board=["2h", "7h", "9c", "3d"],
        call_amount=10,
        pot_before=20,
        opponent_holes=[("Qs", "Qd")],
        seed=42,
    )
    assert bd.street == "turn"
    assert bd.outs_count == 15
    assert len(bd.outs_cards) == 15
    assert bd.unseen_cards_count == 44
    # Exact turn equity = 15/44 ≈ 34.09%, Rule of 2 estimate = 15*2 = 30%
    assert abs(bd.exact_equity_pct - (15 / 44)) < 1e-6
    assert abs(bd.rule_of_2_and_4_pct - 0.30) < 1e-6
    # Pot odds = 10 / (20 + 10) = 1/3 ≈ 33.33%
    assert abs(bd.pot_odds_pct - (1 / 3)) < 1e-6
    assert bd.is_profitable_call is True
    # Must provide Socratic guiding questions & Feynman prompt for kid
    assert len(bd.socratic_steps) >= 3
    assert bd.feynman_prompt and "小熊" in bd.feynman_prompt


def test_privacy_lock_hides_opponent_cards_until_hand_ended() -> None:
    cfg = HandConfig(
        hand_id="priv-1",
        seed=101,
        small_blind=5,
        big_blind=10,
        button_seat=0,
        players=[
            PlayerSeat(seat_index=0, player_id="owner", stack=100),
            PlayerSeat(seat_index=1, player_id="kid1", stack=100),
            PlayerSeat(seat_index=2, player_id="kid2", stack=100),
        ],
    )
    eng = HandEngine(cfg)

    # Even if caller passes reveal_all=True mid-hand, privacy lock MUST refuse
    snap = eng.snapshot_for(viewer_seat=1, reveal_all=True)
    assert snap.players[1].hole_cards is not None
    assert snap.players[0].hole_cards is None
    assert snap.players[2].hole_cards is None

    # Open-face teaching explicitly reveals cards when enabled
    teach_snap = eng.snapshot_for(viewer_seat=1, open_face_teaching=True)
    assert all(p.hole_cards is not None for p in teach_snap.players)

    # Finish hand -> God-view unlocked
    eng.apply_action(0, ActionType.FOLD)
    eng.apply_action(1, ActionType.FOLD)
    assert eng.is_hand_ended
    god_snap = eng.snapshot_for(viewer_seat=1, reveal_all=True)
    assert all(p.hole_cards is not None for p in god_snap.players)


def test_phh_export_replay_and_branch_fork_zero_drift() -> None:
    cfg = HandConfig(
        hand_id="orig-1",
        seed=2026,
        small_blind=5,
        big_blind=10,
        button_seat=0,
        players=[
            PlayerSeat(seat_index=0, player_id="kid1", stack=200),
            PlayerSeat(seat_index=1, player_id="bot_fox", stack=200),
            PlayerSeat(seat_index=2, player_id="owner", stack=200),
        ],
    )
    eng = HandEngine(cfg)
    eng.apply_action(0, ActionType.RAISE_TO, 30, think_ms=4200)
    eng.apply_action(1, ActionType.CALL, think_ms=1100)
    eng.apply_action(2, ActionType.FOLD, think_ms=2500)
    # Check down postflop
    while not eng.is_hand_ended:
        seat = eng.current_actor_seat
        assert seat is not None
        eng.apply_action(seat, ActionType.CHECK, think_ms=1500)

    log = eng.export_event_log()
    assert log.hand_id == "orig-1"
    assert log.seed == 2026
    assert "variant = 'NT'" in log.phh_toml
    assert log.actions[0].think_ms == 4200

    # Replay must reproduce exact final stacks, board, and pots
    replayed = replay_hand_log(log)
    assert replayed.stacks == eng.stacks
    assert replayed.board == eng.board
    assert replayed.export_event_log().final_stacks == log.final_stacks

    # Fork from action index 2 (owner originally folded; now owner raises to 90!)
    forked = fork_hand_from_action(
        log,
        fork_hand_id="fork-1",
        up_to_action_index=2,
        override_action=(2, ActionType.RAISE_TO, 90),
    )
    assert forked.branch_parent_id == "orig-1"
    assert forked.hole_cards == eng.hole_cards
    assert not forked.is_hand_ended
    # Fold remaining players to finish fork
    forked.apply_action(0, ActionType.FOLD)
    forked.apply_action(1, ActionType.FOLD)
    assert forked.is_hand_ended
    assert forked.stacks == {0: 170, 1: 170, 2: 260}
    assert forked.export_event_log().branch_parent_id == "orig-1"


def test_10000_random_hands_chip_conservation_stress() -> None:
    rng = random.Random(123456)
    completed = 0
    for i in range(10_000):
        n_players = rng.choice([2, 3, 4, 5, 6])
        sb = rng.choice([5, 10])
        bb = sb * 2
        stacks = [rng.randint(15, 400) for _ in range(n_players)]
        total_before = sum(stacks)
        cfg = HandConfig(
            hand_id=f"stress-{i}",
            seed=i + 1,
            small_blind=sb,
            big_blind=bb,
            button_seat=rng.randrange(n_players),
            players=[
                PlayerSeat(seat_index=s, player_id=f"p{s}", stack=stacks[s])
                for s in range(n_players)
            ],
            compute_action_equity=False,  # speed mode for 10k stress
        )
        eng = HandEngine(cfg)
        steps = 0
        while not eng.is_hand_ended:
            seat = eng.current_actor_seat
            assert seat is not None
            legal = eng.legal_actions()
            roll = rng.random()
            if legal.can_check and roll < 0.5:
                eng.apply_action(seat, ActionType.CHECK)
            elif legal.can_raise and roll < 0.72:
                hi = min(legal.max_raise_to, legal.min_raise_to + bb * 3)
                amt = rng.randint(legal.min_raise_to, hi)
                eng.apply_action(seat, ActionType.RAISE_TO, amt)
            elif legal.can_call and roll < 0.90:
                eng.apply_action(seat, ActionType.CALL)
            elif legal.can_fold:
                eng.apply_action(seat, ActionType.FOLD)
            elif legal.can_check:
                eng.apply_action(seat, ActionType.CHECK)
            else:
                eng.apply_action(seat, ActionType.ALL_IN)
            steps += 1
            assert steps < 80, f"Infinite loop detected in stress hand {i}"
        assert sum(eng.stacks.values()) == total_before
        assert all(v >= 0 for v in eng.stacks.values())
        completed += 1
    assert completed == 10_000
