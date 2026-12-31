"""Uvicorn entry point for ThreeSeats server with optional launchd socket activation and idle exit."""

from __future__ import annotations

import argparse
import asyncio
import ctypes
import logging
import socket
import time
from collections.abc import Awaitable, Callable
from typing import Any

import uvicorn

from threeseats.config import Settings
from threeseats.server.app import create_app

logger = logging.getLogger("threeseats.server")


def acquire_launchd_sockets(socket_name: str = "Listeners") -> list[socket.socket]:
    """Acquire pre-bound listening sockets passed by macOS launchd via launch_activate_socket."""
    lib = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
    lib.launch_activate_socket.argtypes = [
        ctypes.c_char_p,
        ctypes.POINTER(ctypes.POINTER(ctypes.c_int)),
        ctypes.POINTER(ctypes.c_size_t),
    ]
    lib.launch_activate_socket.restype = ctypes.c_int

    fds = ctypes.POINTER(ctypes.c_int)()
    count = ctypes.c_size_t()
    rc = lib.launch_activate_socket(socket_name.encode("utf-8"), ctypes.byref(fds), ctypes.byref(count))
    if rc != 0 or count.value == 0:
        raise OSError(rc, f"launch_activate_socket({socket_name!r}) failed with code {rc}")

    try:
        raw_fds = [int(fds[i]) for i in range(count.value)]
    finally:
        lib.free(fds)

    return [socket.socket(fileno=fd) for fd in raw_fds]


class IdleTracker:
    """Tracks active HTTP/WebSocket connections and monotonic idle duration."""

    def __init__(self, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._active_connections = 0
        self._last_activity = clock()

    @property
    def active_connections(self) -> int:
        return self._active_connections

    def touch(self) -> None:
        self._last_activity = self._clock()

    def enter(self) -> None:
        self._active_connections += 1
        self._last_activity = self._clock()

    def exit(self) -> None:
        self._active_connections = max(0, self._active_connections - 1)
        self._last_activity = self._clock()

    def seconds_idle(self) -> float:
        return max(0.0, self._clock() - self._last_activity)

    def is_idle(self, timeout_sec: float) -> bool:
        if timeout_sec <= 0:
            return False
        return self._active_connections == 0 and self.seconds_idle() >= timeout_sec


class IdleTrackingASGI:
    """ASGI wrapper that updates IdleTracker on HTTP and WebSocket traffic (ignoring lifespan)."""

    def __init__(self, app: Callable[..., Awaitable[Any]], tracker: IdleTracker) -> None:
        self.app = app
        self.tracker = tracker

    async def __call__(
        self,
        scope: dict[str, Any],
        receive: Callable[[], Awaitable[dict[str, Any]]],
        send: Callable[[dict[str, Any]], Awaitable[None]],
    ) -> None:
        if scope.get("type") not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return

        self.tracker.enter()

        async def _tracked_receive() -> dict[str, Any]:
            msg = await receive()
            self.tracker.touch()
            return msg

        async def _tracked_send(message: dict[str, Any]) -> None:
            self.tracker.touch()
            await send(message)

        try:
            await self.app(scope, _tracked_receive, _tracked_send)
        finally:
            self.tracker.exit()


class IdleAwareServer(uvicorn.Server):
    """Uvicorn server that exits cleanly after an idle period with zero active connections."""

    def __init__(
        self,
        config: uvicorn.Config,
        *,
        tracker: IdleTracker,
        idle_timeout_sec: float = 0.0,
    ) -> None:
        super().__init__(config)
        self._tracker = tracker
        self._idle_timeout_sec = idle_timeout_sec
        self._idle_task: asyncio.Task[None] | None = None

    async def startup(self, sockets: list[socket.socket] | None = None) -> None:
        await super().startup(sockets=sockets)
        if self._idle_timeout_sec > 0:
            self._idle_task = asyncio.create_task(self._watch_idle())

    async def shutdown(self, sockets: list[socket.socket] | None = None) -> None:
        if self._idle_task is not None:
            self._idle_task.cancel()
            try:
                await self._idle_task
            except asyncio.CancelledError:
                pass
            self._idle_task = None
        await super().shutdown(sockets=sockets)

    async def _watch_idle(self) -> None:
        interval = min(5.0, max(0.1, self._idle_timeout_sec / 4.0))
        while not self.should_exit:
            await asyncio.sleep(interval)
            if self._tracker.is_idle(self._idle_timeout_sec):
                logger.info(
                    "ThreeSeats idle for %.1fs with 0 active connections; exiting cleanly.",
                    self._tracker.seconds_idle(),
                )
                self.should_exit = True
                return


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run ThreeSeats FastAPI server.")
    parser.add_argument("--host", default=None, help="Bind host (defaults to THREESEATS_HOST / 0.0.0.0)")
    parser.add_argument("--port", type=int, default=None, help="Bind port (defaults to THREESEATS_PORT / 3890)")
    parser.add_argument(
        "--launchd",
        action="store_true",
        help="Acquire listening socket(s) from macOS launchd via launch_activate_socket",
    )
    parser.add_argument(
        "--launchd-socket-name",
        default="Listeners",
        help="Socket key name defined in the launchd plist Sockets dict (default: Listeners)",
    )
    parser.add_argument(
        "--idle-timeout",
        type=float,
        default=0.0,
        help="Exit cleanly after N seconds with 0 active HTTP/WS connections; 0 disables (default: 0)",
    )
    return parser.parse_args(argv)


def run(argv: list[str] | None = None) -> None:
    args = parse_args(argv)
    cfg = Settings.from_env()
    host = args.host or cfg.host
    port = args.port if args.port is not None else cfg.port

    app = create_app(settings=cfg)
    tracker = IdleTracker()
    wrapped_app: Any = IdleTrackingASGI(app, tracker) if args.idle_timeout > 0 else app

    config = uvicorn.Config(
        wrapped_app,
        host=host,
        port=port,
        log_level="info",
    )
    server = IdleAwareServer(config, tracker=tracker, idle_timeout_sec=args.idle_timeout)

    sockets = acquire_launchd_sockets(args.launchd_socket_name) if args.launchd else None
    try:
        server.run(sockets=sockets)
    finally:
        if sockets:
            for sock in sockets:
                try:
                    sock.close()
                except OSError:
                    pass


if __name__ == "__main__":
    run()
