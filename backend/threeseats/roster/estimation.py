"""Deterministic mental-model equity estimation & expectation-gap calibration helpers."""

from __future__ import annotations

from typing import Any

from .drills import combo_strength_tier, hole_cards_to_combo

_RANK_VALUES: dict[str, int] = {r: idx + 2 for idx, r in enumerate("23456789TJQKA")}

CALIBRATION_BUCKETS: list[dict[str, Any]] = [
    {"id": "weak", "label": "<40% 弱势", "midpoint": 32.0, "min": 0.0, "max": 40.0},
    {"id": "coinflip", "label": "40%–55% 五五开", "midpoint": 48.0, "min": 40.0, "max": 55.0},
    {"id": "favored", "label": "55%–70% 占优", "midpoint": 62.0, "min": 55.0, "max": 70.0},
    {"id": "strong", "label": ">70% 强势", "midpoint": 78.0, "min": 70.0, "max": 100.0},
]

_TIER_LABELS: dict[str, str] = {
    "gold": "第 1 档 · 顶级起手牌",
    "emerald": "第 2 档 · 强力起手牌",
    "sky": "第 3 档 · 可玩潜力牌",
    "slate": "第 4–5 档 · 边缘/弱起手牌",
}


def bucket_for_equity(actual_pct: float) -> dict[str, Any]:
    """Map a percentage in [0, 100] to its calibration bucket."""
    if actual_pct < 40.0:
        return CALIBRATION_BUCKETS[0]
    if actual_pct < 55.0:
        return CALIBRATION_BUCKETS[1]
    if actual_pct < 70.0:
        return CALIBRATION_BUCKETS[2]
    return CALIBRATION_BUCKETS[3]


def grade_expectation_gap(estimated_pct: float, actual_pct: float) -> dict[str, Any]:
    """Score the signed expectation gap (estimated - actual) for calibration coaching."""
    est = round(float(estimated_pct), 1)
    act = round(float(actual_pct), 1)
    gap = round(est - act, 1)
    abs_gap = round(abs(gap), 1)

    if abs_gap <= 5.0:
        grade = "bullseye"
        badge = "🎯 神准直觉"
        feedback = f"误差只有 {abs_gap:.1f}%！你的胜率直觉和电脑算的几乎一模一样！"
    elif abs_gap <= 12.0:
        grade = "close"
        badge = "👍 非常接近"
        direction = "高" if gap > 0 else "低"
        feedback = f"只比电脑算的{direction}了 {abs_gap:.1f}%，已经抓住了大致强弱档位！"
    elif gap > 12.0:
        grade = "overestimated"
        badge = "📈 偏乐观高估"
        feedback = f"你高估了 {abs_gap:.1f}%！小心别把看起来好看的牌想得太稳哦。"
    else:
        grade = "underestimated"
        badge = "📉 偏保守低估"
        feedback = f"你低估了 {abs_gap:.1f}%！这手牌其实比你想象的更抗打/更有优势。"

    return {
        "estimated_pct": est,
        "actual_pct": act,
        "gap_pct": gap,
        "abs_gap_pct": abs_gap,
        "grade": grade,
        "badge": badge,
        "feedback": feedback,
    }


def _card_rank_val(card: str) -> int:
    return _RANK_VALUES[card[0].upper()]


def _is_suited(hole: tuple[str, str]) -> bool:
    return hole[0][1].lower() == hole[1][1].lower()


def _is_pair(hole: tuple[str, str]) -> bool:
    return _card_rank_val(hole[0]) == _card_rank_val(hole[1])


def _sorted_ranks(hole: tuple[str, str]) -> tuple[int, int]:
    r1, r2 = _card_rank_val(hole[0]), _card_rank_val(hole[1])
    return (r1, r2) if r1 >= r2 else (r2, r1)


def classify_preflop_matchup(
    hero_hole: tuple[str, str], opp_hole: tuple[str, str]
) -> dict[str, Any]:
    """Classify two preflop hands into one of the 5 classic mental-model matchups."""
    h_hi, h_lo = _sorted_ranks(hero_hole)
    o_hi, o_lo = _sorted_ranks(opp_hole)
    h_pair = _is_pair(hero_hole)
    o_pair = _is_pair(opp_hole)
    h_suited = _is_suited(hero_hole)
    o_suited = _is_suited(opp_hole)
    hero_combo = hole_cards_to_combo(*hero_hole)
    opp_combo = hole_cards_to_combo(*opp_hole)

    # 1. Pair vs Pair (80:20)
    if h_pair and o_pair:
        if h_hi > o_hi:
            return {
                "pattern_id": "higher_pair",
                "rule_name": "大对子 vs 小对子（80:20）",
                "mental_estimate_pct": 80.0,
                "mental_formula": "口诀约 80% : 20%（4 比 1 领先）",
                "explanation": f"{hero_combo} 压制 {opp_combo}，小对子基本只能盼着翻出另外 2 张同点数逆袭。",
            }
        if h_hi < o_hi:
            return {
                "pattern_id": "lower_pair",
                "rule_name": "小对子 vs 大对子（20:80）",
                "mental_estimate_pct": 20.0,
                "mental_formula": "口诀约 20% : 80%（明显落后）",
                "explanation": f"{hero_combo} 被 {opp_combo} 压住，主要指望击中剩余 2 张暗三条才能翻盘。",
            }
        return {
            "pattern_id": "equal_pair",
            "rule_name": "同大小对子撞车（50:50）",
            "mental_estimate_pct": 50.0,
            "mental_formula": "口诀约 50% : 50%（大概率平分）",
            "explanation": f"两边都是 {hero_combo}，大多情况平分底池，只小心对手凑出同花。",
        }

    # 2. Pair vs Two Non-Pair Cards
    if h_pair and not o_pair:
        overs = sum(1 for r in (o_hi, o_lo) if r > h_hi)
        if overs == 2:
            est = 53.0 if o_suited else 55.0
            return {
                "pattern_id": "pair_vs_two_overcards",
                "rule_name": "对子 vs 两高牌（经典跑马 55:45）",
                "mental_estimate_pct": est,
                "mental_formula": f"口诀约 {est:.0f}% : {100-est:.0f}%（近似抛硬币）",
                "explanation": f"{hero_combo} 对上两张高牌 {opp_combo}，对手有 6 张高牌配对机会，属于经典五五开偏一点。",
            }
        if overs == 1:
            return {
                "pattern_id": "pair_vs_one_over",
                "rule_name": "对子 vs 一高一低（70:30）",
                "mental_estimate_pct": 70.0,
                "mental_formula": "口诀约 70% : 30%（明显占优）",
                "explanation": f"{opp_combo} 只有 1 张高牌压过 {hero_combo}，救命高牌减半，对子约 7 成胜算。",
            }
        return {
            "pattern_id": "pair_vs_two_unders",
            "rule_name": "大对子 vs 两张小牌（82:18）",
            "mental_estimate_pct": 82.0,
            "mental_formula": "口诀约 82% : 18%（大幅领先）",
            "explanation": f"{hero_combo} 两张都压过 {opp_combo}，对手得靠凑两对、三条或顺花才能翻盘。",
        }

    if o_pair and not h_pair:
        overs = sum(1 for r in (h_hi, h_lo) if r > o_hi)
        if overs == 2:
            est = 47.0 if h_suited else 45.0
            return {
                "pattern_id": "two_overcards_vs_pair",
                "rule_name": "两高牌 vs 对子（经典跑马 45:55）",
                "mental_estimate_pct": est,
                "mental_formula": f"口诀约 {est:.0f}% : {100-est:.0f}%（近似抛硬币）",
                "explanation": f"{hero_combo} 两张牌都比 {opp_combo} 大，有 6 张配对救命牌，几乎是五五开跑马。",
            }
        if overs == 1:
            return {
                "pattern_id": "one_over_vs_pair",
                "rule_name": "一高一低 vs 对子（30:70）",
                "mental_estimate_pct": 30.0,
                "mental_formula": "口诀约 30% : 70%（落后需要中大牌）",
                "explanation": f"{hero_combo} 只有 1 张高牌高于 {opp_combo}，救命高牌少了一半。",
            }
        return {
            "pattern_id": "two_unders_vs_pair",
            "rule_name": "两张小牌 vs 大对子（18:82）",
            "mental_estimate_pct": 18.0,
            "mental_formula": "口诀约 18% : 82%（大幅落后）",
            "explanation": f"{hero_combo} 被 {opp_combo} 完全压制，只能指望顺子、同花或两对奇迹。",
        }

    # 3. Identical non-pair ranks (e.g. AKo vs AKo, AKs vs AKo, QJs vs QJo) -> ~50:50
    shared = {h_hi, h_lo} & {o_hi, o_lo}
    if len(shared) == 2:
        if h_suited and not o_suited:
            return {
                "pattern_id": "equal_nonpair_suited_edge",
                "rule_name": "同点数撞车（同花微优 ~52.5:47.5）",
                "mental_estimate_pct": 52.5,
                "mental_formula": "口诀约 52.5% : 47.5%（大概率平分，同花略占优势）",
                "explanation": f"{hero_combo} 与 {opp_combo} 点数完全相同，大概率平分底池，但你的同花带来约 2.5% 的微弱优势。",
            }
        if o_suited and not h_suited:
            return {
                "pattern_id": "equal_nonpair_offsuit_edge",
                "rule_name": "同点数撞车（对手同花微优 ~47.5:52.5）",
                "mental_estimate_pct": 47.5,
                "mental_formula": "口诀约 47.5% : 52.5%（大概率平分，小心对手同花）",
                "explanation": f"{hero_combo} 与 {opp_combo} 点数完全相同，大概率平分底池，但对手同花带来约 2.5% 的微弱优势。",
            }
        return {
            "pattern_id": "equal_nonpair",
            "rule_name": "同点数撞车（50:50 平分）",
            "mental_estimate_pct": 50.0,
            "mental_formula": "口诀约 50% : 50%（大概率平分底池）",
            "explanation": f"{hero_combo} 与 {opp_combo} 点数完全相同，双方胜算几乎持平，大概率平分底池。",
        }

    # 4. Dominated High Card (shared rank, kicker decides -> 70:30)
    if len(shared) == 1:
        shared_r = next(iter(shared))
        h_kicker = h_lo if h_hi == shared_r else h_hi
        o_kicker = o_lo if o_hi == shared_r else o_hi
        if h_kicker > o_kicker:
            est = 73.0 if h_suited and not o_suited else (67.0 if o_suited and not h_suited else 70.0)
            return {
                "pattern_id": "dominating_kicker",
                "rule_name": "大牌压制小牌（70:30 踢脚压制）",
                "mental_estimate_pct": est,
                "mental_formula": f"口诀约 {est:.0f}% : {100-est:.0f}%（踢脚占优）",
                "explanation": f"{hero_combo} 和 {opp_combo} 共用一张大牌，你的另一张更高，就像 3 比 1 压制。",
            }
        if h_kicker < o_kicker:
            est = 33.0 if h_suited and not o_suited else (27.0 if o_suited and not h_suited else 30.0)
            return {
                "pattern_id": "dominated_kicker",
                "rule_name": "小牌被压制（30:70 踢脚吃亏）",
                "mental_estimate_pct": est,
                "mental_formula": f"口诀约 {est:.0f}% : {100-est:.0f}%（小心被压制）",
                "explanation": f"{hero_combo} 和 {opp_combo} 共用一张大牌，但你的踢脚更小，翻出共同大牌反而常输。",
            }

    # 4. Two Overcards vs Two Undercards (60:40)
    if h_lo > o_hi:
        est = 62.0 if h_suited and not o_suited else (57.0 if o_suited and not h_suited else 60.0)
        return {
            "pattern_id": "two_overs_vs_two_unders",
            "rule_name": "两高牌 vs 两低牌（60:40）",
            "mental_estimate_pct": est,
            "mental_formula": f"口诀约 {est:.0f}% : {100-est:.0f}%（高牌领先但没想象悬殊）",
            "explanation": f"{hero_combo} 两张都比 {opp_combo} 大，但小牌（尤其同花连张）依然有约 4 成翻盘力。",
        }
    if o_lo > h_hi:
        est = 43.0 if h_suited and not o_suited else (38.0 if o_suited and not h_suited else 40.0)
        return {
            "pattern_id": "two_unders_vs_two_overs",
            "rule_name": "两低牌 vs 两高牌（40:60）",
            "mental_estimate_pct": est,
            "mental_formula": f"口诀约 {est:.0f}% : {100-est:.0f}%（落后但有韧性）",
            "explanation": f"{hero_combo} 虽然两张都较小，但对手也没有对子，依然有约 4 成翻盘机会。",
        }

    # 5. Interleaved non-pairs (~55:45 / ~45:55)
    bonus = (3.0 if h_suited else 0.0) - (3.0 if o_suited else 0.0)
    if (h_hi, h_lo) > (o_hi, o_lo):
        est = round(min(64.0, max(48.0, 55.0 + bonus)), 1)
        return {
            "pattern_id": "interleaved_ahead",
            "rule_name": "高低交错牌（高牌略占优 ~55:45）",
            "mental_estimate_pct": est,
            "mental_formula": f"估算约 {est:.0f}% : {100-est:.0f}%（同花加分约 +3%）",
            "explanation": f"{hero_combo} 与 {opp_combo} 高低穿插，最高牌略占优势，接近五五开到六四开。",
        }
    est = round(min(52.0, max(36.0, 45.0 + bonus)), 1)
    return {
        "pattern_id": "interleaved_behind",
        "rule_name": "高低交错牌（略处下风 ~45:55）",
        "mental_estimate_pct": est,
        "mental_formula": f"估算约 {est:.0f}% : {100-est:.0f}%（同花加分约 +3%）",
        "explanation": f"{hero_combo} 与 {opp_combo} 高低穿插，最高牌略低一点，仍接近五五开。",
    }


def _anchor_base_estimate(hero_hole: tuple[str, str]) -> tuple[str, float, str]:
    """Return (rule_name, base_pct_vs_random_hu, formula_detail) using the 5-tier anchors."""
    hi, lo = _sorted_ranks(hero_hole)
    suited = _is_suited(hero_hole)
    gap = hi - lo

    if _is_pair(hero_hole):
        # Pairs span 50% (22) up to 85% (AA)
        pair_map = {
            14: 85.0,
            13: 82.0,
            12: 80.0,
            11: 77.0,
            10: 75.0,
            9: 72.0,
            8: 69.0,
            7: 66.0,
            6: 63.0,
            5: 60.0,
            4: 57.0,
            3: 54.0,
            2: 50.0,
        }
        pct = pair_map[hi]
        if hi >= 12:
            name = "第 1 档 · 顶级大对子（80%–85%）"
        elif hi >= 7:
            name = "第 2 档 · 中等对子（66%–77%）"
        else:
            name = "第 3 档 · 小对子（50%–63%）"
        return name, pct, f"单挑随机对手锚点 ≈ {pct:.0f}%"

    # Non-pair baseline from card ranks + suited (+3%) + connected (+2%)
    raw_base = 30.0 + (hi - 6) * 2.8 + (lo - 5) * 1.4
    raw_base = max(32.0, min(63.5, raw_base))
    suited_bonus = 3.0 if suited else 0.0
    conn_bonus = 2.0 if gap == 1 else (1.0 if gap == 2 else 0.0)
    est = round(max(32.0, min(68.0, raw_base + suited_bonus + conn_bonus)), 1)

    parts = [f"基础牌力约 {raw_base:.0f}%"]
    if suited_bonus:
        parts.append("同花 +3%")
    if conn_bonus:
        parts.append(f"连张 +{conn_bonus:.0f}%")
    formula = " + ".join(parts) + f" ≈ {est:.0f}%"

    if est >= 60.0:
        name = "第 2 档 · 强高牌组合（60%–68%）"
    elif est >= 52.0:
        name = "第 3 档 · 潜力高牌/同花连张（52%–60%）"
    elif est >= 42.0:
        name = "第 4 档 · 边缘牌（42%–52%）"
    else:
        name = "第 5 档 · 弱杂色散牌（<42%）"
    return name, est, formula


def estimate_preflop_mental_model(
    hero_hole: tuple[str, str],
    *,
    opponent_holes: list[tuple[str, str]] | None = None,
    active_opponents: int = 1,
) -> dict[str, Any]:
    """Build a human-friendly preflop mental estimation breakdown."""
    combo = hole_cards_to_combo(*hero_hole)
    tier = combo_strength_tier(combo)
    tier_label = _TIER_LABELS.get(tier, "起手牌分级")
    opps_n = max(1, int(active_opponents))

    if opponent_holes and len(opponent_holes) >= 1:
        # Rank visible opponents by simple pair/high-card strength to highlight the toughest threat
        def _strength_key(h: tuple[str, str]) -> tuple[int, int, int]:
            hi, lo = _sorted_ranks(h)
            return (1 if _is_pair(h) else 0, hi, lo)

        toughest = max(opponent_holes, key=_strength_key)
        matchup = classify_preflop_matchup(hero_hole, toughest)
        if len(opponent_holes) == 1:
            mode = "matchup"
            multiway_est = matchup["mental_estimate_pct"]
            multiway_note = matchup["explanation"]
        else:
            mode = "matchup_multiway"
            baseline = 100.0 / (len(opponent_holes) + 1)
            adv = matchup["mental_estimate_pct"] - 50.0
            multiway_est = round(max(12.0, min(80.0, baseline + adv * 0.65)), 1)
            multiway_note = (
                f"场上还有 {len(opponent_holes)} 位亮牌对手，以上口诀是针对最强对手 "
                f"{hole_cards_to_combo(*toughest)} 的单挑估法；多人底池需再打折（粗估约 {multiway_est:.0f}%）。"
            )
        return {
            "mode": mode,
            "combo": combo,
            "tier": tier,
            "tier_label": tier_label,
            "rule_name": matchup["rule_name"],
            "mental_formula": matchup["mental_formula"],
            "mental_estimate_pct": matchup["mental_estimate_pct"],
            "active_opponents": len(opponent_holes),
            "multiway_est_pct": multiway_est,
            "multiway_note": multiway_note,
            "calibration_buckets": CALIBRATION_BUCKETS,
        }

    # Dark-card mode: 5-tier anchors + suited/connected adjustments + multiway discount
    rule_name, hu_est, formula = _anchor_base_estimate(hero_hole)
    if opps_n >= 2:
        baseline = 100.0 / (opps_n + 1)
        # Heuristic: each extra opponent cuts the advantage over fair share by ~1/3
        discount_factor = (2.0 / 3.0) ** (opps_n - 1)
        multiway_est = round(
            max(12.0, min(85.0, baseline + (hu_est - 50.0) * discount_factor)),
            1,
        )
        multiway_note = (
            f"当前还有 {opps_n} 位未弃牌对手。电脑显示的是单挑随机对手参考值；"
            f"按多人折价粗估约为 {multiway_est:.0f}%（若有人主动加注，对方牌更强，还要再扣 5%–15%）。"
        )
    else:
        multiway_est = hu_est
        multiway_note = (
            "当前是单挑局面（对 1 位对手）。若对方已经主动加注，说明对方手里牌偏强，实际胜算要再扣 5%–15%。"
        )

    return {
        "mode": "anchors",
        "combo": combo,
        "tier": tier,
        "tier_label": tier_label,
        "rule_name": rule_name,
        "mental_formula": formula,
        "mental_estimate_pct": hu_est,
        "active_opponents": opps_n,
        "multiway_est_pct": multiway_est,
        "multiway_note": multiway_note,
        "calibration_buckets": CALIBRATION_BUCKETS,
    }


def build_postflop_mental_model(
    street: str,
    *,
    outs_count: int,
    exact_equity_pct: float,
    rule_of_2_and_4_pct: float,
    hero_hand_zh: str,
) -> dict[str, Any]:
    """Build a postflop mental estimation wrapper aligned with the Rule of 2 and 4."""
    exact_pct = round(exact_equity_pct * 100.0, 1)
    rule_pct = round(rule_of_2_and_4_pct * 100.0, 1)
    if street == "flop":
        rule_name = "翻牌圈二四法则（×4）"
        formula = f"救命牌 {outs_count} 张 × 4 ≈ {rule_pct:.0f}%"
        note = f"翻牌圈后面还要发 2 张公牌，用救命牌张数 × 4 快速心算，再对比电脑精确模拟 {exact_pct:.1f}%。"
        est = rule_pct if outs_count > 0 else exact_pct
    elif street == "turn":
        rule_name = "转牌圈二四法则（×2）"
        formula = f"救命牌 {outs_count} 张 × 2 ≈ {rule_pct:.0f}%"
        note = f"转牌圈只剩最后 1 张河牌，用救命牌张数 × 2 快速心算，再对比电脑精确模拟 {exact_pct:.1f}%。"
        est = rule_pct if outs_count > 0 else exact_pct
    else:
        rule_name = "河牌圈摊牌牌力估判"
        formula = f"已成「{hero_hand_zh}」，不再有救命牌"
        note = f"河牌圈牌面已定型，凭对手下注动作估自己领先概率，再对比电脑参考胜算 {exact_pct:.1f}%。"
        est = exact_pct

    return {
        "mode": "postflop",
        "rule_name": rule_name,
        "mental_formula": formula,
        "mental_estimate_pct": est,
        "multiway_note": note,
        "calibration_buckets": CALIBRATION_BUCKETS,
    }
