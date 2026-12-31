import { useEffect, useState } from 'react';
import { apiFetch } from '../api';
import { PlayingCard } from '../components/PlayingCard';
import type { StepReasonRecord } from '../types';

interface HandSummaryItem {
  hand_id: string;
  started_at: number;
  level: number;
  branch_parent_id: string | null;
  tags: string[];
  summary: {
    board: string[];
    action_count: number;
    bad_call_players: string[];
  };
}

interface HandDetail {
  hand_id: string;
  seed: number;
  board: string[];
  hole_cards: Record<string, [string, string]>;
  players: { seat_index: number; player_id: string; starting_stack: number }[];
  final_stacks: Record<string, number>;
  actions: {
    seq: number;
    street: string;
    seat_index: number;
    player_id: string;
    action: string;
    amount: number | null;
    think_ms: number;
    equity_pct: number | null;
    is_bad_call: boolean;
  }[];
  notes: { player_id: string; reason_tag: string; feynman_explanation: string }[];
  tags: string[];
}

interface TheaterPayload {
  hand_id: string;
  prompt: string;
  options: { value: 'fold' | 'call' | 'raise'; label: string }[];
  votes: { user_id: string; user_name: string; choice: string }[];
  vote_counts: Record<string, number>;
  has_voted: boolean;
  my_choice: string | null;
  revealed: boolean;
  commentary: string | null;
  kid_recap: { verdict: string; question: string } | null;
  provider_used: string | null;
}

interface ForkComparison {
  parent_hand_id: string;
  fork_hand_id: string;
  up_to_action_index: number;
  actor_seat: number;
  actor_player_id: string;
  override_action: string;
  original_delta: number;
  forked_delta: number;
  delta_diff: number;
  original_board: string[];
  forked_board: string[];
  original_action_count: number;
  forked_action_count: number;
  summary_text: string;
}

interface Props {
  initialHandId: string | null;
  onActiveHandChange?: (handId: string | null) => void;
}

export function ReplayView({ initialHandId, onActiveHandChange }: Props) {
  const [list, setList] = useState<HandSummaryItem[]>([]);
  const [highlightsOnly, setHighlightsOnly] = useState(false);
  const [detail, setDetail] = useState<HandDetail | null>(null);
  const [stepReasons, setStepReasons] = useState<StepReasonRecord[]>([]);
  const [theater, setTheater] = useState<TheaterPayload | null>(null);
  const [branches, setBranches] = useState<HandSummaryItem[]>([]);
  const [comparison, setComparison] = useState<ForkComparison | null>(null);
  const [voting, setVoting] = useState(false);
  const [stepIdx, setStepIdx] = useState(0);
  const [forkMsg, setForkMsg] = useState('');

  const loadList = async (hl = highlightsOnly) => {
    const res = await apiFetch<{ hands: HandSummaryItem[] }>(`/api/hands?highlights_only=${hl}`);
    setList(res.hands);
  };

  const openHand = async (handId: string) => {
    setForkMsg('');
    setComparison(null);
    setTheater(null);
    const [handRes, theaterRes, branchRes] = await Promise.all([
      apiFetch<{ hand: HandDetail; step_reasons?: StepReasonRecord[] }>(`/api/hands/${handId}`),
      apiFetch<TheaterPayload>(`/api/hands/${handId}/theater`),
      apiFetch<{ branches: HandSummaryItem[] }>(`/api/hands/${handId}/branches`),
    ]);
    setDetail(handRes.hand);
    setStepReasons(handRes.step_reasons ?? []);
    setTheater(theaterRes);
    setBranches(branchRes.branches);
    setStepIdx(handRes.hand.actions.length);
  };

  const castVote = async (choice: 'fold' | 'call' | 'raise') => {
    if (!detail) return;
    setVoting(true);
    try {
      const res = await apiFetch<TheaterPayload>(`/api/hands/${detail.hand_id}/vote`, {
        method: 'POST',
        body: JSON.stringify({ choice }),
      });
      setTheater(res);
    } catch (e) {
      setForkMsg(e instanceof Error ? e.message : '投票失败');
    } finally {
      setVoting(false);
    }
  };

  useEffect(() => {
    void loadList(highlightsOnly);
  }, [highlightsOnly]);

  useEffect(() => {
    if (initialHandId) {
      void openHand(initialHandId);
    }
  }, [initialHandId]);

  useEffect(() => {
    onActiveHandChange?.(detail?.hand_id ?? null);
  }, [detail?.hand_id, onActiveHandChange]);

  const tryFork = async (act: HandDetail['actions'][number], altAction: 'fold' | 'call' | 'raise_to') => {
    if (!detail) return;
    setForkMsg('');
    setComparison(null);
    try {
      const amount = altAction === 'raise_to' ? Math.max(20, (act.amount || 10) * 2) : null;
      const res = await apiFetch<{
        fork_hand_id: string;
        snapshot: { pot_total: number; street: string };
        comparison: ForkComparison;
      }>(`/api/hands/${detail.hand_id}/fork`, {
        method: 'POST',
        body: JSON.stringify({
          up_to_action_index: act.seq,
          seat_index: act.seat_index,
          action: altAction,
          amount,
        }),
      });
      setComparison(res.comparison);
      setForkMsg(`时光重演师已保存平行宇宙分叉：${res.fork_hand_id}`);
      const branchRes = await apiFetch<{ branches: HandSummaryItem[] }>(`/api/hands/${detail.hand_id}/branches`);
      setBranches(branchRes.branches);
    } catch (e) {
      setForkMsg(e instanceof Error ? e.message : '该节点暂不支持此替代动作');
    }
  };

  return (
    <div className="grid md:grid-cols-3 gap-4">
      <div className="bg-white rounded-3xl border border-slate-200 p-4 space-y-3">
        <div className="flex items-center justify-between">
          <h2 className="font-black text-emerald-950 text-base">🎬 战局影院与账本</h2>
          <button
            onClick={() => setHighlightsOnly((v) => !v)}
            className={`px-2.5 py-1 rounded-xl text-xs font-extrabold ${
              highlightsOnly ? 'bg-amber-500 text-white' : 'bg-slate-100 text-slate-600'
            }`}
          >
            {highlightsOnly ? '仅名场面 ★' : '全部手牌'}
          </button>
        </div>

        <div className="space-y-2 max-h-[65vh] overflow-y-auto">
          {list.length === 0 ? (
            <p className="text-xs text-slate-500 text-center py-6">打完第一手牌后，这里会自动记录完整时间轴！</p>
          ) : (
            list.map((h) => (
              <button
                key={h.hand_id}
                onClick={() => void openHand(h.hand_id)}
                className={`w-full text-left p-3 rounded-2xl border transition ${
                  detail?.hand_id === h.hand_id
                    ? 'bg-emerald-50 border-emerald-400'
                    : 'bg-[#FAF7F2] border-slate-200 hover:border-amber-300'
                }`}
              >
                <div className="flex items-center justify-between">
                  <span className="font-extrabold text-xs text-slate-800">{h.hand_id}</span>
                  {h.tags.some((t) => t.startsWith('highlight:')) && (
                    <span className="text-[10px] px-2 py-0.5 rounded-full bg-amber-400 text-amber-950 font-black">
                      名场面
                    </span>
                  )}
                </div>
                <div className="text-[11px] text-slate-500 mt-1">
                  公牌：{h.summary.board.join(' ') || '翻前结束'} · {h.summary.action_count} 步行动
                </div>
              </button>
            ))
          )}
        </div>
      </div>

      <div className="md:col-span-2 bg-white rounded-3xl border border-amber-200 p-5 space-y-4">
        {!detail ? (
          <div className="text-center py-12 text-sm text-slate-500">请从左侧选择一手牌进入上帝视角回放室</div>
        ) : (
          <>
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <h3 className="font-black text-emerald-950 text-base">上帝视角回放 · {detail.hand_id}</h3>
                <p className="text-xs text-slate-500">确定性种子 seed={detail.seed} · 拖拽时间轴回看每一步</p>
              </div>
              <div className="flex items-center gap-1.5">
                {detail.board.map((c) => (
                  <PlayingCard key={c} card={c} size="sm" />
                ))}
              </div>
            </div>

            <div className="grid sm:grid-cols-3 gap-2.5">
              {detail.players.map((p) => {
                const cards = detail.hole_cards[String(p.seat_index)];
                const endStack = detail.final_stacks[String(p.seat_index)];
                const delta = endStack - p.starting_stack;
                return (
                  <div key={p.seat_index} className="p-3 rounded-2xl bg-[#FAF7F2] border border-slate-200 space-y-2">
                    <div className="flex justify-between text-xs font-extrabold">
                      <span>{p.player_id}</span>
                      <span className={delta >= 0 ? 'text-emerald-700' : 'text-rose-600'}>
                        {delta >= 0 ? `+${delta}` : delta} 豆
                      </span>
                    </div>
                    <div className="flex gap-1">
                      <PlayingCard card={cards?.[0]} size="sm" />
                      <PlayingCard card={cards?.[1]} size="sm" />
                    </div>
                  </div>
                );
              })}
            </div>

            {/* Theater Voting & AI Recap Card */}
            {theater && (
              <div className="p-4 rounded-2xl bg-gradient-to-r from-amber-50 via-emerald-50 to-sky-50 border-2 border-amber-300 space-y-3">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="font-black text-sm text-amber-950">🎬 战局影院 · 家庭猜题投票</div>
                  {theater.provider_used && (
                    <span className="px-2 py-0.5 rounded-full bg-white border border-slate-200 text-[10px] font-bold text-slate-600">
                      来源：{theater.provider_used}
                    </span>
                  )}
                </div>
                <p className="text-xs font-bold text-slate-700">{theater.prompt}</p>
                <div className="grid grid-cols-3 gap-2">
                  {theater.options.map((opt) => {
                    const picked = theater.my_choice === opt.value;
                    const count = theater.vote_counts[opt.value] || 0;
                    return (
                      <button
                        key={opt.value}
                        disabled={voting}
                        onClick={() => void castVote(opt.value)}
                        className={`py-2.5 px-3 rounded-xl text-xs font-extrabold border-2 transition ${
                          picked
                            ? 'bg-emerald-700 text-white border-emerald-700 shadow-sm'
                            : 'bg-white text-slate-800 border-amber-200 hover:border-emerald-500'
                        }`}
                      >
                        {opt.label}
                        <span className={`ml-1.5 px-1.5 py-0.5 rounded-full text-[10px] ${picked ? 'bg-white/20 text-white' : 'bg-amber-100 text-amber-900'}`}>
                          {count}票
                        </span>
                      </button>
                    );
                  })}
                </div>

                {theater.revealed ? (
                  <div className="space-y-2 pt-1">
                    {theater.commentary && (
                      <div className="p-3 rounded-xl bg-amber-100/80 border border-amber-300 text-xs font-extrabold text-amber-950">
                        🎙️ 解说：{theater.commentary}
                      </div>
                    )}
                    {theater.kid_recap && (
                      <div className="p-3 rounded-xl bg-white border border-emerald-300 space-y-1">
                        <div className="text-xs font-black text-emerald-900">
                          ✅ 教练小结：{theater.kid_recap.verdict}
                        </div>
                        <div className="text-xs font-bold text-sky-900">
                          🤔 教练反问：{theater.kid_recap.question}
                        </div>
                      </div>
                    )}
                  </div>
                ) : (
                  <div className="flex items-center justify-between text-[11px] font-semibold text-slate-500">
                    <span>投票后立即揭晓解说与 AI 教练复盘！</span>
                    {theater.votes.length > 0 && (
                      <span>已投：{theater.votes.map((v) => v.user_name).join('、')}</span>
                    )}
                  </div>
                )}
              </div>
            )}

            <div className="space-y-2">
              <div className="flex items-center justify-between text-xs font-bold text-slate-600">
                <span>
                  时间轴进度：{stepIdx} / {detail.actions.length} 步
                </span>
                <input
                  type="range"
                  min={0}
                  max={detail.actions.length}
                  value={stepIdx}
                  onChange={(e) => setStepIdx(Number(e.target.value))}
                  className="w-48 accent-emerald-700"
                />
              </div>
              <div className="space-y-1.5 max-h-60 overflow-y-auto">
                {detail.actions.slice(0, stepIdx).map((a) => {
                  const sr = stepReasons.find((r) => r.seq === a.seq);
                  return (
                    <div
                      key={a.seq}
                      className="p-2.5 rounded-xl bg-slate-50 border border-slate-200 flex flex-wrap items-center justify-between gap-2 text-xs"
                    >
                      <div className="space-y-1">
                        <div>
                          <span className="font-black text-emerald-800 mr-1.5">[{a.street}]</span>
                          <span className="font-bold">{a.player_id}</span> →{' '}
                          <span className="font-extrabold text-amber-800">
                            {a.action} {a.amount ? `${a.amount}豆` : ''}
                          </span>
                          {a.equity_pct != null && (
                            <span className="ml-2 text-slate-500">当时胜算 {(a.equity_pct * 100).toFixed(0)}%</span>
                          )}
                          {a.is_bad_call && (
                            <span className="ml-1.5 px-1.5 py-0.5 rounded bg-rose-100 text-rose-700 font-bold">
                              偏贵跟注
                            </span>
                          )}
                        </div>
                        {sr && (
                          <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
                            <span className="px-2 py-0.5 rounded-full bg-emerald-100 text-emerald-900 font-bold">
                              💭 {sr.reason_tag || '已思考'}
                              {sr.reason_note ? `：${sr.reason_note}` : ''}
                            </span>
                            {sr.estimated_equity_pct != null && sr.actual_equity_pct != null && (
                              <span
                                className={`px-2 py-0.5 rounded-full font-bold ${
                                  Math.abs(sr.equity_gap_pct ?? 0) <= 5
                                    ? 'bg-emerald-200 text-emerald-950'
                                    : Math.abs(sr.equity_gap_pct ?? 0) <= 12
                                      ? 'bg-sky-100 text-sky-900'
                                      : 'bg-amber-100 text-amber-950'
                                }`}
                              >
                                🎯 估 {sr.estimated_equity_pct.toFixed(0)}% / 实 {sr.actual_equity_pct.toFixed(0)}%（差{' '}
                                {(sr.equity_gap_pct ?? 0) > 0 ? `+${sr.equity_gap_pct}` : sr.equity_gap_pct}%）
                              </span>
                            )}
                            {sr.changed_mind && (
                              <span className="px-2 py-0.5 rounded-full bg-amber-100 text-amber-900 font-bold">
                                🔄 算完改主意
                              </span>
                            )}
                          </div>
                        )}
                      </div>
                      <div className="flex flex-wrap gap-1">
                        <button
                          onClick={() => void tryFork(a, 'fold')}
                          className="px-2 py-1 rounded-lg bg-slate-200 hover:bg-slate-300 text-slate-800 font-bold text-[11px]"
                        >
                          改弃牌
                        </button>
                        <button
                          onClick={() => void tryFork(a, 'call')}
                          className="px-2 py-1 rounded-lg bg-emerald-100 hover:bg-emerald-200 text-emerald-900 font-bold text-[11px]"
                        >
                          改跟注
                        </button>
                        <button
                          onClick={() => void tryFork(a, 'raise_to')}
                          className="px-2 py-1 rounded-lg bg-indigo-100 hover:bg-indigo-200 text-indigo-900 font-bold text-[11px]"
                        >
                          ⏳ 改加注
                        </button>
                      </div>
                    </div>
                  );
                })}
              </div>
            </div>

            {comparison && (
              <div className="p-4 rounded-2xl bg-indigo-50 border-2 border-indigo-300 space-y-2.5 text-xs">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="font-black text-indigo-950 text-sm">⏳ 平行宇宙对比卡</div>
                  <span
                    className={`px-2 py-0.5 rounded-full font-black ${
                      comparison.delta_diff > 0
                        ? 'bg-emerald-600 text-white'
                        : comparison.delta_diff < 0
                          ? 'bg-rose-600 text-white'
                          : 'bg-slate-500 text-white'
                    }`}
                  >
                    差值：{comparison.delta_diff > 0 ? `+${comparison.delta_diff}` : comparison.delta_diff} 豆
                  </span>
                </div>
                <div className="grid sm:grid-cols-2 gap-2">
                  <div className="p-2.5 rounded-xl bg-white border border-indigo-200">
                    <div className="font-bold text-slate-500">原时间线（{comparison.original_action_count} 步）</div>
                    <div className="font-black text-base text-slate-900">
                      {comparison.original_delta >= 0 ? `+${comparison.original_delta}` : comparison.original_delta} 豆
                    </div>
                    <div className="text-[11px] text-slate-500">公牌：{comparison.original_board.join(' ') || '翻前结束'}</div>
                  </div>
                  <div className="p-2.5 rounded-xl bg-white border border-indigo-400">
                    <div className="font-bold text-indigo-700">
                      平行宇宙改打 {comparison.override_action}（{comparison.forked_action_count} 步）
                    </div>
                    <div className="font-black text-base text-indigo-900">
                      {comparison.forked_delta >= 0 ? `+${comparison.forked_delta}` : comparison.forked_delta} 豆
                    </div>
                    <div className="text-[11px] text-slate-500">公牌：{comparison.forked_board.join(' ') || '翻前结束'}</div>
                  </div>
                </div>
                <p className="font-bold text-indigo-950">{comparison.summary_text}</p>
              </div>
            )}

            {forkMsg && !comparison && (
              <div className="p-3 rounded-xl bg-indigo-50 text-indigo-900 text-xs font-bold">{forkMsg}</div>
            )}

            {branches.length > 0 && (
              <div className="p-3.5 rounded-2xl bg-indigo-50/60 border border-indigo-200 space-y-2">
                <div className="text-xs font-extrabold text-indigo-950">🌿 已保存的平行宇宙分支（{branches.length} 条）</div>
                <div className="flex flex-wrap gap-2">
                  {branches.map((b) => (
                    <button
                      key={b.hand_id}
                      onClick={() => void openHand(b.hand_id)}
                      className="px-2.5 py-1 rounded-xl bg-white border border-indigo-300 hover:bg-indigo-100 text-indigo-900 text-[11px] font-bold"
                    >
                      {b.hand_id} →
                    </button>
                  ))}
                </div>
              </div>
            )}

            {detail.notes.length > 0 && (
              <div className="p-3.5 rounded-2xl bg-sky-50 border border-sky-200 space-y-1.5">
                <div className="text-xs font-extrabold text-sky-900">📝 孩子复盘理由与费曼讲解</div>
                {detail.notes.map((n, idx) => (
                  <div key={idx} className="text-xs text-slate-700">
                    <span className="font-bold">{n.player_id}</span>：【{n.reason_tag}】
                    {n.feynman_explanation && ` —— 教小熊：${n.feynman_explanation}`}
                  </div>
                ))}
              </div>
            )}
          </>
        )}
      </div>
    </div>
  );
}
