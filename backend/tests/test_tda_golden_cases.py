"""TDA 2024 Golden Cases (>=30 deterministic edge cases) for ThreeSeats HandEngine."""

from __future__ import annotations

import pytest

from threeseats.engine.hand_engine import HandConfig, HandEngine, PlayerSeat
from threeseats.engine.models import ActionType


def _make_players(stacks: list[int]) -> list[PlayerSeat]:
    return [PlayerSeat(seat_index=i, player_id=f"p{i}", stack=s) for i, s in enumerate(stacks)]


def _start(
    stacks: list[int],
    *,
    sb: int = 5,
    bb: int = 10,
    ante: int = 0,
    button_seat: int = 0,
    hole_cards: dict[int, tuple[str, str]] | None = None,
    board: list[str] | None = None,
    seed: int = 42,
) -> HandEngine:
    cfg = HandConfig(
        hand_id="test-hand",
        seed=seed,
        small_blind=sb,
        big_blind=bb,
        ante=ante,
        button_seat=button_seat,
        players=_make_players(stacks),
        forced_hole_cards=hole_cards,
        forced_board=board,
    )
    return HandEngine(cfg)


def _check_down(engine: HandEngine) -> None:
    while not engine.is_hand_ended:
        seat = engine.current_actor_seat
        assert seat is not None
        legal = engine.legal_actions()
        if legal.can_check:
            engine.apply_action(seat, ActionType.CHECK)
        else:
            engine.apply_action(seat, ActionType.CALL)


# ---------------------------------------------------------------------------
# 1-5: Blinds, Heads-Up Seating, Button Rotation, Antes
# ---------------------------------------------------------------------------


def test_01_heads_up_button_is_sb_and_acts_first_preflop() -> None:
    eng = _start([100, 100], sb=5, bb=10, button_seat=0)
    # In heads-up TDA rules, BTN posts SB and acts first preflop
    assert eng.current_bets == {0: 5, 1: 10}
    assert eng.current_actor_seat == 0
    eng.apply_action(0, ActionType.CALL)
    assert eng.current_actor_seat == 1
    eng.apply_action(1, ActionType.CHECK)
    # Postflop: BB (non-button, seat 1) acts first
    assert eng.street.value == "flop"
    assert eng.current_actor_seat == 1


def test_02_heads_up_button_seat_1_mapping() -> None:
    eng = _start([100, 100], sb=5, bb=10, button_seat=1)
    assert eng.current_bets == {1: 5, 0: 10}
    assert eng.current_actor_seat == 1
    eng.apply_action(1, ActionType.FOLD)
    assert eng.is_hand_ended
    assert eng.stacks == {0: 105, 1: 95}


def test_03_three_handed_blinds_and_utg_is_button() -> None:
    # seat 0=BTN, seat 1=SB(5), seat 2=BB(10); preflop first actor is BTN(0)
    eng = _start([100, 100, 100], sb=5, bb=10, button_seat=0)
    assert eng.current_bets == {0: 0, 1: 5, 2: 10}
    assert eng.current_actor_seat == 0


def test_04_three_handed_rotated_button_seat_2() -> None:
    # seat 2=BTN, seat 0=SB(5), seat 1=BB(10); preflop first actor is seat 2
    eng = _start([100, 100, 100], sb=5, bb=10, button_seat=2)
    assert eng.current_bets == {2: 0, 0: 5, 1: 10}
    assert eng.current_actor_seat == 2
    eng.apply_action(2, ActionType.FOLD)
    eng.apply_action(0, ActionType.FOLD)
    assert eng.is_hand_ended
    assert eng.stacks == {0: 95, 1: 105, 2: 100}


def test_05_six_max_positions_and_postflop_order() -> None:
    # button=4 -> SB=5, BB=0, UTG=1
    eng = _start([200] * 6, sb=5, bb=10, button_seat=4)
    assert eng.current_bets[5] == 5
    assert eng.current_bets[0] == 10
    assert eng.current_actor_seat == 1
    for seat in (1, 2, 3):
        eng.apply_action(seat, ActionType.FOLD)
    eng.apply_action(4, ActionType.CALL)
    eng.apply_action(5, ActionType.CALL)
    eng.apply_action(0, ActionType.CHECK)
    assert eng.street.value == "flop"
    # Postflop first active left of BTN(4) is SB(5)
    assert eng.current_actor_seat == 5


# ---------------------------------------------------------------------------
# 6-12: Showdown Hand Rankings (All major ranks & kickers)
# ---------------------------------------------------------------------------


def test_06_royal_flush_beats_straight_flush() -> None:
    eng = _start(
        [100, 100],
        hole_cards={0: ("As", "Ks"), 1: ("9s", "8s")},
        board=["Qs", "Js", "Ts", "2c", "3d"],
    )
    _check_down(eng)
    assert eng.stacks == {0: 110, 1: 90}


def test_07_four_of_a_kind_beats_full_house() -> None:
    eng = _start(
        [100, 100],
        hole_cards={0: ("Ah", "Ad"), 1: ("Ks", "Kd")},
        board=["As", "Ac", "Kh", "2d", "7c"],
    )
    _check_down(eng)
    assert eng.stacks == {0: 110, 1: 90}


def test_08_full_house_higher_trips_wins() -> None:
    eng = _start(
        [100, 100],
        hole_cards={0: ("Qs", "Qd"), 1: ("Js", "Jd")},
        board=["Qh", "Jc", "Jh", "Qc", "2s"],
    )
    _check_down(eng)
    assert eng.stacks == {0: 110, 1: 90}


def test_09_wheel_straight_a2345_loses_to_6_high_straight() -> None:
    eng = _start(
        [100, 100],
        hole_cards={0: ("Ah", "2c"), 1: ("6d", "7c")},
        board=["3s", "4h", "5d", "Kc", "9s"],
    )
    _check_down(eng)
    assert eng.stacks == {0: 90, 1: 110}


def test_10_flush_kicker_decides_winner() -> None:
    eng = _start(
        [100, 100],
        hole_cards={0: ("Ah", "2h"), 1: ("Kh", "Qh")},
        board=["9h", "7h", "4h", "2c", "3d"],
    )
    _check_down(eng)
    assert eng.stacks == {0: 110, 1: 90}


def test_11_board_plays_counterfeited_two_pair_splits() -> None:
    eng = _start(
        [100, 100],
        hole_cards={0: ("2c", "3d"), 1: ("4s", "5h")},
        board=["As", "Ad", "Ks", "Kd", "Qh"],
    )
    _check_down(eng)
    assert eng.stacks == {0: 100, 1: 100}


def test_12_two_pair_fifth_card_kicker_matters() -> None:
    eng = _start(
        [100, 100],
        hole_cards={0: ("Ah", "9c"), 1: ("Ad", "8c")},
        board=["As", "Kd", "Ks", "4h", "2d"],
    )
    _check_down(eng)
    assert eng.stacks == {0: 110, 1: 90}


# ---------------------------------------------------------------------------
# 13-19: Side Pots (2-layer, 3-layer, 4-layer, split main + single side)
# ---------------------------------------------------------------------------


def test_13_two_layer_side_pot_short_stack_wins_main_big_wins_side() -> None:
    # p0=50 (AA, wins main 150), p1=200 (KK, wins side 300), p2=200 (QQ)
    eng = _start(
        [50, 200, 200],
        button_seat=0,
        hole_cards={0: ("As", "Ad"), 1: ("Ks", "Kd"), 2: ("Qs", "Qd")},
        board=["2c", "5h", "8d", "Jc", "3s"],
    )
    eng.apply_action(0, ActionType.ALL_IN)  # 50
    eng.apply_action(1, ActionType.ALL_IN)  # 200
    eng.apply_action(2, ActionType.ALL_IN)  # 200
    assert eng.is_hand_ended
    assert eng.stacks == {0: 150, 1: 300, 2: 0}
    assert sum(eng.stacks.values()) == 450


def test_14_two_layer_side_pot_big_stack_sweeps_all() -> None:
    eng = _start(
        [50, 200, 200],
        button_seat=0,
        hole_cards={0: ("Qs", "Qd"), 1: ("As", "Ad"), 2: ("Ks", "Kd")},
        board=["2c", "5h", "8d", "Jc", "3s"],
    )
    eng.apply_action(0, ActionType.ALL_IN)
    eng.apply_action(1, ActionType.ALL_IN)
    eng.apply_action(2, ActionType.ALL_IN)
    assert eng.is_hand_ended
    assert eng.stacks == {0: 0, 1: 450, 2: 0}


def test_15_three_layer_side_pots_distinct_winners() -> None:
    # Stacks: p0=30, p1=80, p2=150, p3=200 (total 460)
    # Main: 30*4=120 -> p0 (AA)
    # Side1: 50*3=150 -> p1 (KK)
    # Side2: 70*2=140 -> p2 (QQ)
    # Uncalled 50 returned to p3 (JJ)
    eng = _start(
        [30, 80, 150, 200],
        button_seat=0,
        hole_cards={
            0: ("As", "Ad"),
            1: ("Ks", "Kd"),
            2: ("Qs", "Qd"),
            3: ("Js", "Jd"),
        },
        board=["2c", "4h", "7d", "9c", "3s"],
    )
    # button=0 -> SB=1(5), BB=2(10), UTG=3
    eng.apply_action(3, ActionType.ALL_IN)  # 200
    eng.apply_action(0, ActionType.ALL_IN)  # 30
    eng.apply_action(1, ActionType.ALL_IN)  # 80
    eng.apply_action(2, ActionType.ALL_IN)  # 150
    assert eng.is_hand_ended
    assert eng.stacks == {0: 120, 1: 150, 2: 140, 3: 50}
    assert sum(eng.stacks.values()) == 460


def test_16_folded_dead_money_included_in_side_pot() -> None:
    # p0=BTN(200), p1=SB(40), p2=BB(200), p3=UTG(200) -> wait 4 players: BTN=0, SB=1, BB=2, UTG=3
    eng = _start(
        [200, 40, 200, 200],
        button_seat=0,
        hole_cards={
            0: ("Ks", "Kd"),
            1: ("As", "Ad"),
            2: ("Qs", "Qd"),
            3: ("7c", "2d"),
        },
        board=["2h", "5c", "9s", "Jc", "4d"],
    )
    eng.apply_action(3, ActionType.RAISE_TO, 30)  # puts 30 dead money then folds
    eng.apply_action(0, ActionType.CALL)  # 30
    eng.apply_action(1, ActionType.ALL_IN)  # 40
    eng.apply_action(2, ActionType.RAISE_TO, 100)  # 100
    eng.apply_action(3, ActionType.FOLD)  # folds 30
    eng.apply_action(0, ActionType.CALL)  # 100
    _check_down(eng)
    # Main pot: p1(40) + p0(40) + p2(40) + p3(30) = 150 -> p1 (AA)
    # Side pot: p0(60) + p2(60) = 120 -> p0 (KK)
    assert eng.stacks == {0: 220, 1: 150, 2: 100, 3: 170}
    assert sum(eng.stacks.values()) == 640


def test_17_split_main_pot_and_exclusive_side_pot() -> None:
    # p0=50 (Ah Kd), p1=150 (As Kc), p2=150 (Qs Qd), board has Ace -> p0 & p1 split main, p1 wins side
    eng = _start(
        [50, 150, 150],
        button_seat=0,
        hole_cards={0: ("Ah", "Kd"), 1: ("As", "Kc"), 2: ("Qs", "Qd")},
        board=["Ac", "7d", "4s", "2h", "9c"],
    )
    eng.apply_action(0, ActionType.ALL_IN)  # 50
    eng.apply_action(1, ActionType.ALL_IN)  # 150
    eng.apply_action(2, ActionType.ALL_IN)  # 150
    assert eng.is_hand_ended
    # Main: 150 split 75/75 between p0 & p1; Side: 200 to p1
    assert eng.stacks == {0: 75, 1: 275, 2: 0}


def test_18_uncalled_overbet_all_in_returned_immediately() -> None:
    eng = _start(
        [50, 500],
        button_seat=0,
        hole_cards={0: ("As", "Ad"), 1: ("Ks", "Kd")},
        board=["2c", "5h", "8d", "Jc", "3s"],
    )
    eng.apply_action(0, ActionType.CALL)
    eng.apply_action(1, ActionType.ALL_IN)  # 500
    eng.apply_action(0, ActionType.ALL_IN)  # calls remaining 40 (total 50)
    assert eng.is_hand_ended
    assert eng.stacks == {0: 100, 1: 450}


def test_19_four_way_equal_split_pot() -> None:
    eng = _start(
        [100, 100, 100, 100],
        button_seat=0,
        hole_cards={
            0: ("2c", "3c"),
            1: ("2d", "3d"),
            2: ("2h", "3h"),
            3: ("2s", "3s"),
        },
        board=["As", "Kd", "Qh", "Jc", "Ts"],
    )
    _check_down(eng)
    assert eng.stacks == {0: 100, 1: 100, 2: 100, 3: 100}


# ---------------------------------------------------------------------------
# 20-23: Incomplete All-in Raise (TDA Rule 47 - Action Reopening)
# ---------------------------------------------------------------------------


def test_20_incomplete_all_in_raise_does_not_reopen_betting_for_original_raiser() -> None:
    # 3-handed: BTN=0(200), SB=1(25), BB=2(200); blinds 5/10
    # p0 raises to 20 (increment +10, so next full raise must be >=30)
    # p1 goes all-in for 25 (only +5, incomplete!)
    # p2 calls 25
    # Action returns to p0: p0 can ONLY fold or call 5, MUST NOT be allowed to re-raise!
    eng = _start([200, 25, 200], sb=5, bb=10, button_seat=0)
    eng.apply_action(0, ActionType.RAISE_TO, 20)
    eng.apply_action(1, ActionType.ALL_IN)  # 25
    eng.apply_action(2, ActionType.CALL)  # 25
    assert eng.current_actor_seat == 0
    legal = engine_legal = eng.legal_actions()
    assert legal.can_call is True
    assert legal.call_amount == 5
    assert engine_legal.can_raise is False
    with pytest.raises(ValueError):
        eng.apply_action(0, ActionType.RAISE_TO, 60)
    eng.apply_action(0, ActionType.CALL)
    assert eng.street.value == "flop"


def test_21_full_all_in_raise_reopens_betting() -> None:
    # p0 raises to 20 (+10), p1 goes all-in for 30 (+10 = full raise!), p2 calls 30 -> p0 CAN re-raise
    eng = _start([200, 30, 200], sb=5, bb=10, button_seat=0)
    eng.apply_action(0, ActionType.RAISE_TO, 20)
    eng.apply_action(1, ActionType.ALL_IN)  # 30
    eng.apply_action(2, ActionType.CALL)  # 30
    assert eng.current_actor_seat == 0
    legal = eng.legal_actions()
    assert legal.can_raise is True
    assert legal.min_raise_to == 40


def test_22_two_cumulative_incomplete_all_ins_reopen_or_not_per_tda() -> None:
    # 4 players: BTN=0(200), SB=1(24), BB=2(29), UTG=3(200)
    # UTG(3) raises to 20 (+10), BTN(0) calls 20, SB(1) all-in 24 (+4), BB(2) all-in 29 (+5, total +9 < +10)
    # Still short of full +10 increment -> UTG(3) cannot raise
    eng = _start([200, 24, 29, 200], sb=5, bb=10, button_seat=0)
    eng.apply_action(3, ActionType.RAISE_TO, 20)
    eng.apply_action(0, ActionType.CALL)
    eng.apply_action(1, ActionType.ALL_IN)  # 24
    eng.apply_action(2, ActionType.ALL_IN)  # 29
    assert eng.current_actor_seat == 3
    assert eng.legal_actions().can_raise is False


def test_23_player_who_has_not_acted_yet_can_raise_after_incomplete_all_in() -> None:
    # BTN(0) raises to 20, SB(1) all-in 25 (+5), BB(2) HAS NOT ACTED YET -> BB CAN raise!
    eng = _start([200, 25, 200], sb=5, bb=10, button_seat=0)
    eng.apply_action(0, ActionType.RAISE_TO, 20)
    eng.apply_action(1, ActionType.ALL_IN)  # 25
    assert eng.current_actor_seat == 2
    assert eng.legal_actions().can_raise is True
    eng.apply_action(2, ActionType.RAISE_TO, 50)
    assert eng.current_actor_seat == 0
    assert eng.legal_actions().can_raise is True


# ---------------------------------------------------------------------------
# 24-26: Odd Chip Rule (TDA Rule 21 - Clockwise from Button)
# ---------------------------------------------------------------------------


def test_24_odd_chip_awarded_to_first_seat_left_of_button() -> None:
    # 3-handed: BTN=0, SB=1, BB=2; blinds 5/10; p0 folds, p1 calls 10 (wait: pot=20 is even)
    # Make odd pot with blinds 5/10 and p0 folds after SB=5, BB=10, ante=1 -> total pot = 3 + 10 + 10 = 23
    eng = _start(
        [100, 100, 100],
        sb=5,
        bb=10,
        ante=1,
        button_seat=0,
        hole_cards={0: ("2c", "7d"), 1: ("Ah", "2s"), 2: ("Ad", "3s")},
        board=["As", "Kd", "Qh", "Jc", "Ts"],
    )
    eng.apply_action(0, ActionType.FOLD)  # leaves 1 ante dead
    eng.apply_action(1, ActionType.CALL)  # total 10 + 1 ante
    eng.apply_action(2, ActionType.CHECK)
    _check_down(eng)
    # Pot = 23 split between seat 1 (SB, left of BTN=0) and seat 2 (BB). Odd chip -> seat 1!
    assert eng.stacks == {0: 99, 1: 101, 2: 100}
    assert sum(eng.stacks.values()) == 300


def test_25_odd_chip_rotates_with_button_position() -> None:
    # BTN=1 -> left of BTN is seat 2 (SB), then seat 0 (BB)
    eng = _start(
        [100, 100, 100],
        sb=5,
        bb=10,
        ante=1,
        button_seat=1,
        hole_cards={1: ("2c", "7d"), 2: ("Ah", "2s"), 0: ("Ad", "3s")},
        board=["As", "Kd", "Qh", "Jc", "Ts"],
    )
    eng.apply_action(1, ActionType.FOLD)
    eng.apply_action(2, ActionType.CALL)
    eng.apply_action(0, ActionType.CHECK)
    _check_down(eng)
    # Seat 2 is first left of BTN(1) -> gets odd chip
    assert eng.stacks == {0: 100, 1: 99, 2: 101}


def test_26_three_way_odd_chip_remainder_2_distributes_clockwise() -> None:
    # Pot = 3*10 + 2 = 32? Use blinds 5/10, 3 players all call 10, ante=0 -> 30.
    # Use stacks [100, 100, 100], sb=5, bb=11 (odd bb=11) -> all call 11 -> pot = 33 (divisible by 3)
    # Better: 4 players, BTN=0, SB=1, BB=2, UTG=3; blinds 5/10; UTG folds after posting ante=1 -> dead=1
    # Remaining 3 players put 10+1=11 each -> pot = 34; 34 // 3 = 11 rem 1 -> seat 1 gets 12, seats 2&0 get 11
    eng = _start(
        [100, 100, 100, 100],
        sb=5,
        bb=10,
        ante=1,
        button_seat=0,
        hole_cards={
            0: ("2c", "3c"),
            1: ("2d", "3d"),
            2: ("2h", "3h"),
            3: ("7c", "8d"),
        },
        board=["As", "Kd", "Qh", "Jc", "Ts"],
    )
    eng.apply_action(3, ActionType.FOLD)
    eng.apply_action(0, ActionType.CALL)
    eng.apply_action(1, ActionType.CALL)
    eng.apply_action(2, ActionType.CHECK)
    _check_down(eng)
    assert eng.stacks == {0: 100, 1: 101, 2: 100, 3: 99}
    assert sum(eng.stacks.values()) == 400


# ---------------------------------------------------------------------------
# 27-32: Short Blinds All-In, Folding to BB, Min-Raise Enforcement, Illegal Actions
# ---------------------------------------------------------------------------


def test_27_small_blind_all_in_for_less_than_sb() -> None:
    # BTN=0(100), SB=1(3 < sb=5), BB=2(100)
    eng = _start(
        [100, 3, 100],
        sb=5,
        bb=10,
        button_seat=0,
        hole_cards={0: ("Ks", "Kd"), 1: ("As", "Ad"), 2: ("Qs", "Qd")},
        board=["2c", "4h", "7d", "9c", "3s"],
    )
    assert eng.current_bets[1] == 3
    assert eng.stacks[1] == 0
    eng.apply_action(0, ActionType.CALL)
    eng.apply_action(2, ActionType.CHECK)
    _check_down(eng)
    # Main: 3*3=9 -> p1 (AA); Side: 7*2=14 -> p0 (KK)
    assert eng.stacks == {0: 104, 1: 9, 2: 90}
    assert sum(eng.stacks.values()) == 203


def test_28_big_blind_all_in_for_less_than_bb() -> None:
    # BTN=0(100), SB=1(100), BB=2(6 < bb=10)
    eng = _start(
        [100, 100, 6],
        sb=5,
        bb=10,
        button_seat=0,
        hole_cards={0: ("Ks", "Kd"), 1: ("Qs", "Qd"), 2: ("As", "Ad")},
        board=["2c", "4h", "7d", "9c", "3s"],
    )
    assert eng.current_bets[2] == 6
    assert eng.stacks[2] == 0
    # Calling still requires full BB=10 or min bet=10? Verify engine handles legally and conserves chips
    eng.apply_action(0, ActionType.CALL)
    eng.apply_action(1, ActionType.CALL)
    _check_down(eng)
    assert sum(eng.stacks.values()) == 206
    assert eng.stacks[2] == 18  # 6*3 main pot


def test_29_walk_in_big_blind_wins_without_flop() -> None:
    eng = _start([100, 100, 100], sb=5, bb=10, button_seat=0)
    eng.apply_action(0, ActionType.FOLD)
    eng.apply_action(1, ActionType.FOLD)
    assert eng.is_hand_ended
    assert eng.street.value == "preflop"
    assert eng.stacks == {0: 100, 1: 95, 2: 105}


def test_30_postflop_bet_below_min_bet_rejected() -> None:
    eng = _start([200, 200], sb=5, bb=10, button_seat=0)
    eng.apply_action(0, ActionType.CALL)
    eng.apply_action(1, ActionType.CHECK)
    assert eng.street.value == "flop"
    with pytest.raises(ValueError):
        eng.apply_action(1, ActionType.BET, 5)  # min_bet is 10
    eng.apply_action(1, ActionType.BET, 10)
    assert eng.current_bets[1] == 10


def test_31_out_of_turn_action_rejected() -> None:
    eng = _start([100, 100, 100], sb=5, bb=10, button_seat=0)
    assert eng.current_actor_seat == 0
    with pytest.raises(ValueError):
        eng.apply_action(1, ActionType.CALL)


def test_32_check_when_facing_bet_rejected() -> None:
    eng = _start([100, 100], sb=5, bb=10, button_seat=0)
    assert eng.current_actor_seat == 0
    with pytest.raises(ValueError):
        eng.apply_action(0, ActionType.CHECK)


def test_33_fold_when_check_is_free_rejected() -> None:
    eng = _start([100, 100], sb=5, bb=10, button_seat=0)
    eng.apply_action(0, ActionType.CALL)
    # BB can check for free -> folding must be rejected
    assert eng.current_actor_seat == 1
    assert eng.legal_actions().can_check is True
    assert eng.legal_actions().can_fold is False
    with pytest.raises(ValueError):
        eng.apply_action(1, ActionType.FOLD)
