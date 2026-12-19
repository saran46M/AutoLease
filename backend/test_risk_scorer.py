"""
Automated pytest test suite for LeaseRiskScorer.
"""

import pytest
from risk_scorer import LeaseRiskScorer


EXPECTED_TOP_LEVEL_KEYS = {
    "status",
    "risk_score",
    "risk_level",
    "breakdown",
    "missing_fields",
    "notes",
}

EXPECTED_BREAKDOWN_FACTORS = {
    "Early Termination Fee",
    "Allowed Mileage",
    "Excess Mileage Fee",
    "Monthly Payment",
    "Interest Rate",
}

EXPECTED_FACTOR_KEYS = {"score", "value", "severity", "weight"}


def test_low_risk_lease():
    lease = {
        "Agreement Number": "LOW-001",
        "Allowed Mileage": "48000",   # 16,000 mi/year over 36 months
        "Excess Mileage Fee": "0.10",
        "Early Termination Fee": "1500",
        "Monthly Payment": "290",
        "Interest Rate": "2.5",
        "Tenure": "36 months",
    }
    result = LeaseRiskScorer.calculate_lease_risk(lease)
    assert result["status"] == "success"
    assert result["risk_score"] == 20
    assert result["risk_level"] == "Low"
    assert result["missing_fields"] == []
    assert result["breakdown"]["Allowed Mileage"]["score"] == 20
    assert result["breakdown"]["Allowed Mileage"]["value"] == "16,000 mi/year"
    assert "No major red flags" in result["notes"]


def test_medium_risk_lease():
    lease = {
        "Agreement Number": "MED-001",
        "Allowed Mileage": "36000",   # 12,000 mi/year over 36 months
        "Excess Mileage Fee": "0.25",
        "Early Termination Fee": "5000",
        "Monthly Payment": "450",
        "Interest Rate": "4.5",
    }
    result = LeaseRiskScorer.calculate_lease_risk(lease)
    assert result["risk_score"] == 45
    assert result["risk_level"] == "Medium"
    assert result["missing_fields"] == []
    assert result["breakdown"]["Allowed Mileage"]["severity"] == "Medium"


def test_high_risk_lease():
    lease = {
        "Agreement Number": "HIGH-001",
        "Allowed Mileage": "33000",   # 11,000 mi/year over 36 months
        "Excess Mileage Fee": "0.30",
        "Early Termination Fee": "8000",
        "Monthly Payment": "650",
        "Interest Rate": "8.5",
        "Tenure": "3 years",
    }
    result = LeaseRiskScorer.calculate_lease_risk(lease)
    assert result["risk_score"] == 70
    assert result["risk_level"] == "High"
    assert result["missing_fields"] == []
    assert "High early termination fee" in result["notes"]
    assert "Limited mileage allowance" in result["notes"]
    assert "High monthly payment" in result["notes"]
    assert "High interest rate" in result["notes"]


def test_critical_risk_lease():
    lease = {
        "Agreement Number": "CRIT-001",
        "Allowed Mileage": "20000",   # 6,667 mi/year over 36 months
        "Excess Mileage Fee": "0.50",
        "Early Termination Fee": "12000",
        "Monthly Payment": "900",
        "Interest Rate": "12.5",
        "Tenure": "36 months",
    }
    result = LeaseRiskScorer.calculate_lease_risk(lease)
    assert result["risk_score"] == 95
    assert result["risk_level"] == "Critical"
    assert result["missing_fields"] == []
    assert "Very low mileage allowance" in result["notes"]
    assert "Very high per-mile overage charges" in result["notes"]


def test_missing_required_fields_no_misleading_warnings():
    lease = {
        "Agreement Number": "MISS-001",
        "Allowed Mileage": None,
        "Excess Mileage Fee": "0.20",
        "Early Termination Fee": None,
        "Monthly Payment": None,
        "Interest Rate": None,
    }
    result = LeaseRiskScorer.calculate_lease_risk(lease)
    assert result["missing_fields"] == [
        "Allowed Mileage",
        "Early Termination Fee",
        "Monthly Payment",
    ]
    assert result["breakdown"]["Allowed Mileage"]["value"] == "Not specified"
    assert result["breakdown"]["Allowed Mileage"]["severity"] == "Missing"
    assert result["breakdown"]["Early Termination Fee"]["value"] == "Not specified"
    assert result["breakdown"]["Early Termination Fee"]["severity"] == "Missing"
    assert result["breakdown"]["Monthly Payment"]["value"] == "Not specified"
    assert result["breakdown"]["Monthly Payment"]["severity"] == "Missing"
    assert result["breakdown"]["Interest Rate"]["severity"] == "Missing"

    # Must generate clear missing-info warnings, NOT misleading high-value warnings
    assert "Missing critical terms: Allowed Mileage, Early Termination Fee, Monthly Payment" in result["notes"]
    assert "Missing information: Interest Rate" in result["notes"]
    assert "High early termination fee" not in result["notes"]
    assert "High monthly payment" not in result["notes"]
    assert "Limited mileage allowance" not in result["notes"]
    assert "High interest rate" not in result["notes"]


@pytest.mark.parametrize(
    "raw_value,expected",
    [
        ("$450/month", 450.0),
        ("$0.25 per mile", 0.25),
        ("12,000 miles", 12000.0),
        ("$5,000", 5000.0),
        ("4.5%", 4.5),
        ("36 months", 36.0),
        ("3 years", 3.0),
        ("  $1,250.50 / mo  ", 1250.5),
        ("0.30/mi", 0.3),
        ("15,000 mi/year", 15000.0),
        ("$0", 0.0),
        ("0%", 0.0),
        ("0 miles", 0.0),
        (0, 0.0),
        (0.0, 0.0),
    ],
)
def test_numeric_parsing_with_units_and_zero(raw_value, expected):
    assert LeaseRiskScorer._parse_numeric_value(raw_value) == expected


@pytest.mark.parametrize(
    "invalid_value",
    [
        None,
        "",
        "   ",
        "null",
        "N/A",
        "TBD",
        "abc",
        "-500",
        "$-25",
        "12.34.56",
        True,
        False,
        float("nan"),
        float("inf"),
        -10.0,
    ],
)
def test_numeric_parsing_invalid_values_return_none(invalid_value):
    assert LeaseRiskScorer._parse_numeric_value(invalid_value) is None


def test_lease_with_unit_strings_end_to_end():
    lease = {
        "Allowed Mileage": "45,000 miles",   # 15,000 mi/year over 3 years -> Low (20)
        "Excess Mileage Fee": "$0.25 per mile",  # Medium (45)
        "Early Termination Fee": "$5,000",       # Medium (45)
        "Monthly Payment": "$450/month",         # Medium (45)
        "Interest Rate": "4.5%",                 # Medium (45)
        "Tenure": "3 years",                     # 36 months
    }
    result = LeaseRiskScorer.calculate_lease_risk(lease)
    assert result["missing_fields"] == []
    assert result["breakdown"]["Allowed Mileage"]["value"] == "15,000 mi/year"
    assert result["breakdown"]["Allowed Mileage"]["score"] == 20
    assert result["breakdown"]["Excess Mileage Fee"]["value"] == "$0.25/mile"
    assert result["breakdown"]["Early Termination Fee"]["value"] == "$5,000"
    assert result["breakdown"]["Monthly Payment"]["value"] == "$450"
    assert result["breakdown"]["Interest Rate"]["value"] == "4.50%"


def test_mileage_annualization_and_direction():
    base = {
        "Excess Mileage Fee": "0.15",
        "Early Termination Fee": "1500",
        "Monthly Payment": "300",
        "Interest Rate": "3.0",
    }
    # Higher annual mileage -> lower risk score
    high_mileage = {**base, "Allowed Mileage": "48,000 miles", "Tenure": "24 months"}  # 24k/yr
    std_mileage = {**base, "Allowed Mileage": "24,000 miles", "Tenure": "24 months"}   # 12k/yr
    low_mileage = {**base, "Allowed Mileage": "16,000 miles", "Tenure": "24 months"}   # 8k/yr

    res_high = LeaseRiskScorer.calculate_lease_risk(high_mileage)
    res_std = LeaseRiskScorer.calculate_lease_risk(std_mileage)
    res_low = LeaseRiskScorer.calculate_lease_risk(low_mileage)

    assert res_high["breakdown"]["Allowed Mileage"]["value"] == "24,000 mi/year"
    assert res_std["breakdown"]["Allowed Mileage"]["value"] == "12,000 mi/year"
    assert res_low["breakdown"]["Allowed Mileage"]["value"] == "8,000 mi/year"

    assert res_high["breakdown"]["Allowed Mileage"]["score"] == 20
    assert res_std["breakdown"]["Allowed Mileage"]["score"] == 45
    assert res_low["breakdown"]["Allowed Mileage"]["score"] == 95
    assert res_high["risk_score"] < res_std["risk_score"] < res_low["risk_score"]


@pytest.mark.parametrize("bad_tenure", [None, "", "null", "invalid", "0 months", "-12 months"])
def test_missing_or_invalid_tenure_defaults_to_36_months(bad_tenure):
    assert LeaseRiskScorer._parse_tenure_months(bad_tenure) == 36
    lease = {
        "Allowed Mileage": "36,000 miles",
        "Excess Mileage Fee": "0.15",
        "Early Termination Fee": "1500",
        "Monthly Payment": "300",
        "Interest Rate": "3.0",
        "Tenure": bad_tenure,
    }
    result = LeaseRiskScorer.calculate_lease_risk(lease)
    assert result["breakdown"]["Allowed Mileage"]["value"] == "12,000 mi/year"


def test_zero_values_distinguished_from_missing():
    lease = {
        "Allowed Mileage": "0 miles",          # Explicit zero allowance -> Critical (95)
        "Excess Mileage Fee": "$0/mile",       # Explicit $0 fee -> Low (20)
        "Early Termination Fee": "$0",         # Explicit $0 fee -> Low (20)
        "Monthly Payment": "$0/month",         # Explicit $0 payment -> Low (20)
        "Interest Rate": "0%",                 # Explicit 0% APR -> Low (20)
        "Tenure": "36 months",
    }
    result = LeaseRiskScorer.calculate_lease_risk(lease)
    assert result["missing_fields"] == []
    assert result["breakdown"]["Allowed Mileage"]["value"] == "0 mi/year"
    assert result["breakdown"]["Allowed Mileage"]["score"] == 95
    assert result["breakdown"]["Allowed Mileage"]["severity"] == "Critical"
    assert result["breakdown"]["Excess Mileage Fee"]["value"] == "$0.00/mile"
    assert result["breakdown"]["Excess Mileage Fee"]["score"] == 20
    assert result["breakdown"]["Early Termination Fee"]["value"] == "$0"
    assert result["breakdown"]["Early Termination Fee"]["score"] == 20
    assert result["breakdown"]["Monthly Payment"]["value"] == "$0"
    assert result["breakdown"]["Monthly Payment"]["score"] == 20
    assert result["breakdown"]["Interest Rate"]["value"] == "0.00%"
    assert result["breakdown"]["Interest Rate"]["score"] == 20


@pytest.mark.parametrize(
    "score,expected_level",
    [
        (0, "Low"),
        (25, "Low"),
        (26, "Medium"),
        (50, "Medium"),
        (51, "High"),
        (75, "High"),
        (76, "Critical"),
        (100, "Critical"),
    ],
)
def test_risk_level_boundaries(score, expected_level):
    assert LeaseRiskScorer._score_to_risk_level(score) == expected_level


def test_overall_score_capped_at_100():
    # Missing critical fields + worst-case values should cap at 100
    lease = {
        "Allowed Mileage": None,
        "Excess Mileage Fee": "1.00",
        "Early Termination Fee": "50000",
        "Monthly Payment": None,
        "Interest Rate": "25%",
    }
    result = LeaseRiskScorer.calculate_lease_risk(lease)
    assert result["risk_score"] <= 100
    assert isinstance(result["risk_score"], int)


def test_api_compatibility_response_schema():
    lease = {
        "Allowed Mileage": "36000",
        "Excess Mileage Fee": "0.20",
        "Early Termination Fee": "3000",
        "Monthly Payment": "400",
        "Interest Rate": "4.0",
        "Tenure": "36 months",
    }
    result = LeaseRiskScorer.calculate_lease_risk(lease)
    assert set(result.keys()) == EXPECTED_TOP_LEVEL_KEYS
    assert isinstance(result["risk_score"], int)
    assert isinstance(result["risk_level"], str)
    assert isinstance(result["missing_fields"], list)
    assert isinstance(result["notes"], str)
    assert set(result["breakdown"].keys()) == EXPECTED_BREAKDOWN_FACTORS
    for factor_details in result["breakdown"].values():
        assert set(factor_details.keys()) == EXPECTED_FACTOR_KEYS
