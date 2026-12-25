"""Tests for the is_demo safety lock refusing live IM connections by default."""

from __future__ import annotations

from pathlib import Path

import pytest

from somebody.cli import main as cli_main
from somebody.runtime.engine import DemoLiveRefusedError, SomebodyEngine


@pytest.mark.asyncio
async def test_demo_data_refuses_live_serve_by_default(demo_data_dir: Path) -> None:
    engine = SomebodyEngine.from_data_dir(demo_data_dir, mock_llm=True)
    assert engine.persona.is_demo is True

    with pytest.raises(DemoLiveRefusedError, match="is_demo: true"):
        await engine.start(allow_demo_live=False, is_live_im=True)

    # Explicit override succeeds (using in-memory adapter here so no network call occurs)
    await engine.start(allow_demo_live=True, is_live_im=True)
    await engine.shutdown(timeout_seconds=1.0)


def test_cli_serve_refuses_demo_data_without_flag(demo_data_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code = cli_main(["serve", "--data-dir", str(demo_data_dir)])
    assert code == 2
    err = capsys.readouterr().err
    assert "is_demo: true" in err
