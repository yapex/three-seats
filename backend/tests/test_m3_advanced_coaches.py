"""M3 tests: Preflop 13x13 sticker atlas, sprint drill, branch simulation persistence, turbo blinds & heads-up."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from threeseats.config import Settings
from threeseats.db.store import GuardrailConfig, ThreeSeatsStore
from threeseats.roster.drills import hole_cards_to_combo
from threeseats.server.app import create_app


def _setup_app(tmp_path: Path) -> tuple[TestClient, TestClient, ThreeSeatsStore]:
    app = create_app(settings=Settings(data_dir=tmp_path / "m3_state"))
    store: ThreeSeatsStore = app.state.store
    for uid in ("kid1", "kid2"):
        store.set_guardrails(uid, GuardrailConfig(enabled=True, curfew_start_hour=0, curfew_end_hour=0, daily_hands=80))
    kid_c = TestClient(app)
    owner_c = TestClient(app)
    assert kid_c.post("/api/auth/bind", json={"user_id": "kid1"}).status_code == 200
    assert owner_c.post("/api/auth/bind", json={"user_id": "owner"}).status_code == 200
    return kid_c, owner_c, store


def _play_hand_to_end(client: TestClient, room: dict, *, fast_forward_on_flop: bool = False) -> dict:
    rid = room["room_id"]
    steps = 0
    while not room["snapshot"]["is_hand_ended"] and steps < 30:
        if fast_forward_on_flop and len(room["snapshot"]["board"]) >= 3:
            ff = client.post(f"/api/rooms/{rid}/sprint-fast-forward")
            assert ff.status_code == 200, ff.text
            return ff.json()["room"]
        lg = room["legal_actions"]
        assert lg is not None
        if lg["can_check"]:
            act = {"action": "check"}
        elif lg["can_call"]:
            act = {"action": "call"}
        else:
            act = {"action": "fold"}
        r = client.post(f"/api/rooms/{rid}/action", json=act)
        assert r.status_code == 200, r.text
        room = r.json()["room"]
        steps += 1
    return room


def test_preflop_atlas_169_combos_and_sticker_persistence(tmp_path: Path) -> None:
    kid_c, owner_c, _ = _setup_app(tmp_path)

    # Canonical mapping checks
    assert hole_cards_to_combo("Kh", "As") == "AKo"
    assert hole_cards_to_combo("Qs", "Js") == "QJs"
    assert hole_cards_to_combo("8c", "8d") == "88"

    # Initial 13x13 matrix has exactly 169 unique cells
    atlas = kid_c.get("/api/atlas/preflop")
    assert atlas.status_code == 200
    data = atlas.json()
    assert len(data["ranks"]) == 13
    assert len(data["cells"]) == 169
    assert len({c["combo"] for c in data["cells"]}) == 169

    # Save sticker & note
    upd = kid_c.put("/api/atlas/preflop/AKs", json={"sticker": "ace_star", "note": "赢过狐狸！"})
    assert upd.status_code == 200
    aks = next(c for c in upd.json()["cells"] if c["combo"] == "AKs")
    assert aks["sticker"] == "ace_star"
    assert aks["note"] == "赢过狐狸！"
    assert aks["tier"] == "gold"

    # Invalid combo or sticker rejected
    assert kid_c.put("/api/atlas/preflop/ZZZ", json={"sticker": "ace_star"}).status_code == 400
    assert kid_c.put("/api/atlas/preflop/AKs", json={"sticker": "unknown_emoji"}).status_code == 400

    # Clear sticker
    cleared = kid_c.put("/api/atlas/preflop/AKs", json={"sticker": "", "note": ""})
    assert cleared.status_code == 200
    aks2 = next(c for c in cleared.json()["cells"] if c["combo"] == "AKs")
    assert aks2["sticker"] == "" and aks2["note"] == ""

    # Member cannot inspect other member's atlas via X-View-User
    assert kid_c.get("/api/atlas/preflop", headers={"X-View-User": "owner"}).status_code == 403
    assert owner_c.get("/api/atlas/preflop", headers={"X-View-User": "kid1"}).status_code == 200


def test_preflop_detective_sprint_drill_and_fast_forward(tmp_path: Path) -> None:
    kid_c, owner_c, store = _setup_app(tmp_path)

    # Locked coach returns 403 for kid1 before unlock
    locked = kid_c.post("/api/rooms/drill", json={"coach_id": "coach_preflop_detective"})
    assert locked.status_code == 403

    # Promote kid1 to L2 and unlock coach_preflop_detective
    assert owner_c.patch("/api/users/kid1", json={"level": 2}).status_code == 200
    assert kid_c.post("/api/roster/coach_preflop_detective/unlock").status_code == 200

    # Launch sprint drill room
    resp = kid_c.post("/api/rooms/drill", json={"coach_id": "coach_preflop_detective"})
    assert resp.status_code == 200, resp.text
    room = resp.json()["room"]
    assert room["drill_info"]["mode"] == "preflop_flop_sprint"
    assert room["drill_info"]["target_hands"] == 10
    assert len(room["drill_info"]["sprint_combos_played"]) == 1

    # Play & fast-forward on flop
    finished = _play_hand_to_end(kid_c, room, fast_forward_on_flop=True)
    assert finished["snapshot"]["is_hand_ended"] is True
    hand_id = finished["last_hand_log_id"]
    log = store.get_hand(hand_id)
    assert log is not None
    assert log.tournament_meta is not None
    assert log.tournament_meta["mode"] == "preflop_flop_sprint"


def test_time_replayer_branch_simulation_persists_with_branch_parent_id(tmp_path: Path) -> None:
    kid_c, owner_c, store = _setup_app(tmp_path)

    room = kid_c.post(
        "/api/rooms",
        json={"title": "平行宇宙测试桌", "bot_ids": ["bot_iron_turtle", "bot_bluff_fox"], "open_face_teaching": True},
    ).json()["room"]
    finished = _play_hand_to_end(kid_c, room)
    orig_id = finished["last_hand_log_id"]
    orig_log = store.get_hand(orig_id)
    assert orig_log is not None and len(orig_log.actions) >= 1

    # Pick an action where a legal alternate exists (CALL/RAISE_TO when to_call>0, else BET/RAISE_TO)
    target_act = orig_log.actions[0]
    if target_act.action.value == "call":
        alt = "fold" if target_act.to_call_before > 0 else "check"
    elif target_act.action.value == "fold":
        alt = "call"
    else:
        alt = "call" if target_act.to_call_before > 0 else "check"

    fork_res = kid_c.post(
        f"/api/hands/{orig_id}/fork",
        json={
            "up_to_action_index": target_act.seq,
            "seat_index": target_act.seat_index,
            "action": alt,
        },
    )
    assert fork_res.status_code == 200, fork_res.text
    payload = fork_res.json()
    fork_id = payload["fork_hand_id"]
    assert payload["branch_parent_id"] == orig_id
    assert payload["snapshot"]["is_hand_ended"] is True

    # Verify persisted in single `hands` ledger with identical seed & hole cards
    fork_log = store.get_hand(fork_id)
    assert fork_log is not None
    assert fork_log.branch_parent_id == orig_id
    assert fork_log.seed == orig_log.seed
    assert fork_log.hole_cards == orig_log.hole_cards
    assert sum(fork_log.final_stacks.values()) == sum(p.starting_stack for p in fork_log.players)

    # Verify comparison deltas match exact stack math
    comp = payload["comparison"]
    start_stack = next(p.starting_stack for p in orig_log.players if p.seat_index == target_act.seat_index)
    assert comp["original_delta"] == orig_log.final_stacks[target_act.seat_index] - start_stack
    assert comp["forked_delta"] == fork_log.final_stacks[target_act.seat_index] - start_stack
    assert comp["delta_diff"] == comp["forked_delta"] - comp["original_delta"]

    # GET /api/hands/{id}/branches lists the persisted fork
    br = owner_c.get(f"/api/hands/{orig_id}/branches")
    assert br.status_code == 200
    assert any(b["hand_id"] == fork_id for b in br.json()["branches"])


def test_tournament_boss_blind_escalation_elimination_and_heads_up(tmp_path: Path) -> None:
    _, owner_c, store = _setup_app(tmp_path)

    # 1. Launch 4-player turbo blind tournament as admin
    t_resp = owner_c.post("/api/rooms/drill", json={"coach_id": "coach_tournament_boss", "variant": "default"})
    assert t_resp.status_code == 200, t_resp.text
    room = t_resp.json()["room"]
    rid = room["room_id"]
    assert len(room["seats"]) == 4
    assert room["drill_info"]["mode"] == "blind_turbo"
    assert room["drill_info"]["allow_rebuy"] is False
    assert room["drill_info"]["blind_level"] == 1
    assert room["small_blind"] == 5 and room["big_blind"] == 10

    # Play through hand 4 so blind schedule escalates (level 1 = hands 1..3, level 2 = hands 4..6)
    seen_level_2 = False
    for h_idx in range(4):
        if h_idx > 0:
            deal = owner_c.post(f"/api/rooms/{rid}/deal")
            if deal.status_code == 403 and ("赛事结束" in deal.text or "已决出冠军" in deal.text):
                break
            assert deal.status_code == 200, deal.text
            room = deal.json()["room"]
            if room["drill_info"]["blind_level"] == 2:
                assert room["small_blind"] == 10
                assert room["big_blind"] == 20
                assert room["drill_info"]["ante"] == 2
                seen_level_2 = True
        room = _play_hand_to_end(owner_c, room)

    if not room["drill_info"]["tournament_finished"]:
        assert seen_level_2 is True
        hand_log = store.get_hand(room["last_hand_log_id"])
        assert hand_log is not None
        assert hand_log.tournament_meta is not None
        assert hand_log.tournament_meta["blind_level"] == 2
        assert hand_log.tournament_meta["ante"] == 2

    # 2. Verify busted player is eliminated without auto-rebuy
    room_obj = owner_c.app.state.rooms.rooms[rid]
    if not room_obj.tournament_finished and len(room_obj.seats) >= 3:
        victim = next(s for s in room_obj.seats if s.is_bot)
        victim_name = victim.display_name
        victim.stack = 0
        ok, err = owner_c.app.state.rooms.start_new_hand(rid, requested_by="owner")
        assert ok is True, err
        assert victim_name in room_obj.eliminated_names
        assert all(s.display_name != victim_name for s in room_obj.seats)

    # 3. Verify 1v1 heads_up variant creates exactly 2 seats
    hu_resp = owner_c.post("/api/rooms/drill", json={"coach_id": "coach_tournament_boss", "variant": "heads_up"})
    assert hu_resp.status_code == 200, hu_resp.text
    hu = hu_resp.json()["room"]
    assert hu["drill_info"]["mode"] == "heads_up"
    assert len(hu["seats"]) == 2
