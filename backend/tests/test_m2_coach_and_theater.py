"""M2 tests: Output Guard, GeminiDock FIFO mock, pi_rpc protocol/timeout, 20-hand budget, theater & brief."""

from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from threeseats.coach.guard import CoachOutputGuard
from threeseats.coach.models import CoachEventPacket
from threeseats.coach.providers import (
    BaseCoachProvider,
    GeminiDockProvider,
    PiRpcProvider,
    ProviderError,
)
from threeseats.coach.service import CoachService
from threeseats.config import Settings
from threeseats.db.store import GuardrailConfig, ThreeSeatsStore
from threeseats.engine.models import ActionType
from threeseats.server.app import create_app


class _SlowSpyProvider(BaseCoachProvider):
    """Spy provider sleeping longer than timeout or returning a controlled reply."""

    def __init__(self, *, delay_sec: float = 0.0, reply: str = "好问题！", name: str = "spy") -> None:
        self.name = name
        self.delay_sec = delay_sec
        self.reply = reply
        self.calls = 0

    async def generate(self, *, system: str, prompt: str, timeout_sec: float) -> str:
        self.calls += 1
        if self.delay_sec > 0:
            await asyncio.sleep(self.delay_sec)
        return self.reply


def test_output_guard_blocks_direct_play_jargon_and_overlength() -> None:
    guard = CoachOutputGuard()

    # Direct play orders must be blocked in ask_coach & bad_call_warn
    assert "direct_play_directive" in guard.validate_text("建议你直接跟注看看！", event_kind="ask_coach", level=1)
    assert "direct_play_directive" in guard.validate_text("你应该弃牌保命", event_kind="bad_call_warn", level=2)
    assert "direct_play_directive" in guard.validate_text("快全下吧！", event_kind="ask_coach", level=1)

    # Untranslated jargon must be blocked in L1/L2, allowed in L4
    jargon_v = guard.validate_text("这里做个 C-bet 考虑 SPR。", event_kind="ask_coach", level=1)
    assert any(v.startswith("untranslated_jargon:") for v in jargon_v)
    assert guard.validate_text("这里做个 C-bet 考虑 SPR。", event_kind="ask_coach", level=4) == []

    # Length budgets enforced
    over_bot = guard.validate_text("这是一句非常非常长长长长超过二十二个字的机器人台词呀", event_kind="bot_line", level=1)
    assert any(v.startswith("too_long:") for v in over_bot)

    # Clean Socratic question passes L1
    assert guard.validate_text("你猜对手这次是在虚张声势，还是手里真有大牌？", event_kind="ask_coach", level=1) == []

    # JSON KidRecap parsing with code fence + length checks
    ok_raw = '```json\n{"verdict": "冷静止损省下豆子！", "question": "下次遇到大注你想先数什么？"}\n```'
    recap, v = guard.validate_kid_recap(ok_raw, level=1)
    assert v == [] and recap is not None
    assert recap.verdict == "冷静止损省下豆子！"

    bad_raw = json.dumps({"verdict": "x" * 35, "question": "y" * 40})
    recap_bad, v_bad = guard.validate_kid_recap(bad_raw, level=1)
    assert recap_bad is None
    assert any(x.startswith("too_long:verdict") for x in v_bad)
    assert any(x.startswith("too_long:question") for x in v_bad)


def test_geminidock_provider_payload_serialization_and_disconnect_fallback() -> None:
    seen_payloads: list[dict[str, Any]] = []
    seen_urls: list[str] = []
    in_flight = 0
    max_in_flight = 0

    async def _handler(request: httpx.Request) -> httpx.Response:
        nonlocal in_flight, max_in_flight
        in_flight += 1
        max_in_flight = max(max_in_flight, in_flight)
        try:
            seen_urls.append(str(request.url))
            seen_payloads.append(json.loads(request.content.decode("utf-8")))
            await asyncio.sleep(0.05)
            return httpx.Response(200, json={"ok": True, "reply": "精彩的反转局！"})
        finally:
            in_flight -= 1

    async def _run() -> None:
        prov = GeminiDockProvider(
            url="http://127.0.0.1:8790/v1/prompts/run",
            lane="threeseats_coach",
            transport=httpx.MockTransport(_handler),
        )
        r1, r2 = await asyncio.gather(
            prov.generate(system="sys1", prompt="p1", timeout_sec=5.0),
            prov.generate(system="sys2", prompt="p2", timeout_sec=5.0),
        )
        assert r1 == "精彩的反转局！"
        assert r2 == "精彩的反转局！"
        # Must serialize requests strictly FIFO (max_in_flight == 1)
        assert max_in_flight == 1
        assert seen_urls == [
            "http://127.0.0.1:8790/v1/prompts/run",
            "http://127.0.0.1:8790/v1/prompts/run",
        ]
        p = seen_payloads[0]
        assert p["app_id"] == "threeseats"
        assert p["lane"] == "threeseats_coach"
        assert p["isolation"] == "lane_reusable"
        assert p["priority"] == 0

        # Verify disconnect / 500 falls back cleanly via CoachService
        async def _fail_handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("connection refused", request=request)

        fail_prov = GeminiDockProvider(
            url="http://127.0.0.1:8790",
            transport=httpx.MockTransport(_fail_handler),
        )
        svc = CoachService(Settings(), deep_provider=fail_prov)
        pkt = CoachEventPacket(event_kind="highlight_commentary", level=1, fallback_text="本地保底解说！")
        rep = await svc.generate_deep(pkt)
        assert rep.provider_used == "local_fallback"
        assert rep.fallback_triggered is True
        assert rep.text == "本地保底解说！"

        # Also test HTTP 500
        async def _err500(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(500, json={"ok": False, "error": "boom"})

        err_prov = GeminiDockProvider(transport=httpx.MockTransport(_err500))
        with pytest.raises(ProviderError):
            await err_prov.generate(system="s", prompt="p", timeout_sec=5.0)

    asyncio.run(_run())


def test_pi_rpc_provider_protocol_and_hot_timeout_fallback(tmp_path: Path) -> None:
    mock_script = tmp_path / "mock_pi_rpc.py"
    mock_script.write_text(
        """
import json, sys, time
for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    cmd = json.loads(line)
    ctype = cmd.get("type")
    if ctype == "abort":
        print(json.dumps({"type": "agent_settled", "aborted": True}), flush=True)
        continue
    if ctype == "prompt":
        msg = cmd.get("message", "")
        if "SLOW_CASE" in msg:
            time.sleep(2.5)
        reply = "先数数有几张救命牌，再猜划不划算？"
        print(json.dumps({"type": "message_end", "message": {"role": "assistant", "content": [{"type": "text", "text": reply}]}}), flush=True)
        print(json.dumps({"type": "agent_settled", "aborted": False}), flush=True)
""".strip(),
        encoding="utf-8",
    )

    async def _run() -> None:
        prov = PiRpcProvider(command_override=[sys.executable, "-u", str(mock_script)])
        svc = CoachService(Settings(coach_hot_timeout_sec=0.4), hot_provider=prov)
        try:
            # 1. Fast valid reply
            pkt_ok = CoachEventPacket(
                event_kind="ask_coach",
                level=1,
                hand_facts={"tag": "FAST_CASE"},
                fallback_text="保底反问",
            )
            rep_ok = await svc.generate_hot(pkt_ok)
            assert rep_ok.provider_used == "pi_rpc"
            assert rep_ok.fallback_triggered is False
            assert "救命牌" in rep_ok.text

            # 2. Slow (>0.4s) reply triggers abort + instant local_fallback
            pkt_slow = CoachEventPacket(
                event_kind="ask_coach",
                level=1,
                hand_facts={"tag": "SLOW_CASE"},
                fallback_text="超时保底反问！",
            )
            t0 = time.monotonic()
            rep_slow = await svc.generate_hot(pkt_slow)
            elapsed = time.monotonic() - t0
            assert elapsed < 1.5
            assert rep_slow.provider_used == "local_fallback"
            assert rep_slow.fallback_triggered is True
            assert rep_slow.text == "超时保底反问！"
        finally:
            await svc.close()

    asyncio.run(_run())


def test_20_hand_session_coach_budget_zero_jargon_zero_direct_play_nonblocking(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    slow_hot = _SlowSpyProvider(delay_sec=3.0, reply="建议你直接跟注且做 C-bet！", name="slow_spy")
    svc = CoachService(Settings(coach_hot_timeout_sec=0.15), hot_provider=slow_hot)
    app = create_app(settings=Settings(data_dir=tmp_path / "m2_20hands"), coach_service=svc)
    store: ThreeSeatsStore = app.state.store
    store.set_guardrails("kid1", GuardrailConfig(enabled=True, curfew_start_hour=0, curfew_end_hour=0, daily_hands=50))

    # Zero out intentional UI bot pacing sleep so the timer measures pure engine + coach non-blocking latency
    orig_drive = app.state.rooms.drive_bots_until_human_or_end

    async def _fast_drive(room_id: str, *, delay_sec: float = 0.0) -> None:
        await orig_drive(room_id, delay_sec=0.0)

    monkeypatch.setattr(app.state.rooms, "drive_bots_until_human_or_end", _fast_drive)

    guard = CoachOutputGuard()
    client = TestClient(app)
    assert client.post("/api/auth/bind", json={"user_id": "kid1"}).status_code == 200

    room_resp = client.post(
        "/api/rooms",
        json={"title": "20手压测桌", "bot_ids": ["bot_bluff_fox", "bot_calling_bear"], "open_face_teaching": True},
    )
    assert room_resp.status_code == 200
    room = room_resp.json()["room"]
    room_id = room["room_id"]

    t_start = time.monotonic()
    max_action_elapsed = 0.0
    for hand_idx in range(20):
        if hand_idx > 0:
            deal = client.post(f"/api/rooms/{room_id}/deal")
            assert deal.status_code == 200, deal.text
            room = deal.json()["room"]

        steps = 0
        while not room["snapshot"]["is_hand_ended"] and steps < 15:
            lg = room["legal_actions"]
            assert lg is not None
            if lg["can_fold"]:
                act = {"action": "fold"}
            elif lg["can_check"]:
                act = {"action": "check"}
            else:
                act = {"action": "call"}
            ta = time.monotonic()
            r = client.post(f"/api/rooms/{room_id}/action", json=act)
            max_action_elapsed = max(max_action_elapsed, time.monotonic() - ta)
            assert r.status_code == 200, r.text
            room = r.json()["room"]
            steps += 1

    total_elapsed = time.monotonic() - t_start
    # Even with a 3.0s-delayed hot LLM provider actively invoked, 20 hands complete rapidly without blocking!
    assert slow_hot.calls > 0
    assert max_action_elapsed < 1.5
    assert total_elapsed < 12.0

    # Verify coach proactive interruption budget <= 4 (20% of 20 hands)
    room_obj = app.state.rooms.rooms[room_id]
    assert len(room_obj.recent_proactive_hands) <= 4

    # Verify every coach message shown to kid1 has zero direct-play directives and zero L1 jargon
    for msg in room_obj.coach_messages.get("kid1", []):
        ev_kind = "bad_call_warn" if msg.kind in ("bad_call_warn", "socratic") else "highlight_commentary"
        violations = guard.validate_text(msg.text, event_kind=ev_kind, level=1)
        assert "direct_play_directive" not in violations, f"Directive leaked: {msg.text}"
        assert not any(v.startswith("untranslated_jargon:") for v in violations), f"Jargon leaked: {msg.text}"


def test_theater_voting_and_parent_brief_hand_id_traceability(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sent_messages: list[str] = []

    async def _fake_notify(_settings: Settings, msg: str) -> bool:
        sent_messages.append(msg)
        return True

    monkeypatch.setattr("threeseats.server.app.send_parent_notification", _fake_notify)

    cfg = Settings(data_dir=tmp_path / "m2_theater", public_url="https://example.ts.net:8890")
    app = create_app(settings=cfg)
    store: ThreeSeatsStore = app.state.store
    store.set_guardrails("kid1", GuardrailConfig(enabled=True, curfew_start_hour=0, curfew_end_hour=0, daily_hands=20))

    kid_c = TestClient(app)
    owner_c = TestClient(app)
    assert kid_c.post("/api/auth/bind", json={"user_id": "kid1"}).status_code == 200
    assert owner_c.post("/api/auth/bind", json={"user_id": "owner"}).status_code == 200

    # Play one quick hand
    room = kid_c.post(
        "/api/rooms",
        json={"title": "影院测试桌", "bot_ids": ["bot_iron_turtle", "bot_bluff_fox"], "open_face_teaching": True},
    ).json()["room"]
    rid = room["room_id"]
    while not room["snapshot"]["is_hand_ended"]:
        lg = room["legal_actions"]
        act = {"action": "check"} if lg["can_check"] else {"action": "call"}
        room = kid_c.post(f"/api/rooms/{rid}/action", json=act).json()["room"]
    hand_id = room["last_hand_log_id"]
    assert hand_id

    # Before voting: kid recap is hidden
    pre = kid_c.get(f"/api/hands/{hand_id}/theater")
    assert pre.status_code == 200
    assert pre.json()["has_voted"] is False
    assert pre.json()["revealed"] is False
    assert pre.json()["kid_recap"] is None

    # After voting: commentary + kid_recap revealed & vote tally incremented
    post = kid_c.post(f"/api/hands/{hand_id}/vote", json={"choice": "call"})
    assert post.status_code == 200
    tp = post.json()
    assert tp["has_voted"] is True
    assert tp["revealed"] is True
    assert tp["vote_counts"]["call"] == 1
    assert tp["commentary"]
    assert tp["kid_recap"]["verdict"] and tp["kid_recap"]["question"]
    assert len(tp["kid_recap"]["verdict"]) <= 30
    assert len(tp["kid_recap"]["question"]) <= 35

    # Non-admin blocked from parent brief endpoints
    assert kid_c.get("/api/admin/brief/kid1").status_code == 403
    assert kid_c.post("/api/admin/brief/kid1/send").status_code == 403

    # Admin gets brief whose leak_hand_id resolves to a REAL hand
    brief_res = owner_c.get("/api/admin/brief/kid1")
    assert brief_res.status_code == 200
    brief = brief_res.json()["brief"]
    assert brief["leak_hand_id"] == hand_id
    assert brief["leak_replay_url"] == f"https://example.ts.net:8890/?hand={hand_id}"
    assert owner_c.get(f"/api/hands/{brief['leak_hand_id']}").status_code == 200

    # Send brief uses mocked notifier
    send_res = owner_c.post("/api/admin/brief/kid1/send")
    assert send_res.status_code == 200
    assert send_res.json()["sent"] is True
    assert len(sent_messages) == 1
    assert hand_id in sent_messages[0]
