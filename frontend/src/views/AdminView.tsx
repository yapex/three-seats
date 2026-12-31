import { useEffect, useState } from 'react';
import { apiFetch } from '../api';
import type { CoachContext, GuardrailConfig, GuardrailEval, UserProfile } from '../types';

interface MemberOverview {
  user: UserProfile;
  guardrails_config: GuardrailConfig;
  guardrails_eval: GuardrailEval;
  coach_context: CoachContext;
}

interface PendingReq {
  id: string;
  user_id: string;
  kind: string;
  detail: string;
}

interface ParentBriefData {
  user_id: string;
  user_name: string;
  progress_line: string;
  leak_line: string;
  leak_hand_id: string | null;
  leak_replay_url: string;
  next_session_tip: string;
  provider_used: string;
}

interface Props {
  onRefreshAuth: () => void;
  onJumpReplay: (handId: string) => void;
}

export function AdminView({ onRefreshAuth, onJumpReplay }: Props) {
  const [members, setMembers] = useState<MemberOverview[]>([]);
  const [requests, setRequests] = useState<PendingReq[]>([]);
  const [hasPin, setHasPin] = useState(false);
  const [newPin, setNewPin] = useState('');
  const [notice, setNotice] = useState('');
  const [briefs, setBriefs] = useState<Record<string, ParentBriefData>>({});
  const [briefBusy, setBriefBusy] = useState<Record<string, boolean>>({});

  const load = async () => {
    const res = await apiFetch<{
      members: MemberOverview[];
      pending_requests: PendingReq[];
      has_admin_pin: boolean;
    }>('/api/admin/overview');
    setMembers(res.members);
    setRequests(res.pending_requests);
    setHasPin(res.has_admin_pin);
  };

  useEffect(() => {
    void load();
  }, []);

  const savePin = async () => {
    setNotice('');
    try {
      await apiFetch('/api/auth/pin', { method: 'PUT', body: JSON.stringify({ pin: newPin }) });
      setNewPin('');
      await load();
      onRefreshAuth();
      setNotice('家长 PIN 已更新（孩子设备切号也将要求输入此 PIN）！');
    } catch (e) {
      setNotice(e instanceof Error ? e.message : '更新 PIN 失败');
    }
  };

  const grantBonus = async (userId: string) => {
    await apiFetch('/api/admin/grant-bonus', {
      method: 'POST',
      body: JSON.stringify({ user_id: userId, minutes: 15, hands: 15 }),
    });
    await load();
    setNotice(`已为 ${userId} 临时加时 +15 分钟 / +15 手，平板实时生效！`);
  };

  const updateUser = async (userId: string, patch: { name?: string; level?: number }) => {
    await apiFetch(`/api/users/${userId}`, { method: 'PATCH', body: JSON.stringify(patch) });
    await load();
    onRefreshAuth();
    setNotice('成员信息已保存！');
  };

  const saveGuard = async (userId: string, cfg: GuardrailConfig) => {
    await apiFetch(`/api/admin/guardrails/${userId}`, { method: 'PUT', body: JSON.stringify(cfg) });
    await load();
    setNotice(`已更新 ${userId} 的防沉迷配额！`);
  };

  const resolveReq = async (reqId: string, approved: boolean) => {
    await apiFetch(`/api/admin/requests/${reqId}/resolve`, {
      method: 'POST',
      body: JSON.stringify({ approved }),
    });
    await load();
    setNotice(approved ? '已批准申请并实时下发！' : '已婉拒申请。');
  };

  const loadBrief = async (userId: string) => {
    setBriefBusy((prev) => ({ ...prev, [userId]: true }));
    setNotice('');
    try {
      const res = await apiFetch<{ brief: ParentBriefData }>(`/api/admin/brief/${userId}`);
      setBriefs((prev) => ({ ...prev, [userId]: res.brief }));
      setNotice(`已生成 ${res.brief.user_name} 的 3 行幕后小抄（${res.brief.provider_used}）。`);
    } catch (e) {
      setNotice(e instanceof Error ? e.message : '生成小抄失败');
    } finally {
      setBriefBusy((prev) => ({ ...prev, [userId]: false }));
    }
  };

  const sendBrief = async (userId: string) => {
    setBriefBusy((prev) => ({ ...prev, [userId]: true }));
    setNotice('');
    try {
      const res = await apiFetch<{ sent: boolean; brief: ParentBriefData }>(`/api/admin/brief/${userId}/send`, {
        method: 'POST',
      });
      setBriefs((prev) => ({ ...prev, [userId]: res.brief }));
      setNotice(
        res.sent
          ? `已将 ${res.brief.user_name} 的幕后小抄推送到通知渠道！`
          : '小抄已生成，但当前通知渠道未启用或推送未成功。'
      );
    } catch (e) {
      setNotice(e instanceof Error ? e.message : '推送小抄失败');
    } finally {
      setBriefBusy((prev) => ({ ...prev, [userId]: false }));
    }
  };

  return (
    <div className="space-y-5">
      <div className="p-5 rounded-3xl bg-white border border-amber-200 shadow-sm flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-lg font-black text-emerald-950">🛡️ 家长控制台与幕后小抄</h2>
          <p className="text-xs text-slate-500">管理孩子账户、家长 PIN 防切号、防沉迷配额、临时加时与成长诊断。</p>
        </div>
        <a
          href="/api/export/hands.json"
          download="threeseats_hands.json"
          className="px-4 py-2 rounded-xl bg-emerald-700 text-white text-xs font-extrabold"
        >
          导出全部手牌 JSON
        </a>
      </div>

      {notice && <div className="p-3 rounded-xl bg-emerald-50 text-emerald-800 text-sm font-bold">{notice}</div>}

      {/* Pending Kid Requests */}
      {requests.length > 0 && (
        <div className="p-4 rounded-3xl bg-amber-50 border-2 border-amber-300 space-y-2.5">
          <div className="font-black text-amber-950 text-sm">📬 待审批的孩子申请</div>
          {requests.map((r) => (
            <div key={r.id} className="p-3 rounded-2xl bg-white flex flex-wrap items-center justify-between gap-2">
              <div className="text-xs font-bold text-slate-800">
                {r.user_id} 申请「{r.kind}」：{r.detail || '无备注'}
              </div>
              <div className="flex gap-2">
                <button
                  onClick={() => void resolveReq(r.id, true)}
                  className="px-3 py-1.5 rounded-xl bg-emerald-600 text-white text-xs font-extrabold"
                >
                  批准 (+15分/+15手)
                </button>
                <button
                  onClick={() => void resolveReq(r.id, false)}
                  className="px-3 py-1.5 rounded-xl bg-slate-200 text-slate-700 text-xs font-extrabold"
                >
                  稍后再说
                </button>
              </div>
            </div>
          ))}
        </div>
      )}

      {/* Parent PIN Setting */}
      <div className="p-4 rounded-3xl bg-white border border-slate-200 flex flex-wrap items-center gap-3">
        <div className="text-sm font-extrabold text-slate-800">
          家长 PIN 状态：{hasPin ? '已开启 🔒（防孩子切号）' : '未设置（建议立即设 4 位 PIN）'}
        </div>
        <input
          type="password"
          value={newPin}
          onChange={(e) => setNewPin(e.target.value)}
          placeholder="输入 4–12 位新 PIN（留空清除）"
          className="px-3 py-2 rounded-xl border border-slate-300 text-xs w-56"
        />
        <button
          onClick={() => void savePin()}
          className="px-4 py-2 rounded-xl bg-amber-500 text-white text-xs font-extrabold"
        >
          保存 PIN
        </button>
      </div>

      {/* Per-Kid Cards */}
      <div className="grid md:grid-cols-2 gap-4">
        {members
          .filter((m) => m.user.role === 'member')
          .map((m) => (
            <div key={m.user.id} className="p-5 rounded-3xl bg-white border border-slate-200 shadow-sm space-y-4">
              <div className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <input
                    defaultValue={m.user.name}
                    onBlur={(e) => {
                      if (e.target.value.trim() && e.target.value !== m.user.name) {
                        void updateUser(m.user.id, { name: e.target.value });
                      }
                    }}
                    className="font-black text-base text-slate-900 border-b border-dashed border-slate-300 w-28 focus:outline-none focus:border-emerald-600"
                  />
                  <select
                    value={m.user.level}
                    onChange={(e) => void updateUser(m.user.id, { level: Number(e.target.value) })}
                    className="px-2 py-1 rounded-lg bg-emerald-50 text-emerald-900 text-xs font-extrabold"
                  >
                    {[1, 2, 3, 4].map((lv) => (
                      <option key={lv} value={lv}>
                        L{lv}
                      </option>
                    ))}
                  </select>
                </div>
                <button
                  onClick={() => void grantBonus(m.user.id)}
                  className="px-3 py-1.5 rounded-xl bg-amber-500 hover:bg-amber-600 text-white text-xs font-extrabold"
                >
                  +15分钟 / +15手
                </button>
              </div>

              {/* Guardrail Status */}
              <div className="p-3 rounded-2xl bg-[#FAF7F2] text-xs space-y-1">
                <div className="font-extrabold text-slate-800">
                  今日已玩：{Math.floor(m.guardrails_eval.used_seconds / 60)} 分钟 / {m.guardrails_eval.used_hands} 手
                  （状态：{m.guardrails_eval.status}）
                </div>
                <div className="grid grid-cols-3 gap-2 pt-2">
                  <label className="space-y-1">
                    <span className="text-[11px] text-slate-500 block">工作日(分)</span>
                    <input
                      type="number"
                      defaultValue={m.guardrails_config.weekday_minutes}
                      onBlur={(e) =>
                        void saveGuard(m.user.id, { ...m.guardrails_config, weekday_minutes: Number(e.target.value) })
                      }
                      className="w-full px-2 py-1 rounded-lg border bg-white font-bold"
                    />
                  </label>
                  <label className="space-y-1">
                    <span className="text-[11px] text-slate-500 block">周末(分)</span>
                    <input
                      type="number"
                      defaultValue={m.guardrails_config.weekend_minutes}
                      onBlur={(e) =>
                        void saveGuard(m.user.id, { ...m.guardrails_config, weekend_minutes: Number(e.target.value) })
                      }
                      className="w-full px-2 py-1 rounded-lg border bg-white font-bold"
                    />
                  </label>
                  <label className="space-y-1">
                    <span className="text-[11px] text-slate-500 block">每日手数</span>
                    <input
                      type="number"
                      defaultValue={m.guardrails_config.daily_hands}
                      onBlur={(e) =>
                        void saveGuard(m.user.id, { ...m.guardrails_config, daily_hands: Number(e.target.value) })
                      }
                      className="w-full px-2 py-1 rounded-lg border bg-white font-bold"
                    />
                  </label>
                </div>
              </div>

              {/* 3-Line Parent Backstage Cheat Sheet */}
              <div className="p-3.5 rounded-2xl bg-emerald-50 border border-emerald-200 text-xs space-y-2">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="font-extrabold text-emerald-900">📋 家长幕后 3 行小抄</div>
                  <div className="flex gap-1.5">
                    <button
                      disabled={Boolean(briefBusy[m.user.id])}
                      onClick={() => void loadBrief(m.user.id)}
                      className="px-2.5 py-1 rounded-lg bg-emerald-700 hover:bg-emerald-800 disabled:bg-slate-300 text-white text-[11px] font-extrabold"
                    >
                      {briefBusy[m.user.id] ? '生成中…' : '生成深度 AI 小抄'}
                    </button>
                    <button
                      disabled={Boolean(briefBusy[m.user.id])}
                      onClick={() => void sendBrief(m.user.id)}
                      className="px-2.5 py-1 rounded-lg bg-amber-500 hover:bg-amber-600 disabled:bg-slate-300 text-white text-[11px] font-extrabold"
                    >
                      推送到飞书/通知
                    </button>
                  </div>
                </div>
                {(() => {
                  const b = briefs[m.user.id];
                  if (b) {
                    return (
                      <div className="space-y-1.5">
                        <div>① 亮点：{b.progress_line}</div>
                        <div className="flex flex-wrap items-center gap-1.5">
                          <span>② 漏勺：{b.leak_line}</span>
                          {b.leak_hand_id && (
                            <button
                              onClick={() => onJumpReplay(b.leak_hand_id!)}
                              className="px-2 py-0.5 rounded-full bg-sky-100 hover:bg-sky-200 text-sky-900 font-extrabold text-[11px]"
                            >
                              查看漏勺手牌 {b.leak_hand_id} →
                            </button>
                          )}
                        </div>
                        <div>③ 引导：{b.next_session_tip}</div>
                        <div className="text-[10px] text-slate-500">来源：{b.provider_used}</div>
                      </div>
                    );
                  }
                  return (
                    <div className="space-y-1.5">
                      <div>① 近 20 手亮点：{m.coach_context.recent_win_moment}</div>
                      <div>
                        ② 重点漏勺标签：<span className="font-bold">{m.coach_context.top_leak_tag}</span>（偏贵跟注率{' '}
                        {(m.coach_context.recent_20_stats.bad_call_rate * 100).toFixed(0)}%，均思考{' '}
                        {m.coach_context.recent_20_stats.avg_think_sec}s）
                      </div>
                      <div>
                        ③ 下场引导：{m.coach_context.active_micro_goal}{' '}
                        {m.coach_context.ready_for_l2 && <span className="text-amber-700 font-black">★ 已达 L2 升阶线！</span>}
                      </div>
                    </div>
                  );
                })()}
                {m.coach_context.calibration_stats && m.coach_context.calibration_stats.samples > 0 && (
                  <div className="pt-1 border-t border-emerald-200/70 text-emerald-900 font-bold">
                    🎯 直觉校准度：样本 {m.coach_context.calibration_stats.samples} 次 · 平均误差{' '}
                    {m.coach_context.calibration_stats.avg_abs_gap_pct}%（
                    {m.coach_context.calibration_stats.bias_label}）
                    {m.coach_context.calibration_stats.preflop_avg_abs_gap_pct != null &&
                      ` · 翻前误差 ${m.coach_context.calibration_stats.preflop_avg_abs_gap_pct}%`}
                    {` · 神准 ${m.coach_context.calibration_stats.bullseye_count} 次`}
                  </div>
                )}
              </div>
            </div>
          ))}
      </div>
    </div>
  );
}
