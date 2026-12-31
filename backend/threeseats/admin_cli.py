"""Local-only admin CLI (`threeseats-admin`) for Hermes + Feishu remote parental management."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import httpx

from threeseats.config import Settings
from threeseats.db.store import GuardrailConfig, ThreeSeatsStore


def _notify_running_server(cfg: Settings) -> None:
    try:
        with httpx.Client(timeout=2.0, trust_env=False) as client:
            client.post(f"http://127.0.0.1:{cfg.port}/api/internal/reload-guardrails")
    except Exception:  # noqa: BLE001
        pass


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="threeseats-admin", description="ThreeSeats local parental admin CLI")
    parser.add_argument("--data-dir", type=Path, default=None, help="Override data directory")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("status", help="Show family members' play usage, guardrails, and pending requests")

    p_grant = sub.add_parser("grant", help="Grant temporary daily bonus minutes & hands")
    p_grant.add_argument("--user", required=True, help="Member user_id (e.g. kid1, kid2)")
    p_grant.add_argument("--minutes", type=int, default=15)
    p_grant.add_argument("--hands", type=int, default=15)

    p_limit = sub.add_parser("set-limit", help="Update daily anti-addiction limits for a member")
    p_limit.add_argument("--user", required=True)
    p_limit.add_argument("--weekday-minutes", type=int, default=None)
    p_limit.add_argument("--weekend-minutes", type=int, default=None)
    p_limit.add_argument("--daily-hands", type=int, default=None)
    p_limit.add_argument("--curfew-start", type=int, default=None)
    p_limit.add_argument("--curfew-end", type=int, default=None)

    p_level = sub.add_parser("set-level", help="Update learning level (1-4) for a member")
    p_level.add_argument("--user", required=True)
    p_level.add_argument("--level", type=int, required=True, choices=[1, 2, 3, 4])

    p_unlock = sub.add_parser("unlock", help="Unlock a coach or sparring bot for a member")
    p_unlock.add_argument("--user", required=True)
    p_unlock.add_argument("--character", required=True)

    args = parser.parse_args(argv)
    cfg = Settings.from_env(data_dir=args.data_dir)
    store = ThreeSeatsStore(cfg)

    if args.cmd == "status":
        out = {
            "members": [
                {
                    "id": u["id"],
                    "name": u["name"],
                    "role": u["role"],
                    "level": u["level"],
                    "beans": u["beans"],
                    "usage": store.evaluate_guardrails(u["id"]).model_dump(),
                }
                for u in store.list_users()
            ],
            "pending_requests": store.list_requests(status="pending"),
        }
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "grant":
        ev = store.grant_daily_bonus(args.user, minutes=args.minutes, hands=args.hands, actor="hermes_cli")
        _notify_running_server(cfg)
        print(json.dumps({"ok": True, "user": args.user, "guardrails": ev.model_dump()}, ensure_ascii=False))
        return 0

    if args.cmd == "set-limit":
        cur = store.get_guardrails(args.user)
        updated = GuardrailConfig(
            enabled=cur.enabled,
            weekday_minutes=args.weekday_minutes if args.weekday_minutes is not None else cur.weekday_minutes,
            weekend_minutes=args.weekend_minutes if args.weekend_minutes is not None else cur.weekend_minutes,
            daily_hands=args.daily_hands if args.daily_hands is not None else cur.daily_hands,
            curfew_start_hour=args.curfew_start if args.curfew_start is not None else cur.curfew_start_hour,
            curfew_end_hour=args.curfew_end if args.curfew_end is not None else cur.curfew_end_hour,
            continuous_minutes_before_rest=cur.continuous_minutes_before_rest,
            rest_minutes=cur.rest_minutes,
        )
        store.set_guardrails(args.user, updated, actor="hermes_cli")
        _notify_running_server(cfg)
        print(json.dumps({"ok": True, "user": args.user, "config": updated.model_dump()}, ensure_ascii=False))
        return 0

    if args.cmd == "set-level":
        u = store.update_user_profile(args.user, level=args.level)
        store.record_audit("hermes_cli", "set_level", args.user, {"level": args.level})
        _notify_running_server(cfg)
        print(json.dumps({"ok": True, "user": u}, ensure_ascii=False))
        return 0

    if args.cmd == "unlock":
        u = store.update_user_profile(args.user, unlock_roster_id=args.character)
        store.record_audit("hermes_cli", "unlock_roster", args.user, {"character": args.character})
        _notify_running_server(cfg)
        print(json.dumps({"ok": True, "user": u}, ensure_ascii=False))
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
