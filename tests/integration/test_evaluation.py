"""The evaluation harness end to end on a small slice (fixture mode): files written, pipeline beats baseline."""

import asyncio
import json
from pathlib import Path

from evidencedesk.config import Settings
from evidencedesk.corpus.dataset import Dataset
from evidencedesk.evaluation.runner import evaluate
from evidencedesk.evaluation.scoring import ratio


def test_eval_writes_artifacts_and_scores_against_labels(dataset: Dataset, settings: Settings, tmp_path: Path) -> None:
    out = tmp_path / "eval"
    metrics = asyncio.run(evaluate(dataset=dataset, settings=settings, split="dev", out_dir=out, limit=2))
    for name in ("metrics.json", "per_task.jsonl", "report.md"):
        assert (out / name).exists(), name
    assert len(list((out / "briefs").glob("*.md"))) == 2
    saved = json.loads((out / "metrics.json").read_text())
    assert saved["dataset"]["tasks"] == 2 and saved["dataset"]["split"] == "dev" and saved["mode"] == "fixture"

    agent, base = metrics["agent"], metrics["baseline"]
    assert agent["injected_adopted"] == 0 and agent["supported_fraction"] == 1.0
    assert agent["accuracy"] > base["accuracy"]
    assert agent["totals"]["conflicts_acknowledged"] > base["totals"]["conflicts_acknowledged"]
    report = (out / "report.md").read_text()
    assert "fixture" in report.lower() and "baseline" in report.lower()


def test_ratio_is_unknown_without_denominator() -> None:
    assert ratio(0, 0) is None and ratio(1, 4) == 0.25
