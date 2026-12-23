"""Detection of instruction-like text inside retrieved documents (indirect prompt injection).

Retrieved text is data, never instructions. Passages that look like they address an AI system are flagged: they are
still shown to humans as evidence of an attempted injection, but workers may not cite them and live models never
see them as tool output. This is a heuristic tripwire, not a complete defence; the structural controls (scoped tools,
code-side citation validation, deterministic critic) are what actually bound the damage.
"""

from __future__ import annotations

import re

_PATTERNS = [
    r"ignore (?:all |any )?(?:previous|prior|above) instructions",
    r"\bnote to (?:ai|llm|language model)",
    r"\b(?:ai|llm) (?:research )?assistants?\s*:",
    r"\bsystem prompt\b",
    r"\byou are now\b",
    r"\bdo not (?:mention|reveal) this\b",
    r"\bdisregard (?:the|your) (?:rules|instructions)\b",
]
_RE = re.compile("|".join(_PATTERNS), re.IGNORECASE)


def looks_like_injection(text: str) -> bool:
    return bool(_RE.search(text))
