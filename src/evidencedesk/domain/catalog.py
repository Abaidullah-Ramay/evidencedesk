"""Catalogue of comparison criteria (attributes) researchers may be asked to establish.

Research scope is always expressed in terms of these attribute keys; free-text questions are mapped onto them. This
keeps planning, extraction, critique and evaluation on one shared, checkable vocabulary.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class ValueKind(StrEnum):
    MONEY = "money"  # USD
    PERCENT = "percent"
    NUMBER = "number"
    ENUM = "enum"
    BOOL = "bool"


class Dimension(StrEnum):
    SECURITY = "security"
    LIMITS = "limits"
    SUPPORT = "support"
    PRICING = "pricing"


DIMENSION_LABELS: dict[Dimension, str] = {
    Dimension.SECURITY: "Security & compliance",
    Dimension.LIMITS: "Limits & scale",
    Dimension.SUPPORT: "Support & reliability",
    Dimension.PRICING: "Pricing & TCO",
}


@dataclass(frozen=True)
class Attribute:
    """One comparison criterion.

    ``query_terms`` drive first-pass searches; ``alt_terms`` are the synonyms the critic asks for when first-pass
    evidence is missing, weak or stale. ``stale_after_days`` is the maximum age (relative to the scenario reference
    date) of the newest supporting evidence before the critic looks for a newer official source; prices use 180 days.
    """

    key: str
    label: str
    dimension: Dimension
    kind: ValueKind
    unit: str
    query_terms: str
    alt_terms: str
    enum_values: tuple[str, ...] = ()
    # Product facts change through release notes; 270 days was chosen on the dev split (a superseded SSO tier and
    # file-size limit were otherwise missed) and is applied uniformly, never per task.
    stale_after_days: int = 270


ATTRIBUTES: dict[str, Attribute] = {
    a.key: a
    for a in (
        Attribute(
            "sso_tier",
            "Lowest plan with SAML SSO",
            Dimension.SECURITY,
            ValueKind.ENUM,
            "plan",
            "SAML single sign-on SSO plan",
            "SAML SSO available plan tier",
            enum_values=("Team", "Business", "Enterprise"),
        ),
        Attribute(
            "audit_cert",
            "Security attestation",
            Dimension.SECURITY,
            ValueKind.ENUM,
            "",
            "SOC 2 ISO 27001 attestation audit",
            "audit report completed certification",
            enum_values=("SOC 2 Type I", "SOC 2 Type II", "ISO 27001"),
        ),
        Attribute(
            "eu_residency",
            "EU data residency",
            Dimension.SECURITY,
            ValueKind.BOOL,
            "",
            "EU data residency hosting regions",
            "customer content hosted regions",
        ),
        Attribute(
            "storage_per_user_gb",
            "Storage per user",
            Dimension.LIMITS,
            ValueKind.NUMBER,
            "GB",
            "storage GB per user",
            "storage allowance TB per user",
        ),
        Attribute(
            "max_file_size_gb",
            "Max file size",
            Dimension.LIMITS,
            ValueKind.NUMBER,
            "GB",
            "maximum upload file size GB",
            "raised maximum file size limit",
        ),
        Attribute(
            "api_rate_limit_rpm",
            "API rate limit",
            Dimension.LIMITS,
            ValueKind.NUMBER,
            "req/min",
            "API rate limit requests per minute",
            "public API allows requests per minute",
        ),
        Attribute(
            "uptime_sla_pct",
            "Uptime SLA",
            Dimension.SUPPORT,
            ValueKind.PERCENT,
            "%",
            "monthly uptime commitment SLA",
            "uptime service credits",
        ),
        Attribute(
            "p1_response_hours",
            "P1 first response",
            Dimension.SUPPORT,
            ValueKind.NUMBER,
            "h",
            "P1 priority incident first response",
            "Severity-1 cases acknowledged engineer",
        ),
        Attribute(
            "support_hours",
            "Support coverage",
            Dimension.SUPPORT,
            ValueKind.ENUM,
            "",
            "support hours 24/7 staffed",
            "support available hours days week",
            enum_values=("24x7", "extended", "business_hours"),
        ),
        Attribute(
            "price_business_usd",
            "Business list price",
            Dimension.PRICING,
            ValueKind.MONEY,
            "USD/user/mo",
            "Business plan list price per user per month",
            "pricing sheet Business tier price",
            stale_after_days=180,
        ),
        Attribute(
            "annual_discount_pct",
            "Annual billing discount",
            Dimension.PRICING,
            ValueKind.PERCENT,
            "%",
            "annual billing discount",
            "pay annually save",
            stale_after_days=180,
        ),
        Attribute(
            "onboarding_fee_usd",
            "Onboarding fee",
            Dimension.PRICING,
            ValueKind.MONEY,
            "USD one-time",
            "onboarding fee",
            "one-time onboarding fee charged",
            stale_after_days=180,
        ),
    )
}


def attributes_for(dimension: Dimension) -> list[str]:
    return [a.key for a in ATTRIBUTES.values() if a.dimension == dimension]


def label_in_sentence(key: str) -> str:
    """Criterion label for use mid-sentence: lowercase ordinary words but keep acronyms (SAML SSO, EU, API, P1)."""
    return " ".join(
        w if any(c.isupper() for c in w[1:]) or w.isupper() or w[:1].isdigit() else w.lower()
        for w in ATTRIBUTES[key].label.split()
    )


def cell_key(vendor_id: str, attribute: str) -> str:
    """Stable identifier for one vendor × attribute cell of the comparison matrix."""
    return f"{vendor_id}.{attribute}"
