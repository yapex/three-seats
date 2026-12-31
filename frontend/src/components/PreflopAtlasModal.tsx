import { useEffect, useState } from 'react';
import { apiFetch } from '../api';
import type { PreflopAtlasCell, PreflopAtlasData } from '../types';

interface Props {
  onClose: () => void;
  highlightCombos?: string[];
}

const TIER_STYLES: Record<string, string> = {
  gold: 'bg-amber-200 border-amber-400 text-amber-950',
  emerald: 'bg-emerald-100 border-emerald-300 text-emerald-950',
  sky: 'bg-sky-100 border-sky-300 text-sky-950',
  slate: 'bg-slate-100 border-slate-200 text-slate-600',
};

const STICKER_ICON: Record<string, string> = {
  ace_star: '⭐',
  trap_bomb: '💣',
  fox_bluff: '🦊',
  careful: '🛡️',
};

export function PreflopAtlasModal({ onClose, highlightCombos = [] }: Props) {
  const [atlas, setAtlas] = useState<PreflopAtlasData | null>(null);
  const [selected, setSelected] = useState<PreflopAtlasCell | null>(null);
  const [sticker, setSticker] = useState('');
  const [note, setNote] = useState('');
  const [saving, setSaving] = useState(false);
  const [msg, setMsg] = useState('');

  useEffect(() => {
    void apiFetch<PreflopAtlasData>('/api/atlas/preflop').then((data) => {
      setAtlas(data);
    });
  }, []);

  const pickCell = (cell: PreflopAtlasCell) => {
    setSelected(cell);
    setSticker(cell.sticker);
    setNote(cell.note);
    setMsg('');
  };

  const saveSticker = async (nextSticker = sticker, nextNote = note) => {
    if (!selected) return;
    setSaving(true);
    setMsg('');
    try {
      const updated = await apiFetch<PreflopAtlasData>(`/api/atlas/preflop/${selected.combo}`, {
        method: 'PUT',
        body: JSON.stringify({ sticker: nextSticker, note: nextNote }),
      });
      setAtlas(updated);
      const refreshed = updated.cells.find((c) => c.combo === selected.combo) || null;
      setSelected(refreshed);
      setSticker(nextSticker);
      setNote(nextNote);
      setMsg(`已保存 ${selected.combo} 贴纸！`);
    } catch (e) {
      setMsg(e instanceof Error ? e.message : '保存失败');
    } finally {
      setSaving(false);
    }
  };

  const hlSet = new Set(highlightCombos);

  return (
    <div className="fixed inset-0 z-50 bg-slate-900/50 flex items-center justify-center p-2 sm:p-4">
      <div className="bg-[#FFFDF9] w-full max-w-4xl max-h-[92vh] overflow-y-auto rounded-3xl shadow-2xl border border-amber-200 p-4 sm:p-6 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h3 className="text-lg font-black text-emerald-950">📒 13×13 起手牌贴纸图鉴</h3>
            <p className="text-xs text-slate-500">
              点击任意格子贴上你的实战贴纸！颜色代表基础强弱：金=超级王牌、绿=强力起手、蓝=灵活潜力、灰=谨慎观察。
            </p>
          </div>
          <button
            onClick={onClose}
            className="px-3.5 py-1.5 rounded-xl bg-slate-100 hover:bg-slate-200 text-xs font-extrabold"
          >
            关闭
          </button>
        </div>

        {!atlas ? (
          <div className="py-12 text-center text-sm font-bold text-slate-500">正在打开贴纸图鉴……</div>
        ) : (
          <>
            <div className="overflow-x-auto pb-1">
              <div
                className="grid gap-1 min-w-[540px]"
                style={{ gridTemplateColumns: 'repeat(13, minmax(0, 1fr))' }}
              >
                {atlas.cells.map((cell) => {
                  const isSel = selected?.combo === cell.combo;
                  const isHl = hlSet.has(cell.combo);
                  return (
                    <button
                      key={cell.combo}
                      onClick={() => pickCell(cell)}
                      title={`${cell.combo}${cell.note ? `：${cell.note}` : ''}`}
                      className={`h-9 rounded-lg border text-[10px] sm:text-[11px] font-extrabold flex flex-col items-center justify-center leading-none transition ${
                        TIER_STYLES[cell.tier] || TIER_STYLES.slate
                      } ${isSel ? 'ring-2 ring-emerald-700 scale-105 z-10' : ''} ${
                        isHl && !isSel ? 'ring-2 ring-rose-500' : ''
                      }`}
                    >
                      <span>{cell.combo}</span>
                      {cell.sticker && (
                        <span className="text-[10px] mt-0.5">{STICKER_ICON[cell.sticker] || '★'}</span>
                      )}
                    </button>
                  );
                })}
              </div>
            </div>

            {selected && (
              <div className="p-4 rounded-2xl bg-amber-50 border-2 border-amber-300 space-y-3">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="font-black text-sm text-amber-950">
                    正在编辑：{selected.combo}{' '}
                    <span className="text-xs font-bold text-slate-600">
                      （基础分组：
                      {selected.tier === 'gold'
                        ? '超级王牌'
                        : selected.tier === 'emerald'
                          ? '强力起手'
                          : selected.tier === 'sky'
                            ? '灵活潜力'
                            : '谨慎观察'}
                      ）
                    </span>
                  </div>
                  {msg && <span className="text-xs font-bold text-emerald-700">{msg}</span>}
                </div>

                <div className="flex flex-wrap gap-2">
                  {Object.entries(atlas.stickers_legend).map(([key, label]) => (
                    <button
                      key={key}
                      disabled={saving}
                      onClick={() => void saveSticker(key, note)}
                      className={`px-3 py-1.5 rounded-xl text-xs font-extrabold border transition ${
                        sticker === key
                          ? 'bg-emerald-700 text-white border-emerald-700'
                          : 'bg-white text-slate-700 border-amber-200 hover:border-emerald-500'
                      }`}
                    >
                      {label}
                    </button>
                  ))}
                  <button
                    disabled={saving}
                    onClick={() => void saveSticker('', '')}
                    className="px-3 py-1.5 rounded-xl text-xs font-bold bg-white text-slate-500 border border-slate-200 hover:bg-slate-100"
                  >
                    清除贴纸
                  </button>
                </div>

                <div className="flex gap-2">
                  <input
                    value={note}
                    onChange={(e) => setNote(e.target.value)}
                    placeholder="写一句你的专属笔记（最多 30 字，如：拿它赢过狐狸）"
                    maxLength={30}
                    className="flex-1 px-3 py-2 rounded-xl border border-amber-300 bg-white text-xs font-semibold"
                  />
                  <button
                    disabled={saving}
                    onClick={() => void saveSticker(sticker, note)}
                    className="px-4 py-2 rounded-xl bg-emerald-700 hover:bg-emerald-800 text-white text-xs font-extrabold"
                  >
                    保存笔记
                  </button>
                </div>
              </div>
            )}

            {highlightCombos.length > 0 && (
              <div className="text-xs font-bold text-rose-700">
                红框标出的是你本轮闪电特训摸到的起手牌：{Array.from(hlSet).join('、')}
              </div>
            )}
          </>
        )}
      </div>
    </div>
  );
}
