import { useState } from 'react';
import type { GlossaryEntry } from '../types';

interface Props {
  entries: GlossaryEntry[];
  level: number;
  onClose: () => void;
}

export function GlossaryModal({ entries, level, onClose }: Props) {
  const [showPro, setShowPro] = useState(false);

  return (
    <div className="fixed inset-0 z-50 bg-slate-900/45 flex items-center justify-center p-3">
      <div className="bg-[#FFFDF9] w-full max-w-2xl max-h-[85vh] overflow-y-auto rounded-3xl shadow-2xl border border-amber-200 p-5 space-y-4">
        <div className="flex items-center justify-between gap-2">
          <div>
            <h3 className="text-lg font-extrabold text-emerald-900">白话小词典（当前 L{level}）</h3>
            <p className="text-xs text-slate-500">默认只看大白话，好奇的话可以点右边切换查看专业词和英文。</p>
          </div>
          <div className="flex items-center gap-2">
            <button
              onClick={() => setShowPro((v) => !v)}
              className="px-3 py-1.5 rounded-xl bg-amber-100 text-amber-900 text-xs font-bold"
            >
              {showPro ? '切回纯白话' : '查看专业词/英文'}
            </button>
            <button onClick={onClose} className="px-3 py-1.5 rounded-xl bg-slate-100 text-xs font-bold">
              关闭
            </button>
          </div>
        </div>

        <div className="grid sm:grid-cols-2 gap-2.5">
          {entries
            .filter((e) => e.min_level <= Math.max(level, showPro ? 4 : level))
            .map((e) => (
              <div key={e.term_id} className="p-3 rounded-2xl bg-white border border-slate-200 space-y-1">
                <div className="flex items-center justify-between gap-2">
                  <span className="font-extrabold text-emerald-900 text-sm">{e.zh_plain}</span>
                  <span className="text-[11px] px-2 py-0.5 rounded-full bg-emerald-50 text-emerald-700 font-bold">
                    L{e.min_level}
                  </span>
                </div>
                {showPro && (
                  <div className="text-xs font-semibold text-amber-700">
                    专业词：{e.zh_pro} ({e.en_term})
                  </div>
                )}
                <p className="text-xs text-slate-600 leading-relaxed">{e.one_line_example}</p>
              </div>
            ))}
        </div>
      </div>
    </div>
  );
}
