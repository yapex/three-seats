"""Tests for always-accessible 1-on-1 AI coach consultation (multi-turn, privacy, guards, offline)."""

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


def _setup_client_app(
    tmp_path: Path, *, coach_service: CoachService | None = None
) -> tuple[TestClient, TestClient, ThreeSeatsStore, Any]:
    app = create_app(settings=Settings(data_dir=tmp_path / "consult_state"), coach_service=coach_service)
    store: ThreeSeatsStore = app.state.store
    for uid in ("kid1", "kid2"):
        store.set_guardrails(uid, GuardrailConfig(enabled=True, curfew_start_hour=0, curfew_end_hour=0, daily_hands=40))
    owner_c = TestClient(app)
    kid_c = TestClient(app)
    assert owner_c.post("/api/auth/bind", json={"user_id": "owner"}).status_code == 200
    assert kid_c.post("/api/auth/bind", json={"user_id": "kid1"}).status_code == 200
    return owner_c, kid_c, store, app


def test_parent_1on1_consultation_multi_turn_history_and_kids_context(tmp_path: Path) -> None:
    seen_payloads: list[dict[str, Any]] = []

    async def _handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        seen_payloads.append(body)
        return httpx.Response(
            200,
            json={
                "ok": True,
                "reply": "可以用披萨举例：底池赔率（Pot Odds）就像花1块抢4块；顺便也可以观察 C-bet 频率来引导孩子。",
            },
        )

    gd_prov = GeminiDockProvider(transport=httpx.MockTransport(_handler))
    svc = CoachService(Settings(), deep_provider=gd_prov)
    owner_c, kid_c, _, _ = _setup_client_app(tmp_path, coach_service=svc)

    # Parent can consult even advanced coaches like coach_tournament_boss
    r1 = owner_c.post(
        "/api/coach/chat",
        json={"message": "怎么给孩子讲底池赔率？", "coach_id": "coach_tournament_boss"},
    )
    assert r1.status_code == 200, r1.text
    d1 = r1.json()
    assert d1["reply"]["provider_used"] == "geminidock"
    assert "Pot Odds" in d1["reply"]["text"]
    assert "kids_overview" in seen_payloads[0]["prompt"]
    assert seen_payloads[0]["history"] == []

    # Second turn MUST forward prior turn history to GeminiDock
    r2 = owner_c.post(
        "/api/coach/chat",
        json={"message": "再给一个更简单的比喻", "coach_id": "coach_tournament_boss"},
    )
    assert r2.status_code == 200, r2.text
    assert len(seen_payloads[1]["history"]) == 2
    assert seen_payloads[1]["history"][0]["role"] == "user"
    assert seen_payloads[1]["history"][0]["content"] == "怎么给孩子讲底池赔率？"
    assert seen_payloads[1]["history"][1]["role"] == "assistant"

    # Kid's chat view is completely isolated from parent's history
    kid_chat = kid_c.get("/api/coach/chat").json()
    assert kid_chat["messages"] == []
    # Kid cannot consult locked advanced coach
    assert kid_c.post("/api/coach/chat", json={"message": "你好", "coach_id": "coach_tournament_boss"}).status_code == 403


def test_kid_mid_hand_1on1_enforces_privacy_and_no_direct_play_guard(tmp_path: Path) -> None:
    seen_prompts: list[str] = []
    next_reply = {"text": "建议你直接跟注，这里做个 C-bet 最划算！"}

    async def _handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        seen_prompts.append(body["prompt"])
        return httpx.Response(200, json={"ok": True, "reply": next_reply["text"]})

    gd_prov = GeminiDockProvider(transport=httpx.MockTransport(_handler))
    svc = CoachService(Settings(), deep_provider=gd_prov)
    owner_c, kid_c, _, app = _setup_client_app(tmp_path, coach_service=svc)

    # Start a private (non-open-face) solo table for kid1
    room = kid_c.post(
        "/api/rooms",
        json={"title": "隐私测试桌", "bot_ids": ["bot_bluff_fox", "bot_iron_turtle"], "open_face_teaching": False},
    ).json()["room"]
    rid = room["room_id"]
    eng = app.state.rooms.rooms[rid].engine
    assert eng is not None and not eng.is_hand_ended
    # Gather hidden opponent hole cards to verify NONE ever appear in the LLM prompt
    hidden_pairs = [
        f"{c[0]}{c[1]}"
        for s_idx, pair in eng.hole_cards.items()
        if s_idx != 0
        for c in (pair,)
    ]

    # 1. Provider tries to issue direct-play order + L1 jargon -> MUST be blocked & fall back
    r_bad = kid_c.post(
        "/api/coach/chat",
        json={"message": "这手牌我该跟还是弃？", "room_id": rid},
    )
    assert r_bad.status_code == 200, r_bad.text
    res_bad = r_bad.json()
    assert res_bad["reply"]["fallback_triggered"] is True
    assert res_bad["reply"]["provider_used"] == "local_fallback"
    assert "direct_play_directive" in res_bad["reply"]["guard_violations"]
    assert any(v.startswith("untranslated_jargon:") for v in res_bad["reply"]["guard_violations"])
    assert "教练不替你出牌" in res_bad["reply"]["text"]

    # Confirm hidden opponent cards were NEVER injected into the prompt
    prompt_sent = seen_prompts[0]
    for s_idx, (c1, c2) in eng.hole_cards.items():
        if s_idx != 0:
            assert f'"{c1}", "{c2}"' not in prompt_sent
    assert hidden_pairs  # sanity check

    # 2. Clean Socratic reply passes guard
    next_reply["text"] = "先看看桌上的公共牌，你猜狐狸手里像是有大牌，还是在吓唬你呢？"
    r_ok = kid_c.post("/api/coach/chat", json={"message": "狐狸加注了怎么办", "room_id": rid})
    assert r_ok.status_code == 200
    assert r_ok.json()["reply"]["provider_used"] == "geminidock"
    assert r_ok.json()["reply"]["fallback_triggered"] is False

    # 3. Clearing kid's history does not touch owner's history
    owner_c.post("/api/coach/chat", json={"message": "家长问题"})
    assert kid_c.delete("/api/coach/chat").status_code == 200
    assert kid_c.get("/api/coach/chat").json()["messages"] == []
    assert len(owner_c.get("/api/coach/chat").json()["messages"]) == 2


def test_offline_glossary_and_hand_context_fallback(tmp_path: Path) -> None:
    owner_c, kid_c, _, _ = _setup_client_app(tmp_path)  # default local_fallback

    # Glossary query answers accurately offline
    g = kid_c.post("/api/coach/chat", json={"message": "什么是底池赔率？"}).json()
    assert g["reply"]["provider_used"] == "local_fallback"
    assert "划算线" in g["reply"]["text"]

    # Kid2 plays a private hand; kid1 gets 403 trying to attach kid2's private hand
    kid2_c = TestClient(owner_c.app)
    assert kid2_c.post("/api/auth/bind", json={"user_id": "kid2"}).status_code == 200
    room = kid2_c.post(
        "/api/rooms",
        json={"title": "kid2私桌", "bot_ids": ["bot_iron_turtle", "bot_calling_bear"], "open_face_teaching": True},
    ).json()["room"]
    rid = room["room_id"]
    while not room["snapshot"]["is_hand_ended"]:
        lg = room["legal_actions"]
        act = {"action": "check"} if lg["can_check"] else {"action": "call"}
        room = kid2_c.post(f"/api/rooms/{rid}/action", json=act).json()["room"]
    hand_id = room["last_hand_log_id"]

    assert kid_c.post("/api/coach/chat", json={"message": "帮我看看这把", "hand_id": hand_id}).status_code == 403

    # Participant (kid2) gets real deterministic hand summary
    ok_hand = kid2_c.post("/api/coach/chat", json={"message": "帮我复盘刚刚那把", "hand_id": hand_id})
    assert ok_hand.status_code == 200
    assert ok_hand.json()["context_ref"] == f"hand:{hand_id}"
    assert "这手公牌" in ok_hand.json()["reply"]["text"]


def test_coach_perceives_live_cards_bets_actions_and_bot_table_talk(tmp_path: Path) -> None:
    seen_payloads: list[dict[str, Any]] = []

    async def _handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        seen_payloads.append(body)
        return httpx.Response(
            200,
            json={"ok": True, "reply": "看你手上的牌和狐狸刚才的动作，你猜他是在保护大牌还是虚张声势呢？"},
        )

    gd_prov = GeminiDockProvider(transport=httpx.MockTransport(_handler))
    svc = CoachService(Settings(), deep_provider=gd_prov)
    _, kid_c, _, app = _setup_client_app(tmp_path, coach_service=svc)

    # Start a private solo table (open_face_teaching=False) and play until bots act & speak while hand is active
    room = kid_c.post(
        "/api/rooms",
        json={"title": "实时观战感知桌", "bot_ids": ["bot_bluff_fox", "bot_iron_turtle"], "open_face_teaching": False},
    ).json()["room"]
    rid = room["room_id"]
    rsession = app.state.rooms.rooms[rid]

    for _ in range(5):
        if not room["snapshot"]["is_hand_ended"] and len(rsession.table_talk) == 0:
            lg = room["legal_actions"]
            act = {"action": "check"} if lg["can_check"] else {"action": "call"}
            room = kid_c.post(f"/api/rooms/{rid}/action", json=act).json()["room"]
        if not room["snapshot"]["is_hand_ended"] and len(rsession.table_talk) > 0:
            break
        if room["snapshot"]["is_hand_ended"]:
            room = kid_c.post(f"/api/rooms/{rid}/deal").json()["room"]

    assert not room["snapshot"]["is_hand_ended"], "Expected an active hand with bot table talk"
    assert len(rsession.table_talk) >= 1
    eng = rsession.engine
    assert eng is not None

    # Age visual bubbles past the 12s UI fade to prove coach STILL remembers spoken table talk
    for s in rsession.seats:
        s.last_bubble_ts = 0.0

    # 1. GET /api/coach/chat?room_id={rid} returns full privacy-safe live_context
    get_res = kid_c.get(f"/api/coach/chat?room_id={rid}")
    assert get_res.status_code == 200, get_res.text
    lc = get_res.json()["live_context"]
    my_cards = list(eng.hole_cards[0])
    assert lc["my_hole_cards"] == my_cards
    assert len(lc["action_history"]) >= 1
    assert len(lc["table_talk"]) >= 1
    last_talk = lc["table_talk"][-1]
    for s in lc["seats"]:
        if s["is_bot"]:
            assert s["visible_hole_cards"] is None

    # 2. POST /api/coach/chat with natural zero-repetition question injects cards, bets & bot talk
    natural_q = "他刚才说那句话还加注，我该怎么判断？"
    post_res = kid_c.post("/api/coach/chat", json={"message": natural_q, "room_id": rid})
    assert post_res.status_code == 200, post_res.text
    assert post_res.json()["reply"]["provider_used"] == "geminidock"
    assert post_res.json()["live_context"]["my_hole_cards"] == my_cards

    sent = seen_payloads[0]
    assert "绝不要反问孩子拿了什么牌" in sent["system"]
    assert f"{my_cards[0]} {my_cards[1]}" in sent["prompt"]
    assert last_talk["text"] in sent["prompt"]
    assert any(a["summary"] in sent["prompt"] for a in lc["action_history"])
    # Hidden opponent hole cards MUST NEVER appear in prompt
    for s_idx, (c1, c2) in eng.hole_cards.items():
        if s_idx != 0:
            assert f'"{c1}", "{c2}"' not in sent["prompt"]
            assert f"{c1} {c2}" not in sent["prompt"]

    # 3. Offline fallback also cites exact hole cards, opponent action & spoken remark (no glossary hijack)
    _, kid_off, _, app_off = _setup_client_app(tmp_path / "offline")
    off_room = kid_off.post(
        "/api/rooms",
        json={"title": "离线观战感知桌", "bot_ids": ["bot_bluff_fox", "bot_iron_turtle"], "open_face_teaching": False},
    ).json()["room"]
    off_rid = off_room["room_id"]
    off_rs = app_off.state.rooms.rooms[off_rid]
    for _ in range(5):
        if not off_room["snapshot"]["is_hand_ended"] and len(off_rs.table_talk) == 0:
            lg = off_room["legal_actions"]
            act = {"action": "check"} if lg["can_check"] else {"action": "call"}
            off_room = kid_off.post(f"/api/rooms/{off_rid}/action", json=act).json()["room"]
        if not off_room["snapshot"]["is_hand_ended"] and len(off_rs.table_talk) > 0:
            break
        if off_room["snapshot"]["is_hand_ended"]:
            off_room = kid_off.post(f"/api/rooms/{off_rid}/deal").json()["room"]

    assert not off_room["snapshot"]["is_hand_ended"] and len(off_rs.table_talk) >= 1
    off_cards = list(off_rs.engine.hole_cards[0])  # type: ignore[union-attr]
    off_talk = off_rs.table_talk[-1]["text"]
    off_res = kid_off.post("/api/coach/chat", json={"message": natural_q, "room_id": off_rid})
    assert off_res.status_code == 200
    off_text = off_res.json()["reply"]["text"]
    assert off_res.json()["reply"]["provider_used"] == "local_fallback"
    assert f"{off_cards[0]} {off_cards[1]}" in off_text
    assert off_talk in off_text
    assert "教练不替你出牌哦" in off_text
