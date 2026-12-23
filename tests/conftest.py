import os
import subprocess
import sys
from pathlib import Path

import pytest

# Tests never touch Azure: force the mock speech engine and disable the Agent Framework agents
# unless a test wires its own fake agents.
os.environ["MOCK_MODE"] = "1"
os.environ["FOUNDRY_PROJECT_ENDPOINT"] = ""
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


@pytest.fixture(scope="session")
def sample_video(tmp_path_factory) -> Path:
    """A 7-second test clip (colour bars + tone) generated with ffmpeg."""
    out = tmp_path_factory.mktemp("media") / "sample.mp4"
    subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
         "-f", "lavfi", "-i", "testsrc=size=320x180:rate=15:duration=7",
         "-f", "lavfi", "-i", "sine=frequency=440:duration=7",
         "-shortest", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(out)],
        check=True,
    )
    return out


def pytest_collection_modifyitems(items):
    # Run plain `async def` tests without needing a plugin.
    import asyncio
    import functools
    import inspect

    for item in items:
        fn = getattr(item, "function", None)
        if fn and inspect.iscoroutinefunction(fn):
            @functools.wraps(fn)
            def runner(*args, __fn=fn, **kwargs):
                return asyncio.run(__fn(*args, **kwargs))
            item.obj = runner
