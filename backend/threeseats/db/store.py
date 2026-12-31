"""Single-source-of-truth SQLite store: family accounts, guardrails, hands, and coach memory."""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator

from pydantic import BaseModel, Field

from threeseats.config import Settings
from threeseats.engine.models import HandEventLog, HandNote
from threeseats.roster.catalog import get_character

STARTER_UNLOCKED_ROSTER: list[str] = [
    "coach_warm_guide",
    "bot_iron_turtle",
    "bot_bluff_fox",
    "bot_calling_bear",
]


class GuardrailConfig(BaseModel):
    enabled: bool = True
    weekday_minutes: int = Field(default=30, ge=5, le=240)
    weekend_minutes: int = Field(default=45, ge=5, le=240)
    daily_hands: int = Field(default=40, ge=5, le=300)
    curfew_start_hour: int = Field(default=21, ge=0, le=23)
    curfew_end_hour: int = Field(default=8, ge=0, le=23)
    continuous_minutes_before_rest: int = Field(default=20, ge=5, le=120)
    rest_minutes: int = Field(default=3, ge=1, le=30)


DEFAULT_GUARDRAILS = GuardrailConfig()


class GuardrailEvaluation(BaseModel):
    allowed: bool
    status: str  # "ok" | "soft_warning" | "limit_reached" | "curfew" | "eye_rest"
    reason: str = ""
    remaining_seconds: int
    remaining_hands: int
    used_seconds: int
    used_hands: int
    daily_limit_seconds: int
    daily_limit_hands: int
    rest_until_ts: int | None = None
    bonus_minutes: int = 0
    bonus_hands: int = 0


class ThreeSeatsStore:
    """Thread-safe SQLite store with family auth, anti-addiction guardrails, and PHH hand logs."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.settings.data_dir.mkdir(parents=True, exist_ok=True)
        self.db_path: Path = self.settings.db_path
        self._init_schema()
        self._seed_defaults()

    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path, timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode = WAL")
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._conn() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS users (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    role TEXT NOT NULL,
                    avatar_color TEXT NOT NULL DEFAULT 'emerald',
                    sort_order INTEGER NOT NULL DEFAULT 0,
                    level INTEGER NOT NULL DEFAULT 1,
                    beans INTEGER NOT NULL DEFAULT 500,
                    unlocked_roster_json TEXT NOT NULL,
                    active_coach_id TEXT NOT NULL DEFAULT 'coach_warm_guide',
                    badges_json TEXT NOT NULL DEFAULT '[]',
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value_json TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS daily_usage (
                    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    play_date TEXT NOT NULL,
                    active_seconds INTEGER NOT NULL DEFAULT 0,
                    hands_played INTEGER NOT NULL DEFAULT 0,
                    continuous_seconds INTEGER NOT NULL DEFAULT 0,
                    rest_until_ts INTEGER NOT NULL DEFAULT 0,
                    bonus_minutes INTEGER NOT NULL DEFAULT 0,
                    bonus_hands INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (user_id, play_date)
                );

                CREATE TABLE IF NOT EXISTS hands (
                    hand_id TEXT PRIMARY KEY,
                    session_id TEXT NOT NULL,
                    started_at INTEGER NOT NULL,
                    seed INTEGER NOT NULL,
                    level INTEGER NOT NULL DEFAULT 1,
                    branch_parent_id TEXT,
                    phh_json TEXT NOT NULL,
                    summary_json TEXT NOT NULL,
                    tags_json TEXT NOT NULL DEFAULT '[]',
                    notes_json TEXT NOT NULL DEFAULT '[]',
                    participants_json TEXT NOT NULL DEFAULT '[]'
                );
                CREATE INDEX IF NOT EXISTS idx_hands_started_at ON hands(started_at DESC);

                CREATE TABLE IF NOT EXISTS family_requests (
                    id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    kind TEXT NOT NULL,
                    detail TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'pending',
                    created_at INTEGER NOT NULL,
                    resolved_at INTEGER
                );

                CREATE TABLE IF NOT EXISTS audit_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    actor TEXT NOT NULL,
                    action TEXT NOT NULL,
                    target_user_id TEXT,
                    payload_json TEXT NOT NULL DEFAULT '{}',
                    created_at INTEGER NOT NULL
                );

                CREATE TABLE IF NOT EXISTS theater_votes (
                    hand_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    choice TEXT NOT NULL,
                    created_at INTEGER NOT NULL,
                    PRIMARY KEY (hand_id, user_id)
                );

                CREATE TABLE IF NOT EXISTS coach_chats (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    coach_id TEXT NOT NULL,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    provider_used TEXT NOT NULL DEFAULT '',
                    context_ref TEXT NOT NULL DEFAULT '',
                    created_at INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_coach_chats_user ON coach_chats(user_id, id DESC);
                """
            )

    def _seed_defaults(self) -> None:
        now = datetime.now().isoformat(timespec="seconds")
        starter_json = json.dumps(STARTER_UNLOCKED_ROSTER, ensure_ascii=False)
        seeds = [
            ("owner", "家长", "admin", "amber", 0, 2, 2000),
            ("kid1", self.settings.member_1_name, "member", "sky", 1, 1, 500),
            ("kid2", self.settings.member_2_name, "member", "rose", 2, 1, 500),
        ]
        with self._conn() as conn:
            for uid, name, role, color, sort_order, level, beans in seeds:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO users
                        (id, name, role, avatar_color, sort_order, level, beans, unlocked_roster_json, active_coach_id, badges_json, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'coach_warm_guide', '[]', ?)
                    """,
                    (uid, name, role, color, sort_order, level, beans, starter_json, now),
                )

    # ------------------------------------------------------------------
    # Settings, Auth Secret, Admin PIN (mirrors ai_reader security model)
    # ------------------------------------------------------------------

    def get_setting(self, key: str, default: Any = None) -> Any:
        with self._conn() as conn:
            row = conn.execute("SELECT value_json FROM settings WHERE key = ?", (key,)).fetchone()
            if not row:
                return default
            return json.loads(row["value_json"])

    def set_setting(self, key: str, value: Any) -> None:
        with self._conn() as conn:
            if value is None:
                conn.execute("DELETE FROM settings WHERE key = ?", (key,))
            else:
                conn.execute(
                    "INSERT INTO settings(key, value_json) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json",
                    (key, json.dumps(value, ensure_ascii=False)),
                )

    def get_auth_secret(self) -> str:
        existing = self.get_setting("auth_secret")
        if isinstance(existing, str) and len(existing) >= 32:
            return existing
        secret = secrets.token_hex(32)
        self.set_setting("auth_secret", secret)
        return secret

    def sign_user_token(self, user_id: str) -> str:
        secret = self.get_auth_secret().encode("utf-8")
        sig = hmac.new(secret, user_id.encode("utf-8"), hashlib.sha256).hexdigest()
        return f"{user_id}.{sig}"

    def verify_user_token(self, token: str | None) -> str | None:
        if not token or "." not in token:
            return None
        user_id, sig = token.rsplit(".", 1)
        expected = self.sign_user_token(user_id).rsplit(".", 1)[1]
        if hmac.compare_digest(sig, expected):
            return user_id
        return None

    def has_admin_pin(self) -> bool:
        stored = self.get_setting("admin_pin_hash")
        return bool(isinstance(stored, dict) and stored.get("salt") and stored.get("hash"))

    def set_admin_pin(self, pin: str) -> bool:
        clean = (pin or "").strip()
        if not clean:
            self.set_setting("admin_pin_hash", None)
            return False
        if len(clean) < 4 or len(clean) > 12:
            raise ValueError("家长 PIN 长度需为 4–12 位")
        salt = secrets.token_hex(16)
        digest = hashlib.pbkdf2_hmac("sha256", clean.encode("utf-8"), salt.encode("utf-8"), 120_000).hex()
        self.set_setting("admin_pin_hash", {"salt": salt, "hash": digest})
        self.record_audit("owner", "set_admin_pin", None, {"enabled": True})
        return True

    def verify_admin_pin(self, pin: str) -> bool:
        stored = self.get_setting("admin_pin_hash")
        if not isinstance(stored, dict) or not stored.get("salt") or not stored.get("hash"):
            return True
        digest = hashlib.pbkdf2_hmac(
            "sha256", (pin or "").strip().encode("utf-8"), stored["salt"].encode("utf-8"), 120_000
        ).hex()
        return hmac.compare_digest(digest, stored["hash"])

    def record_audit(self, actor: str, action: str, target_user_id: str | None, payload: dict[str, Any]) -> None:
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO audit_logs(actor, action, target_user_id, payload_json, created_at) VALUES (?, ?, ?, ?, ?)",
                (actor, action, target_user_id, json.dumps(payload, ensure_ascii=False), int(time.time())),
            )

    # ------------------------------------------------------------------
    # Users & Roster Ownership
    # ------------------------------------------------------------------

    def _row_to_user(self, row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "name": row["name"],
            "role": row["role"],
            "avatar_color": row["avatar_color"],
            "sort_order": row["sort_order"],
            "level": row["level"],
            "beans": row["beans"],
            "unlocked_roster": json.loads(row["unlocked_roster_json"]),
            "active_coach_id": row["active_coach_id"],
            "badges": json.loads(row["badges_json"]),
            "created_at": row["created_at"],
        }

    def list_users(self) -> list[dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute("SELECT * FROM users ORDER BY sort_order ASC, created_at ASC").fetchall()
            return [self._row_to_user(r) for r in rows]

    def get_user(self, user_id: str) -> dict[str, Any] | None:
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
            return self._row_to_user(row) if row else None

    def update_user_profile(
        self,
        user_id: str,
        *,
        name: str | None = None,
        level: int | None = None,
        beans_delta: int | None = None,
        set_beans: int | None = None,
        active_coach_id: str | None = None,
        unlock_roster_id: str | None = None,
        add_badge: str | None = None,
    ) -> dict[str, Any]:
        user = self.get_user(user_id)
        if not user:
            raise KeyError(f"Unknown user: {user_id}")

        new_name = user["name"]
        if name is not None:
            clean = name.strip()
            if not clean or len(clean) > 20:
                raise ValueError("成员名称需为 1–20 个字符")
            new_name = clean

        new_level = user["level"]
        if level is not None:
            if level < 1 or level > 4:
                raise ValueError("等级必须为 1–4")
            new_level = level

        new_beans = user["beans"]
        if set_beans is not None:
            new_beans = max(0, int(set_beans))
        elif beans_delta is not None:
            new_beans = max(0, new_beans + int(beans_delta))

        unlocked: list[str] = list(user["unlocked_roster"])
        if unlock_roster_id and unlock_roster_id not in unlocked:
            get_character(unlock_roster_id)  # validate exists
            unlocked.append(unlock_roster_id)

        new_coach = user["active_coach_id"]
        if active_coach_id is not None:
            char = get_character(active_coach_id)
            if char.kind != "coach":
                raise ValueError("只能雇佣教练角色作为随身教练")
            if active_coach_id not in unlocked:
                raise ValueError("该教练尚未解锁")
            new_coach = active_coach_id

        badges: list[str] = list(user["badges"])
        if add_badge and add_badge not in badges:
            badges.append(add_badge)

        with self._conn() as conn:
            conn.execute(
                """
                UPDATE users
                SET name = ?, level = ?, beans = ?, unlocked_roster_json = ?, active_coach_id = ?, badges_json = ?
                WHERE id = ?
                """,
                (
                    new_name,
                    new_level,
                    new_beans,
                    json.dumps(unlocked, ensure_ascii=False),
                    new_coach,
                    json.dumps(badges, ensure_ascii=False),
                    user_id,
                ),
            )
        updated = self.get_user(user_id)
        assert updated is not None
        return updated

    def unlock_character_with_beans(self, user_id: str, char_id: str) -> dict[str, Any]:
        user = self.get_user(user_id)
        if not user:
            raise KeyError(f"Unknown user: {user_id}")
        char = get_character(char_id)
        if char_id in user["unlocked_roster"]:
            return user
        if user["level"] < char.min_level and user["role"] != "admin":
            raise ValueError(f"需要达到 L{char.min_level} 才能解锁 {char.name}")
        if user["beans"] < char.unlock_cost_beans and user["role"] != "admin":
            raise ValueError(f"能量豆不足（需要 {char.unlock_cost_beans}，当前 {user['beans']}）")
        cost = 0 if user["role"] == "admin" else char.unlock_cost_beans
        return self.update_user_profile(user_id, beans_delta=-cost, unlock_roster_id=char_id)

    def refill_beans(self, user_id: str, target_beans: int = 500) -> dict[str, Any]:
        user = self.get_user(user_id)
        if not user:
            raise KeyError(f"Unknown user: {user_id}")
        if user["beans"] < target_beans:
            return self.update_user_profile(user_id, set_beans=target_beans)
        return user

    # ------------------------------------------------------------------
    # Server-Authoritative Anti-Addiction Guardrails
    # ------------------------------------------------------------------

    def get_guardrails(self, user_id: str) -> GuardrailConfig:
        raw = self.get_setting(f"guardrails:{user_id}")
        if not raw:
            return GuardrailConfig()
        return GuardrailConfig.model_validate(raw)

    def set_guardrails(self, user_id: str, cfg: GuardrailConfig, *, actor: str = "owner") -> GuardrailConfig:
        if not self.get_user(user_id):
            raise KeyError(f"Unknown user: {user_id}")
        self.set_setting(f"guardrails:{user_id}", cfg.model_dump())
        self.record_audit(actor, "set_guardrails", user_id, cfg.model_dump())
        return cfg

    def _get_or_create_usage(self, conn: sqlite3.Connection, user_id: str, play_date: str) -> sqlite3.Row:
        conn.execute(
            "INSERT OR IGNORE INTO daily_usage(user_id, play_date) VALUES (?, ?)",
            (user_id, play_date),
        )
        row = conn.execute(
            "SELECT * FROM daily_usage WHERE user_id = ? AND play_date = ?",
            (user_id, play_date),
        ).fetchone()
        assert row is not None
        return row

    def evaluate_guardrails(
        self,
        user_id: str,
        *,
        now_dt: datetime | None = None,
    ) -> GuardrailEvaluation:
        user = self.get_user(user_id)
        if not user:
            raise KeyError(f"Unknown user: {user_id}")

        now = now_dt or datetime.now()
        play_date = now.strftime("%Y-%m-%d")
        now_ts = int(now.timestamp())

        with self._conn() as conn:
            usage = self._get_or_create_usage(conn, user_id, play_date)

        # Admin (parent) is never blocked by anti-addiction guardrails
        if user["role"] == "admin":
            return GuardrailEvaluation(
                allowed=True,
                status="ok",
                remaining_seconds=999_999,
                remaining_hands=999_999,
                used_seconds=int(usage["active_seconds"]),
                used_hands=int(usage["hands_played"]),
                daily_limit_seconds=999_999,
                daily_limit_hands=999_999,
            )

        cfg = self.get_guardrails(user_id)
        if not cfg.enabled:
            return GuardrailEvaluation(
                allowed=True,
                status="ok",
                remaining_seconds=999_999,
                remaining_hands=999_999,
                used_seconds=int(usage["active_seconds"]),
                used_hands=int(usage["hands_played"]),
                daily_limit_seconds=999_999,
                daily_limit_hands=999_999,
            )

        is_weekend = now.weekday() >= 5
        base_minutes = cfg.weekend_minutes if is_weekend else cfg.weekday_minutes
        bonus_min = int(usage["bonus_minutes"])
        bonus_hands = int(usage["bonus_hands"])

        limit_sec = (base_minutes + bonus_min) * 60
        limit_hands = cfg.daily_hands + bonus_hands
        used_sec = int(usage["active_seconds"])
        used_hands = int(usage["hands_played"])
        rem_sec = max(0, limit_sec - used_sec)
        rem_hands = max(0, limit_hands - used_hands)
        rest_until = int(usage["rest_until_ts"])

        # 1. Curfew window check (e.g. 21:00 -> 08:00)
        hour = now.hour
        in_curfew = False
        if cfg.curfew_start_hour > cfg.curfew_end_hour:
            in_curfew = hour >= cfg.curfew_start_hour or hour < cfg.curfew_end_hour
        elif cfg.curfew_start_hour < cfg.curfew_end_hour:
            in_curfew = cfg.curfew_start_hour <= hour < cfg.curfew_end_hour

        if in_curfew:
            return GuardrailEvaluation(
                allowed=False,
                status="curfew",
                reason=f"现在是休息时段（{cfg.curfew_start_hour:02d}:00–{cfg.curfew_end_hour:02d}:00），明天再来继续练牌哦！",
                remaining_seconds=rem_sec,
                remaining_hands=rem_hands,
                used_seconds=used_sec,
                used_hands=used_hands,
                daily_limit_seconds=limit_sec,
                daily_limit_hands=limit_hands,
                bonus_minutes=bonus_min,
                bonus_hands=bonus_hands,
            )

        # 2. Eye rest lock check
        if rest_until > now_ts:
            wait_left = rest_until - now_ts
            return GuardrailEvaluation(
                allowed=False,
                status="eye_rest",
                reason=f"护眼休息中：看看远处放松一下，还剩 {wait_left} 秒解锁！",
                remaining_seconds=rem_sec,
                remaining_hands=rem_hands,
                used_seconds=used_sec,
                used_hands=used_hands,
                daily_limit_seconds=limit_sec,
                daily_limit_hands=limit_hands,
                rest_until_ts=rest_until,
                bonus_minutes=bonus_min,
                bonus_hands=bonus_hands,
            )

        # 3. Daily duration / hands cap check
        if rem_sec <= 0 or rem_hands <= 0:
            reason = (
                "今天的能量豆练牌时间满额啦！去看看今日勋章和复盘，或者向家长申请加时吧。"
                if rem_sec <= 0
                else "今天的手数目标已经完成啦！歇一歇再看复盘吧。"
            )
            return GuardrailEvaluation(
                allowed=False,
                status="limit_reached",
                reason=reason,
                remaining_seconds=rem_sec,
                remaining_hands=rem_hands,
                used_seconds=used_sec,
                used_hands=used_hands,
                daily_limit_seconds=limit_sec,
                daily_limit_hands=limit_hands,
                bonus_minutes=bonus_min,
                bonus_hands=bonus_hands,
            )

        # 4. Soft warning when <= 5 min or <= 3 hands left
        status = "soft_warning" if (rem_sec <= 300 or rem_hands <= 3) else "ok"
        soft_msg = (
            f"教练温柔提醒：今天还剩约 {max(1, rem_sec // 60)} 分钟 / {rem_hands} 手，打完最后几手咱们就收摊看勋章！"
            if status == "soft_warning"
            else ""
        )
        return GuardrailEvaluation(
            allowed=True,
            status=status,
            reason=soft_msg,
            remaining_seconds=rem_sec,
            remaining_hands=rem_hands,
            used_seconds=used_sec,
            used_hands=used_hands,
            daily_limit_seconds=limit_sec,
            daily_limit_hands=limit_hands,
            bonus_minutes=bonus_min,
            bonus_hands=bonus_hands,
        )

    def record_active_play(
        self,
        user_id: str,
        *,
        seconds_delta: int = 0,
        hands_delta: int = 0,
        now_dt: datetime | None = None,
    ) -> GuardrailEvaluation:
        user = self.get_user(user_id)
        if not user:
            raise KeyError(f"Unknown user: {user_id}")
        now = now_dt or datetime.now()
        play_date = now.strftime("%Y-%m-%d")
        now_ts = int(now.timestamp())
        cfg = self.get_guardrails(user_id)

        with self._conn() as conn:
            usage = self._get_or_create_usage(conn, user_id, play_date)
            new_sec = int(usage["active_seconds"]) + max(0, seconds_delta)
            new_hands = int(usage["hands_played"]) + max(0, hands_delta)
            new_cont = int(usage["continuous_seconds"]) + max(0, seconds_delta)
            rest_until = int(usage["rest_until_ts"])

            # Clear expired rest timer and trigger eye rest when continuous cap reached
            if rest_until > 0 and rest_until <= now_ts:
                rest_until = 0
                new_cont = max(0, seconds_delta)

            if (
                user["role"] != "admin"
                and cfg.enabled
                and new_cont >= cfg.continuous_minutes_before_rest * 60
            ):
                rest_until = now_ts + cfg.rest_minutes * 60
                new_cont = 0

            conn.execute(
                """
                UPDATE daily_usage
                SET active_seconds = ?, hands_played = ?, continuous_seconds = ?, rest_until_ts = ?
                WHERE user_id = ? AND play_date = ?
                """,
                (new_sec, new_hands, new_cont, rest_until, user_id, play_date),
            )
        return self.evaluate_guardrails(user_id, now_dt=now)

    def grant_daily_bonus(
        self,
        user_id: str,
        *,
        minutes: int = 15,
        hands: int = 15,
        actor: str = "owner",
        now_dt: datetime | None = None,
    ) -> GuardrailEvaluation:
        if not self.get_user(user_id):
            raise KeyError(f"Unknown user: {user_id}")
        now = now_dt or datetime.now()
        play_date = now.strftime("%Y-%m-%d")
        with self._conn() as conn:
            usage = self._get_or_create_usage(conn, user_id, play_date)
            conn.execute(
                """
                UPDATE daily_usage
                SET bonus_minutes = ?, bonus_hands = ?, rest_until_ts = 0, continuous_seconds = 0
                WHERE user_id = ? AND play_date = ?
                """,
                (
                    int(usage["bonus_minutes"]) + max(0, minutes),
                    int(usage["bonus_hands"]) + max(0, hands),
                    user_id,
                    play_date,
                ),
            )
        self.record_audit(actor, "grant_bonus", user_id, {"minutes": minutes, "hands": hands})
        return self.evaluate_guardrails(user_id, now_dt=now)

    # ------------------------------------------------------------------
    # Hands Single-Source-of-Truth & Coach 5-Field Context Aggregation
    # ------------------------------------------------------------------

    def save_hand(self, log: HandEventLog, *, session_id: str, level: int) -> None:
        participants = [p.player_id for p in log.players]
        summary = {
            "hand_id": log.hand_id,
            "board": log.board,
            "players": [p.model_dump() for p in log.players],
            "final_stacks": log.final_stacks,
            "action_count": len(log.actions),
            "bad_call_players": sorted({a.player_id for a in log.actions if a.is_bad_call}),
        }
        with self._conn() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO hands
                    (hand_id, session_id, started_at, seed, level, branch_parent_id,
                     phh_json, summary_json, tags_json, notes_json, participants_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    log.hand_id,
                    session_id,
                    int(time.time()),
                    log.seed,
                    level,
                    log.branch_parent_id,
                    log.model_dump_json(),
                    json.dumps(summary, ensure_ascii=False),
                    json.dumps(log.tags, ensure_ascii=False),
                    json.dumps([n.model_dump() for n in log.notes], ensure_ascii=False),
                    json.dumps(participants, ensure_ascii=False),
                ),
            )

    def get_hand(self, hand_id: str) -> HandEventLog | None:
        with self._conn() as conn:
            row = conn.execute("SELECT phh_json, notes_json, tags_json FROM hands WHERE hand_id = ?", (hand_id,)).fetchone()
            if not row:
                return None
            log = HandEventLog.model_validate_json(row["phh_json"])
            log.notes = [HandNote.model_validate(n) for n in json.loads(row["notes_json"])]
            log.tags = json.loads(row["tags_json"])
            return log

    def list_hands(self, *, user_id: str | None = None, limit: int = 30, highlights_only: bool = False) -> list[dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT hand_id, session_id, started_at, level, branch_parent_id, summary_json, tags_json, notes_json, participants_json "
                "FROM hands ORDER BY started_at DESC LIMIT ?",
                (limit * 3,),
            ).fetchall()
        items: list[dict[str, Any]] = []
        for r in rows:
            participants = json.loads(r["participants_json"])
            tags = json.loads(r["tags_json"])
            if user_id and user_id not in participants:
                continue
            if highlights_only and not any(t.startswith("highlight:") for t in tags):
                continue
            items.append(
                {
                    "hand_id": r["hand_id"],
                    "session_id": r["session_id"],
                    "started_at": r["started_at"],
                    "level": r["level"],
                    "branch_parent_id": r["branch_parent_id"],
                    "summary": json.loads(r["summary_json"]),
                    "tags": tags,
                    "notes": json.loads(r["notes_json"]),
                }
            )
            if len(items) >= limit:
                break
        return items

    def append_hand_note(self, hand_id: str, note: HandNote) -> HandEventLog:
        log = self.get_hand(hand_id)
        if not log:
            raise KeyError(f"Unknown hand: {hand_id}")
        # Replace existing note from same player if any
        notes = [n for n in log.notes if n.player_id != note.player_id]
        notes.append(note)
        log.notes = notes
        with self._conn() as conn:
            conn.execute(
                "UPDATE hands SET notes_json = ?, phh_json = ? WHERE hand_id = ?",
                (
                    json.dumps([n.model_dump() for n in notes], ensure_ascii=False),
                    log.model_dump_json(),
                    hand_id,
                ),
            )
        return log

    def build_player_coach_context(self, user_id: str) -> dict[str, Any]:
        """Aggregate 5-field PlayerCoachContext directly from single-source HandEventLog."""
        user = self.get_user(user_id)
        if not user:
            raise KeyError(f"Unknown user: {user_id}")

        recent_rows = self.list_hands(user_id=user_id, limit=20)
        total_hands = len(recent_rows)
        bad_calls = 0
        total_calls = 0
        fast_calls = 0
        good_folds = 0
        think_samples: list[int] = []
        leak_counts: dict[str, int] = {}
        recent_win_moment = "正在积累你的第一批高光好动作！"
        cal_entries: list[dict[str, Any]] = []

        for item in recent_rows:
            log = self.get_hand(item["hand_id"])
            if not log:
                continue
            for sr in (item.get("summary") or {}).get("step_reasons") or []:
                if (
                    sr.get("player_id") == user_id
                    and sr.get("estimated_equity_pct") is not None
                    and sr.get("actual_equity_pct") is not None
                ):
                    cal_entries.append(sr)
            for act in log.actions:
                if act.player_id != user_id:
                    continue
                if act.think_ms > 0:
                    think_samples.append(act.think_ms)
                if act.action.value in ("call", "all_in") and act.to_call_before > 0:
                    total_calls += 1
                    if act.think_ms > 0 and act.think_ms < 2000:
                        fast_calls += 1
                        leak_counts["fast_snap_call"] = leak_counts.get("fast_snap_call", 0) + 1
                    if act.is_bad_call:
                        bad_calls += 1
                        leak_counts["chase_bad_odds"] = leak_counts.get("chase_bad_odds", 0) + 1
                if act.action.value == "fold" and act.to_call_before > 0:
                    good_folds += 1
                    recent_win_moment = f"在手牌 {log.hand_id} 里冷静弃牌止损，保住了能量豆！"

        samples = len(cal_entries)
        signed_gaps = [
            float(r["estimated_equity_pct"]) - float(r["actual_equity_pct"])
            for r in cal_entries
        ]
        avg_abs_gap_pct = round(sum(abs(g) for g in signed_gaps) / samples, 1) if samples else None
        bias_pct = round(sum(signed_gaps) / samples, 1) if samples else None
        bullseye_count = sum(1 for g in signed_gaps if abs(g) <= 5.0)
        preflop_gaps = [
            abs(float(r["estimated_equity_pct"]) - float(r["actual_equity_pct"]))
            for r in cal_entries
            if r.get("street") == "preflop"
        ]
        preflop_avg_abs_gap_pct = (
            round(sum(preflop_gaps) / len(preflop_gaps), 1) if preflop_gaps else None
        )
        if samples == 0 or bias_pct is None:
            bias_label = "暂无预估样本"
        elif bias_pct > 6.0:
            bias_label = "偏乐观（易高估胜算）"
        elif bias_pct < -6.0:
            bias_label = "偏保守（易低估胜算）"
        else:
            bias_label = "直觉校准均衡"

        bad_call_rate = round(bad_calls / total_calls, 3) if total_calls else 0.0
        avg_think_sec = round((sum(think_samples) / len(think_samples)) / 1000.0, 1) if think_samples else 0.0
        top_leak = max(leak_counts, key=leak_counts.get) if leak_counts else "none"
        if top_leak == "none" and samples >= 3 and bias_pct is not None:
            if bias_pct > 10.0:
                top_leak = "overestimate_equity"
            elif bias_pct < -10.0:
                top_leak = "underestimate_equity"
        if bullseye_count >= 1 and recent_win_moment.startswith("正在积累"):
            recent_win_moment = f"直觉校准命中 {bullseye_count} 次神准预估（误差 ≤5%）！"

        micro_goal_map = {
            "chase_bad_odds": "今天只练 1 件事：遇到底池要价太高、救命牌太少时，果断扔牌止损！",
            "fast_snap_call": "今天只练 1 件事：每次点跟注前先等缓冲灯变绿（想满 3 秒）再出手！",
            "overestimate_equity": "今天只练 1 件事：翻前和听牌时先压低乐观预期，用 5 档锚点/二四法则校准后再跟注！",
            "underestimate_equity": "今天只练 1 件事：拿到好牌或强听牌时别太胆小，用胜率锚点给自己撑腰！",
            "none": "今天的小目标：多观察陪练们的说话语气，试着猜出谁在虚张声势！",
        }
        return {
            "user_id": user_id,
            "current_level": user["level"],
            "active_micro_goal": micro_goal_map[top_leak],
            "recent_20_stats": {
                "hands_count": total_hands,
                "bad_call_rate": bad_call_rate,
                "avg_think_sec": avg_think_sec,
                "fast_snap_calls": fast_calls,
                "good_folds": good_folds,
            },
            "calibration_stats": {
                "samples": samples,
                "avg_abs_gap_pct": avg_abs_gap_pct,
                "bias_pct": bias_pct,
                "bias_label": bias_label,
                "bullseye_count": bullseye_count,
                "preflop_avg_abs_gap_pct": preflop_avg_abs_gap_pct,
            },
            "top_leak_tag": top_leak,
            "recent_win_moment": recent_win_moment,
            "ready_for_l2": total_hands >= 20 and bad_call_rate <= 0.15,
        }

    # ------------------------------------------------------------------
    # Family Requests (for parent console & Hermes/Feishu bridge)
    # ------------------------------------------------------------------

    def create_request(self, user_id: str, kind: str, detail: str = "") -> dict[str, Any]:
        req_id = f"req_{secrets.token_hex(4)}"
        now_ts = int(time.time())
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO family_requests(id, user_id, kind, detail, status, created_at) VALUES (?, ?, ?, ?, 'pending', ?)",
                (req_id, user_id, kind, detail.strip()[:120], now_ts),
            )
        return {
            "id": req_id,
            "user_id": user_id,
            "kind": kind,
            "detail": detail.strip()[:120],
            "status": "pending",
            "created_at": now_ts,
        }

    def list_requests(self, *, status: str | None = None, limit: int = 20) -> list[dict[str, Any]]:
        with self._conn() as conn:
            if status:
                rows = conn.execute(
                    "SELECT * FROM family_requests WHERE status = ? ORDER BY created_at DESC LIMIT ?",
                    (status, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM family_requests ORDER BY created_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
        return [dict(r) for r in rows]

    def resolve_request(self, req_id: str, *, approved: bool, actor: str = "owner") -> dict[str, Any]:
        status = "approved" if approved else "rejected"
        now_ts = int(time.time())
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM family_requests WHERE id = ?", (req_id,)).fetchone()
            if not row:
                raise KeyError(f"Unknown request: {req_id}")
            conn.execute(
                "UPDATE family_requests SET status = ?, resolved_at = ? WHERE id = ?",
                (status, now_ts, req_id),
            )
            req = dict(row)
            req["status"] = status
            req["resolved_at"] = now_ts
        if approved and req["kind"] == "bonus_time":
            self.grant_daily_bonus(req["user_id"], minutes=15, hands=15, actor=actor)
        self.record_audit(actor, f"request_{status}", req["user_id"], {"req_id": req_id, "kind": req["kind"]})
        return req

    def export_all_hands(self) -> list[dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute("SELECT phh_json FROM hands ORDER BY started_at DESC").fetchall()
        return [json.loads(r["phh_json"]) for r in rows]

    # ------------------------------------------------------------------
    # Theater Voting & Hand Recap Cache (single ledger in hands.summary_json)
    # ------------------------------------------------------------------

    def cast_theater_vote(self, hand_id: str, user_id: str, choice: str) -> list[dict[str, Any]]:
        if choice not in ("fold", "call", "raise"):
            raise ValueError("投票选项必须是 fold / call / raise")
        if not self.get_hand(hand_id):
            raise KeyError(f"Unknown hand: {hand_id}")
        now_ts = int(time.time())
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO theater_votes(hand_id, user_id, choice, created_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(hand_id, user_id) DO UPDATE SET choice = excluded.choice, created_at = excluded.created_at
                """,
                (hand_id, user_id, choice, now_ts),
            )
        return self.list_theater_votes(hand_id)

    def list_theater_votes(self, hand_id: str) -> list[dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT tv.hand_id, tv.user_id, COALESCE(u.name, tv.user_id) AS user_name, tv.choice, tv.created_at "
                "FROM theater_votes tv LEFT JOIN users u ON u.id = tv.user_id "
                "WHERE tv.hand_id = ? ORDER BY tv.created_at ASC",
                (hand_id,),
            ).fetchall()
        return [dict(r) for r in rows]

    def get_hand_recap_cache(self, hand_id: str) -> dict[str, Any] | None:
        with self._conn() as conn:
            row = conn.execute("SELECT summary_json FROM hands WHERE hand_id = ?", (hand_id,)).fetchone()
        if not row:
            return None
        summary = json.loads(row["summary_json"])
        cached = summary.get("theater_cache")
        return cached if isinstance(cached, dict) else None

    def save_hand_recap_cache(self, hand_id: str, recap_data: dict[str, Any]) -> None:
        with self._conn() as conn:
            row = conn.execute("SELECT summary_json FROM hands WHERE hand_id = ?", (hand_id,)).fetchone()
            if not row:
                raise KeyError(f"Unknown hand: {hand_id}")
            summary = json.loads(row["summary_json"])
            summary["theater_cache"] = recap_data
            conn.execute(
                "UPDATE hands SET summary_json = ? WHERE hand_id = ?",
                (json.dumps(summary, ensure_ascii=False), hand_id),
            )

    def save_hand_step_reasons(self, hand_id: str, step_reasons: list[dict[str, Any]]) -> None:
        with self._conn() as conn:
            row = conn.execute("SELECT summary_json FROM hands WHERE hand_id = ?", (hand_id,)).fetchone()
            if not row:
                raise KeyError(f"Unknown hand: {hand_id}")
            summary = json.loads(row["summary_json"])
            summary["step_reasons"] = step_reasons
            conn.execute(
                "UPDATE hands SET summary_json = ? WHERE hand_id = ?",
                (json.dumps(summary, ensure_ascii=False), hand_id),
            )

    def get_hand_step_reasons(self, hand_id: str) -> list[dict[str, Any]]:
        with self._conn() as conn:
            row = conn.execute("SELECT summary_json FROM hands WHERE hand_id = ?", (hand_id,)).fetchone()
        if not row:
            return []
        summary = json.loads(row["summary_json"])
        reasons = summary.get("step_reasons")
        return reasons if isinstance(reasons, list) else []

    # ------------------------------------------------------------------
    # M3 Preflop Sticker Atlas & Branch Queries (no new tables)
    # ------------------------------------------------------------------

    def get_preflop_stickers(self, user_id: str) -> dict[str, dict[str, str]]:
        if not self.get_user(user_id):
            raise KeyError(f"Unknown user: {user_id}")
        raw = self.get_setting(f"preflop_stickers:{user_id}", {})
        return raw if isinstance(raw, dict) else {}

    def set_preflop_sticker(
        self, user_id: str, combo: str, sticker: str, note: str = ""
    ) -> dict[str, dict[str, str]]:
        from threeseats.roster.drills import STICKER_TYPES, VALID_COMBOS

        if not self.get_user(user_id):
            raise KeyError(f"Unknown user: {user_id}")
        if combo not in VALID_COMBOS:
            raise ValueError(f"无效的起手牌组合：{combo}")
        clean_sticker = (sticker or "").strip()
        if clean_sticker and clean_sticker not in STICKER_TYPES:
            raise ValueError(f"无效的贴纸类型：{clean_sticker}")
        clean_note = (note or "").strip()[:30]

        current = dict(self.get_preflop_stickers(user_id))
        if not clean_sticker and not clean_note:
            current.pop(combo, None)
        else:
            current[combo] = {"sticker": clean_sticker, "note": clean_note}
        self.set_setting(f"preflop_stickers:{user_id}", current)
        return current

    def list_hand_branches(self, parent_hand_id: str) -> list[dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT hand_id, session_id, started_at, level, branch_parent_id, summary_json, tags_json, notes_json "
                "FROM hands WHERE branch_parent_id = ? ORDER BY started_at DESC",
                (parent_hand_id,),
            ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            out.append(
                {
                    "hand_id": r["hand_id"],
                    "session_id": r["session_id"],
                    "started_at": r["started_at"],
                    "level": r["level"],
                    "branch_parent_id": r["branch_parent_id"],
                    "summary": json.loads(r["summary_json"]),
                    "tags": json.loads(r["tags_json"]),
                    "notes": json.loads(r["notes_json"]),
                }
            )
        return out

    # ------------------------------------------------------------------
    # Per-User 1-on-1 Coach Consultation Chat History
    # ------------------------------------------------------------------

    def list_coach_messages(self, user_id: str, *, limit: int = 30) -> list[dict[str, Any]]:
        if not self.get_user(user_id):
            raise KeyError(f"Unknown user: {user_id}")
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT id, user_id, coach_id, role, content, provider_used, context_ref, created_at "
                "FROM coach_chats WHERE user_id = ? ORDER BY id DESC LIMIT ?",
                (user_id, max(1, limit)),
            ).fetchall()
        # Return chronological order (oldest -> newest)
        return [dict(r) for r in reversed(rows)]

    def append_coach_message(
        self,
        user_id: str,
        coach_id: str,
        role: str,
        content: str,
        *,
        provider_used: str = "",
        context_ref: str = "",
    ) -> dict[str, Any]:
        if role not in ("user", "assistant"):
            raise ValueError(f"Invalid chat role: {role}")
        now_ts = int(time.time())
        clean = (content or "").strip()
        with self._conn() as conn:
            cur = conn.execute(
                """
                INSERT INTO coach_chats(user_id, coach_id, role, content, provider_used, context_ref, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (user_id, coach_id, role, clean, provider_used, context_ref, now_ts),
            )
            msg_id = int(cur.lastrowid or 0)
        return {
            "id": msg_id,
            "user_id": user_id,
            "coach_id": coach_id,
            "role": role,
            "content": clean,
            "provider_used": provider_used,
            "context_ref": context_ref,
            "created_at": now_ts,
        }

    def clear_coach_messages(self, user_id: str) -> None:
        with self._conn() as conn:
            conn.execute("DELETE FROM coach_chats WHERE user_id = ?", (user_id,))
