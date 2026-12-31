"""Deterministic hand evaluation, equity calculation, and kid-friendly probability breakdowns."""

from __future__ import annotations

import random
from itertools import combinations
from typing import Sequence

from pokerkit import Card, Deck, StandardHighHand
from pydantic import BaseModel, Field

_ALL_CARDS: tuple[str, ...] = tuple(
    f"{r}{s}" for r in "23456789TJQKA" for s in "cdhs"
)
_SUIT_ZH = {"s": "黑桃♠", "h": "红桃♥", "d": "方块♦", "c": "梅花♣"}

_HAND_CATEGORY_ZH: dict[str, str] = {
    "High card": "高牌",
    "One pair": "一对",
    "Two pair": "两对",
    "Three of a kind": "三条",
    "Straight": "顺子",
    "Flush": "同花",
    "Full house": "葫芦",
    "Four of a kind": "四条",
    "Straight flush": "同花顺",
}


class EvaluatedHand(BaseModel):
    rank_value: int
    en_name: str
    zh_name: str
    best_five: list[str]


class SocraticStep(BaseModel):
    step: int
    question: str
    reveal_hint: str


class ProbabilityBreakdown(BaseModel):
    street: str
    hero_hole: tuple[str, str]
    board: list[str]
    hero_hand_zh: str
    unseen_cards_count: int
    outs_count: int
    outs_cards: list[str]
    outs_groups: dict[str, list[str]] = Field(default_factory=dict)
    exact_equity_pct: float
    rule_of_2_and_4_pct: float
    call_amount: int
    pot_before: int
    pot_after_call: int
    pot_odds_pct: float
    pot_odds_ratio_text: str
    is_profitable_call: bool
    is_bad_call: bool
    socratic_steps: list[SocraticStep]
    feynman_prompt: str


def _parse_cards(cards: Sequence[str]) -> list[Card]:
    return list(Card.parse("".join(cards)))


def _eval_pk_hand(hole: Sequence[str], board: Sequence[str]) -> StandardHighHand:
    hole_cards = _parse_cards(hole)
    board_cards = _parse_cards(board)
    return StandardHighHand.from_game(hole_cards, board_cards)


def evaluate_hand(hole_cards: Sequence[str], board_cards: Sequence[str]) -> EvaluatedHand:
    """Evaluate 5-7 card Texas Hold'em hand deterministically using pokerkit."""
    if len(hole_cards) != 2:
        raise ValueError(f"Expected 2 hole cards, got {len(hole_cards)}")
    if len(board_cards) < 3 or len(board_cards) > 5:
        raise ValueError(f"Expected 3-5 board cards, got {len(board_cards)}")

    hand = _eval_pk_hand(hole_cards, board_cards)
    label = hand.entry.label.value
    zh_name = _HAND_CATEGORY_ZH.get(label, label)
    best_five = [f"{c.rank.value}{c.suit.value}" for c in hand.cards]
    # Royal flush distinction for kids
    if label == "Straight flush" and any(c.startswith("A") for c in best_five) and any(
        c.startswith("K") for c in best_five
    ):
        zh_name = "皇家同花顺"
    return EvaluatedHand(
        rank_value=hand.entry.index,
        en_name=label,
        zh_name=zh_name,
        best_five=best_five,
    )


def calculate_deterministic_equity(
    hole_cards_list: Sequence[tuple[str, str]],
    board_cards: Sequence[str],
    *,
    seed: int = 42,
    samples: int = 2000,
) -> list[float]:
    """Compute exact (turn/river) or fixed-seed Monte Carlo (preflop/flop) equity."""
    n_players = len(hole_cards_list)
    if n_players == 0:
        return []
    if n_players == 1:
        return [1.0]

    board = list(board_cards)
    used: set[str] = set(board)
    parsed_holes: list[list[Card]] = []
    for h in hole_cards_list:
        used.update(h)
        parsed_holes.append(_parse_cards(h))

    parsed_board = _parse_cards(board)
    remaining = [c for c in Deck.STANDARD if f"{c.rank.value}{c.suit.value}" not in used]
    cards_needed = 5 - len(board)

    wins = [0.0] * n_players
    total_runs = 0

    def _score_board(full_board: list[Card]) -> None:
        nonlocal total_runs
        hands = [StandardHighHand.from_game(h, full_board) for h in parsed_holes]
        best = max(hands)
        winners = [i for i, h in enumerate(hands) if h == best]
        share = 1.0 / len(winners)
        for w in winners:
            wins[w] += share
        total_runs += 1

    if cards_needed == 0:
        _score_board(parsed_board)
    elif cards_needed == 1:
        # Turn -> River: exact enumeration (<= 44 cards)
        for c in remaining:
            _score_board(parsed_board + [c])
    elif cards_needed == 2 and samples >= len(remaining) * (len(remaining) - 1) // 2:
        # Exact flop enumeration if sample budget covers all combinations
        for c1, c2 in combinations(remaining, 2):
            _score_board(parsed_board + [c1, c2])
    else:
        rng = random.Random(seed)
        for _ in range(samples):
            drawn = rng.sample(remaining, cards_needed)
            _score_board(parsed_board + drawn)

    return [w / total_runs for w in wins]


def check_bad_call(
    *,
    call_amount: int,
    pot_before: int,
    equity_pct: float,
    threshold: float = 0.15,
) -> tuple[bool, float]:
    """Return (is_bad_call, call_odds_pct) using PRD rule: call_odds > equity + 0.15."""
    if call_amount <= 0:
        return False, 0.0
    pot_after = pot_before + call_amount
    call_odds = call_amount / pot_after if pot_after > 0 else 1.0
    return (call_odds > equity_pct + threshold), call_odds


def _classify_out_label(card_str: str, hand_zh: str, hero_hole: tuple[str, str], board: Sequence[str]) -> str:
    suit = card_str[1]
    hero_suits = [c[1] for c in hero_hole] + [c[1] for c in board]
    if hand_zh in ("同花", "同花顺", "皇家同花顺") and hero_suits.count(suit) >= 4:
        return f"凑成{_SUIT_ZH[suit]}同花"
    if hand_zh == "顺子":
        return "凑成顺子"
    return f"升级为{hand_zh}"


def build_probability_breakdown(
    *,
    hero_hole: tuple[str, str],
    board: Sequence[str],
    call_amount: int,
    pot_before: int,
    opponent_holes: Sequence[tuple[str, str]] | None = None,
    seed: int = 42,
    samples: int = 2000,
) -> ProbabilityBreakdown:
    """Build a transparent, kid-friendly probability breakdown with Socratic & Feynman prompts."""
    board_list = list(board)
    street_map = {0: "preflop", 3: "flop", 4: "turn", 5: "river"}
    street = street_map.get(len(board_list), "preflop")

    used: set[str] = set(hero_hole) | set(board_list)
    opps = list(opponent_holes) if opponent_holes else []
    for opp in opps:
        used.update(opp)
    remaining_strs = [c for c in _ALL_CARDS if c not in used]
    unseen_count = len(remaining_strs)

    hero_hand_zh = (
        evaluate_hand(hero_hole, board_list).zh_name if len(board_list) >= 3 else "起手两张牌"
    )

    # Calculate exact/deterministic equity
    if opps:
        equities = calculate_deterministic_equity(
            [hero_hole, *opps], board_list, seed=seed, samples=samples
        )
        exact_equity = equities[0]
    else:
        # Against an unknown single random opponent when opponent cards are hidden
        rng = random.Random(seed)
        rem_cards = _parse_cards(remaining_strs)
        hero_parsed = _parse_cards(hero_hole)
        board_parsed = _parse_cards(board_list)
        cards_needed = 5 - len(board_list)
        wins = 0.0
        for _ in range(samples):
            drawn = rng.sample(rem_cards, 2 + cards_needed)
            opp_h = drawn[:2]
            runout = board_parsed + drawn[2:]
            h_val = StandardHighHand.from_game(hero_parsed, runout)
            o_val = StandardHighHand.from_game(opp_h, runout)
            if h_val > o_val:
                wins += 1.0
            elif h_val == o_val:
                wins += 0.5
        exact_equity = wins / samples

    # Identify exact next-card outs (cards that improve hero to win/tie against known opps,
    # or improve hand category to strong pair+/straight/flush when opps are unknown)
    outs_cards: list[str] = []
    outs_groups: dict[str, list[str]] = {}

    if len(board_list) in (3, 4):
        if opps:
            hero_now = _eval_pk_hand(hero_hole, board_list)
            best_opp_now = max(_eval_pk_hand(o, board_list) for o in opps)
            hero_currently_ahead = hero_now > best_opp_now
            for c in remaining_strs:
                next_board = board_list + [c]
                h_next = _eval_pk_hand(hero_hole, next_board)
                opp_next = max(_eval_pk_hand(o, next_board) for o in opps)
                if (not hero_currently_ahead and h_next > opp_next) or (
                    hero_currently_ahead and h_next > hero_now and h_next > opp_next
                ):
                    outs_cards.append(c)
                    zh = evaluate_hand(hero_hole, next_board).zh_name
                    grp = _classify_out_label(c, zh, hero_hole, board_list)
                    outs_groups.setdefault(grp, []).append(c)
        else:
            hero_now_eval = evaluate_hand(hero_hole, board_list)
            for c in remaining_strs:
                next_board = board_list + [c]
                h_next_eval = evaluate_hand(hero_hole, next_board)
                if h_next_eval.zh_name != hero_now_eval.zh_name and h_next_eval.rank_value > hero_now_eval.rank_value:
                    outs_cards.append(c)
                    grp = _classify_out_label(c, h_next_eval.zh_name, hero_hole, board_list)
                    outs_groups.setdefault(grp, []).append(c)

    outs_count = len(outs_cards)
    if street == "turn":
        rule_24 = min(1.0, outs_count * 0.02)
    elif street == "flop":
        rule_24 = min(1.0, outs_count * 0.04)
    else:
        rule_24 = exact_equity

    pot_after = pot_before + max(0, call_amount)
    is_bad, pot_odds = check_bad_call(
        call_amount=call_amount, pot_before=pot_before, equity_pct=exact_equity
    )
    if call_amount > 0:
        times_needed = pot_after / call_amount
        ratio_text = f"投入 {call_amount} 颗能量豆去抢总共 {pot_after} 颗豆，约每 {times_needed:.1f} 次赢 1 次（{pot_odds*100:.0f}%）就回本"
    else:
        ratio_text = "现在免费看牌，不用额外花能量豆"

    is_profitable = exact_equity >= pot_odds

    # Socratic 3-step guiding prompts (no spoon-feeding answer first!)
    multiplier_label = "×2（还剩1张牌）" if street == "turn" else "×4（还剩2张牌）"
    socratic_steps = [
        SocraticStep(
            step=1,
            question=f"先数救命牌：牌堆外面还剩 {unseen_count} 张未知牌，你觉得有几张牌一发出来就能帮你反超或凑成大牌？",
            reveal_hint=f"一共有 {outs_count} 张救命牌："
            + (
                "；".join(f"{k}（{len(v)}张）" for k, v in outs_groups.items())
                if outs_groups
                else "当前暂未发现明显反超补牌"
            ),
        ),
        SocraticStep(
            step=2,
            question=f"心算翻盘机会：用『二四法则』把救命牌张数 {multiplier_label}，大约是几成机会？",
            reveal_hint=f"心算估算约 {rule_24*100:.0f}%，电脑精确算出来是 {exact_equity*100:.1f}%。",
        ),
        SocraticStep(
            step=3,
            question=f"算算划不划算：{ratio_text}。对比你刚才算的翻盘机会，你觉得这笔交易值不值？",
            reveal_hint=(
                f"你的机会（{exact_equity*100:.1f}%）大于等于回本线（{pot_odds*100:.1f}%），长期看是划算的！"
                if is_profitable
                else f"你的机会（{exact_equity*100:.1f}%）低于回本线（{pot_odds*100:.1f}%），硬跟长期会亏能量豆哦。"
            ),
        ),
    ]

    feynman_prompt = (
        f"跟注小熊没搞懂这手牌该不该花 {call_amount} 颗能量豆去抢 {pot_after} 颗豆的底池。"
        f"你能当一次小老师，用 1 句话教教小熊：这里大约有几成机会，为什么划算或不划算吗？"
    )

    return ProbabilityBreakdown(
        street=street,
        hero_hole=hero_hole,
        board=board_list,
        hero_hand_zh=hero_hand_zh,
        unseen_cards_count=unseen_count,
        outs_count=outs_count,
        outs_cards=outs_cards,
        outs_groups=outs_groups,
        exact_equity_pct=exact_equity,
        rule_of_2_and_4_pct=rule_24,
        call_amount=call_amount,
        pot_before=pot_before,
        pot_after_call=pot_after,
        pot_odds_pct=pot_odds,
        pot_odds_ratio_text=ratio_text,
        is_profitable_call=is_profitable,
        is_bad_call=is_bad,
        socratic_steps=socratic_steps,
        feynman_prompt=feynman_prompt,
    )
