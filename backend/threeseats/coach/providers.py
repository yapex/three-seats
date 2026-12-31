"""Pluggable coach providers: local_fallback, geminidock (FIFO loopback), pi_rpc, openai_compat."""

from __future__ import annotations

import asyncio
import contextlib
import json
import secrets
import urllib.parse
from abc import ABC, abstractmethod
from typing import Any

import httpx


class ProviderError(RuntimeError):
    """Raised when an AI coach provider fails or returns invalid output."""


class ProviderTimeoutError(ProviderError):
    """Raised when an AI coach provider exceeds its hard latency budget."""


class BaseCoachProvider(ABC):
    name: str

    @abstractmethod
    async def generate(
        self,
        *,
        system: str,
        prompt: str,
        timeout_sec: float,
        history: list[dict[str, str]] | None = None,
    ) -> str:
        """Generate a text reply within timeout_sec."""

    async def close(self) -> None:
        return None


class LocalFallbackProvider(BaseCoachProvider):
    name = "local_fallback"

    async def generate(
        self,
        *,
        system: str,
        prompt: str,
        timeout_sec: float,
        history: list[dict[str, str]] | None = None,
    ) -> str:
        raise ProviderError("local_fallback defers directly to deterministic text")


def _sanitize_history(history: list[dict[str, str]] | None) -> list[dict[str, str]]:
    clean: list[dict[str, str]] = []
    if not history:
        return clean
    for turn in history:
        if not isinstance(turn, dict):
            continue
        role = str(turn.get("role") or "").strip()
        content = str(turn.get("content") or "").strip()
        if role in ("user", "assistant") and content:
            clean.append({"role": role, "content": content})
    return clean


def _normalize_geminidock_base_url(raw_url: str) -> str:
    clean = (raw_url or "http://127.0.0.1:8790").strip().rstrip("/")
    suffix = "/v1/prompts/run"
    if clean.endswith(suffix):
        clean = clean[: -len(suffix)].rstrip("/")
    return clean


class GeminiDockProvider(BaseCoachProvider):
    """Loopback-only serialized FIFO client for local geminidockd `/v1/prompts/run`."""

    name = "geminidock"

    def __init__(
        self,
        url: str = "http://127.0.0.1:8790/v1/prompts/run",
        lane: str = "threeseats_coach",
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.base_url = _normalize_geminidock_base_url(url)
        self.lane = lane or "threeseats_coach"
        self._transport = transport
        self._lock = asyncio.Lock()

    async def generate(
        self,
        *,
        system: str,
        prompt: str,
        timeout_sec: float,
        history: list[dict[str, str]] | None = None,
    ) -> str:
        clean_history = _sanitize_history(history)
        payload: dict[str, Any] = {
            "app_id": "threeseats",
            "lane": self.lane,
            "isolation": "lane_reusable",
            "priority": 0,
            "system": (system or "").strip(),
            "prompt": (prompt or "").strip(),
            "history": clean_history,
            "model": "",
            "require_model": False,
            "allow_model_switch": False,
            "timeout_min": max(0.5, round(timeout_sec / 60.0, 2)),
            "max_turns": 8,
            "reserve_sec": 0.0,
            "title": "threeseats-coach",
        }
        timeout = httpx.Timeout(timeout_sec, connect=min(5.0, timeout_sec))

        async with self._lock:
            try:
                # trust_env=False is mandatory so local proxy never intercepts 127.0.0.1:8790
                async with httpx.AsyncClient(
                    base_url=self.base_url,
                    timeout=timeout,
                    trust_env=False,
                    transport=self._transport,
                ) as client:
                    resp = await client.post("/v1/prompts/run", json=payload)
            except httpx.TimeoutException as exc:
                raise ProviderTimeoutError(f"GeminiDock timeout after {timeout_sec:.1f}s") from exc
            except httpx.HTTPError as exc:
                raise ProviderError(f"GeminiDock connection error: {exc}") from exc

        try:
            data = resp.json()
        except ValueError as exc:
            raise ProviderError(f"GeminiDock returned non-JSON ({resp.status_code})") from exc

        if resp.status_code != 200 or not isinstance(data, dict) or data.get("ok") is False:
            err = data.get("error") if isinstance(data, dict) else resp.text[:200]
            raise ProviderError(f"GeminiDock error ({resp.status_code}): {err}")

        reply = str(data.get("reply") or "").strip()
        if not reply:
            raise ProviderError("GeminiDock returned empty reply")
        return reply


class PiRpcProvider(BaseCoachProvider):
    """Persistent `pi --mode rpc --no-tools` subprocess with strict newline JSONL framing."""

    name = "pi_rpc"

    def __init__(
        self,
        pi_bin: str = "pi",
        model: str = "",
        *,
        default_system: str = "你是 ThreeSeats 亲子德州扑克教练助手，只输出简短中文，绝不使用英文术语。",
        command_override: list[str] | None = None,
    ) -> None:
        self.pi_bin = pi_bin or "pi"
        self.model = (model or "").strip()
        self.default_system = default_system
        self._command_override = list(command_override) if command_override else None
        self._proc: asyncio.subprocess.Process | None = None
        self._lock = asyncio.Lock()

    def _build_command(self) -> list[str]:
        if self._command_override is not None:
            return list(self._command_override)
        cmd = [
            self.pi_bin,
            "--mode",
            "rpc",
            "--no-tools",
            "--no-extensions",
            "--no-context-files",
            "--no-session",
            "--system-prompt",
            self.default_system,
        ]
        if self.model:
            cmd.extend(["--model", self.model])
        return cmd

    async def _ensure_started(self) -> asyncio.subprocess.Process:
        if self._proc is not None and self._proc.returncode is None:
            return self._proc
        cmd = self._build_command()
        try:
            self._proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
                limit=1024 * 1024,
            )
        except OSError as exc:
            raise ProviderError(f"Failed to spawn pi RPC ({cmd[0]}): {exc}") from exc
        return self._proc

    async def _reset_proc(self, *, graceful_timeout: float = 0.5) -> None:
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        if proc.stdin is not None and not proc.stdin.is_closing():
            with contextlib.suppress(Exception):
                proc.stdin.close()
        try:
            await asyncio.wait_for(proc.wait(), timeout=graceful_timeout)
        except (asyncio.TimeoutError, Exception):  # noqa: BLE001
            with contextlib.suppress(ProcessLookupError):
                proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), timeout=0.3)
            except (asyncio.TimeoutError, Exception):  # noqa: BLE001
                with contextlib.suppress(ProcessLookupError):
                    proc.kill()

    @staticmethod
    def _extract_assistant_text(evt: dict[str, Any]) -> str | None:
        if evt.get("type") != "message_end":
            return None
        msg = evt.get("message")
        if not isinstance(msg, dict) or msg.get("role") != "assistant":
            return None
        content = msg.get("content")
        if isinstance(content, str):
            return content.strip()
        if isinstance(content, list):
            parts = [
                str(item.get("text") or "")
                for item in content
                if isinstance(item, dict) and item.get("type") == "text"
            ]
            joined = "".join(parts).strip()
            return joined or None
        return None

    async def _read_until_settled(self, proc: asyncio.subprocess.Process) -> str:
        assert proc.stdout is not None
        last_text = ""
        while True:
            # StreamReader.readline splits strictly on b"\n" (safe against U+2028/U+2029)
            raw_line = await proc.stdout.readline()
            if not raw_line:
                raise ProviderError("pi RPC subprocess closed stdout unexpectedly")
            line = raw_line.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            try:
                evt = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(evt, dict):
                continue
            extracted = self._extract_assistant_text(evt)
            if extracted:
                last_text = extracted
            if evt.get("type") == "agent_settled":
                if evt.get("aborted"):
                    raise ProviderError("pi RPC turn was aborted")
                return last_text

    async def generate(
        self,
        *,
        system: str,
        prompt: str,
        timeout_sec: float,
        history: list[dict[str, str]] | None = None,
    ) -> str:
        clean_history = _sanitize_history(history)
        prompt_text = prompt.strip()
        if clean_history:
            hist_lines = [
                f"{'提问者' if h['role'] == 'user' else '教练'}: {h['content']}" for h in clean_history
            ]
            prompt_text = "最近对话记录:\n" + "\n".join(hist_lines) + "\n\n当前提问:\n" + prompt_text
        combined = f"{system.strip()}\n\n{prompt_text}" if system.strip() else prompt_text
        req_id = f"ts_{secrets.token_hex(4)}"
        payload = (
            json.dumps({"id": req_id, "type": "prompt", "message": combined}, ensure_ascii=False) + "\n"
        ).encode("utf-8")

        async with self._lock:
            proc = await self._ensure_started()
            assert proc.stdin is not None
            try:
                proc.stdin.write(payload)
                await proc.stdin.drain()
            except Exception as exc:  # noqa: BLE001
                await self._reset_proc()
                raise ProviderError(f"Failed to write to pi RPC: {exc}") from exc

            try:
                reply = await asyncio.wait_for(self._read_until_settled(proc), timeout=timeout_sec)
            except asyncio.TimeoutError as exc:
                # Best-effort abort and clean reset so next request starts fresh
                with contextlib.suppress(Exception):
                    abort_line = (
                        json.dumps({"id": f"abort_{req_id}", "type": "abort"}) + "\n"
                    ).encode("utf-8")
                    proc.stdin.write(abort_line)
                    await proc.stdin.drain()
                with contextlib.suppress(Exception):
                    assert proc.stdout is not None
                    await asyncio.wait_for(self._read_until_settled(proc), timeout=0.15)
                await self._reset_proc(graceful_timeout=0.1)
                raise ProviderTimeoutError(f"pi RPC timeout after {timeout_sec:.2f}s") from exc
            except ProviderError:
                await self._reset_proc()
                raise

        if not reply:
            raise ProviderError("pi RPC settled without assistant text")
        return reply

    async def close(self) -> None:
        async with self._lock:
            await self._reset_proc()


class OpenAICompatProvider(BaseCoachProvider):
    """Generic OpenAI-compatible chat completions adapter."""

    name = "openai_compat"

    def __init__(
        self,
        base_url: str,
        api_key: str,
        model: str,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.base_url = (base_url or "").strip().rstrip("/")
        self.api_key = (api_key or "").strip()
        self.model = (model or "").strip()
        self._transport = transport

    def _is_loopback(self) -> bool:
        try:
            host = urllib.parse.urlparse(self.base_url).hostname or ""
        except ValueError:
            return False
        return host in ("127.0.0.1", "localhost", "::1")

    async def generate(
        self,
        *,
        system: str,
        prompt: str,
        timeout_sec: float,
        history: list[dict[str, str]] | None = None,
    ) -> str:
        if not self.base_url or not self.model:
            raise ProviderError("openai_compat base_url/model not configured")

        clean_history = _sanitize_history(history)
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        messages: list[dict[str, str]] = [{"role": "system", "content": (system or "").strip()}]
        messages.extend(clean_history)
        messages.append({"role": "user", "content": (prompt or "").strip()})

        payload = {
            "model": self.model,
            "messages": messages,
            "temperature": 0.5,
            "max_tokens": 450 if clean_history else 200,
        }
        timeout = httpx.Timeout(timeout_sec, connect=min(5.0, timeout_sec))
        try:
            async with httpx.AsyncClient(
                timeout=timeout,
                trust_env=not self._is_loopback(),
                transport=self._transport,
            ) as client:
                resp = await client.post(f"{self.base_url}/chat/completions", headers=headers, json=payload)
        except httpx.TimeoutException as exc:
            raise ProviderTimeoutError(f"openai_compat timeout after {timeout_sec:.1f}s") from exc
        except httpx.HTTPError as exc:
            raise ProviderError(f"openai_compat error: {exc}") from exc

        try:
            data = resp.json()
        except ValueError as exc:
            raise ProviderError(f"openai_compat non-JSON ({resp.status_code})") from exc

        if resp.status_code != 200 or not isinstance(data, dict):
            raise ProviderError(f"openai_compat HTTP {resp.status_code}")

        choices = data.get("choices")
        if not isinstance(choices, list) or not choices:
            raise ProviderError("openai_compat returned no choices")
        content = str((choices[0].get("message") or {}).get("content") or "").strip()
        if not content:
            raise ProviderError("openai_compat returned empty content")
        return content
