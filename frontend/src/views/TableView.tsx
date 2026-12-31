import { useEffect, useRef, useState } from 'react';
import { apiFetch, buildRoomWsUrl } from '../api';
import { PlayingCard } from '../components/PlayingCard';
import { PreflopAtlasModal } from '../components/PreflopAtlasModal';
import { ProbabilityDrawer } from '../components/ProbabilityDrawer';
import type {
  CoachContext,
  GuardrailEval,
  ProbabilityBreakdown,
  RoomSummary,
  RoomView,
  StepTeachingGuide,
  UserProfile,
} from '../types';

interface Props {
  user: UserProfile;
  guardrails: GuardrailEval | null;
  coachContext: CoachContext | null;
  onRefreshAuth: () => void;
  onJumpReplay: (handId: string) => void;
  initialRoom?: RoomView | null;
  onConsumeInitialRoom?: () => void;
  onActiveRoomChange?: (roomId: string | null) => void;
  onOpenCoachDrawer?: () => void;
}

const REASON_TAGS = ['觉得对方在唬人', '想凑同花/顺子', '手牌很强想多赢豆', '感觉太贵果断止损', '手太快冲动了'];
const BOT_OPTIONS = [
  { id: 'bot_iron_turtle', name: '铁龟大叔（稳健）' },
  { id: 'bot_bluff_fox', name: '诈唬狐狸（爱偷鸡）' },
  { id: 'bot_calling_bear', name: '跟注小熊（爱看牌）' },
];

export function TableView({
  user,
  guardrails,
  coachContext,
  onRefreshAuth,
  onJumpReplay,
  initialRoom = null,
  onConsumeInitialRoom,
  onActiveRoomChange,
  onOpenCoachDrawer,
}: Props) {
  const [rooms, setRooms] = useState<RoomSummary[]>([]);
  const [activeRoom, setActiveRoom] = useState<RoomView | null>(null);
  const [showAtlas, setShowAtlas] = useState(false);
  const [selectedBots, setSelectedBots] = useState<string[]>(['bot_bluff_fox', 'bot_calling_bear']);
  const [openFace, setOpenFace] = useState(user.level <= 1);
  const [stepTeaching, setStepTeaching] = useState(true);
  const [raiseVal, setRaiseVal] = useState<number>(20);
  const [probDrawer, setProbDrawer] = useState<ProbabilityBreakdown | null>(null);
  const [pendingIntent, setPendingIntent] = useState<{ action: string; amount?: number } | null>(null);
  const [stepGuide, setStepGuide] = useState<StepTeachingGuide | null>(null);
  const [guideLoading, setGuideLoading] = useState(false);
  const [aiExplainLoading, setAiExplainLoading] = useState(false);
  const [selectedStepReason, setSelectedStepReason] = useState('');
  const [stepReasonNote, setStepReasonNote] = useState('');
  const [hadChangedMind, setHadChangedMind] = useState(false);
  const [guessedEquity, setGuessedEquity] = useState<number | null>(null);
  const [sliderGuess, setSliderGuess] = useState<number>(50);
  const [guessRevealed, setGuessRevealed] = useState(false);
  const [coachReply, setCoachReply] = useState<{
    coach_name: string;
    angle: string;
    question: string;
    breakdown: ProbabilityBreakdown;
  } | null>(null);
  const [askingCoach, setAskingCoach] = useState(false);
  const [noteTag, setNoteTag] = useState(REASON_TAGS[0]);
  const [feynmanText, setFeynmanText] = useState('');
  const [noteSavedHand, setNoteSavedHand] = useState<string | null>(null);
  const [error, setError] = useState('');
  const [reqSent, setReqSent] = useState(false);
  const [busy, setBusy] = useState(false);
  const wsRef = useRef<WebSocket | null>(null);

  const loadRooms = async () => {
    try {
      const res = await apiFetch<{ rooms: RoomSummary[] }>('/api/rooms');
      setRooms(res.rooms);
    } catch {
      /* ignore */
    }
  };

  useEffect(() => {
    void loadRooms();
    const timer = window.setInterval(() => void loadRooms(), 5000);
    return () => window.clearInterval(timer);
  }, []);

  useEffect(() => {
    if (initialRoom) {
      setActiveRoom(initialRoom);
      onConsumeInitialRoom?.();
    }
  }, [initialRoom, onConsumeInitialRoom]);

  useEffect(() => {
    onActiveRoomChange?.(activeRoom?.room_id ?? null);
  }, [activeRoom?.room_id, onActiveRoomChange]);

  useEffect(() => {
    setPendingIntent(null);
    setStepGuide(null);
    setSelectedStepReason('');
    setStepReasonNote('');
    setHadChangedMind(false);
    setGuessedEquity(null);
    setGuessRevealed(false);
    setGuideLoading(false);
    setAiExplainLoading(false);
  }, [
    activeRoom?.room_id,
    activeRoom?.hand_number,
    activeRoom?.snapshot?.street,
    activeRoom?.snapshot?.is_hand_ended,
    activeRoom?.step_teaching_mode,
  ]);

  // Connect WS when inside a room + send 10s heartbeat for server-authoritative active time
  useEffect(() => {
    if (!activeRoom) return;
    const roomId = activeRoom.room_id;
    const ws = new WebSocket(buildRoomWsUrl(roomId));
    wsRef.current = ws;

    ws.onmessage = (ev) => {
      try {
        const msg = JSON.parse(ev.data);
        if (msg.type === 'room_state') {
          setActiveRoom(msg.data as RoomView);
        }
      } catch {
        /* ignore */
      }
    };

    const hb = window.setInterval(() => {
      if (ws.readyState === WebSocket.OPEN) {
        ws.send(JSON.stringify({ type: 'heartbeat' }));
      }
    }, 10_000);

    return () => {
      window.clearInterval(hb);
      ws.close();
      wsRef.current = null;
    };
  }, [activeRoom?.room_id]);

  // Keep raise slider inside legal bounds
  useEffect(() => {
    const lg = activeRoom?.legal_actions;
    if (lg?.min_raise_to != null) {
      setRaiseVal((cur) => {
        if (cur < lg.min_raise_to!) return lg.min_raise_to!;
        if (lg.max_raise_to != null && cur > lg.max_raise_to) return lg.max_raise_to;
        return cur;
      });
    }
  }, [activeRoom?.legal_actions?.min_raise_to, activeRoom?.legal_actions?.max_raise_to]);

  const effectiveGuard = activeRoom?.guardrails ?? guardrails;
  const blockedByGuard = effectiveGuard && !effectiveGuard.allowed;

  const createTable = async (title: string) => {
    setError('');
    setBusy(true);
    try {
      const res = await apiFetch<{ room: RoomView }>('/api/rooms', {
        method: 'POST',
        body: JSON.stringify({
          title,
          bot_ids: selectedBots.length ? selectedBots : ['bot_bluff_fox', 'bot_calling_bear'],
          open_face_teaching: openFace,
          step_teaching_mode: stepTeaching,
        }),
      });
      setActiveRoom(res.room);
      onRefreshAuth();
    } catch (e) {
      setError(e instanceof Error ? e.message : '开桌失败');
    } finally {
      setBusy(false);
    }
  };

  const joinTable = async (roomId: string) => {
    setError('');
    setBusy(true);
    try {
      const res = await apiFetch<{ room: RoomView }>(`/api/rooms/${roomId}/join`, { method: 'POST' });
      setActiveRoom(res.room);
    } catch (e) {
      setError(e instanceof Error ? e.message : '加入失败');
    } finally {
      setBusy(false);
    }
  };

  const sendAction = async (
    action: string,
    amount?: number,
    adminOverride = false,
    meta?: {
      reason_tag?: string;
      reason_note?: string;
      changed_mind?: boolean;
      teaching_viewed?: boolean;
      estimated_equity_pct?: number | null;
      actual_equity_pct?: number | null;
    }
  ) => {
    if (!activeRoom) return;
    setError('');
    setBusy(true);
    try {
      const res = await apiFetch<{ room: RoomView }>(`/api/rooms/${activeRoom.room_id}/action`, {
        method: 'POST',
        body: JSON.stringify({
          action,
          amount: amount ?? null,
          admin_override: adminOverride,
          reason_tag: meta?.reason_tag ?? '',
          reason_note: meta?.reason_note ?? '',
          changed_mind: meta?.changed_mind ?? false,
          teaching_viewed: meta?.teaching_viewed ?? false,
          estimated_equity_pct: meta?.estimated_equity_pct ?? null,
          actual_equity_pct: meta?.actual_equity_pct ?? null,
        }),
      });
      setCoachReply(null);
      setPendingIntent(null);
      setStepGuide(null);
      setSelectedStepReason('');
      setStepReasonNote('');
      setHadChangedMind(false);
      setGuessedEquity(null);
      setGuessRevealed(false);
      setActiveRoom(res.room);
      onRefreshAuth();
    } catch (e) {
      setError(e instanceof Error ? e.message : '操作失败');
    } finally {
      setBusy(false);
    }
  };

  const fetchStepGuide = async (
    action: string,
    amount: number | undefined,
    askAiExplain: boolean,
    reasonTag = ''
  ) => {
    if (!activeRoom) return;
    setError('');
    if (askAiExplain) {
      setAiExplainLoading(true);
    } else {
      setGuideLoading(true);
    }
    try {
      const res = await apiFetch<{ guide: StepTeachingGuide }>(`/api/rooms/${activeRoom.room_id}/step-guide`, {
        method: 'POST',
        body: JSON.stringify({
          intended_action: action,
          intended_amount: amount ?? null,
          reason_tag: reasonTag,
          ask_ai_explain: askAiExplain,
        }),
      });
      setStepGuide(res.guide);
    } catch (e) {
      setError(e instanceof Error ? e.message : '获取教学讲解失败');
    } finally {
      if (askAiExplain) {
        setAiExplainLoading(false);
      } else {
        setGuideLoading(false);
      }
    }
  };

  const handleActionClick = (action: string, amount?: number) => {
    if (!activeRoom?.step_teaching_mode) {
      void sendAction(action, amount);
      return;
    }
    if (pendingIntent && pendingIntent.action !== action) {
      setHadChangedMind(true);
    }
    setPendingIntent({ action, amount });
    setStepGuide(null);
    setSelectedStepReason('');
    setStepReasonNote('');
    setGuessedEquity(null);
    setSliderGuess(50);
    setGuessRevealed(false);
    void fetchStepGuide(action, amount, false);
  };

  const toggleStepTeaching = async () => {
    if (!activeRoom) return;
    setError('');
    try {
      await apiFetch(`/api/rooms/${activeRoom.room_id}/toggle-step-teaching`, { method: 'POST' });
      const latest = await apiFetch<{ room: RoomView }>(`/api/rooms/${activeRoom.room_id}`);
      setActiveRoom(latest.room);
    } catch (e) {
      setError(e instanceof Error ? e.message : '切换教学模式失败');
    }
  };

  const dealNext = async () => {
    if (!activeRoom) return;
    setError('');
    setBusy(true);
    setNoteSavedHand(null);
    setFeynmanText('');
    setCoachReply(null);
    try {
      const res = await apiFetch<{ room: RoomView }>(`/api/rooms/${activeRoom.room_id}/deal`, { method: 'POST' });
      setActiveRoom(res.room);
      onRefreshAuth();
    } catch (e) {
      setError(e instanceof Error ? e.message : '发牌失败');
    } finally {
      setBusy(false);
    }
  };

  const openProbability = async () => {
    if (!activeRoom) return;
    try {
      const res = await apiFetch<{ breakdown: ProbabilityBreakdown }>(`/api/rooms/${activeRoom.room_id}/probability`);
      setProbDrawer(res.breakdown);
    } catch (e) {
      setError(e instanceof Error ? e.message : '无法计算概率');
    }
  };

  const askCoach = async () => {
    if (!activeRoom) return;
    setError('');
    setAskingCoach(true);
    try {
      const res = await apiFetch<{
        coach_name: string;
        angle: string;
        question: string;
        breakdown: ProbabilityBreakdown;
      }>(`/api/rooms/${activeRoom.room_id}/ask-coach`, { method: 'POST' });
      setCoachReply(res);
      const latest = await apiFetch<{ room: RoomView }>(`/api/rooms/${activeRoom.room_id}`);
      setActiveRoom(latest.room);
    } catch (e) {
      setError(e instanceof Error ? e.message : '呼叫教练失败');
    } finally {
      setAskingCoach(false);
    }
  };

  const saveHandNote = async () => {
    if (!activeRoom?.last_hand_log_id) return;
    try {
      await apiFetch(`/api/hands/${activeRoom.last_hand_log_id}/notes`, {
        method: 'POST',
        body: JSON.stringify({
          reason_tag: noteTag,
          comment: '',
          feynman_explanation: feynmanText.trim(),
        }),
      });
      setNoteSavedHand(activeRoom.last_hand_log_id);
    } catch (e) {
      setError(e instanceof Error ? e.message : '保存笔记失败');
    }
  };

  const requestBonus = async () => {
    try {
      await apiFetch('/api/requests', {
        method: 'POST',
        body: JSON.stringify({ kind: 'bonus_time', detail: '想再练 15 分钟！' }),
      });
      setReqSent(true);
    } catch (e) {
      setError(e instanceof Error ? e.message : '发送申请失败');
    }
  };

  // --- LOBBY VIEW ---
  if (!activeRoom) {
    return (
      <div className="space-y-5">
        {blockedByGuard && effectiveGuard && (
          <div className="p-5 rounded-3xl bg-amber-50 border-2 border-amber-300 space-y-3">
            <div className="text-lg font-black text-amber-950">🌙 今日练牌时间已收官</div>
            <p className="text-sm font-semibold text-amber-900">{effectiveGuard.reason}</p>
            <div className="flex flex-wrap gap-2">
              <button
                onClick={requestBonus}
                disabled={reqSent}
                className="px-4 py-2 rounded-xl bg-amber-500 hover:bg-amber-600 text-white text-sm font-extrabold"
              >
                {reqSent ? '已通知家长审核 ✓' : '向家长申请临时加时 15 分钟'}
              </button>
            </div>
          </div>
        )}

        {coachContext && (
          <div className="p-4 rounded-3xl bg-emerald-50 border border-emerald-200 flex items-start gap-3">
            <div className="w-11 h-11 rounded-2xl bg-emerald-700 text-white flex items-center justify-center font-black text-lg shrink-0">
              导
            </div>
            <div className="space-y-1">
              <div className="text-xs font-extrabold text-emerald-800">专属随身教练 · 今日单点微目标</div>
              <p className="text-sm font-bold text-slate-800">{coachContext.active_micro_goal}</p>
              <p className="text-xs text-slate-500">最近亮点：{coachContext.recent_win_moment}</p>
              {coachContext.calibration_stats && coachContext.calibration_stats.samples > 0 && (
                <div className="inline-flex flex-wrap items-center gap-1.5 mt-1 px-2.5 py-1 rounded-full bg-white border border-emerald-300 text-[11px] font-extrabold text-emerald-900">
                  <span>🎯 直觉校准：近20手平均误差 {coachContext.calibration_stats.avg_abs_gap_pct}%</span>
                  <span>（{coachContext.calibration_stats.bias_label}）</span>
                  {coachContext.calibration_stats.bullseye_count > 0 && (
                    <span className="text-amber-700">· 神准 {coachContext.calibration_stats.bullseye_count} 次</span>
                  )}
                </div>
              )}
            </div>
          </div>
        )}

        <div className="grid md:grid-cols-2 gap-4">
          <div className="p-5 rounded-3xl bg-white border border-amber-200 shadow-sm space-y-4">
            <h2 className="text-lg font-black text-emerald-950">开启新牌桌（1–3 位真人随时可玩）</h2>
            <div className="space-y-2">
              <div className="text-xs font-bold text-slate-500">邀请性格陪练 Bot 补位：</div>
              <div className="flex flex-wrap gap-2">
                {BOT_OPTIONS.map((b) => {
                  const on = selectedBots.includes(b.id);
                  return (
                    <button
                      key={b.id}
                      onClick={() =>
                        setSelectedBots((prev) => (on ? prev.filter((x) => x !== b.id) : [...prev, b.id]))
                      }
                      className={`px-3 py-1.5 rounded-xl text-xs font-extrabold border transition ${
                        on
                          ? 'bg-emerald-700 text-white border-emerald-700'
                          : 'bg-slate-50 text-slate-600 border-slate-200'
                      }`}
                    >
                      {b.name}
                    </button>
                  );
                })}
              </div>
            </div>

            <label className="flex items-center gap-2 text-sm font-bold text-slate-700 cursor-pointer">
              <input
                type="checkbox"
                checked={openFace}
                onChange={(e) => setOpenFace(e.target.checked)}
                className="w-4 h-4 accent-emerald-700"
              />
              开启「明牌教学模式」（L1 破冰推荐，降低挫败感）
            </label>

            <label className="flex items-center gap-2 text-sm font-bold text-emerald-900 cursor-pointer">
              <input
                type="checkbox"
                checked={stepTeaching}
                onChange={(e) => setStepTeaching(e.target.checked)}
                className="w-4 h-4 accent-emerald-700"
              />
              开启「逐决策教学模式」（单人默认开启：每步选理由 + 实时讲计算与决策）
            </label>

            <div className="flex flex-wrap gap-2.5 pt-1">
              <button
                disabled={busy || Boolean(blockedByGuard)}
                onClick={() => void createTable(`${user.name}的练牌桌`)}
                className="flex-1 py-3 px-4 rounded-2xl bg-emerald-700 hover:bg-emerald-800 disabled:bg-slate-300 text-white font-black text-sm shadow-sm"
              >
                立即开桌（单人/等家人加入）
              </button>
            </div>
          </div>

          <div className="p-5 rounded-3xl bg-white border border-slate-200 shadow-sm space-y-3">
            <div className="flex items-center justify-between">
              <h2 className="text-lg font-black text-slate-900">正在进行中的家庭牌桌</h2>
              <button onClick={() => void loadRooms()} className="text-xs font-bold text-emerald-700">
                刷新
              </button>
            </div>
            {rooms.length === 0 ? (
              <p className="text-sm text-slate-500 py-6 text-center">暂无牌桌，点左边随时一个人开桌，家人可随时加入！</p>
            ) : (
              <div className="space-y-2.5">
                {rooms.map((r) => (
                  <div
                    key={r.room_id}
                    className="p-3.5 rounded-2xl bg-[#FAF7F2] border border-amber-200 flex items-center justify-between gap-2"
                  >
                    <div>
                      <div className="font-extrabold text-slate-900 text-sm">
                        {r.title}{' '}
                        <span className="text-xs font-bold text-emerald-700">
                          {r.open_face_teaching ? '· 明牌教学' : '· 暗牌实战'}
                          {r.step_teaching_mode ? ' · 逐决策教学' : ''}
                        </span>
                      </div>
                      <div className="text-xs text-slate-500">
                        第 {r.hand_number} 手 · 成员：{r.seat_names.join('、')}
                      </div>
                    </div>
                    <button
                      disabled={busy || Boolean(blockedByGuard)}
                      onClick={() => void joinTable(r.room_id)}
                      className="px-4 py-2 rounded-xl bg-amber-500 hover:bg-amber-600 text-white text-xs font-extrabold"
                    >
                      入座同玩
                    </button>
                  </div>
                ))}
              </div>
            )}
          </div>
        </div>
        {error && <div className="p-3 rounded-xl bg-rose-50 text-rose-700 text-sm font-bold">{error}</div>}
      </div>
    );
  }

  // --- ACTIVE POKER TABLE VIEW ---
  const snap = activeRoom.snapshot;
  const lg = activeRoom.legal_actions;
  const isMyTurn = snap && !snap.is_hand_ended && snap.current_actor_seat === activeRoom.viewer_seat_index;
  const latestCoach = activeRoom.coach_messages[activeRoom.coach_messages.length - 1];
  const elapsed = activeRoom.turn_elapsed_sec;
  const rhythmColor =
    elapsed < 2 ? 'bg-amber-400 text-amber-950' : elapsed <= 25 ? 'bg-emerald-500 text-white' : 'bg-rose-500 text-white';
  const rhythmText =
    elapsed < 2 ? '黄灯：别抢点，先想 2 秒' : elapsed <= 25 ? '绿灯：好节奏，从容决策' : '提醒：思考较久，随时可问教练';

  return (
    <div className="space-y-4">
      {/* Top Bar: Room info + Coach Strip */}
      <div className="flex flex-wrap items-center justify-between gap-2 bg-white p-3.5 rounded-2xl border border-amber-200">
        <div className="flex items-center gap-2.5">
          <button
            onClick={() => setActiveRoom(null)}
            className="px-3 py-1.5 rounded-xl bg-slate-100 hover:bg-slate-200 text-xs font-extrabold"
          >
            ← 大厅
          </button>
          <div>
            <div className="font-black text-slate-900 text-sm">
              {activeRoom.title} · 第 {activeRoom.hand_number} 手
            </div>
            <div className="text-xs text-slate-500">
              盲注 {activeRoom.small_blind}/{activeRoom.big_blind} 豆 ·{' '}
              {activeRoom.open_face_teaching ? '明牌教学' : '暗牌隐私锁'}
            </div>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {isMyTurn && (
            <span className={`px-3 py-1 rounded-full text-xs font-extrabold ${rhythmColor}`}>{rhythmText}</span>
          )}
          {(user.role === 'admin' ||
            activeRoom.host_user_id === user.id ||
            (activeRoom.seats.filter((s) => !s.is_bot).length === 1 &&
              activeRoom.viewer_seat_index !== null)) && (
            <button
              onClick={() => void toggleStepTeaching()}
              className={`px-3 py-1.5 rounded-xl text-xs font-extrabold border transition ${
                activeRoom.step_teaching_mode
                  ? 'bg-emerald-700 text-white border-emerald-700'
                  : 'bg-slate-100 text-slate-700 border-slate-200 hover:bg-slate-200'
              }`}
            >
              {activeRoom.step_teaching_mode ? '🎓 逐决策教学：开' : '🎓 逐决策教学：关'}
            </button>
          )}
          {(user.role === 'admin' || activeRoom.host_user_id === user.id) && (
            <button
              onClick={async () => {
                await apiFetch(`/api/rooms/${activeRoom.room_id}/toggle-open-face`, { method: 'POST' });
                const latest = await apiFetch<{ room: RoomView }>(`/api/rooms/${activeRoom.room_id}`);
                setActiveRoom(latest.room);
              }}
              className="px-3 py-1.5 rounded-xl bg-amber-100 text-amber-900 text-xs font-extrabold"
            >
              {activeRoom.open_face_teaching ? '切暗牌实战' : '切明牌教学'}
            </button>
          )}
        </div>
      </div>

      {/* Coach Floating Bubble */}
      {latestCoach && (
        <div className="p-3.5 rounded-2xl bg-gradient-to-r from-emerald-50 to-amber-50 border border-emerald-200 flex items-center gap-3">
          <span className="px-2.5 py-1 rounded-xl bg-emerald-700 text-white text-xs font-black shrink-0">
            {latestCoach.coach_name}
          </span>
          <p className="text-sm font-bold text-slate-800">{latestCoach.text}</p>
        </div>
      )}

      {/* M3 Drill / Tournament Banner */}
      {activeRoom.drill_info && activeRoom.drill_info.mode === 'preflop_flop_sprint' && (
        <div className="p-3.5 rounded-2xl bg-amber-50 border-2 border-amber-300 flex flex-wrap items-center justify-between gap-2">
          <div className="space-y-1">
            <div className="text-xs font-black text-amber-950">
              🔍 闪电选牌特训 · 第 {activeRoom.drill_info.hand_number} / {activeRoom.drill_info.target_hands ?? 10} 手
            </div>
            {activeRoom.drill_info.sprint_combos_played.length > 0 && (
              <div className="flex flex-wrap items-center gap-1 text-[11px] font-bold text-amber-900">
                <span>本轮已摸：</span>
                {activeRoom.drill_info.sprint_combos_played.slice(-6).map((cb, idx) => (
                  <span key={`${cb}-${idx}`} className="px-1.5 py-0.5 rounded bg-white border border-amber-300">
                    {cb}
                  </span>
                ))}
              </div>
            )}
          </div>
          <div className="flex flex-wrap gap-2">
            {snap && !snap.is_hand_ended && snap.board.length >= 3 && (
              <button
                disabled={busy}
                onClick={async () => {
                  setBusy(true);
                  setError('');
                  try {
                    const res = await apiFetch<{ room: RoomView }>(
                      `/api/rooms/${activeRoom.room_id}/sprint-fast-forward`,
                      { method: 'POST' }
                    );
                    setActiveRoom(res.room);
                  } catch (e) {
                    setError(e instanceof Error ? e.message : '快进结算失败');
                  } finally {
                    setBusy(false);
                  }
                }}
                className="px-3 py-1.5 rounded-xl bg-amber-500 hover:bg-amber-600 text-white text-xs font-extrabold"
              >
                ⚡ 闪电结算看结果
              </button>
            )}
            <button
              onClick={() => setShowAtlas(true)}
              className="px-3 py-1.5 rounded-xl bg-white hover:bg-sky-50 text-sky-900 border border-sky-300 text-xs font-extrabold"
            >
              📒 打开贴纸图鉴
            </button>
          </div>
        </div>
      )}

      {activeRoom.drill_info &&
        (activeRoom.drill_info.mode === 'blind_turbo' || activeRoom.drill_info.mode === 'heads_up') && (
          <div className="p-3.5 rounded-2xl bg-rose-50 border-2 border-rose-300 flex flex-wrap items-center justify-between gap-2">
            <div className="flex flex-wrap items-center gap-2 text-xs font-black text-rose-950">
              <span>
                {activeRoom.drill_info.mode === 'heads_up' ? '⚔️ 1v1 单挑抗压赛' : '🏆 迷你涨盲淘汰赛'}
              </span>
              <span className="px-2 py-0.5 rounded-full bg-rose-600 text-white">
                L{activeRoom.drill_info.blind_level} · 盲注 {activeRoom.small_blind}/{activeRoom.big_blind}
                {activeRoom.drill_info.ante > 0 ? ` · 前注 ${activeRoom.drill_info.ante}` : ''}
              </span>
              {activeRoom.drill_info.next_blind_in_hands > 0 && !activeRoom.drill_info.tournament_finished && (
                <span className="text-rose-800">
                  距下次涨盲：{activeRoom.drill_info.next_blind_in_hands} 手
                </span>
              )}
            </div>
            {activeRoom.drill_info.eliminated_names.length > 0 && (
              <div className="text-[11px] font-bold text-slate-600">
                已淘汰：{activeRoom.drill_info.eliminated_names.join('、')}
              </div>
            )}
            {activeRoom.drill_info.tournament_finished && (
              <div className="w-full p-3 rounded-xl bg-amber-100 border border-amber-400 text-sm font-black text-amber-950 text-center">
                🏆 赛事结束！总冠军：{activeRoom.drill_info.tournament_winner_name}！
              </div>
            )}
          </div>
        )}

      {/* Main Felt Poker Table */}
      <div className="rounded-[2rem] bg-gradient-to-b from-[#17594A] to-[#12453A] border-8 border-[#8B5E3C] shadow-xl p-4 sm:p-6 space-y-5 text-white">
        {/* Seats Grid */}
        <div className="grid grid-cols-2 sm:grid-cols-3 gap-3">
          {activeRoom.seats.map((s) => {
            const isActor = snap && !snap.is_hand_ended && snap.current_actor_seat === s.seat_index;
            const isBtn = snap && snap.button_seat === s.seat_index;
            const isMe = s.seat_index === activeRoom.viewer_seat_index;
            return (
              <div
                key={s.seat_index}
                className={`relative rounded-2xl p-3 border-2 transition ${
                  isActor
                    ? 'bg-emerald-800/90 border-amber-300 shadow-lg'
                    : s.folded
                      ? 'bg-slate-900/40 border-white/10 opacity-60'
                      : 'bg-black/25 border-white/20'
                }`}
              >
                {s.bubble && (
                  <div className="mb-2 px-2.5 py-1 rounded-xl bg-amber-100 text-amber-950 text-xs font-extrabold">
                    💬 {s.bubble}
                  </div>
                )}
                <div className="flex items-center justify-between gap-1">
                  <div className="font-extrabold text-sm truncate">
                    {s.display_name} {isMe ? '(我)' : s.is_bot ? '🤖' : ''}
                  </div>
                  <div className="flex items-center gap-1">
                    {isBtn && (
                      <span className="px-1.5 py-0.5 rounded-full bg-amber-400 text-amber-950 text-[10px] font-black">
                        庄 BTN
                      </span>
                    )}
                    {s.away && (
                      <span className="px-1.5 py-0.5 rounded-full bg-rose-500 text-white text-[10px] font-bold">
                        离线
                      </span>
                    )}
                  </div>
                </div>
                <div className="mt-1 flex items-center justify-between text-xs text-emerald-100">
                  <span>豆子：{s.stack}</span>
                  {s.current_bet > 0 && <span className="text-amber-300 font-bold">本圈投入 {s.current_bet}</span>}
                </div>
                <div className="mt-2.5 flex items-center gap-1.5">
                  <PlayingCard card={s.hole_cards?.[0]} size={isMe ? 'md' : 'sm'} />
                  <PlayingCard card={s.hole_cards?.[1]} size={isMe ? 'md' : 'sm'} />
                  {s.folded && <span className="ml-auto text-xs font-bold text-slate-300">已弃牌</span>}
                  {s.all_in && <span className="ml-auto text-xs font-black text-amber-300">全下!</span>}
                </div>
              </div>
            );
          })}
        </div>

        {/* Center Community Board & Pot */}
        <div className="py-3 px-4 rounded-2xl bg-black/20 flex flex-col items-center gap-3">
          <div className="flex items-center gap-3">
            <span className="px-3.5 py-1 rounded-full bg-amber-400 text-amber-950 font-black text-sm shadow">
              🍯 总底池：{snap?.pot_total ?? 0} 颗能量豆
            </span>
            <span className="text-xs font-bold text-emerald-200 uppercase">
              {snap?.is_hand_ended ? '本手已结算' : `当前阶段：${snap?.street ?? '准备'}`}
            </span>
          </div>
          <div className="flex items-center gap-2 min-h-[70px]">
            {(snap?.board ?? []).length === 0 ? (
              <span className="text-xs text-emerald-200/80 font-semibold">发底牌圈（尚未翻出公共牌）</span>
            ) : (
              snap!.board.map((c) => <PlayingCard key={c} card={c} size="md" />)
            )}
          </div>
        </div>
      </div>

      {/* Action Controls + 3 Fixed Coach Quick Buttons */}
      <div className="bg-white rounded-3xl border border-amber-200 p-4 space-y-3 shadow-sm">
        {snap && !snap.is_hand_ended ? (
          <>
            {isMyTurn && lg ? (
              <div className="space-y-3">
                <div className="grid grid-cols-2 sm:grid-cols-4 gap-2.5">
                  {lg.can_fold && (
                    <button
                      disabled={busy}
                      onClick={() => handleActionClick('fold')}
                      className={`py-3.5 rounded-2xl bg-slate-200 hover:bg-slate-300 text-slate-800 font-black text-base ${
                        pendingIntent?.action === 'fold' ? 'ring-4 ring-amber-400' : ''
                      }`}
                    >
                      扔牌止损
                    </button>
                  )}
                  {lg.can_check && (
                    <button
                      disabled={busy}
                      onClick={() => handleActionClick('check')}
                      className={`py-3.5 rounded-2xl bg-sky-500 hover:bg-sky-600 text-white font-black text-base ${
                        pendingIntent?.action === 'check' ? 'ring-4 ring-amber-300' : ''
                      }`}
                    >
                      免费过牌
                    </button>
                  )}
                  {lg.can_call && (
                    <button
                      disabled={busy}
                      onClick={() => handleActionClick('call')}
                      className={`py-3.5 rounded-2xl bg-emerald-600 hover:bg-emerald-700 text-white font-black text-base ${
                        pendingIntent?.action === 'call' ? 'ring-4 ring-amber-300' : ''
                      }`}
                    >
                      跟注 {lg.call_amount} 豆
                    </button>
                  )}
                  {(lg.can_bet || lg.can_raise) && lg.min_raise_to != null && (
                    <button
                      disabled={busy}
                      onClick={() => handleActionClick(lg.can_bet ? 'bet' : 'raise_to', raiseVal)}
                      className={`py-3.5 rounded-2xl bg-amber-500 hover:bg-amber-600 text-white font-black text-base ${
                        pendingIntent?.action === 'bet' || pendingIntent?.action === 'raise_to'
                          ? 'ring-4 ring-emerald-400'
                          : ''
                      }`}
                    >
                      {lg.can_bet ? `下注 ${raiseVal}` : `加注到 ${raiseVal}`}
                    </button>
                  )}
                  <button
                    disabled={busy}
                    onClick={() => handleActionClick('all_in')}
                    className={`py-3.5 rounded-2xl bg-rose-600 hover:bg-rose-700 text-white font-black text-base ${
                      pendingIntent?.action === 'all_in' ? 'ring-4 ring-amber-300' : ''
                    }`}
                  >
                    全下 All-in
                  </button>
                </div>

                {(lg.can_bet || lg.can_raise) && lg.min_raise_to != null && lg.max_raise_to != null && (
                  <div className="flex items-center gap-3 px-2">
                    <span className="text-xs font-bold text-slate-500">加码额度</span>
                    <input
                      type="range"
                      min={lg.min_raise_to}
                      max={lg.max_raise_to}
                      step={activeRoom.small_blind}
                      value={raiseVal}
                      onChange={(e) => setRaiseVal(Number(e.target.value))}
                      className="flex-1 accent-amber-500"
                    />
                    <span className="text-sm font-black text-amber-700 w-16 text-right">{raiseVal} 豆</span>
                  </div>
                )}

                {activeRoom.step_teaching_mode && pendingIntent && (
                  <div className="p-4 rounded-2xl bg-gradient-to-b from-emerald-50 to-amber-50/70 border-2 border-emerald-400 shadow-sm space-y-3.5">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="px-2.5 py-0.5 rounded-xl bg-emerald-700 text-white text-xs font-black">
                          🎓 逐决策教学 · 选理由 & 算账讲解
                        </span>
                        <span className="text-sm font-black text-emerald-950">
                          你准备执行：【{stepGuide?.action_label ?? pendingIntent.action}】
                        </span>
                      </div>
                      <button
                        onClick={() => void toggleStepTeaching()}
                        className="text-xs font-bold text-slate-500 hover:text-slate-800 underline"
                      >
                        关闭教学模式
                      </button>
                    </div>

                    {guideLoading && !stepGuide ? (
                      <div className="text-xs font-bold text-emerald-800 py-3">
                        ⏳ 正在为你拆解这一步的计算与决策步骤……
                      </div>
                    ) : stepGuide ? (
                      <>
                        {/* 1. Pick reason */}
                        <div className="space-y-2">
                          <div className="text-xs font-extrabold text-slate-800">
                            ① 选一个决策理由（点选一个或写一句话，出牌后会记入回放时间轴）
                          </div>
                          <div className="flex flex-wrap gap-2">
                            {stepGuide.suggested_reasons.map((r) => (
                              <button
                                key={r}
                                onClick={() => setSelectedStepReason(r)}
                                className={`px-3 py-1.5 rounded-xl text-xs font-extrabold border transition ${
                                  selectedStepReason === r
                                    ? 'bg-emerald-700 text-white border-emerald-700 shadow-sm'
                                    : 'bg-white text-slate-700 border-emerald-200 hover:border-emerald-500'
                                }`}
                              >
                                {r}
                              </button>
                            ))}
                          </div>
                          <input
                            value={stepReasonNote}
                            onChange={(e) => setStepReasonNote(e.target.value)}
                            maxLength={80}
                            placeholder="补充一句你的想法（选填，例如：他前面一直在加注像在唬人）"
                            className="w-full px-3 py-2 rounded-xl border border-emerald-200 bg-white text-xs font-medium"
                          />
                        </div>

                        {/* 2. Calculation & decision steps (Expectation-Gap Calibration Gate) */}
                        <div className="space-y-2">
                          <div className="text-xs font-extrabold text-slate-800">
                            ② 这一步怎么算 & 怎么决策
                          </div>
                          {!guessRevealed ? (
                            <div className="p-3.5 rounded-2xl bg-white border-2 border-amber-300 space-y-2.5">
                              <div className="text-xs font-black text-amber-950">
                                🎯 先估一估你的胜率，看看和电脑差多少（预期差训练）
                              </div>
                              <div className="text-[11px] font-semibold text-slate-600">
                                {stepGuide.street === 'preflop'
                                  ? '提示：翻牌前没有固定救命牌，试试用「5 档起手牌锚点」或「经典对决口诀」先猜一档！'
                                  : stepGuide.street === 'river'
                                    ? '提示：河牌圈牌面已定型，结合对手下注线估一下自己领先的概率！'
                                    : '提示：先数数有几张救命牌，用二四法则心算一档再点！'}
                              </div>
                              <div className="grid grid-cols-2 sm:grid-cols-4 gap-2">
                                {(
                                  stepGuide.estimation_guide?.calibration_buckets ?? [
                                    { id: 'weak', label: '<40% 弱势', midpoint: 32, min: 0, max: 40 },
                                    { id: 'coinflip', label: '40%–55% 五五开', midpoint: 48, min: 40, max: 55 },
                                    { id: 'favored', label: '55%–70% 占优', midpoint: 62, min: 55, max: 70 },
                                    { id: 'strong', label: '>70% 强势', midpoint: 78, min: 70, max: 100 },
                                  ]
                                ).map((b) => (
                                  <button
                                    key={b.id}
                                    onClick={() => {
                                      setGuessedEquity(b.midpoint);
                                      setSliderGuess(Math.round(b.midpoint));
                                      setGuessRevealed(true);
                                    }}
                                    className="py-2 px-2.5 rounded-xl bg-amber-50 hover:bg-amber-100 border border-amber-300 text-xs font-black text-amber-950 transition"
                                  >
                                    {b.label}
                                  </button>
                                ))}
                              </div>
                              <div className="flex flex-wrap items-center justify-between gap-2 pt-1">
                                <div className="flex items-center gap-2 text-[11px] font-bold text-slate-600">
                                  <span>精确微调：</span>
                                  <input
                                    type="range"
                                    min={5}
                                    max={95}
                                    step={1}
                                    value={sliderGuess}
                                    onChange={(e) => setSliderGuess(Number(e.target.value))}
                                    className="w-28 accent-emerald-700"
                                  />
                                  <button
                                    onClick={() => {
                                      setGuessedEquity(sliderGuess);
                                      setGuessRevealed(true);
                                    }}
                                    className="px-2.5 py-1 rounded-lg bg-emerald-700 text-white font-extrabold"
                                  >
                                    估 {sliderGuess}% 揭晓
                                  </button>
                                </div>
                                <button
                                  onClick={() => setGuessRevealed(true)}
                                  className="text-[11px] font-bold text-slate-400 hover:text-slate-700 underline"
                                >
                                  跳过，直接看算账
                                </button>
                              </div>
                            </div>
                          ) : (
                            <>
                              {(() => {
                                const actualPct = Number((stepGuide.breakdown.exact_equity_pct * 100).toFixed(1));
                                const gap = guessedEquity !== null ? Number((guessedEquity - actualPct).toFixed(1)) : null;
                                const absGap = gap !== null ? Math.abs(gap) : null;
                                const badgeText =
                                  absGap === null
                                    ? ''
                                    : absGap <= 5
                                      ? '🎯 神准直觉！误差 ≤5%（确认出牌后 +5 豆）'
                                      : absGap <= 12
                                        ? '👍 非常接近！已经抓住强弱档位'
                                        : gap! > 12
                                          ? `📈 偏乐观高估 +${absGap.toFixed(1)}%`
                                          : `📉 偏保守低估 -${absGap.toFixed(1)}%`;
                                return (
                                  <>
                                    {guessedEquity !== null && gap !== null && (
                                      <div
                                        className={`p-3 rounded-xl border-2 text-xs flex flex-wrap items-center justify-between gap-2 ${
                                          absGap! <= 5
                                            ? 'bg-emerald-100/80 border-emerald-400 text-emerald-950'
                                            : absGap! <= 12
                                              ? 'bg-sky-50 border-sky-300 text-sky-950'
                                              : 'bg-amber-50 border-amber-400 text-amber-950'
                                        }`}
                                      >
                                        <span className="font-black">
                                          你预估 {guessedEquity}% vs 电脑算 {actualPct}%（差值 {gap > 0 ? `+${gap}` : gap}%）
                                        </span>
                                        <span className="font-extrabold">{badgeText}</span>
                                      </div>
                                    )}
                                    {stepGuide.estimation_guide && (
                                      <div className="p-2.5 rounded-xl bg-amber-50/90 border border-amber-200 text-[11px] space-y-0.5">
                                        <div className="font-black text-amber-950">
                                          🧠 人脑估法：{stepGuide.estimation_guide.rule_name} · {stepGuide.estimation_guide.mental_formula}
                                        </div>
                                        <div className="font-semibold text-slate-700">
                                          {stepGuide.estimation_guide.multiway_note}
                                        </div>
                                      </div>
                                    )}
                                  </>
                                );
                              })()}
                              <div className="grid sm:grid-cols-3 gap-2">
                                {stepGuide.math_steps.map((st) => (
                                  <div
                                    key={st.step}
                                    className="p-3 rounded-xl bg-white border border-amber-200 space-y-1"
                                  >
                                    <div className="text-[11px] font-black text-emerald-800">{st.title}</div>
                                    <div className="text-xs font-black text-amber-900 bg-amber-50 px-2 py-1 rounded-lg">
                                      {st.formula}
                                    </div>
                                    <p className="text-[11px] font-semibold text-slate-700 leading-relaxed">
                                      {st.explanation}
                                    </p>
                                  </div>
                                ))}
                              </div>

                              {stepGuide.breakdown.outs_cards.length > 0 && (
                                <div className="p-2.5 rounded-xl bg-white/90 border border-sky-200 space-y-1.5">
                                  <div className="text-[11px] font-extrabold text-sky-900">
                                    🃏 救命牌清单（共 {stepGuide.breakdown.outs_count} 张，展示前 12 张）：
                                  </div>
                                  <div className="flex flex-wrap gap-1">
                                    {stepGuide.breakdown.outs_cards.slice(0, 12).map((c) => (
                                      <PlayingCard key={c} card={c} size="sm" />
                                    ))}
                                  </div>
                                </div>
                              )}

                              <div className="p-2.5 rounded-xl bg-sky-50 border border-sky-200 text-xs font-bold text-sky-950">
                                💡 {stepGuide.decision_tip}
                              </div>
                            </>
                          )}

                          <div className="flex flex-wrap items-center gap-2">
                            {guessRevealed && (
                              <button
                                disabled={aiExplainLoading}
                                onClick={() =>
                                  void fetchStepGuide(
                                    pendingIntent.action,
                                    pendingIntent.amount,
                                    true,
                                    selectedStepReason
                                  )
                                }
                                className="px-3 py-1.5 rounded-xl bg-indigo-600 hover:bg-indigo-700 disabled:opacity-60 text-white text-xs font-extrabold"
                              >
                                {aiExplainLoading
                                  ? '⏳ AI 私教思考中…'
                                  : '🤖 请 AI 私教深入讲讲计算和决策'}
                              </button>
                            )}
                            {onOpenCoachDrawer && (
                              <button
                                onClick={() => onOpenCoachDrawer()}
                                className="px-3 py-1.5 rounded-xl bg-white hover:bg-emerald-100 text-emerald-900 border border-emerald-300 text-xs font-extrabold"
                              >
                                💬 去 1对1 私教窗继续问
                              </button>
                            )}
                          </div>

                          {guessRevealed && stepGuide.ai_explanation && (
                            <div className="p-3 rounded-xl bg-indigo-50 border border-indigo-200 space-y-1">
                              <div className="flex items-center justify-between text-[11px] font-extrabold text-indigo-900">
                                <span>🎓 AI 私教补充讲解</span>
                                {stepGuide.ai_provider && (
                                  <span className="px-2 py-0.5 rounded-full bg-white border border-indigo-200 text-[10px]">
                                    {stepGuide.ai_provider}
                                  </span>
                                )}
                              </div>
                              <p className="text-xs font-bold text-slate-800 leading-relaxed whitespace-pre-wrap">
                                {stepGuide.ai_explanation}
                              </p>
                            </div>
                          )}
                        </div>

                        {/* 3. Confirm or change mind */}
                        <div className="flex flex-wrap items-center gap-2.5 pt-2 border-t border-emerald-200">
                          <button
                            disabled={busy || (!selectedStepReason && !stepReasonNote.trim())}
                            onClick={() =>
                              void sendAction(pendingIntent.action, pendingIntent.amount, false, {
                                reason_tag: selectedStepReason || '自定义理由',
                                reason_note: stepReasonNote.trim(),
                                changed_mind: hadChangedMind,
                                teaching_viewed: true,
                                estimated_equity_pct: guessedEquity,
                                actual_equity_pct: Number(
                                  (stepGuide.breakdown.exact_equity_pct * 100).toFixed(1)
                                ),
                              })
                            }
                            className="px-5 py-2.5 rounded-xl bg-emerald-700 hover:bg-emerald-800 disabled:bg-slate-300 text-white text-sm font-black shadow-sm"
                          >
                            ✅ 确认按这个理由出牌
                          </button>
                          <button
                            disabled={busy}
                            onClick={() => {
                              setHadChangedMind(true);
                              setPendingIntent(null);
                              setStepGuide(null);
                            }}
                            className="px-4 py-2.5 rounded-xl bg-white hover:bg-amber-100 text-amber-900 border border-amber-300 text-xs font-extrabold"
                          >
                            ↩ 算完想换个动作
                          </button>
                          {hadChangedMind && (
                            <span className="text-[11px] font-bold text-amber-800">
                              ✓ 已记录你算完重新思考过！
                            </span>
                          )}
                        </div>
                      </>
                    ) : null}
                  </div>
                )}
              </div>
            ) : (
              <div className="flex items-center justify-between text-sm font-bold text-slate-500 py-1">
                <span>等待其他座位行动中……</span>
                {user.role === 'admin' && lg && (
                  <button
                    onClick={() => void sendAction(lg.can_check ? 'check' : 'call', undefined, true)}
                    className="px-3 py-1.5 rounded-xl bg-amber-100 text-amber-900 text-xs font-extrabold"
                  >
                    家长一键代管过/跟
                  </button>
                )}
              </div>
            )}

            {/* Inline Coach Socratic Card (immediately visible right above the button!) */}
            {coachReply && (
              <div className="p-4 rounded-2xl bg-gradient-to-r from-emerald-50 via-amber-50 to-emerald-50 border-2 border-emerald-400 shadow-sm space-y-2.5">
                <div className="flex items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <span className="px-2.5 py-0.5 rounded-xl bg-emerald-700 text-white text-xs font-black">
                      🎓 {coachReply.coach_name}
                    </span>
                    <span className="px-2 py-0.5 rounded-full bg-amber-200 text-amber-950 text-[11px] font-extrabold">
                      思考角度：{coachReply.angle}
                    </span>
                  </div>
                  <button
                    onClick={() => setCoachReply(null)}
                    className="text-xs font-bold text-slate-500 hover:text-slate-800"
                  >
                    收起
                  </button>
                </div>
                <p className="text-sm font-extrabold text-slate-900 leading-relaxed">{coachReply.question}</p>
                <div className="flex flex-wrap gap-2">
                  <button
                    disabled={askingCoach}
                    onClick={() => void askCoach()}
                    className="px-3 py-1.5 rounded-xl bg-white hover:bg-emerald-100 text-emerald-900 text-xs font-extrabold border border-emerald-300"
                  >
                    🔄 再换个角度启发我
                  </button>
                  <button
                    onClick={() => setProbDrawer(coachReply.breakdown)}
                    className="px-3 py-1.5 rounded-xl bg-amber-500 hover:bg-amber-600 text-white text-xs font-extrabold"
                  >
                    🧮 展开概率放大镜自己算
                  </button>
                </div>
              </div>
            )}

            {/* 3 Fixed Coach Quick Buttons (No free-chat box per PRD) */}
            <div className="flex flex-wrap gap-2 pt-2 border-t border-slate-100">
              <button
                disabled={askingCoach}
                onClick={() => void askCoach()}
                className="px-3.5 py-2 rounded-xl bg-emerald-50 hover:bg-emerald-100 text-emerald-900 text-xs font-extrabold border border-emerald-200 disabled:opacity-60"
              >
                {askingCoach ? '⏳ 教练正在看牌面…' : '💡 这手怎么想？（只反问不代打）'}
              </button>
              <button
                onClick={() => void openProbability()}
                className="px-3.5 py-2 rounded-xl bg-amber-50 hover:bg-amber-100 text-amber-900 text-xs font-extrabold border border-amber-200"
              >
                🧮 帮我算划算吗？（概率放大镜）
              </button>
              {activeRoom.last_hand_log_id && (
                <button
                  onClick={() => onJumpReplay(activeRoom.last_hand_log_id!)}
                  className="px-3.5 py-2 rounded-xl bg-sky-50 hover:bg-sky-100 text-sky-900 text-xs font-extrabold border border-sky-200"
                >
                  🎬 重看刚刚那把
                </button>
              )}
            </div>
          </>
        ) : (
          /* Hand Ended: 1-Step Reason Tag + Feynman Challenge + Next Hand */
          <div className="space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="font-black text-emerald-900 text-base">🎉 本手结算完成！底牌已解锁上帝视角</div>
              <div className="flex gap-2">
                {activeRoom.last_hand_log_id && (
                  <button
                    onClick={() => onJumpReplay(activeRoom.last_hand_log_id!)}
                    className="px-4 py-2 rounded-xl bg-sky-100 text-sky-900 text-xs font-extrabold"
                  >
                    进战局影院回放
                  </button>
                )}
                {!blockedByGuard ? (
                  <button
                    disabled={busy}
                    onClick={() => void dealNext()}
                    className="px-5 py-2.5 rounded-xl bg-emerald-700 hover:bg-emerald-800 text-white text-sm font-black shadow"
                  >
                    发下一手 ▶
                  </button>
                ) : (
                  <button
                    onClick={requestBonus}
                    disabled={reqSent}
                    className="px-4 py-2 rounded-xl bg-amber-500 text-white text-xs font-extrabold"
                  >
                    {reqSent ? '已向家长申请加时 ✓' : '今日额度已满 · 申请加时'}
                  </button>
                )}
              </div>
            </div>

            {activeRoom.last_hand_log_id && noteSavedHand !== activeRoom.last_hand_log_id && (
              <div className="p-3.5 rounded-2xl bg-[#FAF7F2] border border-amber-200 space-y-2.5">
                <div className="text-xs font-extrabold text-slate-700">
                  1 步记下刚才的想法（可选 1 句教教跟注小熊 🐻）：
                </div>
                <div className="flex flex-wrap gap-1.5">
                  {REASON_TAGS.map((t) => (
                    <button
                      key={t}
                      onClick={() => setNoteTag(t)}
                      className={`px-2.5 py-1 rounded-xl text-xs font-bold ${
                        noteTag === t ? 'bg-emerald-700 text-white' : 'bg-white border border-slate-200 text-slate-600'
                      }`}
                    >
                      {t}
                    </button>
                  ))}
                </div>
                <div className="flex gap-2">
                  <input
                    value={feynmanText}
                    onChange={(e) => setFeynmanText(e.target.value)}
                    placeholder="费曼小老师：用 1 句话教教小熊为什么这把这么打（选填）"
                    maxLength={120}
                    className="flex-1 px-3 py-2 rounded-xl border border-slate-200 bg-white text-xs"
                  />
                  <button
                    onClick={() => void saveHandNote()}
                    className="px-4 py-2 rounded-xl bg-amber-500 hover:bg-amber-600 text-white text-xs font-extrabold"
                  >
                    存进成长档案
                  </button>
                </div>
              </div>
            )}
            {noteSavedHand === activeRoom.last_hand_log_id && (
              <div className="text-xs font-bold text-emerald-700">✓ 已写入单一手牌档案，教练会记住你的思考！</div>
            )}
          </div>
        )}
      </div>

      {error && <div className="p-3 rounded-xl bg-rose-50 text-rose-700 text-sm font-bold">{error}</div>}
      {probDrawer && <ProbabilityDrawer breakdown={probDrawer} onClose={() => setProbDrawer(null)} />}
      {showAtlas && (
        <PreflopAtlasModal
          onClose={() => setShowAtlas(false)}
          highlightCombos={activeRoom.drill_info?.sprint_combos_played ?? []}
        />
      )}
    </div>
  );
}
