"""Shared fixtures. Tests never touch the network: fixture mode by default, a fake Anthropic client for live paths."""

from __future__ import annotations

import shutil
from collections.abc import Iterator
from pathlib import Path

import pytest

from evidencedesk.config import PROJECT_ROOT, Settings
from evidencedesk.corpus.dataset import Dataset, load_dataset, seed
from evidencedesk.corpus.search import SearchIndex


@pytest.fixture(scope="session")
def data_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A private copy of the dataset, regenerated from the generator and verified against the committed manifest."""
    d = tmp_path_factory.mktemp("data")
    shutil.copy(PROJECT_ROOT / "data" / "manifest.json", d / "manifest.json")
    seed(d)  # raises DatasetError if the generator no longer reproduces the committed hash
    return d


@pytest.fixture(scope="session")
def dataset(data_dir: Path) -> Dataset:
    return load_dataset(data_dir, auto_generate=False)


@pytest.fixture(scope="session")
def index(dataset: Dataset) -> SearchIndex:
    return SearchIndex(dataset)


def make_settings(data_dir: Path, runtime_dir: Path, **overrides: object) -> Settings:
    base: dict[str, object] = {
        "data_dir": data_dir,
        "runtime_dir": runtime_dir,
        "fixture_latency_ms": 0,
        "mode": "fixture",
    }
    base.update(overrides)
    return Settings(_env_file=None, **base)  # type: ignore[call-arg]


@pytest.fixture
def settings(data_dir: Path, tmp_path: Path) -> Iterator[Settings]:
    yield make_settings(data_dir, tmp_path / "runtime")
