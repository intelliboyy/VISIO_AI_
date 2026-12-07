"""A probe that is cancelled (shutdown, a closed request) must not leave its ffmpeg / ffprobe process behind."""
from __future__ import annotations

import asyncio
import sys

import pytest

from app import probe


@pytest.mark.parametrize("how", ["cancelled", "timeout"])
def test_exec_ends_its_process(monkeypatch, how: str) -> None:
    started: list[asyncio.subprocess.Process] = []
    real = asyncio.create_subprocess_exec

    async def spy(*argv, **kwargs):
        started.append(await real(*argv, **kwargs))
        return started[-1]

    monkeypatch.setattr(probe.asyncio, "create_subprocess_exec", spy)
    sleeper = [sys.executable, "-c", "import time; time.sleep(60)"]

    async def scenario() -> None:
        task = asyncio.create_task(probe._exec(sleeper, timeout=0.3 if how == "timeout" else 60))
        while not started:
            await asyncio.sleep(0.01)
        if how == "cancelled":
            task.cancel()
        with pytest.raises(asyncio.CancelledError if how == "cancelled" else asyncio.TimeoutError):
            await task
        assert started[0].returncode is not None

    asyncio.run(scenario())
