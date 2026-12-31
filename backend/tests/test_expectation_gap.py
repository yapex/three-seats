"""Tests for end-to-end expectation-gap calibration (anchors, matchups, persistence, coach context, drills)."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from threeseats.config import Settings
from threeseats.db.store import GuardrailConfig, ThreeSeatsStore
from threeseats.roster.estimation import (
    classify_preflop_matchup,
    estimate_preflop_mental_model,
    grade_expectation_gap,
)
from threeseats.server.app import create_app


def _setup_client(tmp_path: Path) -> tuple[TestClient, ThreeSeatsStore]:
    app = create_app(settings=Settings(data_dir=tmp_path / "exp_gap_state"))
    store: ThreeSeatsStore = app.state.store
    for uid in ("kid1", "kid2"):
        store.set_guardrails(uid, GuardrailConfig(enabled=True, curfew_start_hour=0, curfew_end_hour=0, daily_hands=40))
    client = TestClient(app)
    assert client.post("/api/auth/bind", json={"user_id": "kid1"}).status_code == 200
    return client, store


def test_preflop_mental_model_anchors_and_five_classic_matchups() -> None:
    # 1. Five classic preflop matchups
    m_pair = classify_preflop_matchup(("As", "Ah"), ("Kd", "Kc"))
    assert m_pair["pattern_id"] == "higher_pair"
    assert m_pair["mental_estimate_pct"] == 80.0

    m_flip = classify_preflop_matchup(("8s", "8h"), ("Ac", "Kd"))
    assert m_flip["pattern_id"] == "pair_vs_two_overcards"
    assert m_flip["mental_estimate_pct"] == 55.0

    m_dom = classify_preflop_matchup(("As", "Ks"), ("Ad", "Qc"))
    assert m_dom["pattern_id"] == "dominating_kicker"
    assert m_dom["mental_estimate_pct"] >= 67.0

    m_one_over = classify_preflop_matchup(("Jh", "Jd"), ("As", "8c"))
    assert m_one_over["pattern_id"] == "pair_vs_one_over"
    assert m_one_over["mental_estimate_pct"] == 70.0

    m_two_over = classify_preflop_matchup(("Ac", "Kd"), ("7s", "6s"))
    assert m_two_over["pattern_id"] == "two_overs_vs_two_unders"
    assert m_two_over["mental_estimate_pct"] <= 60.0

    # Equal non-pair ranks (e.g. AKo vs AKo, AKs vs AKo, QJs vs QJo)
    m_ako_ako = classify_preflop_matchup(("As", "Kd"), ("Ah", "Kc"))
    assert m_ako_ako["pattern_id"] == "equal_nonpair"
    assert m_ako_ako["mental_estimate_pct"] == 50.0

    m_aks_aks = classify_preflop_matchup(("As", "Ks"), ("Ah", "Kh"))
    assert m_aks_aks["pattern_id"] == "equal_nonpair"
    assert m_aks_aks["mental_estimate_pct"] == 50.0

    m_aks_ako = classify_preflop_matchup(("As", "Ks"), ("Ah", "Kd"))
    assert m_aks_ako["pattern_id"] == "equal_nonpair_suited_edge"
    assert m_aks_ako["mental_estimate_pct"] == 52.5

    m_ako_aks = classify_preflop_matchup(("As", "Kd"), ("Ah", "Kh"))
    assert m_ako_aks["pattern_id"] == "equal_nonpair_offsuit_edge"
    assert m_ako_aks["mental_estimate_pct"] == 47.5

    m_qjs_qjo = classify_preflop_matchup(("Qs", "Js"), ("Qh", "Jd"))
    assert m_qjs_qjo["pattern_id"] == "equal_nonpair_suited_edge"
    assert m_qjs_qjo["mental_estimate_pct"] == 52.5

    # 2. Dark-card 5-tier anchors + suited advantage + multiway discount
    aa_hu = estimate_preflop_mental_model(("As", "Ah"), opponent_holes=None, active_opponents=1)
    aa_mw = estimate_preflop_mental_model(("As", "Ah"), opponent_holes=None, active_opponents=3)
    assert aa_hu["mode"] == "anchors"
    assert aa_hu["mental_estimate_pct"] == 85.0
    assert aa_mw["multiway_est_pct"] < aa_hu["mental_estimate_pct"]

    aks = estimate_preflop_mental_model(("As", "Ks"), opponent_holes=None, active_opponents=1)
    ako = estimate_preflop_mental_model(("As", "Kd"), opponent_holes=None, active_opponents=1)
    assert aks["mental_estimate_pct"] > ako["mental_estimate_pct"]

    trash = estimate_preflop_mental_model(("7c", "2d"), opponent_holes=None, active_opponents=1)
    assert trash["mental_estimate_pct"] < 40.0

    # 3. Signed expectation-gap grading
    assert grade_expectation_gap(62.0, 65.0)["grade"] == "bullseye"
    assert grade_expectation_gap(62.0, 52.0)["grade"] == "close"
    assert grade_expectation_gap(78.0, 50.0)["grade"] == "overestimated"
    assert grade_expectation_gap(32.0, 58.0)["grade"] == "underestimated"


def test_step_guide_estimation_privacy_and_calibration_persistence_to_coach_context(
    tmp_path: Path,
) -> None:
    kid_c, store = _setup_client(tmp_path)

    # 1. Dark-card mode MUST use anchors and NEVER reveal opponent matchup cards
    dark_room = kid_c.post(
        "/api/rooms",
        json={"title": "暗牌校准桌", "bot_ids": ["bot_bluff_fox", "bot_iron_turtle"], "open_face_teaching": False},
    ).json()["room"]
    drid = dark_room["room_id"]
    dlg = dark_room["legal_actions"]
    g_dark = kid_c.post(
        f"/api/rooms/{drid}/step-guide",
        json={"intended_action": "call" if dlg["can_call"] else "check", "ask_ai_explain": False},
    )
    assert g_dark.status_code == 200, g_dark.text
    eg_dark = g_dark.json()["guide"]["estimation_guide"]
    assert eg_dark["mode"] == "anchors"
    assert len(eg_dark["calibration_buckets"]) == 4

    # 2. Open-face teaching mode uses matchup rulebook
    open_room = kid_c.post(
        "/api/rooms",
        json={"title": "明牌校准桌", "bot_ids": ["bot_bluff_fox"], "open_face_teaching": True},
    ).json()["room"]
    orid = open_room["room_id"]
    olg = open_room["legal_actions"]
    g_open = kid_c.post(
        f"/api/rooms/{orid}/step-guide",
        json={"intended_action": "call" if olg["can_call"] else "check", "ask_ai_explain": False},
    )
    assert g_open.status_code == 200, g_open.text
    eg_open = g_open.json()["guide"]["estimation_guide"]
    assert eg_open["mode"] == "matchup"

    # 3. Play one hand submitting a bullseye guess (+5 beans & badge) and persist to single ledger
    first_seq: int | None = None
    room = open_room
    while not room["snapshot"]["is_hand_ended"]:
        lg = room["legal_actions"]
        act = "check" if lg["can_check"] else "call"
        payload = {
            "action": act,
            "reason_tag": "先算清胜率档位",
            "teaching_viewed": True,
            "estimated_equity_pct": 52.0,
            "actual_equity_pct": 50.0,
        }
        res = kid_c.post(f"/api/rooms/{orid}/action", json=payload)
        assert res.status_code == 200, res.text
        data = res.json()
        if first_seq is None:
            first_seq = data["action"]["seq"]
        room = data["room"]

    hid = room["last_hand_log_id"]
    detail = kid_c.get(f"/api/hands/{hid}").json()
    matched = [r for r in detail["step_reasons"] if r["seq"] == first_seq]
    assert len(matched) == 1
    assert matched[0]["estimated_equity_pct"] == 52.0
    assert matched[0]["actual_equity_pct"] == 50.0
    assert matched[0]["equity_gap_pct"] == 2.0
    assert matched[0]["calibration_grade"] == "bullseye"

    kid_profile = store.get_user("kid1")
    assert kid_profile is not None and "直觉校准师" in kid_profile["badges"]

    ctx = store.build_player_coach_context("kid1")
    cal = ctx["calibration_stats"]
    assert cal["samples"] >= 1
    assert cal["avg_abs_gap_pct"] == 2.0
    assert cal["bias_pct"] == 2.0
    assert cal["bullseye_count"] >= 1


def test_preflop_equity_drill_generation_and_grading(tmp_path: Path) -> None:
    kid_c, _ = _setup_client(tmp_path)

    for _ in range(4):
        q_res = kid_c.get("/api/drill/question?kind=preflop_equity")
        assert q_res.status_code == 200, q_res.text
        q = q_res.json()
        assert q["kind"] == "preflop_equity"
        assert q["board"] == []
        assert len(q["hole_cards"]) == 2
        assert len(q["options"]) == 4

        ans_res = kid_c.post(
            "/api/drill/answer",
            json={"question_id": q["question_id"], "answer": q["options"][0]["value"]},
        )
        assert ans_res.status_code == 200, ans_res.text
        graded = ans_res.json()
        assert "actual_equity_pct" in graded
        assert "gap_pct" in graded
        assert "gap_badge" in graded
        assert graded["explanation"]
