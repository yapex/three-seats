import { useState } from 'react';
import { apiFetch } from '../api';
import type { AuthMeResponse, UserProfile } from '../types';

interface Props {
  users: UserProfile[];
  hasAdminPin: boolean;
  onBound: (auth: AuthMeResponse) => void;
}

const COLOR_MAP: Record<string, string> = {
  amber: 'from-amber-400 to-orange-500',
  sky: 'from-sky-400 to-blue-500',
  rose: 'from-rose-400 to-pink-500',
  emerald: 'from-emerald-400 to-teal-500',
};

export function AuthView({ users, hasAdminPin, onBound }: Props) {
  const [selected, setSelected] = useState<UserProfile | null>(null);
  const [pin, setPin] = useState('');
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(false);

  const doBind = async (u: UserProfile, pinVal = '') => {
    setError('');
    setLoading(true);
    try {
      const res = await apiFetch<AuthMeResponse>('/api/auth/bind', {
        method: 'POST',
        body: JSON.stringify({ user_id: u.id, pin: pinVal }),
      });
      onBound(res);
    } catch (e) {
      setError(e instanceof Error ? e.message : '绑定失败');
    } finally {
      setLoading(false);
    }
  };

  const handlePick = (u: UserProfile) => {
    if (u.role === 'admin' && hasAdminPin) {
      setSelected(u);
      setPin('');
      setError('');
    } else {
      void doBind(u, '');
    }
  };

  return (
    <div className="min-h-screen flex flex-col items-center justify-center p-5 bg-[#FAF7F2]">
      <div className="w-full max-w-2xl bg-white rounded-3xl shadow-xl border border-amber-200/80 p-7 space-y-6">
        <div className="text-center space-y-2">
          <div className="inline-flex items-center gap-2 px-3 py-1 rounded-full bg-emerald-100 text-emerald-900 text-xs font-extrabold">
            ♠ ♥ ♦ ♣ 纯教育娱乐 · 能量豆亲子道场
          </div>
          <h1 className="text-3xl font-black text-emerald-950 tracking-tight">欢迎来到 ThreeSeats</h1>
          <p className="text-sm text-slate-600">请选择这台设备对应的家庭成员，随时 1–3 人都能开局练牌！</p>
        </div>

        <div className="grid sm:grid-cols-3 gap-4">
          {users.map((u) => (
            <button
              key={u.id}
              disabled={loading}
              onClick={() => handlePick(u)}
              className="group p-5 rounded-2xl border-2 border-slate-200 hover:border-emerald-500 bg-[#FFFDF9] hover:shadow-md transition-all flex flex-col items-center gap-3"
            >
              <div
                className={`w-16 h-16 rounded-2xl bg-gradient-to-br ${
                  COLOR_MAP[u.avatar_color] || COLOR_MAP.emerald
                } text-white font-black text-2xl flex items-center justify-center shadow-md group-hover:scale-105 transition-transform`}
              >
                {u.name.slice(0, 1)}
              </div>
              <div className="text-center">
                <div className="font-extrabold text-slate-900 text-lg">{u.name}</div>
                <div className="text-xs text-slate-500">
                  {u.role === 'admin' ? '家长控制台' : `L${u.level} 小棋手 · ${u.beans} 豆`}
                </div>
              </div>
            </button>
          ))}
        </div>

        {selected && (
          <form
            onSubmit={(e) => {
              e.preventDefault();
              void doBind(selected, pin);
            }}
            className="p-4 rounded-2xl bg-amber-50 border border-amber-200 space-y-3"
          >
            <div className="text-sm font-bold text-amber-950">请输入家长 PIN 进入「{selected.name}」：</div>
            <div className="flex gap-2">
              <input
                type="password"
                inputMode="numeric"
                value={pin}
                onChange={(e) => setPin(e.target.value)}
                placeholder="4–12 位家长 PIN"
                autoFocus
                className="flex-1 px-4 py-2.5 rounded-xl border border-amber-300 bg-white text-base font-bold"
              />
              <button
                type="submit"
                disabled={loading}
                className="px-5 py-2.5 rounded-xl bg-emerald-700 hover:bg-emerald-800 text-white font-extrabold text-sm"
              >
                确认进入
              </button>
            </div>
          </form>
        )}

        {error && <div className="p-3 rounded-xl bg-rose-50 text-rose-700 text-sm font-bold text-center">{error}</div>}
      </div>
    </div>
  );
}
