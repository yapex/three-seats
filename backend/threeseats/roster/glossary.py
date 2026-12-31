"""Versioned plain-language glossary loader and L1/L2 jargon guard."""

from __future__ import annotations

import json
import re
from pathlib import Path

from .models import GlossaryEntry

_GLOSSARY_PATH = Path(__file__).resolve().parent / "glossary.json"


def load_glossary(path: Path | None = None) -> list[GlossaryEntry]:
    target = path or _GLOSSARY_PATH
    raw = json.loads(target.read_text(encoding="utf-8"))
    return [GlossaryEntry.model_validate(item) for item in raw]


class GlossaryGuard:
    """Detect untranslated advanced poker jargon in coach text for L1/L2 players."""

    def __init__(self, entries: list[GlossaryEntry]) -> None:
        self.entries = entries

    @classmethod
    def default(cls) -> "GlossaryGuard":
        return cls(load_glossary())

    def find_violations(self, text: str, *, level: int) -> list[str]:
        """Return list of forbidden advanced terms appearing in text at the given level."""
        violations: list[str] = []
        for entry in self.entries:
            if entry.min_level <= level:
                continue
            candidates = [entry.en_term, *entry.aliases]
            for term in candidates:
                if not term:
                    continue
                # Word-boundary case-insensitive check for ASCII terms
                pattern = re.compile(rf"(?<![A-Za-z0-9]){re.escape(term)}(?![A-Za-z0-9])", re.IGNORECASE)
                if pattern.search(text):
                    violations.append(term)
                    break
        return violations
