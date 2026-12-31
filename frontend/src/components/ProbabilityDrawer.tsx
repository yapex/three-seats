import { useState } from 'react';
import type { ProbabilityBreakdown } from '../types';
import { PlayingCard } from './PlayingCard';

interface Props {
  breakdown: ProbabilityBreakdown;
  onClose: () => void;
}

const DRAWER_BUCKETS = [
  { id: 'weak', label: '<40%', midpoint: 32 },
  { id: 'coinflip', label: '40%–55%', midpoint: 48 },
  { id: 'favored', label: '55%–70%', midpoint: 62 },
  { id: 'strong', label: '>70%', midpoint: 78 },
];

export function ProbabilityDrawer({ breakdown, onClose }: Props) {
  const [revealedSteps, setRevealedSteps] = useState<number[]>([]);
  const [guessedPct, setGuessedPct] = useState<number | null>(null);

  const toggleReveal = (step: number) => {
    setRevealedSteps((prev) => (prev.includes(step) ? prev : [...prev, step]));
  };

  return (
    <div className="fixed inset-0 z-50 bg-slate-900/45 flex items-end sm:items-center justify-center p-2 sm:p-4">
      <div className="bg-[#FFFDF9] w-full max-w-xl max-h-[88vh] overflow-y-auto rounded-3xl shadow-2xl border border-amber-200 p-5 space-y-4">
        <div className="flex items-center justify-between">
          <div>
            <h3 className="text-lg font-extrabold text-emerald-900">概率放大镜 · 苏格拉底小课堂</h3>
            <p className="text-xs text-slate-500">先自己猜一猜，再点开看秘密答案，越算越像高手！</p>
          </div>
          <button
            onClick={onClose}
            className="px-3 py-1.5 rounded-xl bg-slate-100 hover:bg-slate-200 text-sm font-bold text-slate-700"
          >
            收起
          </button>
        </div>

        <div className="bg-emerald-50 rounded-2xl p-3 flex flex-wrap items-center gap-3">
          <div className="flex items-center gap-1.5">
            <span className="text-xs font-bold text-emerald-800">我的底牌</span>
            <PlayingCard card={breakdown.hero_hole[0]} size="sm" />
            <PlayingCard card={breakdown.hero_hole[1]} size="sm" />
          </div>
          {breakdown.board.length > 0 && (
            <div className="flex items-center gap-1.5">
              <span className="text-xs font-bold text-emerald-800">公牌</span>
              {breakdown.board.map((c) => (
                <PlayingCard key={c} card={c} size="sm" />
              ))}
            </div>
          )}
          <span className="ml-auto px-2.5 py-1 rounded-full bg-white text-emerald-900 text-xs font-extrabold border border-emerald-200">
            当前：{breakdown.hero_hand_zh}
          </span>
        </div>

        <div className="space-y-3">
          {breakdown.socratic_steps.map((s) => {
            const opened = revealedSteps.includes(s.step);
            return (
              <div key={s.step} className="rounded-2xl border border-amber-200 bg-amber-50/50 p-3.5 space-y-2">
                <div className="flex items-start justify-between gap-2">
                  <p className="text-sm font-bold text-slate-800">
                    <span className="inline-flex items-center justify-center w-6 h-6 rounded-full bg-amber-500 text-white text-xs mr-2">
                      {s.step}
                    </span>
                    {s.question}
                  </p>
                </div>
                {!opened ? (
                  s.step === 2 ? (
                    <div className="space-y-2">
                      <div className="text-[11px] font-extrabold text-amber-900">
                        🎯 先猜一档你的胜率，看看预期差：
                      </div>
                      <div className="flex flex-wrap gap-1.5">
                        {DRAWER_BUCKETS.map((b) => (
                          <button
                            key={b.id}
                            onClick={() => {
                              setGuessedPct(b.midpoint);
                              toggleReveal(2);
                            }}
                            className="px-3 py-1.5 rounded-xl bg-white hover:bg-amber-100 border border-amber-300 text-xs font-black text-amber-950"
                          >
                            {b.label}
                          </button>
                        ))}
                        <button
                          onClick={() => toggleReveal(2)}
                          className="px-3 py-1.5 rounded-xl bg-emerald-700 hover:bg-emerald-800 text-white text-xs font-bold"
                        >
                          直接揭晓第 2 步
                        </button>
                      </div>
                    </div>
                  ) : (
                    <button
                      onClick={() => toggleReveal(s.step)}
                      className="px-3.5 py-1.5 rounded-xl bg-emerald-700 hover:bg-emerald-800 text-white text-xs font-bold"
                    >
                      我想好了，揭晓第 {s.step} 步！
                    </button>
                  )
                ) : (
                  <div className="bg-white rounded-xl p-3 border border-emerald-200 space-y-2">
                    <p className="text-sm font-semibold text-emerald-900">{s.reveal_hint}</p>
                    {s.step === 1 && breakdown.outs_cards.length > 0 && (
                      <div className="flex flex-wrap gap-1 pt-1">
                        {breakdown.outs_cards.slice(0, 18).map((c) => (
                          <PlayingCard key={c} card={c} size="sm" highlight />
                        ))}
                      </div>
                    )}
                    {s.step === 2 && (
                      <div className="space-y-2">
                        {guessedPct !== null && (() => {
                          const actual = Number((breakdown.exact_equity_pct * 100).toFixed(1));
                          const diff = Number((guessedPct - actual).toFixed(1));
                          const absD = Math.abs(diff);
                          const tag = absD <= 5 ? '🎯 神准直觉' : absD <= 12 ? '👍 很接近' : diff > 0 ? '📈 偏高估' : '📉 偏低估';
                          return (
                            <div className="p-2 rounded-lg bg-sky-50 border border-sky-200 text-xs font-bold text-sky-950 flex flex-wrap justify-between gap-1">
                              <span>
                                预期差：你估 {guessedPct}% vs 实际 {actual}%（{diff > 0 ? `+${diff}` : diff}%）
                              </span>
                              <span>{tag}</span>
                            </div>
                          );
                        })()}
                        <div className="grid grid-cols-2 gap-2 text-xs">
                          <div className="p-2 rounded-lg bg-amber-50">
                            <div className="text-slate-500">二四法则心算</div>
                            <div className="text-lg font-extrabold text-amber-700">
                              {(breakdown.rule_of_2_and_4_pct * 100).toFixed(0)}%
                            </div>
                          </div>
                          <div className="p-2 rounded-lg bg-emerald-50">
                            <div className="text-slate-500">精确胜算</div>
                            <div className="text-lg font-extrabold text-emerald-700">
                              {(breakdown.exact_equity_pct * 100).toFixed(1)}%
                            </div>
                          </div>
                        </div>
                      </div>
                    )}
                  </div>
                )}
              </div>
            );
          })}
        </div>

        <div className="rounded-2xl bg-sky-50 border border-sky-200 p-3.5 space-y-1">
          <div className="text-xs font-extrabold text-sky-800">🐻 费曼小老师挑战（结算后可写进复盘！）</div>
          <p className="text-xs text-slate-700 leading-relaxed">{breakdown.feynman_prompt}</p>
        </div>
      </div>
    </div>
  );
}
