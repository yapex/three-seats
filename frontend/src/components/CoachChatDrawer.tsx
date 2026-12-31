import { useEffect, useRef, useState } from 'react';
import { apiFetch } from '../api';
import { PlayingCard } from './PlayingCard';
import type { UserProfile } from '../types';

interface CoachOption {
  id: string;
  name: string;
  title: string;
  min_level: number;
}

interface ChatMessage {
  id: number;
  user_id: string;
  coach_id: string;
  role: 'user' | 'assistant';
  content: string;
  provider_used: string;
  context_ref: string;
  created_at: number;
}

interface LiveCoachAction {
  seq: number;
  street_zh: string;
  display_name: string;
  action_zh: string;
  amount: number | null;
  summary: string;
}

interface LiveCoachTalk {
  seq: number;
  street: string;
  display_name: string;
  action: string;
  amount: number | null;
  text: string;
}

interface LiveCoachContext {
  room_id?: string;
  title?: string;
  hand_number?: number;
  street_zh?: string;
  board?: string[];
  pot_total?: number;
  my_hole_cards?: [string, string] | null;
  hero_hand_zh?: string | null;
  in_active_hand?: boolean;
  to_call?: number;
  open_face_teaching?: boolean;
  action_history?: LiveCoachAction[];
  table_talk?: LiveCoachTalk[];
  kind?: 'hand';
  hand_id?: string;
  action_count?: number;
  winners?: string[];
}

interface Props {
  user: UserProfile;
  activeRoomId: string | null;
  activeHandId: string | null;
  onClose: () => void;
}

const ADMIN_CHIPS = [
  '怎么用白话给孩子讲底池赔率？',
  '两个孩子最近最容易犯什么错？',
  '这手牌怎么用苏格拉底法引导？',
  '帮我分析当前局面',
];

const KID_CHIPS = [
  '底池赔率是什么意思？',
  '怎么快速数救命牌？',
  '怎么看穿诈唬狐狸？',
  '这手牌我该先想什么？',
];

export function CoachChatDrawer({ user, activeRoomId, activeHandId, onClose }: Props) {
  const [coaches, setCoaches] = useState<CoachOption[]>([]);
  const [selectedCoachId, setSelectedCoachId] = useState(user.active_coach_id);
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [liveContext, setLiveContext] = useState<LiveCoachContext | null>(null);
  const [attachContext, setAttachContext] = useState(true);
  const [input, setInput] = useState('');
  const [sending, setSending] = useState(false);
  const [error, setError] = useState('');
  const endRef = useRef<HTMLDivElement | null>(null);

  const hasContext = Boolean(activeRoomId || activeHandId);
  const contextLabel = activeRoomId ? '📍 已同步当前牌桌（底牌/下注/发言）' : activeHandId ? '📍 已关联当前手牌' : '';

  const refreshContext = async () => {
    const params = new URLSearchParams();
    if (activeRoomId) params.set('room_id', activeRoomId);
    else if (activeHandId) params.set('hand_id', activeHandId);
    const qs = params.toString();
    const res = await apiFetch<{
      messages: ChatMessage[];
      active_coach_id: string;
      available_coaches: CoachOption[];
      live_context: LiveCoachContext | null;
    }>(`/api/coach/chat${qs ? `?${qs}` : ''}`);
    setMessages(res.messages);
    setCoaches(res.available_coaches);
    setSelectedCoachId((cur) => cur || res.active_coach_id || user.active_coach_id);
    setLiveContext(res.live_context ?? null);
  };

  useEffect(() => {
    void refreshContext().catch((e) => setError(e instanceof Error ? e.message : '加载教练对话失败'));
  }, [user.id, user.active_coach_id, activeRoomId, activeHandId]);

  useEffect(() => {
    endRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [messages.length, sending]);

  const sendMessage = async (textOverride?: string) => {
    const text = (textOverride ?? input).trim();
    if (!text || sending) return;
    setError('');
    setSending(true);
    try {
      const res = await apiFetch<{ messages: ChatMessage[]; live_context?: LiveCoachContext | null }>(
        '/api/coach/chat',
        {
          method: 'POST',
          body: JSON.stringify({
            message: text,
            coach_id: selectedCoachId,
            room_id: attachContext ? activeRoomId : null,
            hand_id: attachContext && !activeRoomId ? activeHandId : null,
          }),
        }
      );
      setMessages(res.messages);
      if (res.live_context !== undefined) {
        setLiveContext(res.live_context ?? null);
      }
      if (!textOverride) setInput('');
    } catch (e) {
      setError(e instanceof Error ? e.message : '呼叫教练失败');
    } finally {
      setSending(false);
    }
  };

  const clearHistory = async () => {
    setError('');
    try {
      await apiFetch('/api/coach/chat', { method: 'DELETE' });
      setMessages([]);
    } catch (e) {
      setError(e instanceof Error ? e.message : '清空失败');
    }
  };

  const baseChips = user.role === 'admin' ? ADMIN_CHIPS : KID_CHIPS;
  const liveChips: string[] = [];
  if (attachContext && liveContext?.room_id) {
    const lastTalk = liveContext.table_talk?.[liveContext.table_talk.length - 1];
    if (lastTalk) {
      liveChips.push(`${lastTalk.display_name}刚才说的话像真的还是在唬人？`);
    }
    if ((liveContext.to_call ?? 0) > 0) {
      liveChips.push(`面对这笔 ${liveContext.to_call} 豆的注，该怎么想？`);
    }
    liveChips.push(
      user.role === 'admin'
        ? '结合刚才的下注和发言，帮我拆解这一手'
        : '结合桌上刚才的下注，我该先想什么？'
    );
  }
  const chips = liveChips.length > 0 ? [...liveChips, ...baseChips.slice(0, 2)] : baseChips;
  const coachNameMap = Object.fromEntries(coaches.map((c) => [c.id, c.name]));

  return (
    <div className="fixed inset-0 z-50 bg-slate-900/40 flex justify-end items-end sm:items-stretch">
      <div className="bg-[#FFFDF9] w-full sm:w-[430px] h-[88vh] sm:h-full rounded-t-3xl sm:rounded-none sm:rounded-l-3xl shadow-2xl border-l border-amber-200 flex flex-col">
        {/* Header */}
        <div className="p-4 border-b border-amber-200 space-y-2.5 bg-gradient-to-r from-emerald-50 to-amber-50 sm:rounded-tl-3xl">
          <div className="flex items-center justify-between gap-2">
            <div>
              <h3 className="font-black text-base text-emerald-950">🎓 一对一私教呼叫室</h3>
              <p className="text-[11px] text-slate-600">
                {user.role === 'admin'
                  ? '家长模式：可直接问策略、概率拆解与引导孩子的话术'
                  : '随时提问概念、读人与思路；牌局中教练只启发不代打'}
              </p>
            </div>
            <div className="flex gap-1.5">
              <button
                onClick={() => void clearHistory()}
                className="px-2.5 py-1 rounded-xl bg-white border border-slate-200 text-[11px] font-bold text-slate-600 hover:bg-slate-100"
              >
                清空
              </button>
              <button
                onClick={onClose}
                className="px-2.5 py-1 rounded-xl bg-slate-200 text-[11px] font-extrabold text-slate-800 hover:bg-slate-300"
              >
                关闭
              </button>
            </div>
          </div>

          {/* Coach Switcher */}
          {coaches.length > 0 && (
            <div className="flex flex-wrap gap-1.5">
              {coaches.map((c) => (
                <button
                  key={c.id}
                  onClick={() => setSelectedCoachId(c.id)}
                  className={`px-2.5 py-1 rounded-xl text-[11px] font-extrabold border transition ${
                    selectedCoachId === c.id
                      ? 'bg-emerald-700 text-white border-emerald-700'
                      : 'bg-white text-slate-700 border-amber-200 hover:border-emerald-400'
                  }`}
                >
                  {c.name}
                </button>
              ))}
            </div>
          )}

          {/* Context Attachment Toggle */}
          {hasContext && (
            <label className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full bg-white border border-emerald-300 text-[11px] font-extrabold text-emerald-900 cursor-pointer">
              <input
                type="checkbox"
                checked={attachContext}
                onChange={(e) => setAttachContext(e.target.checked)}
                className="accent-emerald-700"
              />
              {contextLabel}
            </label>
          )}

          {/* Live Table Watch Strip */}
          {attachContext && liveContext?.room_id && (
            <div className="p-2.5 rounded-2xl bg-white/95 border border-emerald-300 space-y-2 shadow-sm">
              <div className="flex items-center justify-between gap-2">
                <div className="text-[11px] font-black text-emerald-900">
                  👀 教练正在同步观战 · 第 {liveContext.hand_number} 手 · {liveContext.street_zh} · 底池{' '}
                  {liveContext.pot_total} 豆
                </div>
                <button
                  onClick={() => void refreshContext()}
                  title="刷新观战实况"
                  className="px-1.5 py-0.5 rounded-lg bg-emerald-50 hover:bg-emerald-100 text-[11px] font-bold text-emerald-800"
                >
                  🔄
                </button>
              </div>

              <div className="flex flex-wrap items-center gap-3">
                {liveContext.my_hole_cards && (
                  <div className="flex items-center gap-1">
                    <span className="text-[10px] font-extrabold text-slate-500 mr-0.5">我的牌</span>
                    <PlayingCard card={liveContext.my_hole_cards[0]} size="sm" />
                    <PlayingCard card={liveContext.my_hole_cards[1]} size="sm" />
                    {liveContext.hero_hand_zh && (
                      <span className="ml-0.5 px-1.5 py-0.5 rounded bg-amber-100 text-amber-950 text-[10px] font-black">
                        {liveContext.hero_hand_zh}
                      </span>
                    )}
                  </div>
                )}
                <div className="flex items-center gap-1">
                  <span className="text-[10px] font-extrabold text-slate-500 mr-0.5">公牌</span>
                  {liveContext.board && liveContext.board.length > 0 ? (
                    liveContext.board.map((c) => <PlayingCard key={c} card={c} size="sm" />)
                  ) : (
                    <span className="text-[10px] font-bold text-slate-400">尚未翻牌</span>
                  )}
                </div>
              </div>

              {liveContext.action_history && liveContext.action_history.length > 0 && (
                <div className="text-[10px] font-bold text-slate-700 leading-relaxed">
                  <span className="text-emerald-800 font-black">最新下注：</span>
                  {liveContext.action_history
                    .slice(-3)
                    .map((a) => `${a.display_name} ${a.action_zh}${a.amount ? ` ${a.amount}豆` : ''}`)
                    .join(' → ')}
                </div>
              )}

              {liveContext.table_talk && liveContext.table_talk.length > 0 && (
                <div className="space-y-1">
                  {liveContext.table_talk.slice(-2).map((t) => (
                    <div
                      key={`${t.seq}-${t.display_name}`}
                      className="px-2 py-1 rounded-lg bg-amber-50 border border-amber-200 text-[10px] font-bold text-amber-950 truncate"
                    >
                      💬 {t.display_name}：「{t.text}」
                    </div>
                  ))}
                </div>
              )}

              <div className="text-[10px] font-semibold text-emerald-700">
                教练已看清你的牌、下注和对手发言，直接提问即可，无需重复报牌。
              </div>
            </div>
          )}
        </div>

        {/* Messages */}
        <div className="flex-1 overflow-y-auto p-4 space-y-3">
          {messages.length === 0 ? (
            <div className="space-y-3 py-4">
              <p className="text-xs font-bold text-slate-500 text-center">
                直接点下面一个问题，或在底部输入任何你想问的 👇
              </p>
              <div className="flex flex-wrap gap-2 justify-center">
                {chips.map((q) => (
                  <button
                    key={q}
                    disabled={sending}
                    onClick={() => void sendMessage(q)}
                    className="px-3 py-2 rounded-2xl bg-amber-50 hover:bg-amber-100 border border-amber-200 text-xs font-bold text-amber-950 text-left"
                  >
                    {q}
                  </button>
                ))}
              </div>
            </div>
          ) : (
            messages.map((m) => (
              <div
                key={m.id}
                className={`flex flex-col ${m.role === 'user' ? 'items-end' : 'items-start'}`}
              >
                <div className="flex items-center gap-1.5 mb-1 text-[10px] font-bold text-slate-500">
                  <span>{m.role === 'user' ? user.name : coachNameMap[m.coach_id] || '私教'}</span>
                  {m.role === 'assistant' && m.provider_used && (
                    <span className="px-1.5 py-0.5 rounded bg-slate-100 text-slate-600">
                      {m.provider_used}
                    </span>
                  )}
                  {m.context_ref && (
                    <span className="px-1.5 py-0.5 rounded bg-emerald-50 text-emerald-700">
                      {m.context_ref.startsWith('room:') ? '关联牌桌' : '关联手牌'}
                    </span>
                  )}
                </div>
                <div
                  className={`max-w-[88%] px-3.5 py-2.5 rounded-2xl text-xs leading-relaxed whitespace-pre-wrap font-semibold ${
                    m.role === 'user'
                      ? 'bg-emerald-700 text-white rounded-tr-sm'
                      : 'bg-white border border-amber-200 text-slate-800 rounded-tl-sm shadow-sm'
                  }`}
                >
                  {m.content}
                </div>
              </div>
            ))
          )}
          {sending && (
            <div className="text-xs font-bold text-emerald-700 animate-pulse">⏳ 教练正在思考回答中……</div>
          )}
          <div ref={endRef} />
        </div>

        {/* Footer Input */}
        <div className="p-3.5 border-t border-amber-200 bg-white space-y-2">
          {messages.length > 0 && (
            <div className="flex gap-1.5 overflow-x-auto pb-1">
              {chips.map((q) => (
                <button
                  key={q}
                  disabled={sending}
                  onClick={() => void sendMessage(q)}
                  className="px-2.5 py-1 rounded-full bg-slate-100 hover:bg-amber-100 text-[11px] font-bold text-slate-700 whitespace-nowrap"
                >
                  {q}
                </button>
              ))}
            </div>
          )}
          {error && <div className="p-2 rounded-xl bg-rose-50 text-rose-700 text-xs font-bold">{error}</div>}
          <form
            onSubmit={(e) => {
              e.preventDefault();
              void sendMessage();
            }}
            className="flex gap-2"
          >
            <input
              value={input}
              onChange={(e) => setInput(e.target.value)}
              placeholder="输入你想一对一问教练的问题……"
              maxLength={500}
              disabled={sending}
              className="flex-1 px-3.5 py-2.5 rounded-xl border border-slate-300 text-xs font-semibold focus:outline-none focus:border-emerald-600"
            />
            <button
              type="submit"
              disabled={sending || !input.trim()}
              className="px-4 py-2.5 rounded-xl bg-emerald-700 hover:bg-emerald-800 disabled:bg-slate-300 text-white text-xs font-extrabold"
            >
              发送
            </button>
          </form>
        </div>
      </div>
    </div>
  );
}
