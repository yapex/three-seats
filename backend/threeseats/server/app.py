"""FastAPI HTTP + WebSocket application with ai_reader-style family auth & anti-addiction."""

from __future__ import annotations

import asyncio
import secrets
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator, Literal

from fastapi import FastAPI, HTTPException, Query, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from threeseats.coach.service import CoachService, _compute_hand_summary_facts
from threeseats.config import Settings
from threeseats.db.store import GuardrailConfig, ThreeSeatsStore
from threeseats.engine.hand_engine import fork_hand_from_action, replay_hand_log
from threeseats.engine.models import ActionType, HandNote
from threeseats.roster.catalog import get_character, list_roster
from threeseats.roster.drills import build_preflop_atlas, run_branch_simulation
from threeseats.roster.glossary import load_glossary
from threeseats.server.notifier import send_parent_notification
from threeseats.server.room_manager import RoomManager

AUTH_COOKIE_NAME = "threeseats_user"
AUTH_COOKIE_MAX_AGE = 60 * 60 * 24 * 180  # 180 days


class BindRequest(BaseModel):
    user_id: str
    pin: str = ""


class UnbindRequest(BaseModel):
    pin: str = ""


class UpdatePinRequest(BaseModel):
    pin: str = ""


class UpdateUserRequest(BaseModel):
    name: str | None = None
    level: int | None = None


class CreateRoomRequest(BaseModel):
    title: str = "家庭牌桌"
    bot_ids: list[str] | None = None
    open_face_teaching: bool = True
    step_teaching_mode: bool | None = None
    small_blind: int = Field(default=5, ge=1, le=100)
    big_blind: int = Field(default=10, ge=2, le=200)


class ActionRequest(BaseModel):
    action: ActionType
    amount: int | None = None
    admin_override: bool = False
    reason_tag: str = Field(default="", max_length=60)
    reason_note: str = Field(default="", max_length=80)
    changed_mind: bool = False
    teaching_viewed: bool = False
    estimated_equity_pct: float | None = Field(default=None, ge=0.0, le=100.0)
    actual_equity_pct: float | None = Field(default=None, ge=0.0, le=100.0)


class StepGuideRequest(BaseModel):
    intended_action: ActionType
    intended_amount: int | None = None
    reason_tag: str = Field(default="", max_length=60)
    ask_ai_explain: bool = False


class HandNoteRequest(BaseModel):
    reason_tag: str
    comment: str = Field(default="", max_length=60)
    feynman_explanation: str = Field(default="", max_length=200)


class ForkHandRequest(BaseModel):
    up_to_action_index: int = Field(..., ge=0)
    seat_index: int = Field(..., ge=0, le=5)
    action: ActionType
    amount: int | None = None


class GrantBonusRequest(BaseModel):
    user_id: str
    minutes: int = Field(default=15, ge=0, le=180)
    hands: int = Field(default=15, ge=0, le=200)


class CreateFamilyRequestBody(BaseModel):
    kind: str = "bonus_time"
    detail: str = ""


class ResolveFamilyRequestBody(BaseModel):
    approved: bool = True


class DrillAnswerBody(BaseModel):
    question_id: str
    answer: str


class TheaterVoteBody(BaseModel):
    choice: Literal["fold", "call", "raise"]


class CreateDrillRoomRequest(BaseModel):
    coach_id: str
    variant: str = "default"
    open_face_teaching: bool = False
    step_teaching_mode: bool | None = None


class UpdateStickerRequest(BaseModel):
    sticker: str = ""
    note: str = Field(default="", max_length=30)


class CoachConsultRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=500)
    coach_id: str | None = None
    room_id: str | None = None
    hand_id: str | None = None


def create_app(*, settings: Settings | None = None, coach_service: CoachService | None = None) -> FastAPI:
    cfg = settings or Settings.from_env()
    store = ThreeSeatsStore(cfg)
    coach = coach_service or CoachService(cfg)
    rooms = RoomManager(store, coach_service=coach)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        yield
        await rooms.shutdown()

    app = FastAPI(title="ThreeSeats", version="0.1.0", lifespan=lifespan)
    app.state.settings = cfg
    app.state.store = store
    app.state.rooms = rooms
    app.state.coach_service = coach

    no_store = {"Cache-Control": "no-store"}

    def _resolve_session_user(request: Request) -> dict[str, Any] | None:
        token = request.cookies.get(AUTH_COOKIE_NAME)
        uid = store.verify_user_token(token)
        if not uid:
            return None
        return store.get_user(uid)

    def _require_user(request: Request) -> dict[str, Any]:
        user = _resolve_session_user(request)
        if not user:
            raise HTTPException(status_code=401, detail="请先选择你的家庭成员身份")
        return user

    def _require_admin(request: Request) -> dict[str, Any]:
        user = _require_user(request)
        if user["role"] != "admin":
            raise HTTPException(status_code=403, detail="仅家长管理员可执行此操作")
        return user

    def _resolve_effective_user_id(request: Request, view_user: str | None = None) -> str:
        session_user = _require_user(request)
        target = view_user or request.headers.get("X-View-User")
        if target and target != session_user["id"]:
            if session_user["role"] != "admin":
                raise HTTPException(status_code=403, detail="仅家长可切换查看其他成员档案")
            if not store.get_user(target):
                raise HTTPException(status_code=404, detail="目标成员不存在")
            return target
        return session_user["id"]

    # ------------------------------------------------------------------
    # Health & Glossary
    # ------------------------------------------------------------------

    @app.get("/api/health")
    def health() -> JSONResponse:
        return JSONResponse(
            {
                "status": "ok",
                "app": "ThreeSeats",
                "version": "0.1.0",
                "frontend_built": (cfg.frontend_dist_dir / "index.html").exists(),
                "coach_hot_provider": cfg.coach_hot_provider,
                "coach_deep_provider": cfg.coach_deep_provider,
                "notify_provider": cfg.notify_provider,
            },
            headers=no_store,
        )

    @app.get("/api/glossary")
    def get_glossary() -> dict[str, Any]:
        return {"entries": [e.model_dump() for e in load_glossary()]}

    # ------------------------------------------------------------------
    # Family Auth & Device Binding (mirrors ai_reader)
    # ------------------------------------------------------------------

    @app.get("/api/auth/me")
    def auth_me(request: Request) -> JSONResponse:
        user = _resolve_session_user(request)
        guard = store.evaluate_guardrails(user["id"]).model_dump() if user else None
        ctx = store.build_player_coach_context(user["id"]) if user else None
        return JSONResponse(
            {
                "bound": user is not None,
                "user": user,
                "has_admin_pin": store.has_admin_pin(),
                "users": store.list_users(),
                "guardrails": guard,
                "coach_context": ctx,
            },
            headers=no_store,
        )

    @app.post("/api/auth/bind")
    def auth_bind(body: BindRequest, response: Response) -> dict[str, Any]:
        target = store.get_user(body.user_id)
        if not target:
            raise HTTPException(status_code=404, detail="成员不存在")
        if target["role"] == "admin" and store.has_admin_pin():
            if not store.verify_admin_pin(body.pin):
                raise HTTPException(status_code=403, detail="家长 PIN 不正确")
        response.set_cookie(
            key=AUTH_COOKIE_NAME,
            value=store.sign_user_token(target["id"]),
            max_age=AUTH_COOKIE_MAX_AGE,
            httponly=True,
            samesite="lax",
            path="/",
        )
        return {
            "bound": True,
            "user": target,
            "has_admin_pin": store.has_admin_pin(),
            "users": store.list_users(),
            "guardrails": store.evaluate_guardrails(target["id"]).model_dump(),
            "coach_context": store.build_player_coach_context(target["id"]),
        }

    @app.post("/api/auth/unbind")
    def auth_unbind(request: Request, body: UnbindRequest, response: Response) -> dict[str, Any]:
        session_user = _resolve_session_user(request)
        if session_user and session_user["role"] != "admin" and store.has_admin_pin():
            if not store.verify_admin_pin(body.pin):
                raise HTTPException(status_code=403, detail="需要输入正确的家长 PIN 才能切换设备身份")
        response.delete_cookie(key=AUTH_COOKIE_NAME, path="/", samesite="lax")
        return {
            "bound": False,
            "user": None,
            "has_admin_pin": store.has_admin_pin(),
            "users": store.list_users(),
        }

    @app.put("/api/auth/pin")
    def auth_set_pin(request: Request, body: UpdatePinRequest) -> dict[str, Any]:
        _require_admin(request)
        try:
            has_pin = store.set_admin_pin(body.pin)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"has_admin_pin": has_pin}

    @app.patch("/api/users/{user_id}")
    def patch_user(user_id: str, request: Request, body: UpdateUserRequest) -> dict[str, Any]:
        _require_admin(request)
        try:
            updated = store.update_user_profile(user_id, name=body.name, level=body.level)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"user": updated}

    @app.post("/api/users/me/refill")
    def refill_my_beans(request: Request) -> dict[str, Any]:
        user = _require_user(request)
        updated = store.refill_beans(user["id"], 500)
        return {"user": updated}

    # ------------------------------------------------------------------
    # Hireable Coach & Sparring Roster
    # ------------------------------------------------------------------

    @app.get("/api/roster")
    def get_roster(request: Request, view_user: str | None = Query(default=None)) -> dict[str, Any]:
        uid = _resolve_effective_user_id(request, view_user)
        user = store.get_user(uid)
        assert user is not None
        unlocked = set(user["unlocked_roster"])
        items = []
        for c in list_roster():
            d = c.model_dump()
            d["unlocked"] = c.id in unlocked
            d["hired"] = c.id == user["active_coach_id"]
            items.append(d)
        return {"roster": items, "user": user}

    @app.post("/api/roster/{char_id}/unlock")
    def unlock_roster(char_id: str, request: Request) -> dict[str, Any]:
        user = _require_user(request)
        try:
            updated = store.unlock_character_with_beans(user["id"], char_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"user": updated}

    @app.post("/api/roster/{char_id}/hire")
    def hire_coach(char_id: str, request: Request) -> dict[str, Any]:
        user = _require_user(request)
        try:
            updated = store.update_user_profile(user["id"], active_coach_id=char_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"user": updated}

    # ------------------------------------------------------------------
    # M3 Preflop 13x13 Sticker Atlas
    # ------------------------------------------------------------------

    @app.get("/api/atlas/preflop")
    def get_preflop_atlas(request: Request, view_user: str | None = Query(default=None)) -> dict[str, Any]:
        uid = _resolve_effective_user_id(request, view_user)
        return build_preflop_atlas(store.get_preflop_stickers(uid))

    @app.put("/api/atlas/preflop/{combo}")
    def put_preflop_sticker(combo: str, request: Request, body: UpdateStickerRequest) -> dict[str, Any]:
        user = _require_user(request)
        try:
            stickers = store.set_preflop_sticker(user["id"], combo, body.sticker, body.note)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return build_preflop_atlas(stickers)

    # ------------------------------------------------------------------
    # Rooms, Gameplay, Probability Teaching & WebSocket Sync
    # ------------------------------------------------------------------

    @app.get("/api/rooms")
    def list_rooms(request: Request) -> dict[str, Any]:
        _require_user(request)
        return {"rooms": rooms.list_rooms_summary()}

    @app.post("/api/rooms")
    async def create_room(request: Request, body: CreateRoomRequest) -> dict[str, Any]:
        user = _require_user(request)
        guard = store.evaluate_guardrails(user["id"])
        if not guard.allowed:
            raise HTTPException(status_code=403, detail=guard.reason)
        room = rooms.create_room(
            host_user_id=user["id"],
            title=body.title,
            bot_ids=body.bot_ids,
            open_face_teaching=body.open_face_teaching,
            step_teaching_mode=body.step_teaching_mode,
            small_blind=body.small_blind,
            big_blind=body.big_blind,
        )
        ok, err = rooms.start_new_hand(room.room_id, requested_by=user["id"])
        if not ok:
            raise HTTPException(status_code=403, detail=err or "当前无法发牌")
        await rooms.drive_bots_until_human_or_end(room.room_id, delay_sec=0.05)
        return {"room": rooms.build_room_view_for(room.room_id, user["id"])}

    @app.post("/api/rooms/drill")
    async def create_drill_room_endpoint(request: Request, body: CreateDrillRoomRequest) -> dict[str, Any]:
        user = _require_user(request)
        guard = store.evaluate_guardrails(user["id"])
        if not guard.allowed:
            raise HTTPException(status_code=403, detail=guard.reason)
        try:
            room = rooms.create_drill_room(
                host_user_id=user["id"],
                coach_id=body.coach_id,
                variant=body.variant,
                open_face_teaching=body.open_face_teaching,
                step_teaching_mode=body.step_teaching_mode,
            )
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except (KeyError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        ok, err = rooms.start_new_hand(room.room_id, requested_by=user["id"])
        if not ok:
            raise HTTPException(status_code=403, detail=err or "当前无法发牌")
        await rooms.drive_bots_until_human_or_end(room.room_id, delay_sec=0.05)
        return {"room": rooms.build_room_view_for(room.room_id, user["id"])}

    @app.post("/api/rooms/{room_id}/sprint-fast-forward")
    async def sprint_fast_forward(room_id: str, request: Request) -> dict[str, Any]:
        user = _require_user(request)
        try:
            room_view = rooms.finish_sprint_hand(room_id, user["id"])
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        await rooms.broadcast_room(room_id)
        return {"room": room_view}

    @app.post("/api/rooms/{room_id}/join")
    async def join_room(room_id: str, request: Request) -> dict[str, Any]:
        user = _require_user(request)
        guard = store.evaluate_guardrails(user["id"])
        if not guard.allowed:
            raise HTTPException(status_code=403, detail=guard.reason)
        try:
            rooms.join_room(room_id, user["id"])
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        await rooms.broadcast_room(room_id)
        return {"room": rooms.build_room_view_for(room_id, user["id"])}

    @app.get("/api/rooms/{room_id}")
    def get_room(room_id: str, request: Request) -> dict[str, Any]:
        user = _require_user(request)
        try:
            return {"room": rooms.build_room_view_for(room_id, user["id"])}
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/rooms/{room_id}/deal")
    async def deal_next_hand(room_id: str, request: Request) -> dict[str, Any]:
        user = _require_user(request)
        try:
            ok, err = rooms.start_new_hand(room_id, requested_by=user["id"])
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        if not ok:
            raise HTTPException(status_code=403, detail=err or "已达防沉迷上限")
        await rooms.broadcast_room(room_id)
        await rooms.drive_bots_until_human_or_end(room_id, delay_sec=0.25)
        await rooms.broadcast_room(room_id)
        return {"room": rooms.build_room_view_for(room_id, user["id"])}

    @app.post("/api/rooms/{room_id}/action")
    async def post_action(room_id: str, request: Request, body: ActionRequest) -> dict[str, Any]:
        user = _require_user(request)
        is_override = bool(body.admin_override and user["role"] == "admin")
        try:
            rec = rooms.apply_human_action(
                room_id,
                user["id"],
                body.action,
                body.amount,
                is_admin_override=is_override,
                reason_tag=body.reason_tag,
                reason_note=body.reason_note,
                changed_mind=body.changed_mind,
                teaching_viewed=body.teaching_viewed,
                estimated_equity_pct=body.estimated_equity_pct,
                actual_equity_pct=body.actual_equity_pct,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        await rooms.broadcast_room(room_id)
        await rooms.drive_bots_until_human_or_end(room_id, delay_sec=0.35)
        await rooms.broadcast_room(room_id)
        return {"action": rec, "room": rooms.build_room_view_for(room_id, user["id"])}

    @app.post("/api/rooms/{room_id}/toggle-open-face")
    async def toggle_open_face(room_id: str, request: Request) -> dict[str, Any]:
        user = _require_user(request)
        room = rooms.rooms.get(room_id)
        if not room:
            raise HTTPException(status_code=404, detail="房间不存在")
        if user["role"] != "admin" and room.host_user_id != user["id"]:
            raise HTTPException(status_code=403, detail="仅家长或房主可切换明牌教学模式")
        room.open_face_teaching = not room.open_face_teaching
        await rooms.broadcast_room(room_id)
        return {"open_face_teaching": room.open_face_teaching}

    @app.post("/api/rooms/{room_id}/toggle-step-teaching")
    async def toggle_step_teaching(room_id: str, request: Request) -> dict[str, Any]:
        user = _require_user(request)
        room = rooms.rooms.get(room_id)
        if not room:
            raise HTTPException(status_code=404, detail="房间不存在")
        humans = [s for s in room.seats if not s.is_bot]
        is_solo_seated = len(humans) == 1 and humans[0].player_id == user["id"]
        if user["role"] != "admin" and room.host_user_id != user["id"] and not is_solo_seated:
            raise HTTPException(status_code=403, detail="仅家长、房主或单人玩家可切换逐决策教学模式")
        room.step_teaching_mode = not room.step_teaching_mode
        await rooms.broadcast_room(room_id)
        return {"step_teaching_mode": room.step_teaching_mode}

    @app.post("/api/rooms/{room_id}/step-guide")
    async def room_step_guide(room_id: str, request: Request, body: StepGuideRequest) -> dict[str, Any]:
        user = _require_user(request)
        try:
            guide = await rooms.build_step_teaching_guide(
                room_id,
                user["id"],
                intended_action=body.intended_action,
                intended_amount=body.intended_amount,
                reason_tag=body.reason_tag,
                ask_ai_explain=body.ask_ai_explain,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"guide": guide}

    @app.get("/api/rooms/{room_id}/probability")
    def room_probability(room_id: str, request: Request) -> dict[str, Any]:
        user = _require_user(request)
        try:
            return {"breakdown": rooms.get_probability_teaching(room_id, user["id"])}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/rooms/{room_id}/ask-coach")
    async def room_ask_coach(room_id: str, request: Request) -> dict[str, Any]:
        user = _require_user(request)
        try:
            res = await rooms.ask_coach_socratic_async(room_id, user["id"])
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        await rooms.broadcast_room(room_id)
        return res

    @app.websocket("/ws/rooms/{room_id}")
    async def ws_room(websocket: WebSocket, room_id: str) -> None:
        token = websocket.cookies.get(AUTH_COOKIE_NAME)
        uid = store.verify_user_token(token)
        if not uid or room_id not in rooms.rooms:
            await websocket.close(code=4401)
            return

        await websocket.accept()
        room = rooms.rooms[room_id]
        room.connections.setdefault(uid, set()).add(websocket)
        await websocket.send_json({"type": "room_state", "data": rooms.build_room_view_for(room_id, uid)})
        try:
            while True:
                msg = await websocket.receive_json()
                mtype = msg.get("type")
                if mtype == "heartbeat":
                    seat = next((s for s in room.seats if s.player_id == uid), None)
                    if seat:
                        seat.last_heartbeat_ts = __import__("time").time()
                        seat.away = False
                    if room.engine and not room.engine.is_hand_ended:
                        store.record_active_play(uid, seconds_delta=10)
                    await websocket.send_json(
                        {"type": "guardrails", "data": store.evaluate_guardrails(uid).model_dump()}
                    )
        except WebSocketDisconnect:
            pass
        finally:
            room.connections.get(uid, set()).discard(websocket)

    # ------------------------------------------------------------------
    # Hand History, Timeline Replay & Branch Forking
    # ------------------------------------------------------------------

    @app.get("/api/hands")
    def list_hands(
        request: Request,
        highlights_only: bool = Query(default=False),
        view_user: str | None = Query(default=None),
    ) -> dict[str, Any]:
        uid = _resolve_effective_user_id(request, view_user)
        user = store.get_user(uid)
        assert user is not None
        # Admin without explicit view_user sees all family hands
        filter_uid = None if (user["role"] == "admin" and not view_user and not request.headers.get("X-View-User")) else uid
        return {"hands": store.list_hands(user_id=filter_uid, limit=40, highlights_only=highlights_only)}

    @app.get("/api/hands/{hand_id}")
    def get_hand_detail(hand_id: str, request: Request) -> dict[str, Any]:
        user = _require_user(request)
        log = store.get_hand(hand_id)
        if not log:
            raise HTTPException(status_code=404, detail="手牌记录不存在")
        participants = {p.player_id for p in log.players}
        if user["role"] != "admin" and user["id"] not in participants:
            raise HTTPException(status_code=403, detail="无权查看其他成员的私人单人手牌")
        # Reconstruct step-by-step snapshots for timeline scrubber
        replayed = replay_hand_log(log)
        return {
            "hand": log.model_dump(),
            "verified_final_stacks": replayed.stacks,
            "step_reasons": store.get_hand_step_reasons(hand_id),
        }

    @app.post("/api/hands/{hand_id}/notes")
    def add_hand_note(hand_id: str, request: Request, body: HandNoteRequest) -> dict[str, Any]:
        user = _require_user(request)
        try:
            updated = store.append_hand_note(
                hand_id,
                HandNote(
                    player_id=user["id"],
                    reason_tag=body.reason_tag,
                    comment=body.comment,
                    feynman_explanation=body.feynman_explanation,
                ),
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return {"hand": updated.model_dump()}

    @app.post("/api/hands/{hand_id}/fork")
    def fork_hand(hand_id: str, request: Request, body: ForkHandRequest) -> dict[str, Any]:
        user = _require_user(request)
        log = store.get_hand(hand_id)
        if not log:
            raise HTTPException(status_code=404, detail="原手牌不存在")
        participants = {p.player_id for p in log.players}
        if user["role"] != "admin" and user["id"] not in participants:
            raise HTTPException(status_code=403, detail="无权分叉其他成员的私人单人手牌")
        fork_id = f"{hand_id}_fork_{body.up_to_action_index}_{secrets.token_hex(2)}"
        try:
            forked_log, comparison = run_branch_simulation(
                log,
                fork_hand_id=fork_id,
                up_to_action_index=body.up_to_action_index,
                override_action=(body.seat_index, body.action, body.amount),
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        store.save_hand(forked_log, session_id=f"fork:{hand_id}", level=int(user["level"]))
        return {
            "fork_hand_id": fork_id,
            "branch_parent_id": log.hand_id,
            "snapshot": {
                "hand_id": fork_id,
                "street": "showdown" if len(forked_log.board) == 5 else "ended",
                "pot_total": sum(p.amount for p in forked_log.pots),
                "board": forked_log.board,
                "is_hand_ended": True,
            },
            "forked_hand": forked_log.model_dump(),
            "comparison": comparison,
        }

    @app.get("/api/hands/{hand_id}/branches")
    def get_hand_branches(hand_id: str, request: Request) -> dict[str, Any]:
        user = _require_user(request)
        log = store.get_hand(hand_id)
        if not log:
            raise HTTPException(status_code=404, detail="原手牌不存在")
        participants = {p.player_id for p in log.players}
        if user["role"] != "admin" and user["id"] not in participants:
            raise HTTPException(status_code=403, detail="无权查看其他成员的私人单人手牌")
        return {"branches": store.list_hand_branches(hand_id)}

    # ------------------------------------------------------------------
    # Theater Voting & AI Recap (Single Ledger)
    # ------------------------------------------------------------------

    def _build_name_map() -> dict[str, str]:
        name_map = {u["id"]: u["name"] for u in store.list_users()}
        for c in list_roster():
            name_map[c.id] = c.name
        return name_map

    async def _ensure_theater_cache(hand_id: str, log: Any, user: dict[str, Any]) -> dict[str, Any]:
        cached = store.get_hand_recap_cache(hand_id)
        if cached and "commentary" in cached and "kid_recap" in cached:
            return cached
        name_map = _build_name_map()
        level = int(user.get("level", 1))
        ctx = store.build_player_coach_context(user["id"])
        commentary_reply = await coach.generate_highlight_commentary(log, name_map=name_map, level=level)
        recap, recap_provider, recap_fb = await coach.generate_kid_recap(
            log, user=user, coach_context=ctx, name_map=name_map
        )
        data = {
            "commentary": commentary_reply.text,
            "kid_recap": recap.model_dump(),
            "provider_used": recap_provider,
            "commentary_provider": commentary_reply.provider_used,
            "fallback_triggered": bool(commentary_reply.fallback_triggered or recap_fb),
        }
        store.save_hand_recap_cache(hand_id, data)
        return data

    def _format_theater_response(
        hand_id: str,
        user: dict[str, Any],
        votes: list[dict[str, Any]],
        *,
        revealed: bool,
        cache: dict[str, Any] | None,
    ) -> dict[str, Any]:
        counts = {"fold": 0, "call": 0, "raise": 0}
        my_choice = None
        for v in votes:
            ch = v["choice"]
            if ch in counts:
                counts[ch] += 1
            if v["user_id"] == user["id"]:
                my_choice = ch
        return {
            "hand_id": hand_id,
            "prompt": "如果时间倒流回到关键一圈，你会怎么打？先投一票再揭晓 AI 教练复盘！",
            "options": [
                {"value": "fold", "label": "扔牌止损"},
                {"value": "call", "label": "跟注看牌"},
                {"value": "raise", "label": "加注施压"},
            ],
            "votes": votes,
            "vote_counts": counts,
            "has_voted": my_choice is not None,
            "my_choice": my_choice,
            "revealed": revealed,
            "commentary": cache.get("commentary") if (revealed and cache) else None,
            "kid_recap": cache.get("kid_recap") if (revealed and cache) else None,
            "provider_used": cache.get("provider_used") if (revealed and cache) else None,
        }

    @app.get("/api/hands/{hand_id}/theater")
    async def get_hand_theater(hand_id: str, request: Request, reveal: bool = Query(default=False)) -> dict[str, Any]:
        user = _require_user(request)
        log = store.get_hand(hand_id)
        if not log:
            raise HTTPException(status_code=404, detail="手牌记录不存在")
        participants = {p.player_id for p in log.players}
        if user["role"] != "admin" and user["id"] not in participants:
            raise HTTPException(status_code=403, detail="无权查看其他成员的私人单人手牌")
        votes = store.list_theater_votes(hand_id)
        has_voted = any(v["user_id"] == user["id"] for v in votes)
        should_reveal = has_voted or (reveal and user["role"] == "admin")
        cache = await _ensure_theater_cache(hand_id, log, user) if should_reveal else None
        return _format_theater_response(hand_id, user, votes, revealed=should_reveal, cache=cache)

    @app.post("/api/hands/{hand_id}/vote")
    async def post_hand_vote(hand_id: str, request: Request, body: TheaterVoteBody) -> dict[str, Any]:
        user = _require_user(request)
        log = store.get_hand(hand_id)
        if not log:
            raise HTTPException(status_code=404, detail="手牌记录不存在")
        participants = {p.player_id for p in log.players}
        if user["role"] != "admin" and user["id"] not in participants:
            raise HTTPException(status_code=403, detail="无权参与其他成员的私人单人手牌投票")
        votes = store.cast_theater_vote(hand_id, user["id"], body.choice)
        cache = await _ensure_theater_cache(hand_id, log, user)
        return _format_theater_response(hand_id, user, votes, revealed=True, cache=cache)

    # ------------------------------------------------------------------
    # Always-Accessible 1-on-1 AI Coach Consultation
    # ------------------------------------------------------------------

    @app.get("/api/coach/chat")
    def get_coach_chat(
        request: Request,
        room_id: str | None = Query(default=None),
        hand_id: str | None = Query(default=None),
    ) -> dict[str, Any]:
        user = _require_user(request)
        unlocked = set(user["unlocked_roster"])
        available_coaches = [
            {
                "id": c.id,
                "name": c.name,
                "title": c.title,
                "min_level": c.min_level,
            }
            for c in list_roster()
            if c.kind == "coach" and (user["role"] == "admin" or c.id in unlocked)
        ]
        live_context: dict[str, Any] | None = None
        if room_id and room_id in rooms.rooms:
            live_context = rooms.build_live_coach_context(room_id, user["id"])
        elif hand_id:
            log = store.get_hand(hand_id)
            if log:
                participants = {p.player_id for p in log.players}
                if user["role"] == "admin" or user["id"] in participants:
                    hs = _compute_hand_summary_facts(log, name_map=_build_name_map())
                    live_context = {
                        "kind": "hand",
                        "hand_id": hand_id,
                        "board": hs.get("board") or [],
                        "action_count": hs.get("action_count", 0),
                        "winners": hs.get("winners") or [],
                    }
        return {
            "messages": store.list_coach_messages(user["id"], limit=30),
            "active_coach_id": user["active_coach_id"],
            "available_coaches": available_coaches,
            "live_context": live_context,
        }

    @app.delete("/api/coach/chat")
    def delete_coach_chat(request: Request) -> dict[str, Any]:
        user = _require_user(request)
        store.clear_coach_messages(user["id"])
        return {"cleared": True}

    @app.post("/api/coach/chat")
    async def post_coach_chat(request: Request, body: CoachConsultRequest) -> dict[str, Any]:
        user = _require_user(request)
        coach_id = body.coach_id or user["active_coach_id"]
        try:
            char = get_character(coach_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=f"教练不存在: {coach_id}") from exc
        if char.kind != "coach":
            raise HTTPException(status_code=400, detail="只能向教练角色发起一对一咨询")
        if user["role"] != "admin" and coach_id not in user["unlocked_roster"]:
            raise HTTPException(status_code=403, detail="该教练尚未解锁，请先在教练馆解锁")

        attached_facts: dict[str, Any] = {}
        context_ref = ""
        in_active_hand = False
        live_ctx: dict[str, Any] | None = None

        if body.room_id and body.room_id in rooms.rooms:
            # ALWAYS go through privacy-clipped live context builder; never read hidden opponent cards
            live_ctx = rooms.build_live_coach_context(body.room_id, user["id"])
            in_active_hand = bool(live_ctx["in_active_hand"])
            attached_facts["live_table_brief"] = live_ctx["live_table_brief"]
            attached_facts["room_summary"] = {
                "title": live_ctx["title"],
                "hand_number": live_ctx["hand_number"],
                "street": live_ctx["street"],
                "board": live_ctx["board"],
                "pot_total": live_ctx["pot_total"],
                "my_hole_cards": live_ctx["my_hole_cards"],
                "legal_actions": live_ctx["legal_actions"],
                "open_face_teaching": live_ctx["open_face_teaching"],
                "is_my_turn": live_ctx["is_my_turn"],
                "to_call": live_ctx["to_call"],
            }
            attached_facts["seats"] = live_ctx["seats"]
            attached_facts["action_history"] = live_ctx["action_history"]
            attached_facts["table_talk"] = live_ctx["table_talk"]
            if live_ctx["my_step_reasons"]:
                attached_facts["my_step_reasons"] = live_ctx["my_step_reasons"]
            if live_ctx["probability"] is not None:
                attached_facts["probability"] = live_ctx["probability"]
            if live_ctx["ended_hand_summary"] is not None:
                attached_facts["hand_summary"] = live_ctx["ended_hand_summary"]
            context_ref = f"room:{body.room_id}"
        elif body.hand_id:
            log = store.get_hand(body.hand_id)
            if not log:
                raise HTTPException(status_code=404, detail="关联的手牌不存在")
            participants = {p.player_id for p in log.players}
            if user["role"] != "admin" and user["id"] not in participants:
                raise HTTPException(status_code=403, detail="无权引用其他成员的私人单人手牌")
            attached_facts["hand_summary"] = _compute_hand_summary_facts(log, name_map=_build_name_map())
            if log.notes:
                attached_facts["hand_notes"] = [n.model_dump() for n in log.notes]
            context_ref = f"hand:{body.hand_id}"

        if user["role"] == "admin":
            kids_overview = []
            for m in store.list_users():
                if m["role"] != "member":
                    continue
                kctx = store.build_player_coach_context(m["id"])
                kids_overview.append(
                    {
                        "name": m["name"],
                        "level": m["level"],
                        "top_leak_tag": kctx.get("top_leak_tag"),
                        "bad_call_rate": (kctx.get("recent_20_stats") or {}).get("bad_call_rate"),
                        "recent_win_moment": kctx.get("recent_win_moment"),
                    }
                )
            if kids_overview:
                attached_facts["kids_overview"] = kids_overview

        prior_rows = store.list_coach_messages(user["id"], limit=8)
        history = [{"role": r["role"], "content": r["content"]} for r in prior_rows]
        player_ctx = store.build_player_coach_context(user["id"])

        clean_msg = body.message.strip()
        store.append_coach_message(user["id"], coach_id, "user", clean_msg, context_ref=context_ref)
        reply = await coach.consult_one_on_one(
            user=user,
            coach=char,
            message=clean_msg,
            history=history,
            player_context=player_ctx,
            attached_facts=attached_facts,
            in_active_hand=in_active_hand,
        )
        assistant_msg = store.append_coach_message(
            user["id"],
            coach_id,
            "assistant",
            reply.text,
            provider_used=reply.provider_used,
            context_ref=context_ref,
        )
        return {
            "reply": reply.model_dump(),
            "message": assistant_msg,
            "context_ref": context_ref,
            "messages": store.list_coach_messages(user["id"], limit=30),
            "live_context": live_ctx,
        }

    # ------------------------------------------------------------------
    # 3-Minute Mini-Theater Drills
    # ------------------------------------------------------------------

    @app.get("/api/drill/question")
    def drill_question(request: Request, kind: str = Query(default="hand_rank")) -> dict[str, Any]:
        user = _require_user(request)
        guard = store.evaluate_guardrails(user["id"])
        if not guard.allowed:
            raise HTTPException(status_code=403, detail=guard.reason)
        return rooms.generate_drill_question(user["id"], kind=kind)

    @app.post("/api/drill/answer")
    def drill_answer(request: Request, body: DrillAnswerBody) -> dict[str, Any]:
        user = _require_user(request)
        try:
            return rooms.grade_drill_answer(user["id"], body.question_id, body.answer)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    # ------------------------------------------------------------------
    # Requests & Parent Admin Console (Strict Admin-Only)
    # ------------------------------------------------------------------

    @app.post("/api/requests")
    async def submit_request(request: Request, body: CreateFamilyRequestBody) -> dict[str, Any]:
        user = _require_user(request)
        req = store.create_request(user["id"], body.kind, body.detail)
        guard = store.evaluate_guardrails(user["id"])
        msg = (
            f"【ThreeSeats 申请】{user['name']} 发起了「{body.kind}」申请"
            f"（今日已玩 {guard.used_seconds // 60} 分钟 / {guard.used_hands} 手）。"
            f"备注：{body.detail or '无'}。可在家长端批准或运行 threeseats-admin grant --user {user['id']}。"
        )
        asyncio.create_task(send_parent_notification(cfg, msg))
        return {"request": req}

    @app.get("/api/admin/overview")
    def admin_overview(request: Request) -> dict[str, Any]:
        _require_admin(request)
        members = []
        for u in store.list_users():
            members.append(
                {
                    "user": u,
                    "guardrails_config": store.get_guardrails(u["id"]).model_dump(),
                    "guardrails_eval": store.evaluate_guardrails(u["id"]).model_dump(),
                    "coach_context": store.build_player_coach_context(u["id"]),
                }
            )
        return {
            "members": members,
            "pending_requests": store.list_requests(status="pending"),
            "rooms": rooms.list_rooms_summary(),
            "has_admin_pin": store.has_admin_pin(),
        }

    @app.put("/api/admin/guardrails/{user_id}")
    def admin_set_guardrails(user_id: str, request: Request, body: GuardrailConfig) -> dict[str, Any]:
        _require_admin(request)
        try:
            saved = store.set_guardrails(user_id, body, actor="owner")
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return {"guardrails_config": saved.model_dump(), "guardrails_eval": store.evaluate_guardrails(user_id).model_dump()}

    @app.post("/api/admin/grant-bonus")
    async def admin_grant_bonus(request: Request, body: GrantBonusRequest) -> dict[str, Any]:
        _require_admin(request)
        try:
            ev = store.grant_daily_bonus(body.user_id, minutes=body.minutes, hands=body.hands, actor="owner")
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        # Broadcast updated guardrail state to any active room
        for rid in list(rooms.rooms):
            await rooms.broadcast_room(rid)
        return {"guardrails_eval": ev.model_dump()}

    @app.post("/api/admin/requests/{req_id}/resolve")
    async def admin_resolve_request(req_id: str, request: Request, body: ResolveFamilyRequestBody) -> dict[str, Any]:
        _require_admin(request)
        try:
            req = store.resolve_request(req_id, approved=body.approved, actor="owner")
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        for rid in list(rooms.rooms):
            await rooms.broadcast_room(rid)
        return {"request": req}

    @app.get("/api/admin/brief/{user_id}")
    async def admin_get_brief(user_id: str, request: Request) -> dict[str, Any]:
        _require_admin(request)
        kid = store.get_user(user_id)
        if not kid:
            raise HTTPException(status_code=404, detail="成员不存在")
        ctx = store.build_player_coach_context(user_id)
        recent = store.list_hands(user_id=user_id, limit=20)
        brief = await coach.generate_parent_brief(
            kid_user=kid,
            coach_context=ctx,
            recent_hands=recent,
            public_url=cfg.public_url,
        )
        return {"brief": brief.model_dump()}

    @app.post("/api/admin/brief/{user_id}/send")
    async def admin_send_brief(user_id: str, request: Request) -> dict[str, Any]:
        _require_admin(request)
        kid = store.get_user(user_id)
        if not kid:
            raise HTTPException(status_code=404, detail="成员不存在")
        ctx = store.build_player_coach_context(user_id)
        recent = store.list_hands(user_id=user_id, limit=20)
        brief = await coach.generate_parent_brief(
            kid_user=kid,
            coach_context=ctx,
            recent_hands=recent,
            public_url=cfg.public_url,
        )
        msg = (
            f"【ThreeSeats 幕后小抄】{brief.user_name}\n"
            f"1) 亮点：{brief.progress_line}\n"
            f"2) 漏勺：{brief.leak_line}"
            + (f" ({brief.leak_replay_url})" if brief.leak_replay_url else "")
            + f"\n3) 引导：{brief.next_session_tip}"
        )
        sent = await send_parent_notification(cfg, msg)
        return {"sent": sent, "brief": brief.model_dump()}

    @app.get("/api/export/hands.json")
    def export_hands(request: Request) -> JSONResponse:
        _require_admin(request)
        return JSONResponse({"hands": store.export_all_hands()}, headers=no_store)

    # Loopback-only reload endpoint called by local `threeseats-admin` CLI
    @app.post("/api/internal/reload-guardrails")
    async def internal_reload(request: Request) -> dict[str, Any]:
        client_host = request.client.host if request.client else ""
        if client_host not in ("127.0.0.1", "::1", "testclient"):
            raise HTTPException(status_code=403, detail="Loopback only")
        for rid in list(rooms.rooms):
            await rooms.broadcast_room(rid)
        return {"reloaded": True}

    # ------------------------------------------------------------------
    # Static Frontend PWA Hosting (when frontend/dist exists)
    # ------------------------------------------------------------------

    dist = cfg.frontend_dist_dir
    if (dist / "assets").exists():
        app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")

    @app.get("/{full_path:path}")
    def serve_spa(full_path: str) -> Response:
        if full_path.startswith("api/") or full_path.startswith("ws/"):
            raise HTTPException(status_code=404, detail="Not found")
        candidate = dist / full_path
        if full_path and candidate.is_file():
            return FileResponse(candidate)
        index_file = dist / "index.html"
        if index_file.is_file():
            return FileResponse(index_file, headers=no_store)
        return JSONResponse(
            {"app": "ThreeSeats", "message": "Backend running; build frontend/ to serve PWA."},
            headers=no_store,
        )

    return app
