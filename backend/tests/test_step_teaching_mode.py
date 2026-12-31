"""Tests for solo default step-by-step decision teaching mode."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
from fastapi.testclient import TestClient

from threeseats.coach.providers import GeminiDockProvider
from threeseats.coach.service import CoachService
from threeseats.config import Settings
from threeseats.db.store import GuardrailConfig, ThreeSeatsStore
from threeseats.server.app import create_app


def _setup_clients(
    tmp_path: Path, *, coach_service: CoachService | None = None
) -> tuple[TestClient, TestClient, ThreeSeatsStore, Any]:
    app = create_app(settings=Settings(data_dir=tmp_path / "step_teaching_state"), coach_service=coach_service)
    store: ThreeSeatsStore = app.state.store
    for uid in ("kid1", "kid2"):
        store.set_guardrails(uid, GuardrailConfig(enabled=True, curfew_start_hour=0, curfew_end_hour=0, daily_hands=40))
    owner_c = TestClient(app)
    kid_c = TestClient(app)
    assert owner_c.post("/api/auth/bind", json={"user_id": "owner"}).status_code == 200
    assert kid_c.post("/api/auth/bind", json={"user_id": "kid1"}).status_code == 200
    return owner_c, kid_c, store, app


def test_solo_room_and_drill_default_step_teaching_on_and_toggle(tmp_path: Path) -> None:
    owner_c, kid_c, _, _ = _setup_clients(tmp_path)

    # 1. Solo regular room defaults to step_teaching_mode=True
    r_default = kid_c.post(
        "/api/rooms",
        json={"title": "单人教学测试桌", "bot_ids": ["bot_bluff_fox", "bot_calling_bear"], "open_face_teaching": False},
    )
    assert r_default.status_code == 200, r_default.text
    room = r_default.json()["room"]
    rid = room["room_id"]
    assert room["step_teaching_mode"] is True

    # 2. Solo player can toggle step_teaching_mode OFF and back ON
    t_off = kid_c.post(f"/api/rooms/{rid}/toggle-step-teaching")
    assert t_off.status_code == 200, t_off.text
    assert t_off.json()["step_teaching_mode"] is False
    assert kid_c.get(f"/api/rooms/{rid}").json()["room"]["step_teaching_mode"] is False

    t_on = kid_c.post(f"/api/rooms/{rid}/toggle-step-teaching")
    assert t_on.status_code == 200, t_on.text
    assert t_on.json()["step_teaching_mode"] is True

    # 3. Explicit step_teaching_mode=False at creation is respected
    r_off = kid_c.post(
        "/api/rooms",
        json={
            "title": "关闭教学桌",
            "bot_ids": ["bot_bluff_fox"],
            "open_face_teaching": False,
            "step_teaching_mode": False,
        },
    )
    assert r_off.status_code == 200
    assert r_off.json()["room"]["step_teaching_mode"] is False

    # 4. Drill room also defaults to step_teaching_mode=True (owner has all coaches unlocked)
    r_drill = owner_c.post(
        "/api/rooms/drill",
        json={"coach_id": "coach_preflop_detective", "open_face_teaching": False},
    )
    assert r_drill.status_code == 200, r_drill.text
    assert r_drill.json()["room"]["step_teaching_mode"] is True


def test_step_guide_deterministic_math_privacy_and_kid_ai_guard(tmp_path: Path) -> None:
    seen_prompts: list[str] = []
    mock_reply = {"text": "建议你直接跟注，这里打个 C-bet 最划算！"}

    async def _handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        seen_prompts.append(body["prompt"])
        return httpx.Response(200, json={"ok": True, "reply": mock_reply["text"]})

    gd_prov = GeminiDockProvider(transport=httpx.MockTransport(_handler))
    svc = CoachService(Settings(), deep_provider=gd_prov)
    owner_c, kid_c, _, app = _setup_clients(tmp_path, coach_service=svc)

    # Create private solo table for kid1 (open_face_teaching=False)
    room = kid_c.post(
        "/api/rooms",
        json={"title": "隐私算账桌", "bot_ids": ["bot_bluff_fox", "bot_iron_turtle"], "open_face_teaching": False},
    ).json()["room"]
    rid = room["room_id"]
    eng = app.state.rooms.rooms[rid].engine
    assert eng is not None and not eng.is_hand_ended

    lg = room["legal_actions"]
    intended = "call" if lg["can_call"] else "check"

    # 1. Deterministic step guide without AI call
    g_det = kid_c.post(
        f"/api/rooms/{rid}/step-guide",
        json={"intended_action": intended, "ask_ai_explain": False},
    )
    assert g_det.status_code == 200, g_det.text
    guide = g_det.json()["guide"]
    assert len(guide["math_steps"]) == 3
    assert len(guide["suggested_reasons"]) >= 3
    assert guide["breakdown"]["hero_hand_zh"]
    assert "exact_equity_pct" in guide["breakdown"]
    assert "pot_odds_pct" in guide["breakdown"]
    assert guide["ai_explanation"] is None
    assert seen_prompts == []

    # 2. ask_ai_explain=True with direct-play + L1 jargon -> MUST block, fall back to probability branch, and leak NO hidden cards
    g_bad = kid_c.post(
        f"/api/rooms/{rid}/step-guide",
        json={"intended_action": intended, "reason_tag": "想先算清楚", "ask_ai_explain": True},
    )
    assert g_bad.status_code == 200, g_bad.text
    bad_guide = g_bad.json()["guide"]
    assert bad_guide["ai_fallback_triggered"] is True
    assert bad_guide["ai_provider"] == "local_fallback"
    assert "direct_play_directive" in bad_guide["ai_guard_violations"]
    assert "教练不替你出牌" in bad_guide["ai_explanation"]

    sent_prompt = seen_prompts[0]
    for s_idx, (c1, c2) in eng.hole_cards.items():
        if s_idx != 0:
            assert f'"{c1}", "{c2}"' not in sent_prompt

    # 3. Clean Socratic reply passes guard
    mock_reply["text"] = "先看桌上的牌和底池大小，算算补这笔豆需要多少胜算，你觉得划算吗？"
    g_ok = kid_c.post(
        f"/api/rooms/{rid}/step-guide",
        json={"intended_action": intended, "ask_ai_explain": True},
    )
    assert g_ok.status_code == 200, g_ok.text
    ok_guide = g_ok.json()["guide"]
    assert ok_guide["ai_fallback_triggered"] is False
    assert ok_guide["ai_provider"] == "geminidock"
    assert "底池" in ok_guide["ai_explanation"]

    # 4. Parent gets full analytical explanation without kid guard blocking EV/C-bet terms
    owner_room = owner_c.post(
        "/api/rooms",
        json={"title": "家长分析桌", "bot_ids": ["bot_bluff_fox"], "open_face_teaching": False},
    ).json()["room"]
    owner_intended = "call" if owner_room["legal_actions"]["can_call"] else "check"
    mock_reply["text"] = "从底池赔率和 EV 角度拆解，可引导孩子对比 C-bet 与过牌收益。"
    g_parent = owner_c.post(
        f"/api/rooms/{owner_room['room_id']}/step-guide",
        json={"intended_action": owner_intended, "ask_ai_explain": True},
    )
    assert g_parent.status_code == 200, g_parent.text
    p_guide = g_parent.json()["guide"]
    assert p_guide["ai_fallback_triggered"] is False
    assert p_guide["ai_provider"] == "geminidock"
    assert "EV" in p_guide["ai_explanation"]


def test_step_reason_persistence_and_replay_retrieval(tmp_path: Path) -> None:
    _, kid_c, _, _ = _setup_clients(tmp_path)

    room = kid_c.post(
        "/api/rooms",
        json={"title": "理由记录桌", "bot_ids": ["bot_iron_turtle", "bot_calling_bear"], "open_face_teaching": True},
    ).json()["room"]
    rid = room["room_id"]
    first_seq: int | None = None

    while not room["snapshot"]["is_hand_ended"]:
        lg = room["legal_actions"]
        act = "check" if lg["can_check"] else "call"
        payload = {
            "action": act,
            "reason_tag": "算下来划算，愿意跟进",
            "reason_note": "看清底池比例后才决定",
            "changed_mind": True,
            "teaching_viewed": True,
        }
        res = kid_c.post(f"/api/rooms/{rid}/action", json=payload)
        assert res.status_code == 200, res.text
        data = res.json()
        if first_seq is None:
            first_seq = data["action"]["seq"]
        room = data["room"]

    hand_id = room["last_hand_log_id"]
    assert hand_id and first_seq is not None

    detail = kid_c.get(f"/api/hands/{hand_id}")
    assert detail.status_code == 200, detail.text
    reasons = detail.json()["step_reasons"]
    assert len(reasons) >= 1
    matched = [r for r in reasons if r["seq"] == first_seq]
    assert len(matched) == 1
    rec = matched[0]
    assert rec["reason_tag"] == "算下来划算，愿意跟进"
    assert rec["reason_note"] == "看清底池比例后才决定"
    assert rec["changed_mind"] is True
    assert rec["teaching_viewed"] is True
