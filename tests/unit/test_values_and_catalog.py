import pytest

from evidencedesk.domain.catalog import ATTRIBUTES, label_in_sentence
from evidencedesk.domain.values import extract_values, format_value, parse_value, quote_supports, values_equal


@pytest.mark.parametrize(
    ("attribute", "sentence", "expected"),
    [
        ("sso_tier", "SAML single sign-on requires the Business plan.", ["Business"]),
        (
            "audit_cert",
            "Quillmesh holds a current SOC 2 Type II attestation from an independent auditor.",
            ["SOC 2 Type II"],
        ),
        ("uptime_sla_pct", "Monthly uptime commitment: 99.9% with service credits.", [99.9]),
        ("price_business_usd", "The Business tier is listed at $33/user/month.", [33.0]),
        ("p1_response_hours", "In our experience Scrivora answers P1 tickets within 1 hour.", [1.0]),
    ],
)
def test_extract_values_reads_the_stated_value(attribute: str, sentence: str, expected: list[object]) -> None:
    assert extract_values(attribute, sentence) == expected


def test_extract_values_ignores_unrelated_sentences() -> None:
    assert extract_values("price_business_usd", "Administrators can manage members and groups.") == []
    assert extract_values("uptime_sla_pct", "SAML single sign-on requires the Business plan.") == []


def test_parse_value_normalises_model_strings_and_rejects_nonsense() -> None:
    assert parse_value("price_business_usd", "$33") == 33.0
    assert parse_value("uptime_sla_pct", "99.95%") == 99.95
    assert parse_value("sso_tier", "business") == "Business"
    assert parse_value("sso_tier", "Platinum Ultra") is None
    assert parse_value("price_business_usd", "call sales") is None


def test_values_equal_tolerates_float_noise_only() -> None:
    assert values_equal(99.9, 99.90000001)
    assert not values_equal(99.9, 99.95)
    assert values_equal("Business", "Business")
    assert not values_equal("Business", "Enterprise")


def test_quote_supports_requires_the_value_in_the_quote() -> None:
    quote = "The Business tier is listed at $33/user/month."
    assert quote_supports("price_business_usd", quote, 33.0)
    assert not quote_supports("price_business_usd", quote, 0.0)


def test_format_value_handles_missing() -> None:
    assert format_value("price_business_usd", None) == "—"
    assert "33" in format_value("price_business_usd", 33.0)


def test_label_in_sentence_keeps_acronyms() -> None:
    assert label_in_sentence("api_rate_limit_rpm") == "API rate limit"
    assert label_in_sentence("sso_tier") == "lowest plan with SAML SSO"
    assert label_in_sentence("eu_residency") == "EU data residency"
    assert all(label_in_sentence(k) for k in ATTRIBUTES)
