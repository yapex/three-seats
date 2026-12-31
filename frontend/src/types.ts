export interface UserProfile {
  id: string;
  name: string;
  role: 'admin' | 'member';
  avatar_color: string;
  level: number;
  beans: number;
  unlocked_roster: string[];
  active_coach_id: string;
  badges: string[];
}

export interface GuardrailEval {
  allowed: boolean;
  status: 'ok' | 'soft_warning' | 'limit_reached' | 'curfew' | 'eye_rest';
  reason: string;
  remaining_seconds: number;
  remaining_hands: number;
  used_seconds: number;
  used_hands: number;
  daily_limit_seconds: number;
  daily_limit_hands: number;
  rest_until_ts?: number | null;
  bonus_minutes: number;
  bonus_hands: number;
}

export interface GuardrailConfig {
  enabled: boolean;
  weekday_minutes: number;
  weekend_minutes: number;
  daily_hands: number;
  curfew_start_hour: number;
  curfew_end_hour: number;
  continuous_minutes_before_rest: number;
  rest_minutes: number;
}

export interface CalibrationStats {
  samples: number;
  avg_abs_gap_pct: number | null;
  bias_pct: number | null;
  bias_label: string;
  bullseye_count: number;
  preflop_avg_abs_gap_pct: number | null;
}

export interface CoachContext {
  user_id: string;
  current_level: number;
  active_micro_goal: string;
  recent_20_stats: {
    hands_count: number;
    bad_call_rate: number;
    avg_think_sec: number;
    fast_snap_calls: number;
    good_folds: number;
  };
  calibration_stats?: CalibrationStats;
  top_leak_tag: string;
  recent_win_moment: string;
  ready_for_l2: boolean;
}

export interface AuthMeResponse {
  bound: boolean;
  user: UserProfile | null;
  has_admin_pin: boolean;
  users: UserProfile[];
  guardrails: GuardrailEval | null;
  coach_context: CoachContext | null;
}

export interface LegalActions {
  can_fold: boolean;
  can_check: boolean;
  can_call: boolean;
  call_amount: number;
  can_bet: boolean;
  can_raise: boolean;
  min_raise_to: number | null;
  max_raise_to: number | null;
}

export interface RoomSeatView {
  seat_index: number;
  player_id: string;
  display_name: string;
  is_bot: boolean;
  avatar_color: string;
  stack: number;
  current_bet: number;
  folded: boolean;
  all_in: boolean;
  hole_cards: [string, string] | null;
  away: boolean;
  rhythm_energy: number;
  loss_streak: number;
  bubble: string;
}

export interface CoachMsg {
  coach_id: string;
  coach_name: string;
  kind: string;
  text: string;
  ts: number;
}

export interface DrillInfo {
  coach_id: string | null;
  mode: 'preflop_flop_sprint' | 'blind_turbo' | 'heads_up' | string | null;
  target_hands: number | null;
  hand_number: number;
  blind_level: number;
  ante: number;
  next_blind_in_hands: number;
  allow_rebuy: boolean;
  tournament_finished: boolean;
  tournament_winner_name: string | null;
  eliminated_names: string[];
  sprint_combos_played: string[];
}

export interface PreflopAtlasCell {
  row: number;
  col: number;
  combo: string;
  tier: 'gold' | 'emerald' | 'sky' | 'slate';
  sticker: string;
  note: string;
}

export interface PreflopAtlasData {
  ranks: string[];
  stickers_legend: Record<string, string>;
  cells: PreflopAtlasCell[];
}

export interface RoomView {
  room_id: string;
  title: string;
  host_user_id: string;
  open_face_teaching: boolean;
  step_teaching_mode?: boolean;
  small_blind: number;
  big_blind: number;
  hand_number: number;
  last_hand_log_id: string | null;
  paused_reason: string | null;
  viewer_seat_index: number | null;
  turn_elapsed_sec: number;
  snapshot: {
    hand_id: string;
    street: string;
    button_seat: number;
    board: string[];
    pot_total: number;
    current_actor_seat: number | null;
    is_hand_ended: boolean;
  } | null;
  legal_actions: LegalActions | null;
  seats: RoomSeatView[];
  coach_messages: CoachMsg[];
  guardrails: GuardrailEval | null;
  drill_info?: DrillInfo | null;
}

export interface RoomSummary {
  room_id: string;
  title: string;
  host_user_id: string;
  open_face_teaching: boolean;
  step_teaching_mode?: boolean;
  hand_number: number;
  human_count: number;
  bot_count: number;
  seat_names: string[];
  in_hand: boolean;
}

export interface ProbabilityBreakdown {
  street: string;
  hero_hole: [string, string];
  board: string[];
  hero_hand_zh: string;
  unseen_cards_count: number;
  outs_count: number;
  outs_cards: string[];
  outs_groups: Record<string, string[]>;
  exact_equity_pct: number;
  rule_of_2_and_4_pct: number;
  call_amount: number;
  pot_before: number;
  pot_after_call: number;
  pot_odds_pct: number;
  pot_odds_ratio_text: string;
  is_profitable_call: boolean;
  is_bad_call: boolean;
  socratic_steps: { step: number; question: string; reveal_hint: string }[];
  feynman_prompt: string;
}

export interface RosterItem {
  id: string;
  kind: 'coach' | 'sparring_bot';
  name: string;
  title: string;
  min_level: number;
  unlock_cost_beans: number;
  persona_prompt: string;
  bot_policy?: { vpip: number; pfr: number; af: number; fold_to_cbet: number } | null;
  drill_template?: { mode: string; hands_per_session: number; description: string } | null;
  unlocked: boolean;
  hired: boolean;
}

export interface GlossaryEntry {
  term_id: string;
  zh_plain: string;
  zh_pro: string;
  en_term: string;
  one_line_example: string;
  min_level: number;
}

export interface StepMathItem {
  step: number;
  title: string;
  formula: string;
  explanation: string;
}

export interface CalibrationBucket {
  id: string;
  label: string;
  midpoint: number;
  min: number;
  max: number;
}

export interface EstimationGuide {
  mode: 'anchors' | 'matchup' | 'matchup_multiway' | 'postflop';
  combo?: string;
  tier?: string;
  tier_label?: string;
  rule_name: string;
  mental_formula: string;
  mental_estimate_pct: number;
  active_opponents?: number;
  multiway_est_pct?: number;
  multiway_note: string;
  calibration_buckets: CalibrationBucket[];
}

export interface StepTeachingGuide {
  room_id: string;
  street: string;
  intended_action: string;
  intended_amount: number | null;
  action_label: string;
  suggested_reasons: string[];
  math_steps: StepMathItem[];
  decision_tip: string;
  estimation_guide?: EstimationGuide;
  breakdown: ProbabilityBreakdown;
  ai_explanation: string | null;
  ai_provider: string | null;
  ai_fallback_triggered?: boolean;
}

export interface StepReasonRecord {
  seq: number;
  street: string;
  seat_index: number;
  player_id: string;
  action: string;
  amount: number | null;
  reason_tag: string;
  reason_note: string;
  changed_mind: boolean;
  teaching_viewed: boolean;
  estimated_equity_pct?: number | null;
  actual_equity_pct?: number | null;
  equity_gap_pct?: number | null;
  calibration_grade?: string | null;
}
