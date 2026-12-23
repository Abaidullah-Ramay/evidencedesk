"""Typed attribute values: parsing from evidence text, equality and display.

The same parser is used by the fixture extractor, by validation of live-model claims (the cited quote must actually
contain the claimed value) and by evaluation. That single source of truth is what makes "citation supports claim"
an objective check instead of a judgement.
"""

from __future__ import annotations

import re

from evidencedesk.domain.catalog import ATTRIBUTES, ValueKind

Value = float | str | bool

_NUM = r"(\d[\d,]*(?:\.\d+)?)"


def _num(text: str) -> float:
    return float(text.replace(",", ""))


def _has(sentence: str, *needles: str) -> bool:
    low = sentence.lower()
    return any(n.lower() in low for n in needles)


def extract_values(attribute: str, sentence: str) -> list[Value]:
    """Return every value for ``attribute`` stated in one sentence (usually zero or one).

    Patterns are deliberately conservative: a sentence must mention the attribute's subject (e.g. "uptime") before a
    number is read as that attribute, which avoids attributing stray numbers.
    """
    s = sentence
    match attribute:
        case "price_business_usd":
            if not _has(s, "business"):
                return []
            return [_num(m) for m in re.findall(r"\$" + _NUM + r"\s*(?:per user per month|/user/month)", s)]
        case "annual_discount_pct":
            if not _has(s, "annual"):
                return []
            return [_num(m) for m in re.findall(_NUM + r"%", s)]
        case "onboarding_fee_usd":
            if not _has(s, "onboarding fee"):
                return []
            if re.search(r"\bno onboarding fee\b", s, re.IGNORECASE):
                return [0.0]
            return [_num(m) for m in re.findall(r"\$" + _NUM, s)]
        case "sso_tier":
            if not _has(s, "sso", "single sign-on"):
                return []
            m = re.search(r"(?:on the|starting with|requires the|from the)\s+(Team|Business|Enterprise)\b", s)
            return [m.group(1)] if m else []
        case "audit_cert":
            if not _has(s, "attestation", "audit", "certif"):
                return []
            out: list[Value] = []
            for m in re.finditer(r"SOC 2 Type (II|I)\b|ISO 27001", s):
                out.append(m.group(0))
            return out
        case "eu_residency":
            if not _has(s, "data residency"):
                return []
            if re.search(r"not (?:offered|available)|US regions only", s, re.IGNORECASE):
                return [False]
            return [True] if "EU" in s else []
        case "storage_per_user_gb":
            vals: list[Value] = []
            for num, unit in re.findall(_NUM + r"\s*(GB|TB)(?: of storage)? per user", s):
                vals.append(_num(num) * (1000.0 if unit == "TB" else 1.0))
            return vals
        case "max_file_size_gb":
            if not _has(s, "file size", "upload size"):
                return []
            return [_num(m) for m in re.findall(_NUM + r"\s*GB", s)]
        case "api_rate_limit_rpm":
            return [_num(m) for m in re.findall(_NUM + r" requests per minute", s)]
        case "uptime_sla_pct":
            if not _has(s, "uptime"):
                return []
            return [_num(m) for m in re.findall(r"(\d{2}(?:\.\d+)?)%", s)]
        case "p1_response_hours":
            if not re.search(r"\bP1\b|Priority-1|Severity-1", s):
                return []
            out_h: list[Value] = []
            for num, unit in re.findall(_NUM + r" (hours?|minutes)", s):
                out_h.append(_num(num) / 60.0 if unit == "minutes" else _num(num))
            return out_h
        case "support_hours":
            if not _has(s, "support"):
                return []
            if "24/7" in s:
                return ["24x7"]
            if _has(s, "extended hours"):
                return ["extended"]
            if _has(s, "business hours"):
                return ["business_hours"]
            return []
    raise KeyError(f"unknown attribute {attribute!r}")


def parse_value(attribute: str, raw: str | float | bool) -> Value | None:
    """Normalize a value reported by a model (e.g. ``"$21"``, ``"15%"``, ``"yes"``) into the attribute's type.

    Returns ``None`` if the raw value cannot be interpreted; callers treat that as an invalid claim.
    """
    attr = ATTRIBUTES[attribute]
    if attr.kind is ValueKind.BOOL:
        if isinstance(raw, bool):
            return raw
        low = str(raw).strip().lower()
        if low in {"yes", "true", "available", "offered"}:
            return True
        if low in {"no", "false", "not available", "not offered"}:
            return False
        return None
    if attr.kind is ValueKind.ENUM:
        text = str(raw).strip()
        norm = text.lower().replace(" ", "").replace("_", "").replace("/", "x").replace("-", "")
        for option in attr.enum_values:
            if option.lower().replace(" ", "").replace("_", "") == norm:
                return option
        if attribute == "support_hours":
            if "24" in norm:
                return "24x7"
            if "extended" in norm:
                return "extended"
            if "business" in norm:
                return "business_hours"
        return None
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int | float):
        return float(raw)
    text = str(raw).strip().lower()
    m = re.search(_NUM, text)
    if not m:
        return None
    number = _num(m.group(1))
    if attribute == "storage_per_user_gb" and "tb" in text:
        number *= 1000.0
    if attribute == "p1_response_hours" and "minute" in text:
        number /= 60.0
    return number


def values_equal(a: Value, b: Value) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        return a is b
    if isinstance(a, float) and isinstance(b, float):
        return abs(a - b) < 1e-6
    return a == b


def quote_supports(attribute: str, quote: str, value: Value) -> bool:
    """True if ``quote`` itself states ``value`` for ``attribute`` (sentence by sentence)."""
    return any(
        values_equal(v, value) for sentence in split_sentences(quote) for v in extract_values(attribute, sentence)
    )


def format_value(attribute: str, value: Value | None) -> str:
    if value is None:
        return "—"
    attr = ATTRIBUTES[attribute]
    if attr.kind is ValueKind.BOOL:
        return "Yes" if value else "No"
    if attr.kind is ValueKind.ENUM:
        return {"24x7": "24/7", "business_hours": "Business hours", "extended": "Extended hours"}.get(
            str(value), str(value)
        )
    assert isinstance(value, float)
    number = f"{value:,.2f}".rstrip("0").rstrip(".")
    if attr.kind is ValueKind.MONEY:
        return f"${number}"
    if attr.kind is ValueKind.PERCENT:
        return f"{number}%"
    if attribute == "p1_response_hours" and value < 1:
        return f"{round(value * 60)} min"
    return f"{number} {attr.unit}".strip()


_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+(?=[A-Z\"'(])")


def split_sentences(text: str) -> list[str]:
    """Split on sentence boundaries without breaking decimals like ``99.9%`` or ``$1,500.``."""
    return [s.strip() for s in _SENTENCE_SPLIT.split(text) if s.strip()]
