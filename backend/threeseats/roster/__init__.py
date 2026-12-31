"""Hireable coach & sparring bot roster, plain-language glossary, and deterministic bot AI."""

from .bot_ai import BotDecision, decide_bot_action
from .catalog import get_character, list_roster
from .drills import (
    RANKS,
    STICKER_TYPES,
    VALID_COMBOS,
    build_preflop_atlas,
    combo_strength_tier,
    hole_cards_to_combo,
    resolve_tournament_level,
    run_branch_simulation,
)
from .glossary import GlossaryGuard, load_glossary
from .models import BotPolicy, DrillTemplate, GlossaryEntry, RosterCharacter

__all__ = [
    "BotDecision",
    "BotPolicy",
    "DrillTemplate",
    "GlossaryEntry",
    "GlossaryGuard",
    "RANKS",
    "RosterCharacter",
    "STICKER_TYPES",
    "VALID_COMBOS",
    "build_preflop_atlas",
    "combo_strength_tier",
    "decide_bot_action",
    "get_character",
    "hole_cards_to_combo",
    "list_roster",
    "load_glossary",
    "resolve_tournament_level",
    "run_branch_simulation",
]
