"""CoachService orchestrating dual-track routing (hot <=1.5s, deep async), guardrails, and fallbacks."""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any

from threeseats.config import Settings
from threeseats.engine.models import HandEventLog
from threeseats.roster.glossary import load_glossary
from threeseats.roster.models import RosterCharacter

from .guard import CoachOutputGuard
from .models import CoachEventPacket, CoachReply, KidRecap, ParentBrief
from .providers import (
    BaseCoachProvider,
    GeminiDockProvider,
    LocalFallbackProvider,
    OpenAICompatProvider,
    PiRpcProvider,
    ProviderError,
)


def _build_provider(kind: str, settings: Settings, *, is_hot: bool) -> BaseCoachProvider:
    norm = (kind or "local_fallback").strip().lower()
    if norm == "geminidock":
        return GeminiDockProvider(url=settings.geminidock_url, lane=settings.geminidock_lane)
    if norm == "pi_rpc":
        return PiRpcProvider(pi_bin=settings.pi_bin, model=settings.pi_hot_model if is_hot else "")
    if norm == "openai_compat":
        model = settings.openai_hot_model if is_hot else settings.openai_deep_model
        return OpenAICompatProvider(
            base_url=settings.openai_base_url,
            api_key=settings.openai_api_key,
            model=model,
        )
    return LocalFallbackProvider()


def _system_prompt_for(packet: CoachEventPacket) -> str:
    level_rule = (
        "当前是 L1/L2 破冰规则期，严禁出现任何未翻译英文或专业缩写（如 C-bet/SPR/Blocker/3-bet/VPIP/PFR/ICM）。"
        if packet.level <= 2
        else "表达保持简短生动，优先用孩子听得懂的比喻。"
    )
    if packet.event_kind == "bot_line":
        return f"你正在扮演德州扑克陪练角色「{packet.coach_name}」。{packet.persona_prompt} 只输出一句 18 字以内的中文台词，不加引号。"
    if packet.event_kind == "ask_coach":
        return (
            f"你是亲子德州扑克教练「{packet.coach_name}」。{packet.persona_prompt} "
            f"绝不能直接命令孩子跟注、弃牌、全下或加注，只给一个启发式反问（不超过 75 字）。{level_rule}"
        )
    if packet.event_kind in ("bad_call_warn", "good_fold_praise", "micro_goal"):
        return (
            f"你是亲子德州扑克教练「{packet.coach_name}」。只输出 1 句不超过 35 字的中文短句，"
            f"夸具体动作不夸手气，不说教。{level_rule}"
        )
    if packet.event_kind == "highlight_commentary":
        return (
            f"你是活泼的体育解说风格教练「{packet.coach_name}」，用 1-2 句（不超过 80 字）点评这把名场面，"
            f"只引用提供的事实，不编造牌面。{level_rule}"
        )
    return f"你是亲子德州扑克教练「{packet.coach_name}」。{level_rule}"


def _user_prompt_for(packet: CoachEventPacket) -> str:
    facts_json = json.dumps(packet.hand_facts, ensure_ascii=False)
    ctx_json = json.dumps(packet.player_context, ensure_ascii=False)
    return (
        f"事件类型: {packet.event_kind}\n"
        f"玩家: {packet.player_name or packet.player_id} (L{packet.level})\n"
        f"玩家近况: {ctx_json}\n"
        f"确定性牌局事实（严禁自行重新算牌）: {facts_json}\n"
        "请直接输出符合长度和规则要求的中文回复。"
    )


def _compute_hand_summary_facts(hand_log: HandEventLog, name_map: dict[str, str] | None = None) -> dict[str, Any]:
    names = name_map or {}
    pot_total = sum(p.amount for p in hand_log.pots)
    if pot_total == 0:
        pot_total = sum(p.starting_stack for p in hand_log.players) - sum(hand_log.final_stacks.values())
        pot_total = abs(pot_total)
    deltas: list[dict[str, Any]] = []
    winners: list[str] = []
    for p in hand_log.players:
        end_stack = hand_log.final_stacks.get(p.seat_index, p.starting_stack)
        delta = end_stack - p.starting_stack
        label = names.get(p.player_id, p.player_id)
        deltas.append({"player": label, "player_id": p.player_id, "delta": delta})
        if delta > 0:
            winners.append(label)
    bad_calls = [
        {
            "player": names.get(a.player_id, a.player_id),
            "street": a.street.value,
            "equity_pct": round((a.equity_pct or 0.0) * 100, 1),
            "call_odds_pct": round((a.call_odds_pct or 0.0) * 100, 1),
        }
        for a in hand_log.actions
        if a.is_bad_call
    ]
    return {
        "hand_id": hand_log.hand_id,
        "board": hand_log.board,
        "action_count": len(hand_log.actions),
        "winners": winners,
        "deltas": deltas,
        "bad_calls": bad_calls,
        "tags": hand_log.tags,
    }


class CoachService:
    """Dual-track coach router: fast hot path + serialized deep path + hard Output Guard."""

    def __init__(
        self,
        settings: Settings,
        *,
        hot_provider: BaseCoachProvider | None = None,
        deep_provider: BaseCoachProvider | None = None,
        deep_fallback_provider: BaseCoachProvider | None = None,
        guard: CoachOutputGuard | None = None,
    ) -> None:
        self.settings = settings
        self.hot_provider = hot_provider or _build_provider(settings.coach_hot_provider, settings, is_hot=True)
        self.deep_provider = deep_provider or _build_provider(settings.coach_deep_provider, settings, is_hot=False)
        if deep_fallback_provider is not None:
            self.deep_fallback_provider: BaseCoachProvider | None = deep_fallback_provider
        elif self.deep_provider.name == "geminidock" and settings.coach_hot_provider.strip().lower() == "pi_rpc":
            # Reuse pi_rpc as automatic deep fallback when geminidock is primary
            self.deep_fallback_provider = self.hot_provider
        else:
            self.deep_fallback_provider = None
        self.guard = guard or CoachOutputGuard()

    @property
    def hot_enabled(self) -> bool:
        return self.hot_provider.name != "local_fallback"

    @property
    def deep_enabled(self) -> bool:
        return self.deep_provider.name != "local_fallback" or (
            self.deep_fallback_provider is not None and self.deep_fallback_provider.name != "local_fallback"
        )

    async def close(self) -> None:
        seen: set[int] = set()
        for p in (self.hot_provider, self.deep_provider, self.deep_fallback_provider):
            if p is not None and id(p) not in seen:
                seen.add(id(p))
                await p.close()

    async def generate_hot(self, packet: CoachEventPacket) -> CoachReply:
        t0 = time.monotonic()
        if self.hot_provider.name == "local_fallback":
            return CoachReply(
                text=packet.fallback_text,
                question=packet.fallback_question,
                provider_used="local_fallback",
                fallback_triggered=False,
                elapsed_ms=int((time.monotonic() - t0) * 1000),
            )
        try:
            raw = await asyncio.wait_for(
                self.hot_provider.generate(
                    system=_system_prompt_for(packet),
                    prompt=_user_prompt_for(packet),
                    timeout_sec=self.settings.coach_hot_timeout_sec,
                ),
                timeout=self.settings.coach_hot_timeout_sec + 0.05,
            )
            cleaned = raw.strip().strip('"').strip("“”")
            violations = self.guard.validate_text(cleaned, event_kind=packet.event_kind, level=packet.level)
            if violations:
                return CoachReply(
                    text=packet.fallback_text,
                    question=packet.fallback_question,
                    provider_used="local_fallback",
                    fallback_triggered=True,
                    guard_violations=violations,
                    elapsed_ms=int((time.monotonic() - t0) * 1000),
                )
            return CoachReply(
                text=cleaned,
                question=packet.fallback_question,
                provider_used=self.hot_provider.name,
                fallback_triggered=False,
                elapsed_ms=int((time.monotonic() - t0) * 1000),
            )
        except asyncio.TimeoutError:
            return CoachReply(
                text=packet.fallback_text,
                question=packet.fallback_question,
                provider_used="local_fallback",
                fallback_triggered=True,
                guard_violations=["provider_timeout"],
                elapsed_ms=int((time.monotonic() - t0) * 1000),
            )
        except ProviderError as exc:
            return CoachReply(
                text=packet.fallback_text,
                question=packet.fallback_question,
                provider_used="local_fallback",
                fallback_triggered=True,
                guard_violations=[f"provider_error:{exc.__class__.__name__}"],
                elapsed_ms=int((time.monotonic() - t0) * 1000),
            )

    async def generate_deep(self, packet: CoachEventPacket) -> CoachReply:
        t0 = time.monotonic()
        candidates = [p for p in (self.deep_provider, self.deep_fallback_provider) if p is not None and p.name != "local_fallback"]
        if not candidates:
            return CoachReply(
                text=packet.fallback_text,
                question=packet.fallback_question,
                provider_used="local_fallback",
                fallback_triggered=False,
                elapsed_ms=int((time.monotonic() - t0) * 1000),
            )
        last_violations: list[str] = []
        system = _system_prompt_for(packet)
        prompt = _user_prompt_for(packet)
        for prov in candidates:
            try:
                raw = await prov.generate(
                    system=system,
                    prompt=prompt,
                    timeout_sec=self.settings.coach_deep_timeout_sec,
                )
                cleaned = raw.strip()
                violations = self.guard.validate_text(cleaned, event_kind=packet.event_kind, level=packet.level)
                if violations:
                    last_violations = violations
                    continue
                return CoachReply(
                    text=cleaned,
                    question=packet.fallback_question,
                    provider_used=prov.name,
                    fallback_triggered=False,
                    elapsed_ms=int((time.monotonic() - t0) * 1000),
                )
            except asyncio.TimeoutError:
                last_violations = [f"{prov.name}:timeout"]
                continue
            except ProviderError as exc:
                last_violations = [f"{prov.name}:{exc.__class__.__name__}"]
                continue

        return CoachReply(
            text=packet.fallback_text,
            question=packet.fallback_question,
            provider_used="local_fallback",
            fallback_triggered=True,
            guard_violations=last_violations,
            elapsed_ms=int((time.monotonic() - t0) * 1000),
        )

    async def generate_kid_recap(
        self,
        hand_log: HandEventLog,
        *,
        user: dict[str, Any],
        coach_context: dict[str, Any],
        name_map: dict[str, str] | None = None,
    ) -> tuple[KidRecap, str, bool]:
        level = int(user.get("level", 1))
        facts = _compute_hand_summary_facts(hand_log, name_map=name_map)
        winners_str = "、".join(facts["winners"]) if facts["winners"] else "本局平分"
        if facts["bad_calls"]:
            bc = facts["bad_calls"][0]
            fb_verdict = f"本手{winners_str}胜出，有1次偏贵跟注。"[:30]
            fb_question = f"胜算约{bc['equity_pct']:.0f}%时，花豆硬追划算吗？"[:35]
        elif len(hand_log.board) == 5:
            fb_verdict = f"打到最后亮牌，{winners_str}拿下这锅豆！"[:30]
            fb_question = "回看转牌时，你猜对方像拿大牌吗？"[:35]
        else:
            fb_verdict = f"提前分出胜负，{winners_str}稳稳收豆。"[:30]
            fb_question = "这一手如果重来，你想先试探一下吗？"[:35]
        fallback_recap = KidRecap(verdict=fb_verdict, question=fb_question)

        candidates = [p for p in (self.deep_provider, self.deep_fallback_provider) if p is not None and p.name != "local_fallback"]
        if not candidates:
            return fallback_recap, "local_fallback", False

        level_rule = (
            "L1/L2 严禁出现 C-bet/SPR/Blocker/3-bet/VPIP/PFR/ICM 等未翻译英文专业词。"
            if level <= 2
            else "语言简短生动，避免堆砌术语。"
        )
        system = (
            "你是面向 11 岁孩子的德州扑克复盘教练。"
            "只输出合法 JSON 对象：{\"verdict\": \"<=30字结论\", \"question\": \"<=35字启发反问\"}。"
            f"{level_rule}"
        )
        prompt = (
            f"孩子: {user.get('name', user.get('id', 'player'))} (L{level})\n"
            f"近况: {json.dumps(coach_context, ensure_ascii=False)}\n"
            f"手牌事实: {json.dumps(facts, ensure_ascii=False)}\n"
            "请严格返回 JSON。"
        )
        for prov in candidates:
            try:
                raw = await prov.generate(
                    system=system,
                    prompt=prompt,
                    timeout_sec=self.settings.coach_deep_timeout_sec,
                )
                recap, violations = self.guard.validate_kid_recap(raw, level=level)
                if recap is not None and not violations:
                    return recap, prov.name, False
            except ProviderError:
                continue

        return fallback_recap, "local_fallback", True

    async def generate_highlight_commentary(
        self,
        hand_log: HandEventLog,
        *,
        name_map: dict[str, str] | None = None,
        level: int = 1,
    ) -> CoachReply:
        facts = _compute_hand_summary_facts(hand_log, name_map=name_map)
        winners_str = "、".join(facts["winners"]) if facts["winners"] else "双方平分"
        if "highlight:suckout" in hand_log.tags:
            fb = f"精彩大反转！{winners_str}逆风翻盘拿下这锅能量豆，快猜猜转折点在哪一圈！"
        elif "highlight:split_pot" in hand_log.tags:
            fb = f"难分胜负！{winners_str}平分底池，简直像电影里的平局时刻！"
        elif "highlight:all_in_showdown" in hand_log.tags:
            fb = f"全下大对决！最终由 {winners_str}笑到最后，先投一票重来你会怎么打！"
        else:
            fb = f"这把共走了 {len(hand_log.actions)} 步，{winners_str}拿下底池！重来一次你会换招吗？"

        packet = CoachEventPacket(
            event_kind="highlight_commentary",
            level=level,
            hand_facts=facts,
            fallback_text=fb,
        )
        return await self.generate_deep(packet)

    async def generate_parent_brief(
        self,
        *,
        kid_user: dict[str, Any],
        coach_context: dict[str, Any],
        recent_hands: list[dict[str, Any]],
        public_url: str = "",
    ) -> ParentBrief:
        user_id = str(kid_user["id"])
        user_name = str(kid_user.get("name") or user_id)
        stats = coach_context.get("recent_20_stats") or {}

        # Always select a REAL hand_id deterministically; never let LLM invent hand IDs
        leak_hand_id: str | None = None
        for item in recent_hands:
            summary = item.get("summary") or {}
            if user_id in (summary.get("bad_call_players") or []):
                leak_hand_id = str(item["hand_id"])
                break
        if leak_hand_id is None and recent_hands:
            leak_hand_id = str(recent_hands[0]["hand_id"])

        clean_base = (public_url or self.settings.public_url or "").strip().rstrip("/")
        leak_replay_url = f"{clean_base}/?hand={leak_hand_id}" if (clean_base and leak_hand_id) else ""

        progress_fb = str(coach_context.get("recent_win_moment") or "正在积累第一批好习惯！")
        bad_rate = float(stats.get("bad_call_rate") or 0.0) * 100.0
        avg_think = float(stats.get("avg_think_sec") or 0.0)
        leak_tag = str(coach_context.get("top_leak_tag") or "none")
        leak_fb = (
            f"重点关注：{leak_tag}（偏贵跟注 {bad_rate:.0f}%，均思考 {avg_think:.1f}s）。"
            + (f"可直跳复盘 {leak_hand_id}。" if leak_hand_id else "暂无可回放手牌。")
        )
        tip_fb = str(coach_context.get("active_micro_goal") or "陪玩时多问一句：现在还有几张救命牌？")
        if coach_context.get("ready_for_l2"):
            tip_fb += "（已达 L2 升阶线，可考虑升级！）"

        candidates = [p for p in (self.deep_provider, self.deep_fallback_provider) if p is not None and p.name != "local_fallback"]
        if not candidates:
            return ParentBrief(
                user_id=user_id,
                user_name=user_name,
                progress_line=progress_fb,
                leak_line=leak_fb,
                leak_hand_id=leak_hand_id,
                leak_replay_url=leak_replay_url,
                next_session_tip=tip_fb,
                provider_used="local_fallback",
            )

        system = (
            "你是给家长看的 3 行幕后小抄撰写助手。"
            "只输出合法 JSON：{\"progress_line\":\"<=45字\",\"leak_line\":\"<=45字\",\"next_session_tip\":\"<=45字\"}。"
            "只能引用给出的事实，不要编造 hand_id，不说教。"
        )
        prompt = json.dumps(
            {
                "kid": user_name,
                "level": kid_user.get("level", 1),
                "stats": stats,
                "calibration_stats": coach_context.get("calibration_stats") or {},
                "top_leak_tag": leak_tag,
                "recent_win_moment": progress_fb,
                "leak_hand_id": leak_hand_id,
                "active_micro_goal": coach_context.get("active_micro_goal"),
                "ready_for_l2": bool(coach_context.get("ready_for_l2")),
            },
            ensure_ascii=False,
        )
        for prov in candidates:
            try:
                raw = await prov.generate(
                    system=system,
                    prompt=prompt,
                    timeout_sec=self.settings.coach_deep_timeout_sec,
                )
                data = self.guard.parse_json_object(raw)
                if not data:
                    continue
                p_line = str(data.get("progress_line") or "").strip()
                l_line = str(data.get("leak_line") or "").strip()
                t_line = str(data.get("next_session_tip") or "").strip()
                if p_line and l_line and t_line:
                    return ParentBrief(
                        user_id=user_id,
                        user_name=user_name,
                        progress_line=p_line[:60],
                        leak_line=l_line[:60],
                        leak_hand_id=leak_hand_id,
                        leak_replay_url=leak_replay_url,
                        next_session_tip=t_line[:60],
                        provider_used=prov.name,
                    )
            except ProviderError:
                continue

        return ParentBrief(
            user_id=user_id,
            user_name=user_name,
            progress_line=progress_fb,
            leak_line=leak_fb,
            leak_hand_id=leak_hand_id,
            leak_replay_url=leak_replay_url,
            next_session_tip=tip_fb,
            provider_used="local_fallback",
        )

    @staticmethod
    def _build_consult_fallback(
        *,
        user: dict[str, Any],
        coach: RosterCharacter,
        message: str,
        player_context: dict[str, Any],
        attached_facts: dict[str, Any],
        in_active_hand: bool,
    ) -> str:
        is_admin = user.get("role") == "admin"
        level = int(user.get("level", 1))
        msg_lower = (message or "").lower()
        is_definition_q = any(
            k in msg_lower for k in ("什么", "意思", "解释", "定义", "白话", "怎么算", "怎么数")
        )

        def _glossary_hit() -> str | None:
            for entry in load_glossary():
                candidates = [entry.zh_plain, entry.zh_pro, entry.en_term, *entry.aliases]
                if any(c and c.lower() in msg_lower for c in candidates):
                    if is_admin or level >= 3:
                        return (
                            f"【{entry.zh_plain}（{entry.zh_pro} / {entry.en_term}）】"
                            f"{entry.one_line_example}"
                        )
                    return f"「{entry.zh_plain}」很简单：{entry.one_line_example}"
            return None

        # 1. Definitional queries always resolve to plain-language glossary first
        if is_definition_q:
            hit = _glossary_hit()
            if hit:
                return hit

        # 2. Live table-side awareness fallback (cards + bets + action history + table talk)
        room_sum = attached_facts.get("room_summary")
        prob = attached_facts.get("probability")
        if isinstance(room_sum, dict) or isinstance(prob, dict):
            my_cards_list = room_sum.get("my_hole_cards") if isinstance(room_sum, dict) else None
            my_cards = " ".join(my_cards_list) if my_cards_list else ""
            pot_total = int(room_sum.get("pot_total") or 0) if isinstance(room_sum, dict) else 0
            board_list = (room_sum.get("board") or []) if isinstance(room_sum, dict) else []
            board_str = " ".join(board_list) if board_list else ""

            # Latest opponent action & speech
            action_history = attached_facts.get("action_history") or []
            last_opp_act = next(
                (a for a in reversed(action_history) if a.get("player_id") != user.get("id")),
                None,
            )
            table_talk = attached_facts.get("table_talk") or []
            last_talk = table_talk[-1] if table_talk else None

            scene_parts: list[str] = []
            if my_cards:
                hand_zh = prob.get("hero_hand_zh") if isinstance(prob, dict) else ""
                card_desc = f"我看到你手里拿的是 {my_cards}" + (f"（{hand_zh}）" if hand_zh else "")
                scene_parts.append(card_desc)
            elif isinstance(prob, dict) and prob.get("hero_hand_zh"):
                scene_parts.append(f"当前牌型是「{prob.get('hero_hand_zh')}」")

            if board_str:
                scene_parts.append(f"公牌是 {board_str}")
            if pot_total > 0:
                scene_parts.append(f"底池 {pot_total} 豆")

            if isinstance(last_opp_act, dict) and last_opp_act.get("summary"):
                scene_parts.append(f"刚才 {last_opp_act['summary']}")
            if isinstance(last_talk, dict) and last_talk.get("text"):
                speaker = last_talk.get("display_name") or "对手"
                scene_parts.append(f"{speaker}还说了一句「{last_talk['text']}」")

            scene_prefix = "，".join(scene_parts) + "。" if scene_parts else ""

            if isinstance(prob, dict):
                outs = prob.get("outs_count", 0)
                eq_pct = float(prob.get("exact_equity_pct", 0.0)) * 100.0
                po_pct = float(prob.get("pot_odds_pct", 0.0)) * 100.0
                if is_admin:
                    return (
                        f"{scene_prefix}救命牌 {outs} 张，精确胜算约 {eq_pct:.1f}%，"
                        f"回本线（底池赔率）约 {po_pct:.1f}%。"
                        "引导孩子时可以先问：『看他刚才这个下注额和说话语气，你觉得他是在保护强牌还是在施压？』"
                    )
                if in_active_hand:
                    return (
                        f"教练不替你出牌哦！{scene_prefix}"
                        f"数数外面还有 {outs} 张救命牌，你猜花这笔豆子去抢底池划算吗？"
                    )
                return f"{scene_prefix}救命牌约 {outs} 张，翻盘胜算约 {eq_pct:.1f}%，回本线约 {po_pct:.1f}%。"

            if scene_prefix:
                if is_admin:
                    return f"{scene_prefix}你可以结合对手的风格人设与刚才的发言，拆解他可能的牌力范围。"
                if in_active_hand:
                    return f"教练不替你出牌哦！{scene_prefix}你觉得他像拿大牌了，还是在装强呢？"
                return f"{scene_prefix}这把牌的节奏很有意思，回头可以去战局影院重演试试！"

        # 3. Replay hand summary fallback
        hs = attached_facts.get("hand_summary")
        if isinstance(hs, dict):
            winners = "、".join(hs.get("winners") or []) or "双方平分"
            board = " ".join(hs.get("board") or []) or "翻前结束"
            bad_calls = hs.get("bad_calls") or []
            if bad_calls:
                bc = bad_calls[0]
                return (
                    f"这手公牌「{board}」，由 {winners} 拿下；"
                    f"关键点在 {bc.get('street')} 圈有一次偏贵跟注（胜算约 {bc.get('equity_pct')}% vs 回本线 {bc.get('call_odds_pct')}%）。"
                )
            return f"这手公牌「{board}」，共走了 {hs.get('action_count', 0)} 步，最终由 {winners} 收下能量豆。"

        # 4. Non-definitional glossary fallback
        hit = _glossary_hit()
        if hit:
            return hit

        # 5. General coach guidance
        micro_goal = str(player_context.get("active_micro_goal") or "多观察对手的行动习惯")
        if is_admin:
            return (
                f"我是「{coach.name}」。当前已就绪（离线模板模式）：你可以问我某个规则/概率词怎么用白话教孩子、"
                "或者切到牌桌/复盘页勾选关联当前局面让我帮你拆解。"
            )
        return (
            f"我是「{coach.name}」，随时陪你一起想！你可以问我："
            f"『什么是划算线』『怎么数救命牌』或『怎么看穿狐狸』。今天的小目标：{micro_goal}"
        )

    async def consult_one_on_one(
        self,
        *,
        user: dict[str, Any],
        coach: RosterCharacter,
        message: str,
        history: list[dict[str, str]],
        player_context: dict[str, Any],
        attached_facts: dict[str, Any],
        in_active_hand: bool = False,
    ) -> CoachReply:
        t0 = time.monotonic()
        is_admin = user.get("role") == "admin"
        level = int(user.get("level", 1))
        fallback_text = self._build_consult_fallback(
            user=user,
            coach=coach,
            message=message,
            player_context=player_context,
            attached_facts=attached_facts,
            in_active_hand=in_active_hand,
        )

        candidates = [
            p
            for p in (self.deep_provider, self.deep_fallback_provider)
            if p is not None and p.name != "local_fallback"
        ]
        if not candidates:
            return CoachReply(
                text=fallback_text,
                provider_used="local_fallback",
                fallback_triggered=False,
                elapsed_ms=int((time.monotonic() - t0) * 1000),
            )

        live_brief = str(attached_facts.get("live_table_brief") or "").strip()

        if is_admin:
            system = (
                f"你是 ThreeSeats 的一对一私教「{coach.name}」（{coach.title}）。"
                "正在和家长进行一对一交流。你可以直接给出清晰、有深度的德州扑克策略/概率拆解，"
                "并附带用苏格拉底反问或费曼方式引导 11 岁孩子的方法。"
                "只引用提供的确定性牌局事实，不编造牌面或数字，控制在 280 字以内。"
            )
            if live_brief:
                system += (
                    " 你正坐在牌桌旁实时观战，已经看清提问者的底牌、公共牌、底池、每一圈的下注流水以及对手说过的话。"
                    "绝不要反问对方拿了什么牌、公牌是什么或对手下了多少注；请直接结合当前牌面、具体下注额和对手发言切入分析和教学建议。"
                )
        else:
            system = (
                f"你是面向 11 岁孩子的一对一私教「{coach.name}」（{coach.title}）。"
                f"{coach.persona_prompt} 回答简短温暖（不超过 150 字），多用生活比喻和反问引导思考。"
            )
            if live_brief:
                system += (
                    " 你正坐在孩子旁边实时观战，已经看清孩子的底牌、公共牌、底池、对手的下注动作和说过的话。"
                    "绝不要反问孩子拿了什么牌或对手下了多少注；直接自然点出当前牌面、下注和对手的话来启发思考。"
                )
            if in_active_hand:
                system += " 当前孩子正在打牌，严禁直接命令跟注、弃牌、全下或加注，只能启发思考！"
            if level <= 2:
                system += " 严禁出现 C-bet/SPR/Blocker/3-bet/VPIP/PFR/ICM 等未翻译英文专业词。"

        prompt_parts = [f"提问者: {user.get('name') or user.get('id')} ({'家长' if is_admin else f'孩子 L{level}'})"]
        if live_brief:
            prompt_parts.append(f"【实时牌桌观战实况（你已亲眼看到，无需用户复述）】\n{live_brief}")
        if player_context:
            prompt_parts.append(f"近况摘要: {json.dumps(player_context, ensure_ascii=False)}")
        compact_facts = {k: v for k, v in attached_facts.items() if k != "live_table_brief"}
        if compact_facts:
            prompt_parts.append(
                f"确定性关联事实（严禁自行编造牌面或隐藏底牌）: {json.dumps(compact_facts, ensure_ascii=False)}"
            )
        prompt_parts.append(f"问题: {message.strip()}")
        prompt = "\n".join(prompt_parts)

        clean_hist = history[-6:] if history else []
        last_violations: list[str] = []

        for prov in candidates:
            try:
                raw = await asyncio.wait_for(
                    prov.generate(
                        system=system,
                        prompt=prompt,
                        timeout_sec=self.settings.coach_deep_timeout_sec,
                        history=clean_hist,
                    ),
                    timeout=self.settings.coach_deep_timeout_sec + 1.0,
                )
                cleaned = raw.strip()
                if is_admin:
                    violations = []
                    if not cleaned:
                        violations.append("empty")
                    elif len(cleaned) > 600:
                        violations.append(f"too_long:{len(cleaned)}>600")
                else:
                    violations = self.guard.validate_text(
                        cleaned,
                        event_kind="consult_chat",
                        level=level,
                        enforce_no_direct_play=in_active_hand,
                        max_len_override=240,
                    )
                if violations:
                    last_violations = violations
                    continue
                return CoachReply(
                    text=cleaned,
                    provider_used=prov.name,
                    fallback_triggered=False,
                    elapsed_ms=int((time.monotonic() - t0) * 1000),
                )
            except asyncio.TimeoutError:
                last_violations = [f"{prov.name}:timeout"]
                continue
            except ProviderError as exc:
                last_violations = [f"{prov.name}:{exc.__class__.__name__}"]
                continue

        return CoachReply(
            text=fallback_text,
            provider_used="local_fallback",
            fallback_triggered=True,
            guard_violations=last_violations,
            elapsed_ms=int((time.monotonic() - t0) * 1000),
        )
