"""Dual-track AI coach subsystem with strict output guards and deterministic fallbacks."""

from .guard import CoachOutputGuard
from .models import CoachEventPacket, CoachReply, KidRecap, ParentBrief
from .providers import (
    GeminiDockProvider,
    LocalFallbackProvider,
    OpenAICompatProvider,
    PiRpcProvider,
    ProviderError,
    ProviderTimeoutError,
)
from .service import CoachService

__all__ = [
    "CoachEventPacket",
    "CoachOutputGuard",
    "CoachReply",
    "CoachService",
    "GeminiDockProvider",
    "KidRecap",
    "LocalFallbackProvider",
    "OpenAICompatProvider",
    "ParentBrief",
    "PiRpcProvider",
    "ProviderError",
    "ProviderTimeoutError",
]
