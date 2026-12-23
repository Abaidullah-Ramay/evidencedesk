"""Fail if a fresh fixture evaluation differs from the committed report (ignoring timestamps and timings).

uv run evidencedesk eval --split dev --out .runtime/eval-check-dev
uv run python scripts/check_eval_reproducible.py reports/fixture-dev .runtime/eval-check-dev
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

VOLATILE = {"generated_at", "python", "latency_ms_p50", "latency_ms_max", "duration_ms", "latency_ms"}


def _strip(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {k: _strip(v) for k, v in obj.items() if k not in VOLATILE}
    if isinstance(obj, list):
        return [_strip(v) for v in obj]
    return obj


def _load(path: Path) -> tuple[Any, list[Any]]:
    metrics = json.loads((path / "metrics.json").read_text(encoding="utf-8"))
    rows = [json.loads(line) for line in (path / "per_task.jsonl").read_text(encoding="utf-8").splitlines() if line]
    return _strip(metrics), _strip(rows)


def main(committed: str, fresh: str) -> int:
    a, b = _load(Path(committed)), _load(Path(fresh))
    if a != b:
        print(f"evaluation drift: {fresh} does not reproduce {committed}", file=sys.stderr)
        return 1
    print(f"reproduced {committed}")
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    sys.exit(main(sys.argv[1], sys.argv[2]))
