"""Hard output guard blocking direct-play orders, untranslated L1/L2 jargon, and overlength text."""

from __future__ import annotations

import json
import re
from typing import Any

from threeseats.roster.glossary import GlossaryGuard

from .models import KidRecap

_DIRECT_PLAY_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"建议(你)?(直接|立刻|马上)?(跟注|弃牌|扔牌|全下|加注|过牌|all[- ]?in)", re.IGNORECASE),
    re.compile(r"你(应该|必须|最好|直接)(去)?(跟注|弃牌|扔牌|全下|加注|all[- ]?in)", re.IGNORECASE),
    re.compile(r"(快|赶紧|直接|立刻)(弃牌|扔牌|跟注|全下|加注)"),
    re.compile(r"一定要(跟|弃|扔|全下|加注)"),
)

_MAX_LENGTH_BY_KIND: dict[str, int] = {
    "bot_line": 22,
    "bad_call_warn": 40,
    "good_fold_praise": 40,
    "micro_goal": 40,
    "ask_coach": 90,
    "highlight_commentary": 90,
}

_NO_DIRECT_PLAY_KINDS: frozenset[str] = frozenset({"ask_coach", "bad_call_warn"})


class CoachOutputGuard:
    """Validate LLM outputs against kid-friendly plain language and Socratic non-spoon-feeding rules."""

    def __init__(self, glossary_guard: GlossaryGuard | None = None) -> None:
        self.glossary_guard = glossary_guard or GlossaryGuard.default()

    def validate_text(
        self,
        text: str,
        *,
        event_kind: str,
        level: int,
        enforce_no_direct_play: bool = False,
        max_len_override: int | None = None,
    ) -> list[str]:
        cleaned = (text or "").strip()
        if not cleaned:
            return ["empty"]

        violations: list[str] = []
        if event_kind in _NO_DIRECT_PLAY_KINDS or enforce_no_direct_play:
            if any(pat.search(cleaned) for pat in _DIRECT_PLAY_PATTERNS):
                violations.append("direct_play_directive")

        jargon_hits = self.glossary_guard.find_violations(cleaned, level=level)
        for term in jargon_hits:
            violations.append(f"untranslated_jargon:{term}")

        max_len = max_len_override if max_len_override is not None else _MAX_LENGTH_BY_KIND.get(event_kind)
        if max_len is not None and len(cleaned) > max_len:
            violations.append(f"too_long:{len(cleaned)}>{max_len}")

        return violations

    @staticmethod
    def parse_json_object(raw: str) -> dict[str, Any] | None:
        text = (raw or "").strip()
        if not text:
            return None
        # Strip optional markdown code fences
        fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL | re.IGNORECASE)
        if fenced:
            text = fenced.group(1).strip()
        try:
            parsed = json.loads(text)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            pass

        # Fallback: extract first balanced-ish JSON object substring
        start = text.find("{")
        end = text.rfind("}")
        if start != -1 and end > start:
            try:
                parsed = json.loads(text[start : end + 1])
                if isinstance(parsed, dict):
                    return parsed
            except json.JSONDecodeError:
                return None
        return None

    def validate_kid_recap(self, raw: str, *, level: int) -> tuple[KidRecap | None, list[str]]:
        data = self.parse_json_object(raw)
        if not data:
            return None, ["invalid_json"]

        verdict = str(data.get("verdict") or "").strip()
        question = str(data.get("question") or "").strip()
        violations: list[str] = []

        if not verdict:
            violations.append("empty:verdict")
        elif len(verdict) > 30:
            violations.append(f"too_long:verdict:{len(verdict)}>30")

        if not question:
            violations.append("empty:question")
        elif len(question) > 35:
            violations.append(f"too_long:question:{len(question)}>35")

        for term in self.glossary_guard.find_violations(f"{verdict} {question}", level=level):
            violations.append(f"untranslated_jargon:{term}")

        if violations:
            return None, violations
        return KidRecap(verdict=verdict, question=question), []
