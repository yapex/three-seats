"""Tests for launchd socket activation CLI flags and idle auto-exit tracking."""

from __future__ import annotations

import asyncio

from threeseats.server.main import IdleTracker, IdleTrackingASGI, parse_args


def test_parse_args_defaults_and_launchd_flags() -> None:
    default_args = parse_args([])
    assert default_args.host is None
    assert default_args.port is None
    assert default_args.launchd is False
    assert default_args.launchd_socket_name == "Listeners"
    assert default_args.idle_timeout == 0.0

    launchd_args = parse_args(["--launchd", "--launchd-socket-name", "Web", "--idle-timeout", "1800"])
    assert launchd_args.launchd is True
    assert launchd_args.launchd_socket_name == "Web"
    assert launchd_args.idle_timeout == 1800.0


def test_idle_tracker_blocks_while_connection_active() -> None:
    now = [100.0]
    tracker = IdleTracker(clock=lambda: now[0])

    assert tracker.is_idle(0.0) is False
    assert tracker.is_idle(10.0) is False

    now[0] = 111.0
    assert tracker.is_idle(10.0) is True

    tracker.enter()
    now[0] = 200.0
    assert tracker.active_connections == 1
    assert tracker.is_idle(10.0) is False

    tracker.exit()
    assert tracker.active_connections == 0
    assert tracker.is_idle(10.0) is False

    now[0] = 210.0
    assert tracker.is_idle(10.0) is True


def test_idle_tracking_asgi_ignores_lifespan_and_tracks_http_and_ws() -> None:
    now = [0.0]
    tracker = IdleTracker(clock=lambda: now[0])
    seen_active: list[tuple[str, int]] = []

    async def dummy_app(scope, receive, send):
        seen_active.append((scope["type"], tracker.active_connections))
        await receive()
        await send({"type": "dummy.send"})

    wrapped = IdleTrackingASGI(dummy_app, tracker)

    async def _run() -> None:
        async def noop_recv():
            return {"type": "dummy.recv"}

        async def noop_send(_msg):
            return None

        await wrapped({"type": "lifespan"}, noop_recv, noop_send)
        assert tracker.active_connections == 0

        now[0] = 5.0
        await wrapped({"type": "http"}, noop_recv, noop_send)
        assert tracker.active_connections == 0
        assert tracker.seconds_idle() == 0.0

        now[0] = 12.0
        await wrapped({"type": "websocket"}, noop_recv, noop_send)
        assert tracker.active_connections == 0

    asyncio.run(_run())
    assert seen_active == [("lifespan", 0), ("http", 1), ("websocket", 1)]
