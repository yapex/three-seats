"""Optional pluggable notification bridge (none | webhook | hermes send)."""

from __future__ import annotations

import asyncio
import logging
import shutil

import httpx

from threeseats.config import Settings

logger = logging.getLogger(__name__)


async def send_parent_notification(settings: Settings, message: str) -> bool:
    """Fire-and-forget notification to parent via configured provider; never blocks gameplay."""
    provider = (settings.notify_provider or "none").strip().lower()
    if provider == "none":
        return False

    if provider == "hermes":
        hermes_bin = shutil.which("hermes")
        if not hermes_bin:
            logger.warning("hermes binary not found; skipping notification")
            return False
        try:
            proc = await asyncio.create_subprocess_exec(
                hermes_bin,
                "send",
                "--to",
                settings.notify_target,
                message,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await asyncio.wait_for(proc.wait(), timeout=10.0)
            return proc.returncode == 0
        except Exception as exc:  # noqa: BLE001
            logger.warning("hermes send failed: %s", exc)
            return False

    if provider == "webhook" and settings.notify_webhook_url:
        try:
            async with httpx.AsyncClient(timeout=8.0) as client:
                resp = await client.post(settings.notify_webhook_url, json={"text": message})
                return resp.is_success
        except Exception as exc:  # noqa: BLE001
            logger.warning("webhook notify failed: %s", exc)
            return False

    return False
