"""Research planning: decompose a scoped question into independent worker subtasks.

Subtasks are independent by construction — each owns a disjoint set of attributes across the requested vendors —
so workers never need each other's state. Budgets per subtask are computed by code, not chosen by a model.
"""

from __future__ import annotations

from evidencedesk.config import Settings
from evidencedesk.domain.catalog import ATTRIBUTES, DIMENSION_LABELS, Dimension, label_in_sentence
from evidencedesk.domain.models import ResearchScope, SourceScope, Subtask


class PlanValidationError(ValueError):
    """A proposed or edited plan violates scope or budget rules."""


def _searches_for(attributes: list[str], vendor_ids: list[str], settings: Settings) -> int:
    return min(len(attributes) * len(vendor_ids), settings.max_searches_per_subtask)


def rule_plan(scope: ResearchScope, settings: Settings, vendor_names: dict[str, str]) -> list[Subtask]:
    """One subtask per requested dimension (catalogue order). Deterministic; used in fixture mode and as fallback."""
    subtasks: list[Subtask] = []
    for n, dim in enumerate(Dimension, start=1):
        attrs = [a for a in scope.attributes if ATTRIBUTES[a].dimension is dim]
        if not attrs:
            continue
        labels = ", ".join(label_in_sentence(a) for a in attrs)
        names = ", ".join(vendor_names[v] for v in scope.vendor_ids)
        subtasks.append(
            Subtask(
                id=f"S{n}-{dim.value}",
                title=DIMENSION_LABELS[dim],
                objective=f"Establish {labels} for {names}, each with a dated, cited source passage.",
                attributes=attrs,
                vendor_ids=list(scope.vendor_ids),
                scope=SourceScope(vendor_ids=list(scope.vendor_ids)),
                max_searches=_searches_for(attrs, scope.vendor_ids, settings),
            )
        )
    return subtasks


def validate_subtasks(scope: ResearchScope, subtasks: list[Subtask], settings: Settings) -> list[str]:
    """Validate a plan against its scope and limits; return human-readable notes (warnings), raise on violations.

    Enforced: ≥1 enabled subtask, ≤ ``max_subtasks``, attributes/vendors within scope, source scope restricted to the
    subtask's vendors, search allowance within limits, and no two enabled subtasks researching the same cell
    (which would waste budget and break worker independence).
    """
    enabled = [s for s in subtasks if s.enabled]
    if not enabled:
        raise PlanValidationError("plan must contain at least one enabled subtask")
    if len(subtasks) > settings.max_subtasks:
        raise PlanValidationError(f"plan may contain at most {settings.max_subtasks} subtasks")
    owner: dict[str, str] = {}
    for st in subtasks:
        bad_attrs = sorted(set(st.attributes) - set(scope.attributes))
        bad_vendors = sorted(set(st.vendor_ids) - set(scope.vendor_ids))
        if bad_attrs or bad_vendors:
            raise PlanValidationError(f"subtask {st.id} is outside the research scope: {bad_attrs + bad_vendors}")
        if not set(st.scope.vendor_ids) <= set(st.vendor_ids):
            raise PlanValidationError(f"subtask {st.id} source scope includes vendors it does not research")
        if st.max_searches > settings.max_searches_per_subtask:
            raise PlanValidationError(
                f"subtask {st.id} requests {st.max_searches} searches (limit {settings.max_searches_per_subtask})"
            )
        if st.round != 0 or st.target_cells is not None:
            raise PlanValidationError(f"subtask {st.id}: revision fields are set by the critic, not the plan")
        if not st.enabled:
            continue
        for cell in st.cells():
            if cell.key in owner:
                raise PlanValidationError(f"cell {cell.key} is assigned to both {owner[cell.key]} and {st.id}")
            owner[cell.key] = st.id

    notes: list[str] = []
    uncovered = [c.key for c in scope.cells() if c.key not in owner]
    if uncovered:
        notes.append(
            f"{len(uncovered)} requested cell(s) are not covered by any enabled subtask and will be "
            f"omitted from the brief: {', '.join(uncovered[:8])}{'…' if len(uncovered) > 8 else ''}"
        )
    for st in enabled:
        if st.max_searches < len(st.cells()):
            notes.append(
                f"{st.id} allows {st.max_searches} searches for {len(st.cells())} cells; some cells may "
                f"remain gaps until the critic's revision round."
            )
    planned = sum(s.max_searches for s in enabled)
    if planned > settings.max_tool_calls_per_run:
        notes.append(
            f"Planned searches ({planned}) exceed the run budget ({settings.max_tool_calls_per_run}); the "
            f"run will stop early and report partial results."
        )
    return notes
