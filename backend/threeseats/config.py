"""Runtime configuration loaded from environment variables (MIT open-source clean)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class Settings:
    host: str = "0.0.0.0"
    port: int = 3890
    data_dir: Path = _REPO_ROOT / "data"
    frontend_dist_dir: Path = _REPO_ROOT / "frontend" / "dist"
    member_1_name: str = "Player1"
    member_2_name: str = "Player2"
    notify_provider: str = "none"  # none | webhook | hermes
    notify_target: str = "feishu"
    notify_webhook_url: str = ""
    coach_hot_provider: str = "local_fallback"
    coach_deep_provider: str = "local_fallback"
    coach_hot_timeout_sec: float = 1.5
    coach_deep_timeout_sec: float = 20.0
    pi_bin: str = "pi"
    pi_hot_model: str = ""
    openai_base_url: str = ""
    openai_api_key: str = ""
    openai_hot_model: str = ""
    openai_deep_model: str = ""
    geminidock_url: str = "http://127.0.0.1:8790/v1/prompts/run"
    geminidock_lane: str = "threeseats_coach"
    public_url: str = ""

    @property
    def db_path(self) -> Path:
        return self.data_dir / "threeseats.sqlite"

    @classmethod
    def from_env(cls, *, data_dir: Path | None = None) -> "Settings":
        env_dir = os.environ.get("THREESEATS_DATA_DIR")
        resolved_dir = data_dir or (Path(env_dir).expanduser().resolve() if env_dir else _REPO_ROOT / "data")
        return cls(
            host=os.environ.get("THREESEATS_HOST", "0.0.0.0"),
            port=int(os.environ.get("THREESEATS_PORT", "3890")),
            data_dir=resolved_dir,
            frontend_dist_dir=_REPO_ROOT / "frontend" / "dist",
            member_1_name=os.environ.get("THREESEATS_MEMBER_1_NAME", "Player1"),
            member_2_name=os.environ.get("THREESEATS_MEMBER_2_NAME", "Player2"),
            notify_provider=os.environ.get("THREESEATS_NOTIFY_PROVIDER", "none"),
            notify_target=os.environ.get("THREESEATS_NOTIFY_TARGET", "feishu"),
            notify_webhook_url=os.environ.get("THREESEATS_NOTIFY_WEBHOOK_URL", ""),
            coach_hot_provider=os.environ.get("THREESEATS_COACH_HOT_PROVIDER", "local_fallback"),
            coach_deep_provider=os.environ.get("THREESEATS_COACH_DEEP_PROVIDER", "local_fallback"),
            coach_hot_timeout_sec=float(os.environ.get("THREESEATS_COACH_HOT_TIMEOUT_SEC", "1.5")),
            coach_deep_timeout_sec=float(os.environ.get("THREESEATS_COACH_DEEP_TIMEOUT_SEC", "20.0")),
            pi_bin=os.environ.get("THREESEATS_PI_BIN", "pi"),
            pi_hot_model=os.environ.get("THREESEATS_PI_HOT_MODEL", ""),
            openai_base_url=os.environ.get("THREESEATS_OPENAI_BASE_URL", ""),
            openai_api_key=os.environ.get("THREESEATS_OPENAI_API_KEY", ""),
            openai_hot_model=os.environ.get("THREESEATS_OPENAI_HOT_MODEL", ""),
            openai_deep_model=os.environ.get("THREESEATS_OPENAI_DEEP_MODEL", ""),
            geminidock_url=os.environ.get("THREESEATS_GEMINIDOCK_URL", "http://127.0.0.1:8790/v1/prompts/run"),
            geminidock_lane=os.environ.get("THREESEATS_GEMINIDOCK_LANE", "threeseats_coach"),
            public_url=os.environ.get("THREESEATS_PUBLIC_URL", "").strip().rstrip("/"),
        )
