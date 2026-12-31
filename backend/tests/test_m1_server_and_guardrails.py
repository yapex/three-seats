"""M1 integration tests: family auth/PIN, anti-addiction guardrails, multi/solo play, drills, CLI."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from fastapi.testclient import TestClient

from threeseats.admin_cli import main as admin_cli_main
from threeseats.config import Settings
from threeseats.db.store import GuardrailConfig, ThreeSeatsStore
from threeseats.server.app import create_app


def _bind(client: TestClient, user_id: str, pin: str = "") -> dict:
    res = client.post("/api/auth/bind", json={"user_id": user_id, "pin": pin})
    assert res.status_code == 200, res.text
    return res.json()


def test_family_accounts_pin_lock_and_member_isolation(tmp_path: Path) -> None:
    app = create_app(settings=Settings(data_dir=tmp_path / "state"))
    owner_c = TestClient(app)
    kid1_c = TestClient(app)
    kid2_c = TestClient(app)

    _bind(owner_c, "owner")
    _bind(kid1_c, "kid1")
    _bind(kid2_c, "kid2")

    # Parent sets PIN
    assert owner_c.put("/api/auth/pin", json={"pin": "2468"}).status_code == 200

    # Non-admin cannot set PIN, rename users, read admin overview, or use X-View-User
    assert kid1_c.put("/api/auth/pin", json={"pin": "0000"}).status_code == 403
    assert kid1_c.patch("/api/users/kid2", json={"name": "Hacked"}).status_code == 403
    assert kid1_c.get("/api/admin/overview").status_code == 403
    assert kid1_c.get("/api/roster", headers={"X-View-User": "owner"}).status_code == 403
    assert kid1_c.post("/api/admin/grant-bonus", json={"user_id": "kid1", "minutes": 60, "hands": 60}).status_code == 403

    # Kid CANNOT unbind/switch identity without parent PIN!
    assert kid1_c.post("/api/auth/unbind", json={"pin": ""}).status_code == 403
    assert kid1_c.post("/api/auth/unbind", json={"pin": "1111"}).status_code == 403
    assert kid1_c.post("/api/auth/unbind", json={"pin": "2468"}).status_code == 200

    # Re-binding owner requires PIN
    new_c = TestClient(app)
    assert new_c.post("/api/auth/bind", json={"user_id": "owner", "pin": "wrong"}).status_code == 403
    assert new_c.post("/api/auth/bind", json={"user_id": "owner", "pin": "2468"}).status_code == 200

    # Admin CAN rename kids and view via X-View-User
    assert owner_c.patch("/api/users/kid1", json={"name": "哥哥", "level": 2}).status_code == 200
    assert owner_c.get("/api/roster", headers={"X-View-User": "kid1"}).json()["user"]["name"] == "哥哥"


def test_anti_addiction_curfew_eye_rest_daily_cap_and_cli_bonus(tmp_path: Path, capsys) -> None:
    data_dir = tmp_path / "guard_state"
    store = ThreeSeatsStore(Settings(data_dir=data_dir))
    store.set_guardrails(
        "kid1",
        GuardrailConfig(
            enabled=True,
            weekday_minutes=20,
            weekend_minutes=30,
            daily_hands=5,
            curfew_start_hour=21,
            curfew_end_hour=8,
            continuous_minutes_before_rest=10,
            rest_minutes=3,
        ),
    )

    today = datetime.now()

    # 1. Curfew at 21:30 blocks kid1, never blocks owner
    night = today.replace(hour=21, minute=30, second=0, microsecond=0)
    assert store.evaluate_guardrails("kid1", now_dt=night).status == "curfew"
    assert store.evaluate_guardrails("kid1", now_dt=night).allowed is False
    assert store.evaluate_guardrails("owner", now_dt=night).allowed is True

    # 2. Continuous 10 minutes triggers 3-min eye rest
    day = today.replace(hour=15, minute=0, second=0, microsecond=0)
    ev_rest = store.record_active_play("kid1", seconds_delta=600, now_dt=day)
    assert ev_rest.status == "eye_rest"
    assert ev_rest.allowed is False

    # 3. Daily hands cap triggers hard limit; CLI grant unlocks immediately
    day_after_rest = today.replace(hour=15, minute=10, second=0, microsecond=0)
    ev_limit = store.record_active_play("kid1", hands_delta=5, now_dt=day_after_rest)
    assert ev_limit.status == "limit_reached"
    assert ev_limit.allowed is False

    # Use local admin CLI to grant bonus
    rc = admin_cli_main(["--data-dir", str(data_dir), "grant", "--user", "kid1", "--minutes", "15", "--hands", "15"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is True

    ev_unlocked = store.evaluate_guardrails("kid1", now_dt=day_after_rest)
    assert ev_unlocked.allowed is True
    assert ev_unlocked.remaining_hands == 15


def test_solo_and_multiplayer_table_privacy_probability_replay_and_drill(tmp_path: Path) -> None:
    app = create_app(settings=Settings(data_dir=tmp_path / "play_state"))
    # Disable curfew for deterministic testing regardless of local clock hour
    store: ThreeSeatsStore = app.state.store
    for uid in ("kid1", "kid2"):
        store.set_guardrails(uid, GuardrailConfig(enabled=True, curfew_start_hour=0, curfew_end_hour=0, daily_hands=10))

    kid1_c = TestClient(app)
    kid2_c = TestClient(app)
    owner_c = TestClient(app)
    _bind(kid1_c, "kid1")
    _bind(kid2_c, "kid2")
    _bind(owner_c, "owner")

    # 1. Solo kid1 creates a room with 2 bots (open_face_teaching=False to test privacy!)
    r_create = kid1_c.post(
        "/api/rooms",
        json={"title": "单人练牌桌", "bot_ids": ["bot_bluff_fox", "bot_calling_bear"], "open_face_teaching": False},
    )
    assert r_create.status_code == 200, r_create.text
    room = r_create.json()["room"]
    room_id = room["room_id"]
    assert len(room["seats"]) == 3

    # Privacy check: while hand is active, kid1 sees own cards, NEVER bot hole cards
    if not room["snapshot"]["is_hand_ended"]:
        my_seat = next(s for s in room["seats"] if s["player_id"] == "kid1")
        bot_seats = [s for s in room["seats"] if s["is_bot"]]
        assert my_seat["hole_cards"] is not None
        assert all(b["hole_cards"] is None for b in bot_seats)

        # Probability teaching & Socratic ask-coach work seamlessly mid-hand
        prob = kid1_c.get(f"/api/rooms/{room_id}/probability").json()["breakdown"]
        assert len(prob["socratic_steps"]) == 3
        assert "小熊" in prob["feynman_prompt"]

        ask = kid1_c.post(f"/api/rooms/{room_id}/ask-coach").json()
        assert "不替你出牌" in ask["question"]

    # Play out the hand to completion
    steps = 0
    while not room["snapshot"]["is_hand_ended"] and steps < 20:
        legal = room["legal_actions"]
        assert legal is not None
        if legal["can_check"]:
            act = {"action": "check"}
        elif legal["can_call"]:
            act = {"action": "call"}
        else:
            act = {"action": "fold"}
        resp = kid1_c.post(f"/api/rooms/{room_id}/action", json=act)
        assert resp.status_code == 200, resp.text
        room = resp.json()["room"]
        steps += 1
    assert room["snapshot"]["is_hand_ended"] is True
    hand_id = room["last_hand_log_id"]
    assert hand_id

    # Hand persisted -> kid1 can save 1-step note + Feynman explanation, and admin can inspect
    note_res = kid1_c.post(
        f"/api/hands/{hand_id}/notes",
        json={"reason_tag": "觉得对方在唬人", "comment": "狐狸太爱加注了", "feynman_explanation": "底池赔率够划算所以跟注"},
    )
    assert note_res.status_code == 200
    assert note_res.json()["hand"]["notes"][0]["feynman_explanation"] == "底池赔率够划算所以跟注"

    # Kid2 joins the same room between hands (2 humans + 2 bots!)
    join_res = kid2_c.post(f"/api/rooms/{room_id}/join")
    assert join_res.status_code == 200
    assert len(join_res.json()["room"]["seats"]) == 4

    # 3-minute drill works
    q = kid1_c.get("/api/drill/question?kind=pot_odds").json()
    assert q["question_id"] and len(q["options"]) == 2
    g = kid1_c.post("/api/drill/answer", json={"question_id": q["question_id"], "answer": "call"}).json()
    assert "explanation" in g
