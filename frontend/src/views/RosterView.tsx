import { useEffect, useState } from 'react';
import { apiFetch } from '../api';
import { PreflopAtlasModal } from '../components/PreflopAtlasModal';
import type { RoomView, RosterItem, UserProfile } from '../types';

interface Props {
  user: UserProfile;
  onUserUpdated: () => void;
  onLaunchDrillRoom: (room: RoomView) => void;
  onJumpReplay: () => void;
}

export function RosterView({ user, onUserUpdated, onLaunchDrillRoom, onJumpReplay }: Props) {
  const [items, setItems] = useState<RosterItem[]>([]);
  const [msg, setMsg] = useState('');
  const [showAtlas, setShowAtlas] = useState(false);
  const [launching, setLaunching] = useState(false);

  const load = async () => {
    const res = await apiFetch<{ roster: RosterItem[] }>('/api/roster');
    setItems(res.roster);
  };

  useEffect(() => {
    void load();
  }, []);

  const unlock = async (id: string) => {
    setMsg('');
    try {
      await apiFetch(`/api/roster/${id}/unlock`, { method: 'POST' });
      await load();
      onUserUpdated();
      setMsg('解锁成功！');
    } catch (e) {
      setMsg(e instanceof Error ? e.message : '解锁失败');
    }
  };

  const hire = async (id: string) => {
    setMsg('');
    try {
      await apiFetch(`/api/roster/${id}/hire`, { method: 'POST' });
      await load();
      onUserUpdated();
      setMsg('已切换随身教练！');
    } catch (e) {
      setMsg(e instanceof Error ? e.message : '雇佣失败');
    }
  };

  const launchDrill = async (coachId: string, variant = 'default') => {
    setMsg('');
    setLaunching(true);
    try {
      const res = await apiFetch<{ room: RoomView }>('/api/rooms/drill', {
        method: 'POST',
        body: JSON.stringify({ coach_id: coachId, variant }),
      });
      onLaunchDrillRoom(res.room);
    } catch (e) {
      setMsg(e instanceof Error ? e.message : '开启特训失败');
    } finally {
      setLaunching(false);
    }
  };

  const coaches = items.filter((i) => i.kind === 'coach');
  const bots = items.filter((i) => i.kind === 'sparring_bot');

  return (
    <div className="space-y-6">
      <div className="p-4 rounded-3xl bg-amber-50 border border-amber-200 flex items-center justify-between">
        <div>
          <h2 className="text-lg font-black text-amber-950">教练与陪练招募馆</h2>
          <p className="text-xs text-amber-900">用对局和闯关赚到的能量豆解锁不同风格教练，一路从入门练到精通！</p>
        </div>
        <div className="px-4 py-2 rounded-2xl bg-white border border-amber-300 font-black text-amber-700 text-sm">
          🫘 {user.beans} 能量豆 · L{user.level}
        </div>
      </div>

      {msg && <div className="p-3 rounded-xl bg-emerald-50 text-emerald-800 text-sm font-bold">{msg}</div>}

      <section className="space-y-3">
        <h3 className="text-base font-black text-emerald-950">🎓 随身 AI 教练团</h3>
        <div className="grid sm:grid-cols-2 gap-3.5">
          {coaches.map((c) => (
            <div key={c.id} className="p-4 rounded-3xl bg-white border border-slate-200 shadow-sm space-y-2.5">
              <div className="flex items-start justify-between gap-2">
                <div>
                  <div className="font-black text-slate-900 text-base">{c.name}</div>
                  <div className="text-xs font-bold text-emerald-700">
                    {c.title} · L{c.min_level}+
                  </div>
                </div>
                {c.hired ? (
                  <span className="px-3 py-1 rounded-full bg-emerald-700 text-white text-xs font-extrabold">
                    当前随身教练
                  </span>
                ) : c.unlocked ? (
                  <button
                    onClick={() => void hire(c.id)}
                    className="px-3 py-1.5 rounded-xl bg-emerald-600 hover:bg-emerald-700 text-white text-xs font-extrabold"
                  >
                    雇佣随身指导
                  </button>
                ) : (
                  <button
                    onClick={() => void unlock(c.id)}
                    className="px-3 py-1.5 rounded-xl bg-amber-500 hover:bg-amber-600 text-white text-xs font-extrabold"
                  >
                    {c.unlock_cost_beans} 豆解锁
                  </button>
                )}
              </div>
              <p className="text-xs text-slate-600 leading-relaxed">
                {c.drill_template ? c.drill_template.description : c.persona_prompt}
              </p>

              {(c.unlocked || user.role === 'admin') && c.id === 'coach_preflop_detective' && (
                <div className="flex flex-wrap gap-2 pt-1">
                  <button
                    disabled={launching}
                    onClick={() => void launchDrill('coach_preflop_detective')}
                    className="px-3 py-1.5 rounded-xl bg-amber-500 hover:bg-amber-600 disabled:bg-slate-300 text-white text-xs font-extrabold"
                  >
                    🔍 10 手闪电选牌特训
                  </button>
                  <button
                    onClick={() => setShowAtlas(true)}
                    className="px-3 py-1.5 rounded-xl bg-sky-50 hover:bg-sky-100 text-sky-900 border border-sky-200 text-xs font-extrabold"
                  >
                    📒 起手牌贴纸图鉴
                  </button>
                </div>
              )}

              {(c.unlocked || user.role === 'admin') && c.id === 'coach_time_replayer' && (
                <div className="flex flex-wrap gap-2 pt-1">
                  <button
                    onClick={onJumpReplay}
                    className="px-3 py-1.5 rounded-xl bg-indigo-600 hover:bg-indigo-700 text-white text-xs font-extrabold"
                  >
                    ⏳ 进入时光重演室
                  </button>
                </div>
              )}

              {(c.unlocked || user.role === 'admin') && c.id === 'coach_tournament_boss' && (
                <div className="flex flex-wrap gap-2 pt-1">
                  <button
                    disabled={launching}
                    onClick={() => void launchDrill('coach_tournament_boss', 'default')}
                    className="px-3 py-1.5 rounded-xl bg-rose-600 hover:bg-rose-700 disabled:bg-slate-300 text-white text-xs font-extrabold"
                  >
                    🏆 4 人迷你涨盲赛
                  </button>
                  <button
                    disabled={launching}
                    onClick={() => void launchDrill('coach_tournament_boss', 'heads_up')}
                    className="px-3 py-1.5 rounded-xl bg-amber-500 hover:bg-amber-600 disabled:bg-slate-300 text-white text-xs font-extrabold"
                  >
                    ⚔️ 1v1 单挑抗压赛
                  </button>
                </div>
              )}
            </div>
          ))}
        </div>
      </section>

      <section className="space-y-3">
        <h3 className="text-base font-black text-emerald-950">🤖 性格陪练团（观察他们的习惯学会读人！）</h3>
        <div className="grid sm:grid-cols-3 gap-3.5">
          {bots.map((b) => (
            <div key={b.id} className="p-4 rounded-3xl bg-white border border-slate-200 shadow-sm space-y-3">
              <div>
                <div className="font-black text-slate-900 text-base">{b.name}</div>
                <div className="text-xs font-bold text-amber-700">{b.title}</div>
              </div>
              {b.bot_policy && (
                <div className="space-y-1.5 text-xs">
                  <div>
                    <div className="flex justify-between text-slate-600 font-semibold">
                      <span>爱凑热闹指数</span>
                      <span>{Math.round(b.bot_policy.vpip * 100)}%</span>
                    </div>
                    <div className="h-2 rounded-full bg-slate-100 overflow-hidden">
                      <div className="h-full bg-emerald-500" style={{ width: `${b.bot_policy.vpip * 100}%` }} />
                    </div>
                  </div>
                  <div>
                    <div className="flex justify-between text-slate-600 font-semibold">
                      <span>开局抢攻指数</span>
                      <span>{Math.round(b.bot_policy.pfr * 100)}%</span>
                    </div>
                    <div className="h-2 rounded-full bg-slate-100 overflow-hidden">
                      <div className="h-full bg-amber-500" style={{ width: `${b.bot_policy.pfr * 100}%` }} />
                    </div>
                  </div>
                </div>
              )}
              <p className="text-xs text-slate-500">{b.persona_prompt}</p>
            </div>
          ))}
        </div>
      </section>

      {showAtlas && <PreflopAtlasModal onClose={() => setShowAtlas(false)} />}
    </div>
  );
}
