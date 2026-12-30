"""Shared test fixtures."""

from pathlib import Path

import pytest

import commands_handler
from models import CUSTOM_ALIASES
from predictions_manager import PredictionsManager


@pytest.fixture(autouse=True)
def isolated_roster():
    """Players and nicknames added by one test must not leak into the next."""
    CUSTOM_ALIASES.clear()
    yield
    CUSTOM_ALIASES.clear()


@pytest.fixture(autouse=True)
def isolated_predictions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keeps tests from scoring or clearing the real data/predictions.json."""
    monkeypatch.setattr(
        commands_handler,
        "PREDICTIONS_MANAGER",
        PredictionsManager(storage_path=tmp_path / "predictions.json"),
    )
