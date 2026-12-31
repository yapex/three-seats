import { useState } from 'react';
import { apiFetch } from '../api';
import { PlayingCard } from '../components/PlayingCard';

interface DrillQuestion {
  question_id: string;
  kind: string;
  prompt: string;
  hole_cards: string[];
  opponent_cards?: string[];
  board: string[];
  options: { value: string; label: string }[];
}

interface DrillResult {
  correct: boolean;
  explanation: string;
  beans_rewarded: number;
  actual_equity_pct?: number;
  estimated_pct?: number;
  gap_pct?: number;
  gap_badge?: string;
}

interface Props {
  onScoreUpdate: () => void;
}

export function DrillView({ onScoreUpdate }: Props) {
  const [kind, setKind] = useState<'hand_rank' | 'pot_odds' | 'preflop_equity'>('hand_rank');
  const [q, setQ] = useState<DrillQuestion | null>(null);
  const [result, setResult] = useState<DrillResult | null>(null);
  const [streak, setStreak] = useState(0);
  const [error, setError] = useState('');

  const nextQuestion = async (nextKind = kind) => {
    setError('');
    setResult(null);
    try {
      const data = await apiFetch<DrillQuestion>(`/api/drill/question?kind=${nextKind}`);
      setQ(data);
    } catch (e) {
      setError(e instanceof Error ? e.message : '无法出题');
    }
  };

  const answer = async (val: string) => {
    if (!q || result) return;
    try {
      const res = await apiFetch<DrillResult>('/api/drill/answer', {
        method: 'POST',
        body: JSON.stringify({ question_id: q.question_id, answer: val }),
      });
      setResult(res);
      setStreak((s) => (res.correct ? s + 1 : 0));
      onScoreUpdate();
    } catch (e) {
      setError(e instanceof Error ? e.message : '提交失败');
    }
  };

  return (
    <div className="space-y-4">
      <div className="p-5 rounded-3xl bg-white border border-amber-200 shadow-sm space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h2 className="text-lg font-black text-emerald-950">⚡ 3 分钟闯关小剧场</h2>
            <p className="text-xs text-slate-500">单人随时练：3 秒认牌型、二四法则心算概率，答对赢 +20 能量豆！</p>
          </div>
          <span className="px-3 py-1 rounded-full bg-amber-100 text-amber-900 text-xs font-extrabold">
            🔥 连对：{streak} 题
          </span>
        </div>

        <div className="flex flex-wrap gap-2">
          <button
            onClick={() => {
              setKind('hand_rank');
              void nextQuestion('hand_rank');
            }}
            className={`px-4 py-2 rounded-xl text-xs font-extrabold ${
              kind === 'hand_rank' ? 'bg-emerald-700 text-white' : 'bg-slate-100 text-slate-700'
            }`}
          >
            牌型秒认训练
          </button>
          <button
            onClick={() => {
              setKind('pot_odds');
              void nextQuestion('pot_odds');
            }}
            className={`px-4 py-2 rounded-xl text-xs font-extrabold ${
              kind === 'pot_odds' ? 'bg-emerald-700 text-white' : 'bg-slate-100 text-slate-700'
            }`}
          >
            救命牌与概率心算
          </button>
          <button
            onClick={() => {
              setKind('preflop_equity');
              void nextQuestion('preflop_equity');
            }}
            className={`px-4 py-2 rounded-xl text-xs font-extrabold ${
              kind === 'preflop_equity' ? 'bg-emerald-700 text-white' : 'bg-slate-100 text-slate-700'
            }`}
          >
            🎯 翻前胜率直觉赛
          </button>
        </div>

        {!q ? (
          <button
            onClick={() => void nextQuestion()}
            className="w-full py-4 rounded-2xl bg-emerald-700 hover:bg-emerald-800 text-white font-black text-base"
          >
            开始闯关！
          </button>
        ) : (
          <div className="space-y-4 pt-2">
            <p className="text-base font-extrabold text-slate-800">{q.prompt}</p>
            <div className="p-4 rounded-2xl bg-[#17594A] flex flex-wrap items-center justify-center gap-4">
              <div className="flex items-center gap-1.5">
                <span className="text-xs font-bold text-amber-300">我的底牌</span>
                {q.hole_cards.map((c) => (
                  <PlayingCard key={c} card={c} size="md" />
                ))}
              </div>
              {q.opponent_cards && q.opponent_cards.length > 0 && (
                <div className="flex items-center gap-1.5">
                  <span className="text-xs font-bold text-rose-200">对手明牌</span>
                  {q.opponent_cards.map((c) => (
                    <PlayingCard key={c} card={c} size="md" />
                  ))}
                </div>
              )}
              {q.board.length > 0 && (
                <div className="flex items-center gap-1.5">
                  <span className="text-xs font-bold text-emerald-200">公共牌</span>
                  {q.board.map((c) => (
                    <PlayingCard key={c} card={c} size="md" />
                  ))}
                </div>
              )}
            </div>

            <div className="grid sm:grid-cols-2 gap-2.5">
              {q.options.map((o) => (
                <button
                  key={o.value}
                  disabled={Boolean(result)}
                  onClick={() => void answer(o.value)}
                  className="py-3.5 px-4 rounded-2xl border-2 border-slate-200 hover:border-emerald-500 bg-[#FFFDF9] font-extrabold text-sm text-slate-800 disabled:opacity-60"
                >
                  {o.label}
                </button>
              ))}
            </div>

            {result && (
              <div
                className={`p-4 rounded-2xl border space-y-2 ${
                  result.correct ? 'bg-emerald-50 border-emerald-300' : 'bg-amber-50 border-amber-300'
                }`}
              >
                <div className="font-black text-sm flex flex-wrap items-center gap-2">
                  <span>
                    {result.correct
                      ? `🎉 答对啦！+${result.beans_rewarded} 能量豆`
                      : `💡 差一点点！+${result.beans_rewarded} 参与豆`}
                  </span>
                  {result.actual_equity_pct !== undefined && (
                    <span className="px-2.5 py-0.5 rounded-full bg-white border border-emerald-300 text-[11px] font-extrabold text-emerald-900">
                      实测胜率 {result.actual_equity_pct}% · 预期差{' '}
                      {result.gap_pct !== undefined && result.gap_pct > 0 ? `+${result.gap_pct}` : result.gap_pct}%{' '}
                      {result.gap_badge ?? ''}
                    </span>
                  )}
                </div>
                <p className="text-xs text-slate-700 leading-relaxed">{result.explanation}</p>
                <button
                  onClick={() => void nextQuestion()}
                  className="px-4 py-2 rounded-xl bg-emerald-700 text-white text-xs font-extrabold"
                >
                  下一题 ▶
                </button>
              </div>
            )}
          </div>
        )}
        {error && <div className="p-3 rounded-xl bg-rose-50 text-rose-700 text-sm font-bold">{error}</div>}
      </div>
    </div>
  );
}
