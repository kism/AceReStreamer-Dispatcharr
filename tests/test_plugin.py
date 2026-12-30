"""Tests for the scheduler and the stream profile."""

import logging
import shlex
import subprocess
from pathlib import Path
from typing import Any

import pytest

from acerestreamer import plugin


def test_schedule_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    """Scrapes at startup, when settings change, and when the interval elapses."""
    # (clock, settings) for each poll
    polls: list[tuple[float, dict[str, Any]]] = [
        (1000, {}),
        (1010, {}),
        (1020, {"remote_settings_url": "http://pytest.internal"}),
        (1030, {"remote_settings_url": "http://pytest.internal"}),
        (1020 + 3600, {"remote_settings_url": "http://pytest.internal"}),
    ]
    scraped_at: list[float] = []
    current = 0

    class StopEvent:
        def is_set(self) -> bool:
            return current >= len(polls)

        def wait(self, _seconds: float) -> None:
            nonlocal current
            current += 1

    monkeypatch.setattr(plugin.time, "monotonic", lambda: polls[current][0])
    context = {
        "logger": logging.getLogger(__name__),
        "get_settings": lambda: polls[current][1],
        "dispatch_scheduled_task": lambda *_: scraped_at.append(polls[current][0]),
    }
    plugin._schedule_loop(context, StopEvent())  # noqa: SLF001  # ty: ignore[invalid-argument-type]

    assert scraped_at == [1000, 1020, 4620]


def test_stream_profile_command(tmp_path: Path) -> None:
    """Sends one null TS packet, then runs ffmpeg with the URL and user agent intact."""
    ffmpeg = tmp_path / "ffmpeg"
    ffmpeg.write_text("#!/bin/sh\nprintf '%s\\n' \"$@\"\n")
    ffmpeg.chmod(0o755)
    values = {"{userAgent}": "UA/1.0 (a b)", "{streamUrl}": "http://pytest.internal/?id=1&pid=$(id)"}
    args = [values.get(arg, arg) for arg in shlex.split(plugin.STREAM_PROFILE_PARAMETERS)]

    output = subprocess.run(  # noqa: S603
        [f"/bin/{plugin.STREAM_PROFILE_COMMAND}", *args],
        env={"PATH": f"{tmp_path}:/usr/bin:/bin"},
        capture_output=True,
        check=True,
    ).stdout

    assert output[:188] == b"\x47\x1f\xff\x10" + b"\xff" * 184
    ffmpeg_args = output[188:].decode().splitlines()
    assert ffmpeg_args[ffmpeg_args.index("-user_agent") + 1] == values["{userAgent}"]
    assert ffmpeg_args[ffmpeg_args.index("-i") + 1] == values["{streamUrl}"]
