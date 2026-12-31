"""Multi-room server-authoritative table manager (1-3 humans + style bots + coach)."""

from __future__ import annotations

import asyncio
import random
import secrets
import time
from dataclasses import dataclass, field
from typing import Any

from fastapi import WebSocket

from threeseats.coach.models import CoachEventPacket
from threeseats.coach.service import CoachService, _compute_hand_summary_facts
from threeseats.db.store import ThreeSeatsStore
from threeseats.engine.equity import (
    build_probability_breakdown,
    calculate_deterministic_equity,
    evaluate_hand,
)
from threeseats.engine.hand_engine import HandConfig, HandEngine, PlayerSeat
from threeseats.engine.models import ActionType
from threeseats.roster.bot_ai import decide_bot_action
from threeseats.roster.catalog import get_character
from threeseats.roster.drills import hole_cards_to_combo, resolve_tournament_level
from threeseats.roster.estimation import (
    CALIBRATION_BUCKETS,
    bucket_for_equity,
    build_postflop_mental_model,
    estimate_preflop_mental_model,
    grade_expectation_gap,
)
from threeseats.server.notifier import send_parent_notification

DEFAULT_BOT_IDS = ["bot_iron_turtle", "bot_bluff_fox", "bot_calling_bear"]


@dataclass
class RoomSeat:
    seat_index: int
    player_id: str
    display_name: str
    is_bot: bool
    stack: int
    avatar_color: str = "emerald"
    bot_character_id: str | None = None
    last_heartbeat_ts: float = field(default_factory=time.time)
    away: bool = False
    rhythm_energy: int = 100
    loss_streak: int = 0
    last_bubble: str = ""
    last_bubble_ts: float = 0.0


@dataclass
class CoachMessage:
    coach_id: str
    coach_name: str
    kind: str  # "micro_goal" | "bad_call_warn" | "good_fold_praise" | "socratic" | "soft_stop" | "highlight"
    text: str
    ts: float = field(default_factory=time.time)


@dataclass
class RoomSession:
    room_id: str
    title: str
    host_user_id: str
    open_face_teaching: bool = True
    step_teaching_mode: bool = True
    step_reasons: list[dict[str, Any]] = field(default_factory=list)
    table_talk: list[dict[str, Any]] = field(default_factory=list)
    small_blind: int = 5
    big_blind: int = 10
    starting_stack: int = 200
    seats: list[RoomSeat] = field(default_factory=list)
    button_seat: int = 0
    hand_number: int = 0
    engine: HandEngine | None = None
    hand_saved: bool = False
    last_hand_log_id: str | None = None
    turn_started_ts: float = field(default_factory=time.time)
    recent_proactive_hands: list[int] = field(default_factory=list)
    coach_messages: dict[str, list[CoachMessage]] = field(default_factory=dict)
    connections: dict[str, set[WebSocket]] = field(default_factory=dict)
    paused_reason: str | None = None
    # M3 pluggable drill & tournament metadata
    drill_coach_id: str | None = None
    drill_mode: str | None = None  # "preflop_flop_sprint" | "blind_turbo" | "heads_up"
    target_hands: int | None = None
    allow_rebuy: bool = True
    ante: int = 0
    blind_schedule: list[dict[str, int]] = field(default_factory=list)
    blind_level: int = 1
    next_blind_in_hands: int = 0
    sprint_combos_played: list[str] = field(default_factory=list)
    tournament_finished: bool = False
    tournament_winner_name: str | None = None
    eliminated_names: list[str] = field(default_factory=list)
    _heads_up_announced: bool = False


class RoomManager:
    """Manages active poker tables, bot pacing, privacy-clipped broadcasts, and drills."""

    def __init__(self, store: ThreeSeatsStore, *, coach_service: CoachService | None = None) -> None:
        self.store = store
        self.coach_service = coach_service or CoachService(store.settings)
        self.rooms: dict[str, RoomSession] = {}
        self._rng = random.Random()
        self._drills: dict[str, dict[str, Any]] = {}
        self._bg_tasks: set[asyncio.Task[Any]] = set()

    def _spawn_bg(self, coro: Any) -> None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            coro.close()
            return
        task = loop.create_task(coro)
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)

    async def shutdown(self) -> None:
        for t in list(self._bg_tasks):
            t.cancel()
        if self._bg_tasks:
            await asyncio.gather(*self._bg_tasks, return_exceptions=True)
        await self.coach_service.close()

    def list_rooms_summary(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for r in self.rooms.values():
            humans = [s for s in r.seats if not s.is_bot]
            bots = [s for s in r.seats if s.is_bot]
            out.append(
                {
                    "room_id": r.room_id,
                    "title": r.title,
                    "host_user_id": r.host_user_id,
                    "open_face_teaching": r.open_face_teaching,
                    "step_teaching_mode": r.step_teaching_mode,
                    "hand_number": r.hand_number,
                    "human_count": len(humans),
                    "bot_count": len(bots),
                    "seat_names": [s.display_name for s in r.seats],
                    "in_hand": bool(r.engine and not r.engine.is_hand_ended),
                }
            )
        return out

    def create_room(
        self,
        *,
        host_user_id: str,
        title: str = "家庭牌桌",
        bot_ids: list[str] | None = None,
        open_face_teaching: bool = True,
        step_teaching_mode: bool | None = None,
        small_blind: int = 5,
        big_blind: int = 10,
    ) -> RoomSession:
        host = self.store.get_user(host_user_id)
        if not host:
            raise KeyError(f"Unknown user: {host_user_id}")

        # Ensure starter beans >= 200 for frictionless non-monetary play
        if host["beans"] < 200:
            host = self.store.refill_beans(host_user_id, 500)

        chosen_bots = bot_ids if bot_ids is not None else ["bot_bluff_fox", "bot_calling_bear"]
        chosen_bots = chosen_bots[:5]
        if not chosen_bots:
            chosen_bots = ["bot_bluff_fox", "bot_calling_bear"]

        room_id = f"room_{secrets.token_hex(3)}"
        seats: list[RoomSeat] = [
            RoomSeat(
                seat_index=0,
                player_id=host["id"],
                display_name=host["name"],
                is_bot=False,
                stack=min(200, max(100, host["beans"])),
                avatar_color=host["avatar_color"],
            )
        ]
        for bid in chosen_bots:
            char = get_character(bid)
            if char.kind != "sparring_bot":
                continue
            seats.append(
                RoomSeat(
                    seat_index=len(seats),
                    player_id=char.id,
                    display_name=char.name,
                    is_bot=True,
                    stack=200,
                    avatar_color="emerald",
                    bot_character_id=char.id,
                )
            )

        effective_step_teaching = True if step_teaching_mode is None else bool(step_teaching_mode)
        room = RoomSession(
            room_id=room_id,
            title=title.strip() or "家庭牌桌",
            host_user_id=host_user_id,
            open_face_teaching=open_face_teaching,
            step_teaching_mode=effective_step_teaching,
            small_blind=small_blind,
            big_blind=big_blind,
            seats=seats,
        )
        self.rooms[room_id] = room
        self._push_micro_goal(room, host_user_id)
        return room

    def create_drill_room(
        self,
        *,
        host_user_id: str,
        coach_id: str,
        variant: str = "default",
        open_face_teaching: bool = False,
        step_teaching_mode: bool | None = None,
    ) -> RoomSession:
        host = self.store.get_user(host_user_id)
        if not host:
            raise KeyError(f"Unknown user: {host_user_id}")
        if host["role"] != "admin" and coach_id not in host["unlocked_roster"]:
            raise PermissionError("该进阶教练尚未解锁，请先在教练馆用能量豆解锁")

        char = get_character(coach_id)
        tpl = char.drill_template
        if tpl is None:
            raise ValueError(f"{char.name} 没有关联的特训局模板")

        room_id = f"room_{secrets.token_hex(3)}"
        if coach_id == "coach_preflop_detective":
            bots = tpl.default_bots or ["bot_iron_turtle", "bot_bluff_fox"]
            mode = "preflop_flop_sprint"
            title = "🔍 闪电选牌特训"
            target_hands = tpl.hands_per_session
            allow_rebuy = True
            schedule: list[dict[str, int]] = []
            start_stack = tpl.starting_stack
            sb, bb = 5, 10
            welcome_key = "drill_start"
        elif coach_id == "coach_tournament_boss":
            if variant == "heads_up":
                bots = ["bot_bluff_fox"]
                mode = "heads_up"
                title = "⚔️ 1v1 单挑抗压赛"
                target_hands = 15
                welcome_key = "heads_up"
            else:
                bots = tpl.default_bots or ["bot_iron_turtle", "bot_bluff_fox", "bot_calling_bear"]
                mode = "blind_turbo"
                title = "🏆 迷你涨盲淘汰赛"
                target_hands = tpl.hands_per_session
                welcome_key = "blind_up"
            allow_rebuy = False
            schedule = list(tpl.blind_schedule)
            start_stack = tpl.starting_stack
            lv1 = resolve_tournament_level(1, schedule)
            sb, bb = lv1["sb"], lv1["bb"]
        else:
            raise ValueError(f"{char.name} 请从战局影院进入重演模式")

        seats: list[RoomSeat] = [
            RoomSeat(
                seat_index=0,
                player_id=host["id"],
                display_name=host["name"],
                is_bot=False,
                stack=start_stack,
                avatar_color=host["avatar_color"],
            )
        ]
        for bid in bots[:5]:
            bchar = get_character(bid)
            if bchar.kind != "sparring_bot":
                continue
            seats.append(
                RoomSeat(
                    seat_index=len(seats),
                    player_id=bchar.id,
                    display_name=bchar.name,
                    is_bot=True,
                    stack=start_stack,
                    avatar_color="emerald",
                    bot_character_id=bchar.id,
                )
            )

        effective_step_teaching = True if step_teaching_mode is None else bool(step_teaching_mode)
        room = RoomSession(
            room_id=room_id,
            title=title,
            host_user_id=host_user_id,
            open_face_teaching=open_face_teaching,
            step_teaching_mode=effective_step_teaching,
            small_blind=sb,
            big_blind=bb,
            starting_stack=start_stack,
            seats=seats,
            drill_coach_id=coach_id,
            drill_mode=mode,
            target_hands=target_hands,
            allow_rebuy=allow_rebuy,
            blind_schedule=schedule,
            blind_level=1,
            next_blind_in_hands=resolve_tournament_level(1, schedule)["next_level_in_hands"] if schedule else 0,
        )
        self.rooms[room_id] = room
        lines = char.fallback_lines.get(welcome_key) or [tpl.description]
        room.coach_messages.setdefault(host_user_id, []).append(
            CoachMessage(coach_id=char.id, coach_name=char.name, kind="micro_goal", text=lines[0])
        )
        return room

    def join_room(self, room_id: str, user_id: str) -> RoomSession:
        room = self.rooms.get(room_id)
        if not room:
            raise KeyError(f"Unknown room: {room_id}")
        user = self.store.get_user(user_id)
        if not user:
            raise KeyError(f"Unknown user: {user_id}")

        # Already seated -> just refresh heartbeat
        for s in room.seats:
            if s.player_id == user_id:
                s.last_heartbeat_ts = time.time()
                s.away = False
                return room

        if len(room.seats) >= 6:
            # Replace one bot seat if full and not in active hand
            bot_idx = next((i for i, s in enumerate(room.seats) if s.is_bot), None)
            if bot_idx is None or (room.engine and not room.engine.is_hand_ended):
                raise ValueError("房间座位已满，请等本手结束后再加入")
            room.seats.pop(bot_idx)
            for idx, s in enumerate(room.seats):
                s.seat_index = idx

        if room.engine and not room.engine.is_hand_ended:
            raise ValueError("当前牌局正在进行中，请等这一手结算后再入座")

        if user["beans"] < 200:
            user = self.store.refill_beans(user_id, 500)

        room.seats.append(
            RoomSeat(
                seat_index=len(room.seats),
                player_id=user["id"],
                display_name=user["name"],
                is_bot=False,
                stack=200,
                avatar_color=user["avatar_color"],
            )
        )
        self._push_micro_goal(room, user_id)
        return room

    def _push_micro_goal(self, room: RoomSession, user_id: str) -> None:
        user = self.store.get_user(user_id)
        if not user:
            return
        ctx = self.store.build_player_coach_context(user_id)
        coach = get_character(user["active_coach_id"])
        room.coach_messages.setdefault(user_id, []).append(
            CoachMessage(
                coach_id=coach.id,
                coach_name=coach.name,
                kind="micro_goal",
                text=ctx["active_micro_goal"],
            )
        )

    def _can_proactively_speak(self, room: RoomSession) -> bool:
        # Respect PRD打扰预算: <= 20% hands (at most 1 per 5 hands, never consecutive)
        if not room.recent_proactive_hands:
            return True
        last_h = room.recent_proactive_hands[-1]
        if room.hand_number - last_h <= 1:
            return False
        recent_in_5 = [h for h in room.recent_proactive_hands if room.hand_number - h < 5]
        return len(recent_in_5) < 1

    def _add_coach_msg(
        self, room: RoomSession, user_id: str, kind: str, text: str, *, proactive: bool = False
    ) -> CoachMessage | None:
        user = self.store.get_user(user_id)
        if not user:
            return None
        if proactive:
            if not self._can_proactively_speak(room):
                return None
            room.recent_proactive_hands.append(room.hand_number)
        coach = get_character(user["active_coach_id"])
        msg = CoachMessage(coach_id=coach.id, coach_name=coach.name, kind=kind, text=text)
        msgs = room.coach_messages.setdefault(user_id, [])
        msgs.append(msg)
        if len(msgs) > 12:
            del msgs[:-12]
        return msg

    def _find_seat(self, room: RoomSession, user_id: str) -> RoomSeat | None:
        return next((s for s in room.seats if s.player_id == user_id), None)

    def start_new_hand(self, room_id: str, *, requested_by: str) -> tuple[bool, str | None]:
        room = self.rooms.get(room_id)
        if not room:
            raise KeyError(f"Unknown room: {room_id}")

        if room.tournament_finished:
            return False, f"本场赛事已决出冠军：{room.tournament_winner_name}"

        # Anti-addiction guardrail hard gate for every seated human member
        for s in room.seats:
            if s.is_bot:
                continue
            eval_res = self.store.evaluate_guardrails(s.player_id)
            if not eval_res.allowed:
                return False, f"{s.display_name}：{eval_res.reason}"
            if eval_res.status == "soft_warning" and eval_res.reason:
                self._add_coach_msg(room, s.player_id, "soft_stop", eval_res.reason, proactive=False)

        if not room.allow_rebuy:
            # Tournament mode: eliminate busted seats without rebuy, keep seat indices contiguous 0..k-1
            surviving: list[RoomSeat] = []
            for s in room.seats:
                if s.stack <= 0:
                    if s.display_name not in room.eliminated_names:
                        room.eliminated_names.append(s.display_name)
                else:
                    s.last_bubble = ""
                    surviving.append(s)
            for idx, s in enumerate(surviving):
                s.seat_index = idx
            room.seats = surviving
            host_alive = any(s.player_id == room.host_user_id for s in room.seats)
            if len(room.seats) <= 1 or not host_alive:
                room.tournament_finished = True
                room.tournament_winner_name = room.seats[0].display_name if room.seats else ""
                if len(room.seats) == 1 and room.seats[0].player_id == room.host_user_id:
                    self.store.update_user_profile(room.host_user_id, beans_delta=100, add_badge="涨盲冠军")
                return False, f"赛事结束！冠军：{room.tournament_winner_name}"

            if room.blind_schedule:
                lv_info = resolve_tournament_level(room.hand_number + 1, room.blind_schedule)
                if lv_info["level"] > room.blind_level:
                    boss = get_character("coach_tournament_boss")
                    hike_msg = boss.fallback_lines.get("blind_up", ["盲注升级！"])[0]
                    for s in room.seats:
                        if not s.is_bot:
                            self._add_coach_msg(room, s.player_id, "soft_stop", hike_msg, proactive=False)
                room.blind_level = lv_info["level"]
                room.small_blind = lv_info["sb"]
                room.big_blind = lv_info["bb"]
                room.ante = lv_info["ante"]
                room.next_blind_in_hands = lv_info["next_level_in_hands"]

            if len(room.seats) == 2 and room.drill_mode == "blind_turbo" and not room._heads_up_announced:
                room._heads_up_announced = True
                boss = get_character("coach_tournament_boss")
                hu_msg = boss.fallback_lines.get("heads_up", ["进入单挑决胜局！"])[0]
                for s in room.seats:
                    if not s.is_bot:
                        self._add_coach_msg(room, s.player_id, "highlight", hu_msg, proactive=False)
        else:
            # Auto-refill busted non-monetary seats so kids never hit a paywall/dead-end
            for s in room.seats:
                if s.stack < room.big_blind * 2:
                    s.stack = room.starting_stack
                s.last_bubble = ""

        room.hand_number += 1
        if room.hand_number > 1:
            room.button_seat = (room.button_seat + 1) % len(room.seats)
        else:
            room.button_seat = room.button_seat % len(room.seats)

        tournament_meta: dict[str, Any] | None = None
        if room.drill_mode in ("blind_turbo", "heads_up"):
            tournament_meta = {
                "mode": room.drill_mode,
                "blind_level": room.blind_level,
                "sb": room.small_blind,
                "bb": room.big_blind,
                "ante": room.ante,
                "players_remaining": len(room.seats),
            }
        elif room.drill_mode == "preflop_flop_sprint":
            tournament_meta = {
                "mode": "preflop_flop_sprint",
                "hand_index": room.hand_number,
                "target_hands": room.target_hands,
            }

        seed = self._rng.randint(1000, 9_999_999)
        hand_id = f"{room.room_id}_h{room.hand_number}_{seed % 10000}"
        cfg = HandConfig(
            hand_id=hand_id,
            seed=seed,
            small_blind=room.small_blind,
            big_blind=room.big_blind,
            ante=room.ante,
            button_seat=room.button_seat,
            players=[
                PlayerSeat(seat_index=s.seat_index, player_id=s.player_id, stack=s.stack)
                for s in room.seats
            ],
            tournament_meta=tournament_meta,
            compute_action_equity=True,
        )
        room.engine = HandEngine(cfg)
        room.hand_saved = False
        room.step_reasons = []
        room.table_talk = []
        room.paused_reason = None
        room.turn_started_ts = time.time()

        if room.drill_mode == "preflop_flop_sprint":
            host_seat = self._find_seat(room, room.host_user_id)
            if host_seat and host_seat.seat_index in room.engine.hole_cards:
                combo = hole_cards_to_combo(*room.engine.hole_cards[host_seat.seat_index])
                room.sprint_combos_played.append(combo)
        return True, None

    def finish_sprint_hand(self, room_id: str, user_id: str) -> dict[str, Any]:
        room = self.rooms.get(room_id)
        if not room or not room.engine:
            raise ValueError("当前没有进行中的牌局")
        if room.drill_mode != "preflop_flop_sprint":
            raise ValueError("仅选牌闪电特训房支持快进结算")
        if room.engine.is_hand_ended:
            raise ValueError("本手牌已经结算")
        if len(room.engine.board) < 3:
            raise ValueError("请先打到翻牌圈（发出前三张公牌）再闪电结算")

        steps = 0
        while not room.engine.is_hand_ended and steps < 40:
            actor = room.engine.current_actor_seat
            if actor is None:
                break
            lg = room.engine.legal_actions()
            if lg.can_check:
                room.engine.apply_action(actor, ActionType.CHECK, 0, think_ms=0)
            elif lg.can_call:
                room.engine.apply_action(actor, ActionType.CALL, None, think_ms=0)
            elif lg.can_fold:
                room.engine.apply_action(actor, ActionType.FOLD, None, think_ms=0)
            else:
                break
            steps += 1

        self._sync_stacks_and_maybe_finalize(room)
        if room.target_hands and room.hand_number >= room.target_hands:
            det = get_character("coach_preflop_detective")
            end_msg = det.fallback_lines.get("drill_end", ["特训完成！快去贴纸图鉴吧。"])[0]
            self._add_coach_msg(room, user_id, "highlight", end_msg, proactive=False)
        return self.build_room_view_for(room_id, user_id)

    def apply_human_action(
        self,
        room_id: str,
        user_id: str,
        action: ActionType,
        amount: int | None = None,
        *,
        is_admin_override: bool = False,
        reason_tag: str = "",
        reason_note: str = "",
        changed_mind: bool = False,
        teaching_viewed: bool = False,
        estimated_equity_pct: float | None = None,
        actual_equity_pct: float | None = None,
    ) -> dict[str, Any]:
        room = self.rooms.get(room_id)
        if not room or not room.engine:
            raise ValueError("当前没有进行中的牌局")
        if room.paused_reason:
            raise ValueError(f"牌局已暂停：{room.paused_reason}")

        actor_seat = room.engine.current_actor_seat
        if actor_seat is None:
            raise ValueError("当前无需行动")

        target_seat = room.seats[actor_seat]
        if target_seat.player_id != user_id and not is_admin_override:
            raise ValueError("还没轮到你行动哦")

        think_ms = int((time.time() - room.turn_started_ts) * 1000)

        # Objective rhythm energy adjustment (PRD 4.4: no subjective Tilt labels)
        if not target_seat.is_bot:
            legal = room.engine.legal_actions()
            if action in (ActionType.CALL, ActionType.ALL_IN) and legal.call_amount >= room.big_blind * 2 and think_ms < 2000:
                target_seat.rhythm_energy = max(20, target_seat.rhythm_energy - 10)
            elif action == ActionType.FOLD and legal.call_amount > 0 and think_ms >= 3000:
                target_seat.rhythm_energy = min(100, target_seat.rhythm_energy + 8)

        rec = room.engine.apply_action(actor_seat, action, amount, think_ms=think_ms)
        room.turn_started_ts = time.time()

        clean_tag = (reason_tag or "").strip()[:60]
        clean_note = (reason_note or "").strip()[:80]
        has_cal = estimated_equity_pct is not None and actual_equity_pct is not None
        if clean_tag or clean_note or changed_mind or teaching_viewed or has_cal:
            entry: dict[str, Any] = {
                "seq": rec.seq,
                "street": rec.street.value,
                "seat_index": rec.seat_index,
                "player_id": rec.player_id,
                "action": rec.action.value,
                "amount": rec.amount,
                "reason_tag": clean_tag,
                "reason_note": clean_note,
                "changed_mind": bool(changed_mind),
                "teaching_viewed": bool(teaching_viewed),
            }
            if has_cal:
                gap = grade_expectation_gap(estimated_equity_pct, actual_equity_pct)  # type: ignore[arg-type]
                entry["estimated_equity_pct"] = gap["estimated_pct"]
                entry["actual_equity_pct"] = gap["actual_pct"]
                entry["equity_gap_pct"] = gap["gap_pct"]
                entry["calibration_grade"] = gap["grade"]
                if not target_seat.is_bot and gap["grade"] == "bullseye":
                    self.store.update_user_profile(
                        target_seat.player_id, beans_delta=5, add_badge="直觉校准师"
                    )
            room.step_reasons.append(entry)

        # Coach reactions on deterministic triggers (non-blocking: immediate fallback, optional async polish)
        if not target_seat.is_bot:
            if rec.is_bad_call:
                fb_warn = (
                    f"底池要价{(rec.call_odds_pct or 0)*100:.0f}%，胜算约{(rec.equity_pct or 0)*100:.0f}%，下次先问教练算算哦！"
                )
                msg_obj = self._add_coach_msg(room, target_seat.player_id, "bad_call_warn", fb_warn, proactive=True)
                if msg_obj and self.coach_service.hot_enabled:
                    user = self.store.get_user(target_seat.player_id) or {}
                    coach = get_character(user.get("active_coach_id", "coach_warm_guide"))
                    packet = CoachEventPacket(
                        event_kind="bad_call_warn",
                        level=int(user.get("level", 1)),
                        coach_id=coach.id,
                        coach_name=coach.name,
                        persona_prompt=coach.persona_prompt,
                        player_id=target_seat.player_id,
                        player_name=target_seat.display_name,
                        hand_facts={
                            "street": rec.street.value,
                            "equity_pct": round((rec.equity_pct or 0) * 100, 1),
                            "call_odds_pct": round((rec.call_odds_pct or 0) * 100, 1),
                            "to_call": rec.to_call_before,
                        },
                        fallback_text=fb_warn,
                    )
                    self._spawn_bg(self._polish_coach_msg(room.room_id, room.hand_number, msg_obj, packet))
            elif action == ActionType.FOLD and rec.to_call_before >= room.big_blind * 2:
                fb_praise = f"冷静扔牌省下 {rec.to_call_before} 颗能量豆，止损定力超棒！"
                msg_obj = self._add_coach_msg(room, target_seat.player_id, "good_fold_praise", fb_praise, proactive=True)
                self.store.update_user_profile(target_seat.player_id, add_badge="及时止损")
                if msg_obj and self.coach_service.hot_enabled:
                    user = self.store.get_user(target_seat.player_id) or {}
                    coach = get_character(user.get("active_coach_id", "coach_warm_guide"))
                    packet = CoachEventPacket(
                        event_kind="good_fold_praise",
                        level=int(user.get("level", 1)),
                        coach_id=coach.id,
                        coach_name=coach.name,
                        persona_prompt=coach.persona_prompt,
                        player_id=target_seat.player_id,
                        player_name=target_seat.display_name,
                        hand_facts={"saved_beans": rec.to_call_before, "street": rec.street.value},
                        fallback_text=fb_praise,
                    )
                    self._spawn_bg(self._polish_coach_msg(room.room_id, room.hand_number, msg_obj, packet))

        self._sync_stacks_and_maybe_finalize(room)
        return rec.model_dump()

    async def _polish_coach_msg(
        self, room_id: str, hand_number: int, msg_obj: CoachMessage, packet: CoachEventPacket
    ) -> None:
        reply = await self.coach_service.generate_hot(packet)
        room = self.rooms.get(room_id)
        if not room or room.hand_number != hand_number:
            return
        if not reply.fallback_triggered and reply.text and reply.text != msg_obj.text:
            msg_obj.text = reply.text
            await self.broadcast_room(room_id)

    async def _polish_bot_bubble(
        self,
        room_id: str,
        hand_number: int,
        seat: RoomSeat,
        packet: CoachEventPacket,
        *,
        talk_entry: dict[str, Any] | None = None,
    ) -> None:
        reply = await self.coach_service.generate_hot(packet)
        room = self.rooms.get(room_id)
        if not room or room.hand_number != hand_number:
            return
        if not reply.fallback_triggered and reply.text:
            seat.last_bubble = reply.text
            seat.last_bubble_ts = time.time()
            if talk_entry is not None:
                talk_entry["text"] = reply.text
            await self.broadcast_room(room_id)

    async def _push_milestone_parent_brief(self, user_id: str, trigger_label: str) -> None:
        user = self.store.get_user(user_id)
        if not user:
            return
        ctx = self.store.build_player_coach_context(user_id)
        recent = self.store.list_hands(user_id=user_id, limit=20)
        brief = await self.coach_service.generate_parent_brief(
            kid_user=user,
            coach_context=ctx,
            recent_hands=recent,
            public_url=self.store.settings.public_url,
        )
        msg = (
            f"【ThreeSeats 幕后小抄 · {trigger_label}】{brief.user_name}\n"
            f"1) 亮点：{brief.progress_line}\n"
            f"2) 漏勺：{brief.leak_line}"
            + (f" ({brief.leak_replay_url})" if brief.leak_replay_url else "")
            + f"\n3) 引导：{brief.next_session_tip}"
        )
        await send_parent_notification(self.store.settings, msg)

    async def drive_bots_until_human_or_end(self, room_id: str, *, delay_sec: float = 0.45) -> None:
        room = self.rooms.get(room_id)
        if not room or not room.engine:
            return
        while room.engine and not room.engine.is_hand_ended and not room.paused_reason:
            actor = room.engine.current_actor_seat
            if actor is None:
                break
            seat = room.seats[actor]
            if not seat.is_bot or not seat.bot_character_id:
                break
            if delay_sec > 0:
                await asyncio.sleep(delay_sec)
            if not room.engine or room.engine.is_hand_ended:
                break
            char = get_character(seat.bot_character_id)
            dec = decide_bot_action(
                room.engine,
                actor,
                char,
                rng=random.Random(room.engine.config.seed + len(room.engine.export_event_log().actions) * 19 + actor),
            )
            lines = char.fallback_lines.get(dec.intent_tag) or char.fallback_lines.get("call") or ["嗯……轮到你啦！"]
            fallback_line = lines[(room.hand_number + actor) % len(lines)]
            seat.last_bubble = fallback_line
            seat.last_bubble_ts = time.time()
            hand_no_snapshot = room.hand_number
            street_val = room.engine.street.value
            rec = room.engine.apply_action(actor, dec.action, dec.amount, think_ms=int(delay_sec * 1000))
            talk_entry: dict[str, Any] = {
                "seq": rec.seq,
                "street": street_val,
                "seat_index": actor,
                "player_id": seat.player_id,
                "display_name": seat.display_name,
                "action": dec.action.value,
                "amount": rec.amount,
                "text": fallback_line,
                "ts": seat.last_bubble_ts,
            }
            room.table_talk.append(talk_entry)
            room.turn_started_ts = time.time()
            self._sync_stacks_and_maybe_finalize(room)
            await self.broadcast_room(room_id)
            if self.coach_service.hot_enabled:
                human_levels = [
                    (self.store.get_user(hs.player_id) or {}).get("level", 1)
                    for hs in room.seats
                    if not hs.is_bot
                ]
                packet = CoachEventPacket(
                    event_kind="bot_line",
                    level=min(human_levels) if human_levels else 1,
                    coach_id=char.id,
                    coach_name=char.name,
                    persona_prompt=char.persona_prompt,
                    hand_facts={"street": street_val, "action": dec.action.value, "intent": dec.intent_tag},
                    fallback_text=fallback_line,
                )
                self._spawn_bg(
                    self._polish_bot_bubble(room_id, hand_no_snapshot, seat, packet, talk_entry=talk_entry)
                )

    def _sync_stacks_and_maybe_finalize(self, room: RoomSession) -> None:
        if not room.engine:
            return
        for s in room.seats:
            s.stack = room.engine.stacks[s.seat_index]

        if room.engine.is_hand_ended and not room.hand_saved:
            room.hand_saved = True
            log = room.engine.export_event_log()
            room.last_hand_log_id = log.hand_id
            # Determine table level from seated humans
            human_levels = [
                (self.store.get_user(s.player_id) or {}).get("level", 1)
                for s in room.seats
                if not s.is_bot
            ]
            level = min(human_levels) if human_levels else 1
            self.store.save_hand(log, session_id=room.room_id, level=level)
            if room.step_reasons:
                self.store.save_hand_step_reasons(log.hand_id, list(room.step_reasons))

            for s in room.seats:
                if s.is_bot:
                    continue
                start_stack = next(p.starting_stack for p in log.players if p.seat_index == s.seat_index)
                delta = s.stack - start_stack
                # Reward +10 participation beans + net chip gain (never negative penalty to total vault)
                reward = max(10, 10 + max(0, delta // 2))
                self.store.update_user_profile(s.player_id, beans_delta=reward)
                if delta < 0:
                    s.loss_streak += 1
                else:
                    s.loss_streak = 0
                eval_after = self.store.record_active_play(s.player_id, hands_delta=1)
                user_row = self.store.get_user(s.player_id)
                if user_row and user_row["role"] != "admin":
                    if eval_after.used_hands in (15, 30):
                        self._spawn_bg(
                            self._push_milestone_parent_brief(s.player_id, f"完成第{eval_after.used_hands}手")
                        )
                    elif eval_after.status == "limit_reached":
                        self._spawn_bg(self._push_milestone_parent_brief(s.player_id, "今日收官"))

                if any(t.startswith("highlight:") for t in log.tags):
                    self._add_coach_msg(
                        room,
                        s.player_id,
                        "highlight",
                        "哇！这是一把名场面高光牌局，快去「战局影院」拉大家重放看看胜率反转吧！",
                        proactive=False,
                    )

            # Check immediate tournament completion when a hand ends
            if not room.allow_rebuy:
                alive_now = [s for s in room.seats if s.stack > 0]
                for s in room.seats:
                    if s.stack <= 0 and s.display_name not in room.eliminated_names:
                        room.eliminated_names.append(s.display_name)
                host_alive = any(s.player_id == room.host_user_id for s in alive_now)
                if len(alive_now) <= 1 or not host_alive:
                    room.tournament_finished = True
                    room.tournament_winner_name = (
                        alive_now[0].display_name if alive_now else ""
                    )
                    if len(alive_now) == 1 and alive_now[0].player_id == room.host_user_id:
                        self.store.update_user_profile(room.host_user_id, beans_delta=100, add_badge="涨盲冠军")
                        self._add_coach_msg(
                            room,
                            room.host_user_id,
                            "highlight",
                            "太棒了！你赢下整场淘汰赛，获得「涨盲冠军」勋章与 +100 能量豆奖励！",
                            proactive=False,
                        )

    def get_probability_teaching(self, room_id: str, user_id: str) -> dict[str, Any]:
        room = self.rooms.get(room_id)
        if not room or not room.engine:
            raise ValueError("当前没有进行中的牌局")
        seat = self._find_seat(room, user_id)
        if not seat:
            raise ValueError("你当前不在这张牌桌上")

        eng = room.engine
        legal = eng.legal_actions()
        call_amt = legal.call_amount if eng.current_actor_seat == seat.seat_index else 0
        # Only pass opponent hole cards when open_face_teaching or hand_ended (respect privacy!)
        opp_holes: list[tuple[str, str]] | None = None
        if room.open_face_teaching or eng.is_hand_ended:
            opp_holes = [
                eng.hole_cards[s]
                for s in eng.active_seats()
                if s != seat.seat_index
            ] or None

        bd = build_probability_breakdown(
            hero_hole=eng.hole_cards[seat.seat_index],
            board=eng.board,
            call_amount=call_amt,
            pot_before=eng.pot_total,
            opponent_holes=opp_holes,
            seed=eng.config.seed + len(eng.board) * 7,
            samples=1500,
        )
        return bd.model_dump()

    def _prepare_socratic_prompt(self, room_id: str, user_id: str) -> tuple[RoomSession, dict[str, Any], str, str, str, int]:
        room = self.rooms.get(room_id)
        if not room or not room.engine:
            raise ValueError("当前没有进行中的牌局")
        seat = self._find_seat(room, user_id)
        if not seat:
            raise ValueError("你当前不在这张牌桌上")

        eng = room.engine
        bd = self.get_probability_teaching(room_id, user_id)
        prev_msgs = room.coach_messages.get(user_id, [])
        ask_count = sum(1 for m in prev_msgs if m.kind == "socratic")

        hole_str = " ".join(eng.hole_cards[seat.seat_index])
        street_zh = {"preflop": "发底牌圈", "flop": "翻牌圈", "turn": "转牌圈", "river": "河牌圈"}.get(
            bd["street"], "当前圈"
        )

        # Rotate concrete Socratic angles so repeated clicks always give fresh thinking prompts
        candidates: list[tuple[str, str]] = []
        if bd["call_amount"] > 0:
            candidates.append(
                (
                    "算划算线",
                    f"【{street_zh} · {bd['hero_hand_zh']}】花 {bd['call_amount']} 颗豆去抢 {bd['pot_after_call']} 颗豆（约需 {bd['pot_odds_pct']*100:.0f}% 胜算回本）。你猜你现在有几成机会赢？",
                )
            )
            candidates.append(
                (
                    "数救命牌",
                    f"手里是 {hole_str}（{bd['hero_hand_zh']}），外面还剩 {bd['unseen_cards_count']} 张未知牌。如果现在落后，你数数大约有几张救命牌能帮你翻盘？",
                )
            )
            candidates.append(
                (
                    "读对手人设",
                    "先别急着点按钮！回想一下刚才下注的是哪位陪练——他是『只在拿大牌时出手』，还是『总爱虚张声势』？",
                )
            )
        else:
            candidates.append(
                (
                    "免费看牌 vs 主动施压",
                    f"【{street_zh} · {bd['hero_hand_zh']}】现在不用花豆就能免费看下一张！你觉得自己牌力够强想多赢点豆，还是免费看牌更稳妥？",
                )
            )
            candidates.append(
                (
                    "位置与牌面观察",
                    f"看看你手里的 {hole_str} 和桌面公牌：如果下张牌发出同花或顺子，对谁更有利？",
                )
            )
            candidates.append(
                (
                    "读对手反应",
                    "如果现在你下一个小注（半个底池），你猜桌子上的陪练们会扔牌还是会跟？",
                )
            )

        angle, q = candidates[ask_count % len(candidates)]
        user = self.store.get_user(user_id)
        coach_name = get_character(user["active_coach_id"]).name if user else "暖心领航员"
        level = int(user["level"]) if user else 1
        return room, bd, coach_name, angle, f"教练不替你出牌哦！{q}", level

    def ask_coach_socratic(self, room_id: str, user_id: str) -> dict[str, Any]:
        room, bd, coach_name, angle, fallback_q, _ = self._prepare_socratic_prompt(room_id, user_id)
        self._add_coach_msg(room, user_id, "socratic", f"（{angle}）{fallback_q}", proactive=False)
        return {
            "coach_name": coach_name,
            "angle": angle,
            "question": fallback_q,
            "breakdown": bd,
            "provider_used": "local_fallback",
        }

    def build_live_coach_context(self, room_id: str, user_id: str) -> dict[str, Any]:
        """Build a privacy-safe, table-side live snapshot of cards, bets, action log & table talk."""
        view = self.build_room_view_for(room_id, user_id)
        room = self.rooms[room_id]
        snap = view.get("snapshot")
        in_active_hand = bool(snap and not snap.get("is_hand_ended"))
        street_map = {
            "preflop": "发底牌圈",
            "flop": "翻牌圈",
            "turn": "转牌圈",
            "river": "河牌圈",
            "showdown": "亮牌结算",
        }
        action_zh_map = {
            "fold": "弃牌",
            "check": "过牌",
            "call": "跟注",
            "bet": "下注",
            "raise_to": "加注到",
            "all_in": "全下",
        }
        street = snap.get("street") if snap else None
        street_zh = street_map.get(str(street or ""), "等待发牌")
        board: list[str] = list(snap.get("board") or []) if snap else []
        pot_total = int(snap.get("pot_total") or 0) if snap else 0
        viewer_seat_idx = view.get("viewer_seat_index")
        my_seat = next(
            (s for s in view.get("seats", []) if s.get("seat_index") == viewer_seat_idx),
            None,
        )

        # Build seat metadata map & public-only seat brief (strictly reusing privacy-clipped hole_cards)
        bot_style_by_seat: dict[int, str] = {}
        for rs in room.seats:
            if rs.is_bot and rs.bot_character_id:
                bot_style_by_seat[rs.seat_index] = get_character(rs.bot_character_id).title
            else:
                bot_style_by_seat[rs.seat_index] = "真人"

        seat_name_map: dict[int, str] = {}
        seats_brief: list[dict[str, Any]] = []
        for sv in view.get("seats", []):
            sidx = int(sv["seat_index"])
            seat_name_map[sidx] = str(sv["display_name"])
            seats_brief.append(
                {
                    "seat_index": sidx,
                    "player_id": sv["player_id"],
                    "display_name": sv["display_name"],
                    "is_bot": bool(sv["is_bot"]),
                    "style": bot_style_by_seat.get(sidx, "真人"),
                    "is_me": sidx == viewer_seat_idx,
                    "is_button": bool(snap and snap.get("button_seat") == sidx),
                    "is_acting": bool(snap and not snap.get("is_hand_ended") and snap.get("current_actor_seat") == sidx),
                    "stack": int(sv["stack"]),
                    "current_bet": int(sv["current_bet"]),
                    "folded": bool(sv["folded"]),
                    "all_in": bool(sv["all_in"]),
                    "visible_hole_cards": sv.get("hole_cards"),
                    "latest_bubble": sv.get("bubble") or "",
                }
            )

        # Public-only action history (NEVER leak opponent HandActionRecord.equity_pct while hand is active & closed)
        action_history: list[dict[str, Any]] = []
        if room.engine:
            for rec in room.engine.export_event_log().actions:
                dname = seat_name_map.get(rec.seat_index, rec.player_id)
                st_zh = street_map.get(rec.street.value, rec.street.value)
                act_zh = action_zh_map.get(rec.action.value, rec.action.value)
                if rec.action.value in ("bet", "raise_to", "call", "all_in") and rec.amount is not None:
                    summary = f"[{st_zh}] {dname} {act_zh} {rec.amount} 豆"
                else:
                    summary = f"[{st_zh}] {dname} {act_zh}"
                action_history.append(
                    {
                        "seq": rec.seq,
                        "street": rec.street.value,
                        "street_zh": st_zh,
                        "seat_index": rec.seat_index,
                        "player_id": rec.player_id,
                        "display_name": dname,
                        "action": rec.action.value,
                        "action_zh": act_zh,
                        "amount": rec.amount,
                        "pot_before": rec.pot_before,
                        "to_call_before": rec.to_call_before,
                        "summary": summary,
                    }
                )

        # Full current-hand table talk (does NOT disappear after 12s bubble fade)
        table_talk = [
            {
                "seq": t["seq"],
                "street": t["street"],
                "display_name": t["display_name"],
                "action": t["action"],
                "amount": t["amount"],
                "text": t["text"],
            }
            for t in room.table_talk[-10:]
        ]

        my_step_reasons = [r for r in room.step_reasons if r.get("player_id") == user_id]

        probability: dict[str, Any] | None = None
        if my_seat is not None and in_active_hand:
            try:
                probability = self.get_probability_teaching(room_id, user_id)
            except ValueError:
                probability = None

        ended_hand_summary: dict[str, Any] | None = None
        if snap and snap.get("is_hand_ended") and room.last_hand_log_id:
            log = self.store.get_hand(room.last_hand_log_id)
            if log:
                name_map = {u["id"]: u["name"] for u in self.store.list_users()}
                for rs in room.seats:
                    name_map[rs.player_id] = rs.display_name
                ended_hand_summary = _compute_hand_summary_facts(log, name_map=name_map)

        legal = view.get("legal_actions") or {}
        is_my_turn = bool(in_active_hand and snap and snap.get("current_actor_seat") == viewer_seat_idx)
        to_call = int(legal.get("call_amount") or 0) if is_my_turn else 0
        my_cards = my_seat.get("hole_cards") if my_seat else None
        hero_hand_zh = str(probability["hero_hand_zh"]) if probability else None

        # Compose crisp Chinese live watch brief so the coach perceives everything like sitting table-side
        lines: list[str] = []
        mode_zh = "明牌教学模式" if view["open_face_teaching"] else "暗牌实战模式（隐藏未亮对手底牌）"
        lines.append(
            f"房间「{view['title']}」第 {view['hand_number']} 手 | 盲注 {view['small_blind']}/{view['big_blind']} 豆 | "
            f"{mode_zh} | 阶段：{street_zh} | 底池：{pot_total} 豆"
        )
        if my_seat:
            cards_str = " ".join(my_cards) if my_cards else "未知"
            pos_str = "庄位(最后出手)" if (snap and snap.get("button_seat") == my_seat["seat_index"]) else "非庄位"
            turn_str = (
                f"当前正轮到提问者行动，需补 {to_call} 豆跟注"
                if (is_my_turn and to_call > 0)
                else ("当前正轮到提问者行动，可免费过牌" if is_my_turn else "当前等待其他玩家行动")
            )
            hand_label = f"（当前牌型：{hero_hand_zh}）" if hero_hand_zh else ""
            lines.append(
                f"提问者底牌：{cards_str}{hand_label} | 剩余筹码：{my_seat['stack']} 豆 | {pos_str} | {turn_str}"
            )
        board_str = " ".join(board) if board else "尚未翻出公共牌"
        lines.append(f"桌面公共牌：{board_str}")

        opp_parts: list[str] = []
        for s in seats_brief:
            if s["is_me"]:
                continue
            status = "已弃牌" if s["folded"] else ("全下" if s["all_in"] else f"剩{s['stack']}豆")
            bet_part = f"，本圈投入{s['current_bet']}豆" if s["current_bet"] > 0 else ""
            cards_part = f"，亮牌{' '.join(s['visible_hole_cards'])}" if s["visible_hole_cards"] else ""
            btn_part = "[庄]" if s["is_button"] else ""
            opp_parts.append(f"{s['display_name']}{btn_part}（{s['style']}，{status}{bet_part}{cards_part}）")
        if opp_parts:
            lines.append("其他座位：" + "；".join(opp_parts))

        if action_history:
            recent_acts = " → ".join(a["summary"] for a in action_history[-10:])
            lines.append(f"本手行动流水：{recent_acts}")
        else:
            lines.append("本手行动流水：刚发牌，尚无主动行动")

        if table_talk:
            talk_str = "；".join(f"{t['display_name']}说「{t['text']}」" for t in table_talk[-6:])
            lines.append(f"对手本手发言：{talk_str}")

        if my_step_reasons:
            def _fmt_reason(r: dict[str, Any]) -> str:
                base = f"[{r['street']}] {r['action']} 理由：{r['reason_tag']}"
                if r.get("reason_note"):
                    base += f"（{r['reason_note']}）"
                if r.get("estimated_equity_pct") is not None and r.get("actual_equity_pct") is not None:
                    gap_val = float(r.get("equity_gap_pct") or 0.0)
                    tag = "高估" if gap_val > 0 else ("低估" if gap_val < 0 else "命中")
                    base += f"，预估{float(r['estimated_equity_pct']):.0f}% vs 实际{float(r['actual_equity_pct']):.0f}%（{tag}{gap_val:+.1f}%）"
                return base

            rs_str = "；".join(_fmt_reason(r) for r in my_step_reasons[-4:])
            lines.append(f"提问者本手已选理由：{rs_str}")

        if probability:
            eq_pct = float(probability.get("exact_equity_pct") or 0.0) * 100.0
            po_pct = float(probability.get("pot_odds_pct") or 0.0) * 100.0
            outs = int(probability.get("outs_count") or 0)
            lines.append(
                f"确定性概率：救命牌 {outs} 张，精确胜算约 {eq_pct:.1f}%，底池回本线约 {po_pct:.1f}%"
            )
        elif ended_hand_summary:
            winners = "、".join(ended_hand_summary.get("winners") or []) or "平分底池"
            lines.append(f"本手已结算：赢家 {winners}")

        live_table_brief = "\n".join(lines)
        return {
            "room_id": room_id,
            "title": view["title"],
            "hand_number": view["hand_number"],
            "small_blind": view["small_blind"],
            "big_blind": view["big_blind"],
            "open_face_teaching": view["open_face_teaching"],
            "in_active_hand": in_active_hand,
            "street": street,
            "street_zh": street_zh,
            "board": board,
            "pot_total": pot_total,
            "my_hole_cards": my_cards,
            "hero_hand_zh": hero_hand_zh,
            "is_my_turn": is_my_turn,
            "to_call": to_call,
            "legal_actions": view.get("legal_actions"),
            "seats": seats_brief,
            "action_history": action_history,
            "table_talk": table_talk,
            "my_step_reasons": my_step_reasons,
            "probability": probability,
            "ended_hand_summary": ended_hand_summary,
            "live_table_brief": live_table_brief,
        }

    async def ask_coach_socratic_async(self, room_id: str, user_id: str) -> dict[str, Any]:
        room, bd, coach_name, angle, fallback_q, level = self._prepare_socratic_prompt(room_id, user_id)
        live_ctx = self.build_live_coach_context(room_id, user_id)
        user = self.store.get_user(user_id) or {}
        coach = get_character(user.get("active_coach_id", "coach_warm_guide"))
        packet = CoachEventPacket(
            event_kind="ask_coach",
            level=level,
            coach_id=coach.id,
            coach_name=coach_name,
            persona_prompt=coach.persona_prompt,
            player_id=user_id,
            player_name=str(user.get("name") or user_id),
            hand_facts={
                "street": bd["street"],
                "hero_hand_zh": bd["hero_hand_zh"],
                "call_amount": bd["call_amount"],
                "pot_after_call": bd["pot_after_call"],
                "pot_odds_pct": round(bd["pot_odds_pct"] * 100, 1),
                "outs_count": bd["outs_count"],
                "angle": angle,
                "recent_actions": [a["summary"] for a in live_ctx["action_history"][-4:]],
                "recent_table_talk": [
                    f"{t['display_name']}：「{t['text']}」" for t in live_ctx["table_talk"][-2:]
                ],
            },
            fallback_text=fallback_q,
        )
        reply = await self.coach_service.generate_hot(packet)
        final_q = reply.text or fallback_q
        self._add_coach_msg(room, user_id, "socratic", f"（{angle}）{final_q}", proactive=False)
        return {
            "coach_name": coach_name,
            "angle": angle,
            "question": final_q,
            "breakdown": bd,
            "provider_used": reply.provider_used,
            "fallback_triggered": reply.fallback_triggered,
        }

    async def build_step_teaching_guide(
        self,
        room_id: str,
        user_id: str,
        *,
        intended_action: ActionType,
        intended_amount: int | None = None,
        reason_tag: str = "",
        ask_ai_explain: bool = False,
    ) -> dict[str, Any]:
        room = self.rooms.get(room_id)
        if not room or not room.engine:
            raise ValueError("当前没有进行中的牌局")
        if room.engine.is_hand_ended:
            raise ValueError("本手牌已结算，请先发下一手")
        seat = self._find_seat(room, user_id)
        if not seat:
            raise ValueError("你当前不在这张牌桌上")

        user = self.store.get_user(user_id) or {
            "id": user_id,
            "name": user_id,
            "role": "member",
            "level": 1,
            "active_coach_id": "coach_warm_guide",
        }
        is_admin = user.get("role") == "admin"
        bd = self.get_probability_teaching(room_id, user_id)

        street = bd["street"]
        street_zh = {
            "preflop": "发底牌圈",
            "flop": "翻牌圈",
            "turn": "转牌圈",
            "river": "河牌圈",
        }.get(street, "当前圈")
        hole_pair = room.engine.hole_cards[seat.seat_index]
        hole_str = " ".join(hole_pair)
        board_cards: list[str] = list(bd["board"])
        board_str = " ".join(board_cards) if board_cards else "尚未翻出公牌"
        outs = int(bd["outs_count"])
        exact_pct = float(bd["exact_equity_pct"]) * 100.0
        rule_pct = float(bd["rule_of_2_and_4_pct"]) * 100.0
        call_amt = int(bd["call_amount"])
        pot_before = int(bd["pot_before"])
        pot_after = int(bd["pot_after_call"])
        pot_odds_pct = float(bd["pot_odds_pct"]) * 100.0
        ratio_text = str(bd["pot_odds_ratio_text"])
        hand_zh = str(bd["hero_hand_zh"])
        unseen = int(bd["unseen_cards_count"])

        reasons_map: dict[ActionType, list[str]] = {
            ActionType.FOLD: [
                "底池要价太高，不划算",
                "救命牌太少，先止损保豆",
                "觉得对手真的有大牌",
                "起手牌偏弱，等下一把",
            ],
            ActionType.CHECK: [
                "免费看下一张最稳妥",
                "牌力中等，不想把底池撑大",
                "先观察对手怎么行动",
                "手里有成牌，先低调隐藏",
            ],
            ActionType.CALL: [
                "算下来划算，愿意跟进",
                "有同花/顺子听牌想追一张",
                "怀疑对手在虚张声势",
                "先跟一圈看下一张公牌",
            ],
            ActionType.BET: [
                "我有好牌，想多赢点豆子",
                "不想让对手免费凑牌",
                "桌面挺合适，试试施压",
                "探探对手到底有多强",
            ],
            ActionType.RAISE_TO: [
                "我有强牌，把门槛抬高",
                "想用加码保护自己当前的牌",
                "感觉对手偏弱，主动施压",
                "主动拿回节奏，测对手真假",
            ],
            ActionType.ALL_IN: [
                "牌面极大，全部豆子压上",
                "豆子所剩不多，干脆全下",
                "想给对手最大压力",
                "相信此刻胜算够高",
            ],
        }
        suggested_reasons = reasons_map.get(intended_action, reasons_map[ActionType.CALL])

        action_label_map = {
            ActionType.FOLD: "扔牌止损",
            ActionType.CHECK: "免费过牌",
            ActionType.CALL: f"跟注 {call_amt} 豆",
            ActionType.BET: f"下注 {intended_amount} 豆" if intended_amount else "主动下注",
            ActionType.RAISE_TO: f"加注到 {intended_amount} 豆" if intended_amount else "主动加注",
            ActionType.ALL_IN: "全下 All-in",
        }
        action_label = action_label_map[intended_action]

        # Step 1: Current cards & hand strength
        combo_note = ""
        if street == "preflop":
            combo_note = f"（起手牌组合 {hole_cards_to_combo(hole_pair[0], hole_pair[1])}）"
        step1_explanation = (
            f"当前在{street_zh}，你手里是 {hole_str}{combo_note}，桌面：{board_str}。"
            f"你目前是「{hand_zh}」，外面还有 {unseen} 张未知牌。"
        )
        math_steps: list[dict[str, Any]] = [
            {
                "step": 1,
                "title": "① 看牌面与当前牌力",
                "formula": f"{hole_str} | 桌面: {board_str} → {hand_zh}",
                "explanation": step1_explanation,
            }
        ]

        # Step 2: Outs & Rule of 2 and 4 vs exact equity
        outs_groups: dict[str, list[str]] = bd.get("outs_groups") or {}
        group_desc = ""
        if outs_groups:
            parts = [f"{k} {len(v)} 张" for k, v in outs_groups.items() if v]
            if parts:
                group_desc = f"（含 {'、'.join(parts)}）"
        # Build deterministic human mental-model estimation guide (strictly privacy-safe!)
        active_opponents = max(1, len(room.engine.active_seats()) - 1)
        opp_holes_visible: list[tuple[str, str]] | None = None
        if room.open_face_teaching:
            opp_holes_visible = [
                room.engine.hole_cards[s]
                for s in room.engine.active_seats()
                if s != seat.seat_index
            ] or None

        if street == "preflop":
            estimation_guide = estimate_preflop_mental_model(
                hole_pair,
                opponent_holes=opp_holes_visible,
                active_opponents=active_opponents,
            )
            step2_formula = (
                f"{estimation_guide['rule_name']}：{estimation_guide['mental_formula']}"
                f"（电脑模拟 {exact_pct:.1f}%）"
            )
            step2_exp = (
                f"翻牌前没有固定救命牌数，先用人脑估算尺子：{estimation_guide['mental_formula']}。"
                f"{estimation_guide['multiway_note']} 电脑模拟参考胜算约为 {exact_pct:.1f}%。"
            )
        elif len(board_cards) == 3:
            estimation_guide = build_postflop_mental_model(
                street,
                outs_count=outs,
                exact_equity_pct=float(bd["exact_equity_pct"]),
                rule_of_2_and_4_pct=float(bd["rule_of_2_and_4_pct"]),
                hero_hand_zh=hand_zh,
            )
            step2_formula = f"翻牌圈二四法则：{outs} 张 × 4 ≈ {rule_pct:.0f}%（精确模拟 {exact_pct:.1f}%）"
            step2_exp = (
                f"后面还要发转牌和河牌 2 张牌，所以用救命牌张数 × 4 心算：{outs} × 4 ≈ {rule_pct:.0f}%{group_desc}。"
                f"电脑精确模拟胜算约为 {exact_pct:.1f}%。"
            )
        elif len(board_cards) == 4:
            estimation_guide = build_postflop_mental_model(
                street,
                outs_count=outs,
                exact_equity_pct=float(bd["exact_equity_pct"]),
                rule_of_2_and_4_pct=float(bd["rule_of_2_and_4_pct"]),
                hero_hand_zh=hand_zh,
            )
            step2_formula = f"转牌圈二四法则：{outs} 张 × 2 ≈ {rule_pct:.0f}%（精确模拟 {exact_pct:.1f}%）"
            step2_exp = (
                f"只剩最后 1 张河牌了，所以用救命牌张数 × 2 心算：{outs} × 2 ≈ {rule_pct:.0f}%{group_desc}。"
                f"电脑精确模拟胜算约为 {exact_pct:.1f}%。"
            )
        else:
            estimation_guide = build_postflop_mental_model(
                street,
                outs_count=outs,
                exact_equity_pct=float(bd["exact_equity_pct"]),
                rule_of_2_and_4_pct=float(bd["rule_of_2_and_4_pct"]),
                hero_hand_zh=hand_zh,
            )
            step2_formula = f"河牌圈已定型：精确胜算 ≈ {exact_pct:.1f}%"
            step2_exp = (
                f"5 张公牌都发完了，不再有救命牌。现在比的是你的「{hand_zh}」能不能赢过对手，"
                f"模拟胜算约为 {exact_pct:.1f}%。"
            )
        math_steps.append(
            {
                "step": 2,
                "title": "② 怎么算胜算（救命牌与二四法则）",
                "formula": step2_formula,
                "explanation": step2_exp,
            }
        )

        # Step 3: Pot odds & action trade-off
        if call_amt > 0:
            step3_formula = (
                f"回本线：{call_amt} ÷ ({pot_before} + {call_amt}) = {call_amt} ÷ {pot_after} ≈ {pot_odds_pct:.1f}%（{ratio_text}）"
            )
            compare_str = (
                f"精确胜算 {exact_pct:.1f}% vs 回本线 {pot_odds_pct:.1f}%。"
                if call_amt > 0
                else ""
            )
            if is_admin:
                ev_delta = exact_pct - pot_odds_pct
                verdict_side = "正期望区域" if ev_delta >= 0 else "负期望区域（需隐含赔率或弃牌）"
                action_notes = {
                    ActionType.FOLD: "弃牌立即止损（EV=0），适合处于负期望且隐含赔率不足时。",
                    ActionType.CALL: f"跟注需胜算 ≥ {pot_odds_pct:.1f}%，当前差值 {ev_delta:+.1f}%（{verdict_side}）。",
                    ActionType.RAISE_TO: "加注会放大底池并引入弃牌率（Fold Equity），需评估对手弃牌倾向与自身范围优势。",
                    ActionType.ALL_IN: "全下同时决定全部后手命运，应确认有效赔率及对手跟注范围。",
                }
                step3_exp = f"{compare_str} {action_notes.get(intended_action, '')}"
                decision_tip = (
                    f"教学切入点：先让孩子算出 {call_amt}÷{pot_after}≈{pot_odds_pct:.0f}%，再对比 {exact_pct:.0f}% 胜算；"
                    "然后追问一句「为什么这个价格划算或不划算？」。"
                )
            else:
                kid_notes = {
                    ActionType.FOLD: "放下手牌可以立刻省下这笔豆子，等更划算的机会再来！",
                    ActionType.CALL: "跟进去相当于用这笔豆子买一张看下一张牌的门票，看看门票价格划不划算？",
                    ActionType.RAISE_TO: "把门槛抬高会让对手更难免费看牌，也要想想如果对方反击你怎么办哦。",
                    ActionType.ALL_IN: "全下会把剩下的能量豆一次压上，出手前先深呼吸核对一下胜算和回本线！",
                }
                step3_exp = f"{compare_str} {kid_notes.get(intended_action, '')}"
                decision_tip = (
                    f"小提示（不替你决定哦）：回本线大约是 {pot_odds_pct:.1f}%，你的胜算大约是 {exact_pct:.1f}%。"
                    "比一比哪边更大，再结合对手平时的脾气选个理由吧！"
                )
        else:
            step3_formula = f"免费过牌：花费 0 豆，底池 {pot_before} 豆"
            if intended_action in (ActionType.BET, ActionType.RAISE_TO, ActionType.ALL_IN):
                bet_amt = int(intended_amount) if intended_amount else int(seat.stack)
                bet_pct = (bet_amt / pot_before * 100.0) if pot_before > 0 else 0.0
                step3_formula = f"主动投入 {bet_amt} 豆（约底池的 {bet_pct:.0f}%）"
                if is_admin:
                    step3_exp = (
                        f"当前可免费过牌，若投入 {bet_amt} 豆（约 {bet_pct:.0f}% 底池），需明确目的是「价值获取」还是「阻断免费牌/施压诈唬」。"
                    )
                    decision_tip = (
                        f"教学切入点：问孩子「现在不用花豆就能看牌，你主动放 {bet_amt} 豆是想赢更多豆，还是想吓跑谁？」。"
                    )
                else:
                    step3_exp = (
                        f"不用花豆就能免费看下一张，而你准备先放 {bet_amt} 豆（约底池 {bet_pct:.0f}%）。想想你是想多赢点豆，还是不想让对手免费凑牌？"
                    )
                    decision_tip = "小提示（不替你决定哦）：主动出击会让底池变大，看看你最想让对手「跟着投豆」还是「被吓跑」？"
            else:
                if is_admin:
                    step3_exp = "免费过牌属于零成本实现权益（Realize Equity），也可用于控池或设伏。"
                    decision_tip = "教学切入点：引导孩子比较「免费看下一张」和「小注试探」各自会吸引对手做什么反应。"
                else:
                    step3_exp = "前面没人下注，不用花一颗能量豆就能免费看下一张牌，既稳妥又能观察对手动作！"
                    decision_tip = "小提示（不替你决定哦）：如果觉得牌还在成长，免费看下一张很轻松；如果觉得牌已经很大，也可以想想对手会不会愿意投豆。"

        math_steps.append(
            {
                "step": 3,
                "title": "③ 怎么算划算线 & 这一步怎么决策",
                "formula": step3_formula,
                "explanation": step3_exp,
            }
        )

        ai_reply = None
        if ask_ai_explain:
            coach = get_character(user.get("active_coach_id", "coach_warm_guide"))
            player_ctx = self.store.build_player_coach_context(user_id)
            live_ctx = self.build_live_coach_context(room_id, user_id)
            attached_facts = {
                "live_table_brief": live_ctx["live_table_brief"],
                "room_summary": {
                    "title": live_ctx["title"],
                    "hand_number": live_ctx["hand_number"],
                    "street": live_ctx["street"],
                    "board": live_ctx["board"],
                    "pot_total": live_ctx["pot_total"],
                    "my_hole_cards": live_ctx["my_hole_cards"],
                    "is_my_turn": live_ctx["is_my_turn"],
                    "to_call": live_ctx["to_call"],
                    "legal_actions": live_ctx["legal_actions"],
                    "open_face_teaching": live_ctx["open_face_teaching"],
                },
                "seats": live_ctx["seats"],
                "action_history": live_ctx["action_history"],
                "table_talk": live_ctx["table_talk"],
                "intended_action": intended_action.value,
                "intended_amount": intended_amount,
                "reason_tag": reason_tag.strip(),
                "probability": bd,
                "math_steps": math_steps,
            }
            # Keep message free of glossary trigger terms so offline fallback hits probability branch
            prompt_msg = "请结合附带的牌面与概率数据，用一步步算账的方法解释我此刻这一步的计算过程和决策权衡。"
            ai_reply = await self.coach_service.consult_one_on_one(
                user=user,
                coach=coach,
                message=prompt_msg,
                history=[],
                player_context=player_ctx,
                attached_facts=attached_facts,
                in_active_hand=True,
            )

        return {
            "room_id": room_id,
            "street": street,
            "intended_action": intended_action.value,
            "intended_amount": intended_amount,
            "action_label": action_label,
            "suggested_reasons": suggested_reasons,
            "math_steps": math_steps,
            "decision_tip": decision_tip,
            "estimation_guide": estimation_guide,
            "breakdown": bd,
            "ai_explanation": ai_reply.text if ai_reply else None,
            "ai_provider": ai_reply.provider_used if ai_reply else None,
            "ai_fallback_triggered": ai_reply.fallback_triggered if ai_reply else False,
            "ai_guard_violations": ai_reply.guard_violations if ai_reply else [],
        }

    def build_room_view_for(self, room_id: str, viewer_user_id: str) -> dict[str, Any]:
        room = self.rooms.get(room_id)
        if not room:
            raise KeyError(f"Unknown room: {room_id}")

        viewer_user = self.store.get_user(viewer_user_id)
        viewer_seat_obj = self._find_seat(room, viewer_user_id)
        viewer_seat_idx = viewer_seat_obj.seat_index if viewer_seat_obj else None

        # Detect away human players (>30s without heartbeat)
        now_ts = time.time()
        for s in room.seats:
            if not s.is_bot and s.player_id != viewer_user_id:
                s.away = (now_ts - s.last_heartbeat_ts) > 30.0

        snap = None
        legal = None
        if room.engine:
            snap = room.engine.snapshot_for(
                viewer_seat=viewer_seat_idx,
                reveal_all=room.engine.is_hand_ended,
                open_face_teaching=room.open_face_teaching,
            ).model_dump()
            if room.engine.current_actor_seat == viewer_seat_idx or (
                viewer_user and viewer_user["role"] == "admin" and room.engine.current_actor_seat is not None
            ):
                lg = room.engine.legal_actions()
                legal = {
                    "can_fold": lg.can_fold,
                    "can_check": lg.can_check,
                    "can_call": lg.can_call,
                    "call_amount": lg.call_amount,
                    "can_bet": lg.can_bet,
                    "can_raise": lg.can_raise,
                    "min_raise_to": lg.min_raise_to,
                    "max_raise_to": lg.max_raise_to,
                }

        guard = self.store.evaluate_guardrails(viewer_user_id).model_dump() if viewer_user else None

        seats_payload = []
        for s in room.seats:
            snap_p = snap["players"][s.seat_index] if (snap and s.seat_index < len(snap["players"])) else None
            seats_payload.append(
                {
                    "seat_index": s.seat_index,
                    "player_id": s.player_id,
                    "display_name": s.display_name,
                    "is_bot": s.is_bot,
                    "avatar_color": s.avatar_color,
                    "stack": snap_p["stack"] if snap_p else s.stack,
                    "current_bet": snap_p["current_bet"] if snap_p else 0,
                    "folded": snap_p["folded"] if snap_p else False,
                    "all_in": snap_p["all_in"] if snap_p else False,
                    "hole_cards": snap_p["hole_cards"] if snap_p else None,
                    "away": s.away,
                    "rhythm_energy": s.rhythm_energy,
                    "loss_streak": s.loss_streak,
                    "bubble": s.last_bubble if (now_ts - s.last_bubble_ts) < 12 else "",
                }
            )

        return {
            "room_id": room.room_id,
            "title": room.title,
            "host_user_id": room.host_user_id,
            "open_face_teaching": room.open_face_teaching,
            "step_teaching_mode": room.step_teaching_mode,
            "small_blind": room.small_blind,
            "big_blind": room.big_blind,
            "hand_number": room.hand_number,
            "last_hand_log_id": room.last_hand_log_id,
            "paused_reason": room.paused_reason,
            "viewer_seat_index": viewer_seat_idx,
            "turn_elapsed_sec": round(now_ts - room.turn_started_ts, 1) if room.engine and not room.engine.is_hand_ended else 0.0,
            "snapshot": snap,
            "legal_actions": legal,
            "seats": seats_payload,
            "coach_messages": [m.__dict__ for m in room.coach_messages.get(viewer_user_id, [])[-5:]],
            "guardrails": guard,
            "drill_info": (
                {
                    "coach_id": room.drill_coach_id,
                    "mode": room.drill_mode,
                    "target_hands": room.target_hands,
                    "hand_number": room.hand_number,
                    "blind_level": room.blind_level,
                    "ante": room.ante,
                    "next_blind_in_hands": room.next_blind_in_hands,
                    "allow_rebuy": room.allow_rebuy,
                    "tournament_finished": room.tournament_finished,
                    "tournament_winner_name": room.tournament_winner_name,
                    "eliminated_names": list(room.eliminated_names),
                    "sprint_combos_played": list(room.sprint_combos_played),
                }
                if room.drill_mode
                else None
            ),
        }

    async def broadcast_room(self, room_id: str) -> None:
        room = self.rooms.get(room_id)
        if not room:
            return
        dead: list[tuple[str, WebSocket]] = []
        for uid, sockets in list(room.connections.items()):
            view = self.build_room_view_for(room_id, uid)
            for ws in list(sockets):
                try:
                    await ws.send_json({"type": "room_state", "data": view})
                except Exception:  # noqa: BLE001
                    dead.append((uid, ws))
        for uid, ws in dead:
            room.connections.get(uid, set()).discard(ws)

    # ------------------------------------------------------------------
    # 3-Minute Mini-Theater Drills (Hand Rank + Outs/Odds Intuition)
    # ------------------------------------------------------------------

    def generate_drill_question(self, user_id: str, kind: str = "hand_rank") -> dict[str, Any]:
        deck = [f"{r}{s}" for r in "23456789TJQKA" for s in "cdhs"]
        self._rng.shuffle(deck)
        q_id = f"drill_{secrets.token_hex(4)}"

        if kind == "preflop_equity":
            is_matchup = self._rng.random() < 0.55
            seed_val = self._rng.randint(1000, 999_999)
            if is_matchup:
                hero = (deck[0], deck[1])
                opp = (deck[2], deck[3])
                eq_pct = round(
                    calculate_deterministic_equity([hero, opp], [], seed=seed_val, samples=1500)[0] * 100.0,
                    1,
                )
                est_info = estimate_preflop_mental_model(hero, opponent_holes=[opp], active_opponents=1)
                prompt = "翻前明牌直觉赛：对上右侧对手的起手牌，你的胜率大概落在哪个档位？"
                opp_cards_out = list(opp)
                explanation = (
                    f"命中口诀【{est_info['rule_name']}】：{est_info['mental_formula']}。"
                    f"电脑实测胜率约 {eq_pct:.1f}%！{est_info['multiway_note']}"
                )
            else:
                hero = (deck[0], deck[1])
                bd_pre = build_probability_breakdown(
                    hero_hole=hero,
                    board=[],
                    call_amount=0,
                    pot_before=15,
                    opponent_holes=None,
                    seed=seed_val,
                    samples=1200,
                )
                eq_pct = round(bd_pre.exact_equity_pct * 100.0, 1)
                est_info = estimate_preflop_mental_model(hero, opponent_holes=None, active_opponents=1)
                prompt = f"翻前暗牌锚点赛：拿到 {est_info['combo']} 对 1 位随机对手，胜率大概落在哪个档位？"
                opp_cards_out = []
                explanation = (
                    f"参考【{est_info['rule_name']}】：{est_info['mental_formula']}。"
                    f"电脑实测约 {eq_pct:.1f}%！记住同花 +3%、连张 +2% 的心算微调哦。"
                )
            correct_bucket = bucket_for_equity(eq_pct)
            self._drills[q_id] = {
                "user_id": user_id,
                "kind": "preflop_equity",
                "answer": correct_bucket["id"],
                "actual_equity_pct": eq_pct,
                "explanation": explanation,
            }
            return {
                "question_id": q_id,
                "kind": "preflop_equity",
                "prompt": prompt,
                "hole_cards": list(hero),
                "opponent_cards": opp_cards_out,
                "board": [],
                "options": [{"value": b["id"], "label": b["label"]} for b in CALIBRATION_BUCKETS],
            }

        if kind == "pot_odds":
            # Construct clean flush draw on turn for instant Rule-of-2 & pot odds intuition
            suit = self._rng.choice(["h", "s", "d", "c"])
            suited_cards = [c for c in deck if c[1] == suit]
            off_cards = [c for c in deck if c[1] != suit]
            hole = (suited_cards[0], suited_cards[1])
            board = [suited_cards[2], suited_cards[3], off_cards[0], off_cards[1]]
            call_amt = self._rng.choice([10, 20, 30])
            pot_before = self._rng.choice([20, 40, 80, 100])
            # 9 outs on turn -> ~18% equity (Rule of 2)
            pot_odds = call_amt / (pot_before + call_amt)
            profitable = 0.195 >= pot_odds
            self._drills[q_id] = {
                "user_id": user_id,
                "kind": "pot_odds",
                "answer": "call" if profitable else "fold",
                "explanation": (
                    f"你有 4 张同花，外面剩 9 张救命牌（转牌用二四法则 9×2 ≈ 18% 机会）。"
                    f"花 {call_amt} 豆抢总共 {pot_before + call_amt} 豆，需要 {pot_odds*100:.0f}% 才回本，"
                    + ("所以划算，可以跟！" if profitable else "回本线太高，果断弃牌更省豆！")
                ),
            }
            return {
                "question_id": q_id,
                "kind": "pot_odds",
                "prompt": f"转牌圈你手里差 1 张凑成同花！花 {call_amt} 颗豆去抢总共 {pot_before + call_amt} 颗豆，划算吗？",
                "hole_cards": list(hole),
                "board": board,
                "options": [
                    {"value": "call", "label": "划算，跟注看河牌！"},
                    {"value": "fold", "label": "太贵了，果断弃牌省豆！"},
                ],
            }

        # Default: Hand Rank Speed Recognition
        hole = (deck[0], deck[1])
        board = deck[2:7]
        ev = evaluate_hand(hole, board)
        all_choices = ["高牌", "一对", "两对", "三条", "顺子", "同花", "葫芦", "四条", "同花顺"]
        correct = "同花顺" if ev.zh_name == "皇家同花顺" else ev.zh_name
        distractors = [c for c in all_choices if c != correct]
        self._rng.shuffle(distractors)
        opts = [correct, *distractors[:3]]
        self._rng.shuffle(opts)

        self._drills[q_id] = {
            "user_id": user_id,
            "kind": "hand_rank",
            "answer": correct,
            "explanation": f"这 7 张牌能凑出的最大 5 张组合是【{ev.zh_name}】（最佳五张：{' '.join(ev.best_five)}）！",
        }
        return {
            "question_id": q_id,
            "kind": "hand_rank",
            "prompt": "3 秒秒认牌型：下面你的底牌 + 公共牌最大能凑出什么牌型？",
            "hole_cards": list(hole),
            "board": board,
            "options": [{"value": o, "label": o} for o in opts],
        }

    def grade_drill_answer(self, user_id: str, question_id: str, answer: str) -> dict[str, Any]:
        entry = self._drills.pop(question_id, None)
        if not entry or entry["user_id"] != user_id:
            raise KeyError("题目不存在或已作答")
        correct = answer == entry["answer"]
        reward = 20 if correct else 5
        self.store.update_user_profile(user_id, beans_delta=reward)
        self.store.record_active_play(user_id, seconds_delta=15)
        res: dict[str, Any] = {
            "correct": correct,
            "correct_answer": entry["answer"],
            "explanation": entry["explanation"],
            "beans_rewarded": reward,
        }
        if entry["kind"] == "preflop_equity" and "actual_equity_pct" in entry:
            chosen = next((b for b in CALIBRATION_BUCKETS if b["id"] == answer), None)
            actual_eq = float(entry["actual_equity_pct"])
            est_mid = float(chosen["midpoint"]) if chosen else actual_eq
            gap = grade_expectation_gap(est_mid, actual_eq)
            res["actual_equity_pct"] = actual_eq
            res["estimated_pct"] = est_mid
            res["gap_pct"] = gap["gap_pct"]
            res["gap_badge"] = gap["badge"]
        return res
