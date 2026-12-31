import { useEffect, useState } from 'react';
import { apiFetch } from './api';
import { CoachChatDrawer } from './components/CoachChatDrawer';
import { GlossaryModal } from './components/GlossaryModal';
import type { AuthMeResponse, GlossaryEntry, RoomView } from './types';
import { AdminView } from './views/AdminView';
import { AuthView } from './views/AuthView';
import { DrillView } from './views/DrillView';
import { ReplayView } from './views/ReplayView';
import { RosterView } from './views/RosterView';
import { TableView } from './views/TableView';

type Tab = 'table' | 'roster' | 'drill' | 'replay' | 'admin';

export default function App() {
  const [auth, setAuth] = useState<AuthMeResponse | null>(null);
  const [tab, setTab] = useState<Tab>('table');
  const [glossary, setGlossary] = useState<GlossaryEntry[]>([]);
  const [showGlossary, setShowGlossary] = useState(false);
  const [replayHandId, setReplayHandId] = useState<string | null>(null);
  const [pendingDrillRoom, setPendingDrillRoom] = useState<RoomView | null>(null);
  const [coachDrawerOpen, setCoachDrawerOpen] = useState(false);
  const [activeRoomId, setActiveRoomId] = useState<string | null>(null);
  const [activeHandId, setActiveHandId] = useState<string | null>(null);
  const [unbindModal, setUnbindModal] = useState(false);
  const [unbindPin, setUnbindPin] = useState('');
  const [unbindErr, setUnbindErr] = useState('');

  const refreshAuth = async () => {
    const me = await apiFetch<AuthMeResponse>('/api/auth/me');
    setAuth(me);
  };

  useEffect(() => {
    void refreshAuth();
    void apiFetch<{ entries: GlossaryEntry[] }>('/api/glossary').then((r) => setGlossary(r.entries));
    const handParam = new URLSearchParams(window.location.search).get('hand');
    if (handParam) {
      setReplayHandId(handParam);
      setTab('replay');
    }
  }, []);

  if (!auth) {
    return (
      <div className="min-h-screen flex items-center justify-center text-emerald-900 font-bold">
        正在进入 ThreeSeats 家庭扑克道场……
      </div>
    );
  }

  if (!auth.bound || !auth.user) {
    return <AuthView users={auth.users} hasAdminPin={auth.has_admin_pin} onBound={(next) => setAuth(next)} />;
  }

  const user = auth.user;
  const g = auth.guardrails;

  const doUnbind = async () => {
    setUnbindErr('');
    try {
      const next = await apiFetch<AuthMeResponse>('/api/auth/unbind', {
        method: 'POST',
        body: JSON.stringify({ pin: unbindPin }),
      });
      setAuth(next);
      setUnbindModal(false);
      setUnbindPin('');
    } catch (e) {
      setUnbindErr(e instanceof Error ? e.message : '切换失败');
    }
  };

  const navItems: { id: Tab; label: string }[] = [
    { id: 'table', label: '♠ 牌桌' },
    { id: 'roster', label: '🎓 教练馆' },
    { id: 'drill', label: '⚡ 3分钟闯关' },
    { id: 'replay', label: '🎬 影院复盘' },
    ...(user.role === 'admin' ? [{ id: 'admin' as Tab, label: '🛡️ 家长控制' }] : []),
  ];

  return (
    <div className="min-h-screen flex flex-col bg-[#FAF7F2]">
      {/* Header */}
      <header className="sticky top-0 z-30 bg-[#FFFDF9]/95 backdrop-blur border-b border-amber-200 px-4 py-2.5">
        <div className="max-w-5xl mx-auto flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2.5">
            <span className="font-black text-lg text-emerald-900 tracking-tight">ThreeSeats</span>
            <span className="px-2.5 py-0.5 rounded-full bg-emerald-100 text-emerald-900 text-xs font-extrabold">
              {user.name} · L{user.level}
            </span>
            <span className="px-2.5 py-0.5 rounded-full bg-amber-100 text-amber-900 text-xs font-extrabold">
              🫘 {user.beans}
            </span>
            {user.role === 'member' && g && (
              <span className="hidden sm:inline-block px-2.5 py-0.5 rounded-full bg-sky-50 text-sky-800 text-xs font-bold">
                今日余 {Math.ceil(g.remaining_seconds / 60)}分 / {g.remaining_hands}手
              </span>
            )}
          </div>

          <div className="flex items-center gap-1.5">
            <button
              onClick={() => setCoachDrawerOpen(true)}
              className="px-3 py-1.5 rounded-xl bg-emerald-700 hover:bg-emerald-800 text-white text-xs font-extrabold shadow-sm"
            >
              🎓 呼叫教练
            </button>
            <button
              onClick={() => setShowGlossary(true)}
              className="px-3 py-1.5 rounded-xl bg-amber-50 hover:bg-amber-100 text-amber-900 text-xs font-extrabold border border-amber-200"
            >
              📖 白话词典
            </button>
            <button
              onClick={async () => {
                await apiFetch('/api/users/me/refill', { method: 'POST' });
                await refreshAuth();
              }}
              className="px-3 py-1.5 rounded-xl bg-emerald-50 hover:bg-emerald-100 text-emerald-900 text-xs font-extrabold border border-emerald-200"
            >
              补满豆
            </button>
            <button
              onClick={() => {
                if (user.role === 'member' && auth.has_admin_pin) {
                  setUnbindModal(true);
                } else {
                  void doUnbind();
                }
              }}
              className="px-3 py-1.5 rounded-xl bg-slate-100 hover:bg-slate-200 text-slate-700 text-xs font-bold"
            >
              切人
            </button>
          </div>
        </div>

        {/* Nav Pills */}
        <nav className="max-w-5xl mx-auto flex gap-1.5 mt-2 overflow-x-auto pb-0.5">
          {navItems.map((item) => (
            <button
              key={item.id}
              onClick={() => setTab(item.id)}
              className={`px-4 py-1.5 rounded-xl text-xs font-extrabold whitespace-nowrap transition ${
                tab === item.id
                  ? 'bg-emerald-700 text-white shadow-sm'
                  : 'bg-slate-100/80 text-slate-700 hover:bg-slate-200/80'
              }`}
            >
              {item.label}
            </button>
          ))}
        </nav>
      </header>

      {/* Main Content */}
      <main className="flex-1 max-w-5xl w-full mx-auto p-4 pb-10">
        {tab === 'table' && (
          <TableView
            user={user}
            guardrails={auth.guardrails}
            coachContext={auth.coach_context}
            initialRoom={pendingDrillRoom}
            onConsumeInitialRoom={() => setPendingDrillRoom(null)}
            onActiveRoomChange={setActiveRoomId}
            onOpenCoachDrawer={() => setCoachDrawerOpen(true)}
            onRefreshAuth={() => void refreshAuth()}
            onJumpReplay={(hid) => {
              setReplayHandId(hid);
              setTab('replay');
            }}
          />
        )}
        {tab === 'roster' && (
          <RosterView
            user={user}
            onUserUpdated={() => void refreshAuth()}
            onLaunchDrillRoom={(room) => {
              setPendingDrillRoom(room);
              setTab('table');
            }}
            onJumpReplay={() => setTab('replay')}
          />
        )}
        {tab === 'drill' && <DrillView onScoreUpdate={() => void refreshAuth()} />}
        {tab === 'replay' && (
          <ReplayView initialHandId={replayHandId} onActiveHandChange={setActiveHandId} />
        )}
        {tab === 'admin' && user.role === 'admin' && (
          <AdminView
            onRefreshAuth={() => void refreshAuth()}
            onJumpReplay={(hid) => {
              setReplayHandId(hid);
              setTab('replay');
            }}
          />
        )}
      </main>

      {showGlossary && (
        <GlossaryModal entries={glossary} level={user.level} onClose={() => setShowGlossary(false)} />
      )}

      {!coachDrawerOpen && (
        <button
          onClick={() => setCoachDrawerOpen(true)}
          className="fixed bottom-5 right-5 z-40 px-4 py-3 rounded-full bg-emerald-700 hover:bg-emerald-800 text-white font-black text-sm shadow-xl border-2 border-amber-300 flex items-center gap-1.5 transition-transform hover:scale-105"
        >
          <span>🎓</span>
          <span>呼叫私教</span>
        </button>
      )}

      {coachDrawerOpen && (
        <CoachChatDrawer
          user={user}
          activeRoomId={tab === 'replay' ? null : activeRoomId}
          activeHandId={tab === 'replay' ? activeHandId : null}
          onClose={() => setCoachDrawerOpen(false)}
        />
      )}

      {unbindModal && (
        <div className="fixed inset-0 z-50 bg-slate-900/45 flex items-center justify-center p-4">
          <div className="bg-white w-full max-w-sm rounded-3xl p-5 space-y-3 shadow-2xl border border-amber-200">
            <h3 className="font-black text-base text-slate-900">🔒 切换成员身份需要家长 PIN</h3>
            <input
              type="password"
              inputMode="numeric"
              value={unbindPin}
              onChange={(e) => setUnbindPin(e.target.value)}
              placeholder="请输入家长 PIN"
              className="w-full px-3.5 py-2.5 rounded-xl border border-slate-300 text-sm font-bold"
            />
            {unbindErr && <div className="text-xs font-bold text-rose-600">{unbindErr}</div>}
            <div className="flex justify-end gap-2">
              <button
                onClick={() => setUnbindModal(false)}
                className="px-4 py-2 rounded-xl bg-slate-100 text-xs font-bold"
              >
                取消
              </button>
              <button
                onClick={() => void doUnbind()}
                className="px-4 py-2 rounded-xl bg-emerald-700 text-white text-xs font-extrabold"
              >
                确认切换
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
