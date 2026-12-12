"""Shared test fixtures."""

from pathlib import Path

import pytest

import commands_handler
from predictions_manager import PredictionsManager


@pytest.fixture(autouse=True)
def isolated_predictions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keeps tests from scoring or clearing the real data/predictions.json."""
    monkeypatch.setattr(
        commands_handler,
        "PREDICTIONS_MANAGER",
        PredictionsManager(storage_path=tmp_path / "predictions.json"),
    )
