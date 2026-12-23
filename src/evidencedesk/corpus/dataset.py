"""Loading and verifying the generated synthetic dataset.

The generated files live under ``data/generated/`` (git-ignored) and are re-created on demand. ``data/manifest.json``
is committed; a mismatch between a fresh generation and the manifest means the generator changed and the evaluation
labels must be re-baselined deliberately (``evidencedesk seed --update-manifest``).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

from evidencedesk.corpus import generator
from evidencedesk.domain.models import GroundTruthClaim, Passage, ResearchTask, Source, Vendor


class DatasetError(RuntimeError):
    """The dataset is missing, unreadable or does not match the committed manifest."""


@dataclass
class Dataset:
    version: str
    reference_date: date
    content_sha256: str
    vendors: dict[str, Vendor]
    sources: dict[str, Source]
    tasks: dict[str, ResearchTask]
    ground_truth: list[GroundTruthClaim]
    passages: dict[str, Passage] = field(init=False)

    def __post_init__(self) -> None:
        self.passages = {p.id: p for s in self.sources.values() for p in s.passages}

    def vendor_name(self, vendor_id: str) -> str:
        return self.vendors[vendor_id].name


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise DatasetError(f"cannot read {path.name}: {exc}") from exc


def seed(data_dir: Path, *, update_manifest: bool = False) -> dict[str, Any]:
    """Generate the dataset and verify it against (or rewrite) the committed manifest."""
    manifest = generator.generate(data_dir / "generated")
    manifest_path = data_dir / "manifest.json"
    if update_manifest or not manifest_path.exists():
        manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        return manifest
    committed = _read_json(manifest_path)
    if committed.get("content_sha256") != manifest["content_sha256"]:
        raise DatasetError(
            "generated dataset does not match data/manifest.json; if the generator change is intentional run "
            "`evidencedesk seed --update-manifest` and re-run the evaluation"
        )
    return manifest


def load_dataset(data_dir: Path, *, auto_generate: bool = True) -> Dataset:
    """Load the generated dataset, generating it first on a clean checkout."""
    gen = data_dir / "generated"
    if auto_generate and not (gen / "corpus.json").exists():
        seed(data_dir)
    manifest = _read_json(data_dir / "manifest.json") if (data_dir / "manifest.json").exists() else {}
    corpus = _read_json(gen / "corpus.json")
    tasks = _read_json(gen / "tasks.json")
    truth = _read_json(gen / "ground_truth.json")
    try:
        return Dataset(
            version=corpus["dataset_version"],
            reference_date=date.fromisoformat(corpus["reference_date"]),
            content_sha256=manifest.get("content_sha256", "unverified"),
            vendors={v["id"]: Vendor.model_validate(v) for v in corpus["vendors"]},
            sources={s["id"]: Source.model_validate(s) for s in corpus["sources"]},
            tasks={t["id"]: ResearchTask.model_validate(t) for t in tasks["tasks"]},
            ground_truth=[GroundTruthClaim.model_validate(c) for c in truth["claims"]],
        )
    except (KeyError, ValueError) as exc:
        raise DatasetError(f"dataset schema invalid: {exc}") from exc


def verify_dataset(data_dir: Path) -> tuple[bool, str]:
    """Readiness check: generated files exist and hash to the committed manifest (without regenerating)."""
    import hashlib

    manifest_path = data_dir / "manifest.json"
    if not manifest_path.exists():
        return False, "data/manifest.json missing"
    manifest = _read_json(manifest_path)
    digests: dict[str, str] = {}
    for name in manifest.get("files", {}):
        path = data_dir / "generated" / name
        if not path.exists():
            return False, f"data/generated/{name} missing (run `evidencedesk seed`)"
        digests[name] = hashlib.sha256(path.read_bytes()).hexdigest()
    content = hashlib.sha256("".join(f"{k}:{digests[k]}" for k in sorted(digests)).encode()).hexdigest()
    if content != manifest.get("content_sha256"):
        return False, "generated dataset hash does not match manifest"
    return True, f"{manifest['dataset_version']} ({content[:12]})"
