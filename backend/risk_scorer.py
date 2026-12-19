"""
Lease Risk Scoring Module

Calculates a comprehensive risk score (0-100) based on lease agreement terms.
Risk score uses weighted factors to assess financial and legal risks.
"""

from typing import Dict, Any, Optional
import math
import re


class LeaseRiskScorer:
    """
    Calculates lease risk score based on extracted lease agreement data.
    
    Risk Factors (weighted):
    - Early Termination Fee (40%) - Highest impact, major financial risk
    - Allowed Mileage (30%) - Significant concern for high-usage drivers
    - Excess Mileage Fee (20%) - Can accumulate quickly
    - Monthly Payment (5%) - Reflects affordability concern
    - Interest Rate (5%) - Cost of money indicator
    
    Score Range: 0-100
    - 0-25: Low Risk (Green)
    - 26-50: Medium Risk (Yellow)
    - 51-75: High Risk (Orange)
    - 76-100: Critical Risk (Red)
    """
    
    # Thresholds for individual risk factors
    # For Allowed Mileage, higher annual allowance = lower risk for the lessee.
    MILEAGE_THRESHOLDS = {
        "low": 15000,      # >= 15k/year = low risk (generous allowance)
        "medium": 12000,   # 12k-14,999/year = medium risk (standard)
        "high": 10000,     # 10k-11,999/year = high risk (tight); < 10k = critical
    }
    
    EXCESS_MILEAGE_FEE_THRESHOLDS = {
        "low": 0.15,       # Less than or equal to $0.15/mile = low risk
        "medium": 0.25,    # $0.15-$0.25/mile = medium risk
        "high": 0.35,      # More than $0.35/mile = critical risk
    }
    
    TERMINATION_FEE_THRESHOLDS = {
        "low": 2000,       # Less than or equal to $2000 = low risk
        "medium": 5000,    # $2000-$5000 = medium risk
        "high": 10000,     # More than $10000 = critical risk
    }
    
    MONTHLY_PAYMENT_THRESHOLDS = {
        "low": 300,        # Less than or equal to $300/month = low risk
        "medium": 500,     # $300-$500/month = medium risk
        "high": 700,       # More than $700/month = critical risk
    }
    
    INTEREST_RATE_THRESHOLDS = {
        "low": 3.0,        # Less than or equal to 3% = low risk
        "medium": 6.0,     # 3%-6% = medium risk
        "high": 10.0,      # More than 10% = critical risk
    }
    
    # Weights for each factor (sum = 1.0)
    FACTOR_WEIGHTS = {
        "termination_fee": 0.40,
        "mileage": 0.30,
        "excess_fee": 0.20,
        "monthly_payment": 0.05,
        "interest_rate": 0.05,
    }

    _MISSING_SENTINELS = {"", "null", "none", "n/a", "na", "unknown", "tbd", "-"}

    # Matches an optional currency symbol, a non-negative integer/decimal (with optional commas),
    # and optional known trailing unit expressions.
    _NUMERIC_WITH_UNITS_RE = re.compile(
        r"""
        ^\s*
        (?:[$€£₹]\s*)?                                  # optional currency symbol
        (\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d+))?            # non-negative number (optional commas & decimals)
        \s*
        (?:
            %                                           # percentage
            | (?:per\s+|/\s*)?(?:month|months|mo|year|years|yr|yrs|mile|miles|mi)
              (?:\s*/\s*(?:year|years|yr|yrs|month|months|mo))?
        )?
        \s*$
        """,
        re.IGNORECASE | re.VERBOSE,
    )

    @classmethod
    def _parse_numeric_value(cls, value: Any) -> Optional[float]:
        """
        Safely parse a non-negative numeric value from various formats.
        Returns None if the value is missing, null, or invalid.
        Preserves explicit zero values as 0.0.
        """
        if value is None or isinstance(value, bool):
            return None

        if isinstance(value, (int, float)):
            numeric = float(value)
            if not math.isfinite(numeric) or numeric < 0:
                return None
            return numeric

        if isinstance(value, str):
            stripped = value.strip()
            if stripped.lower() in cls._MISSING_SENTINELS:
                return None

            match = cls._NUMERIC_WITH_UNITS_RE.match(stripped)
            if not match:
                return None

            int_part = match.group(1).replace(",", "")
            frac_part = match.group(2)
            number_str = f"{int_part}.{frac_part}" if frac_part is not None else int_part
            try:
                numeric = float(number_str)
            except ValueError:
                return None

            if not math.isfinite(numeric) or numeric < 0:
                return None
            return numeric

        return None

    @classmethod
    def _parse_tenure_months(cls, tenure: Any) -> int:
        """
        Parse tenure string/number and return duration in months.
        Handles formats like "36 months", "3 years", "2.5 years", etc.
        Defaults to 36 months if missing or invalid.
        """
        parsed = cls._parse_numeric_value(tenure)
        if parsed is None or parsed <= 0:
            return 36

        if isinstance(tenure, str):
            tenure_str = tenure.lower().strip()
            if "year" in tenure_str or re.search(r"\byrs?\b", tenure_str):
                months = int(round(parsed * 12))
                return months if months > 0 else 36

        months = int(round(parsed))
        return months if months > 0 else 36

    @staticmethod
    def _score_factor(
        actual_value: Optional[float],
        thresholds: Dict[str, float],
        higher_is_better: bool = False,
    ) -> float:
        """
        Score a factor based on thresholds.
        Returns a value 0-100 where lower is lower risk and higher is higher risk.
        Missing/invalid values (None) return 60 to reflect uncertainty risk.
        """
        if actual_value is None:
            return 60

        if higher_is_better:
            if actual_value >= thresholds["low"]:
                return 20  # Low risk (generous allowance)
            elif actual_value >= thresholds["medium"]:
                return 45  # Medium risk (standard allowance)
            elif actual_value >= thresholds["high"]:
                return 70  # High risk (tight allowance)
            else:
                return 95  # Critical risk (very low allowance)

        if actual_value <= thresholds["low"]:
            return 20  # Low risk
        elif actual_value <= thresholds["medium"]:
            return 45  # Medium risk
        elif actual_value <= thresholds["high"]:
            return 70  # High risk
        else:
            return 95  # Critical risk

    @staticmethod
    def _score_to_risk_level(score: float) -> str:
        """Convert overall 0-100 score to risk level label."""
        if score <= 25:
            return "Low"
        elif score <= 50:
            return "Medium"
        elif score <= 75:
            return "High"
        else:
            return "Critical"

    @classmethod
    def calculate_lease_risk(cls, lease_data: Dict[str, Any]) -> Dict[str, Any]:
        """
        Calculate comprehensive lease risk score.
        
        Args:
            lease_data: Extracted lease agreement data (JSON dict)
            
        Returns:
            Dictionary containing:
            - status: "success"
            - risk_score: 0-100 numeric score
            - risk_level: "Low", "Medium", "High", or "Critical"
            - breakdown: Dict with individual factor scores, values, severities, and weights
            - missing_fields: List of critical fields that are missing or invalid
            - notes: Human-readable risk interpretation
        """
        
        # Extract and parse values (None = missing/invalid; 0.0 = explicit zero)
        mileage = cls._parse_numeric_value(lease_data.get("Allowed Mileage"))
        excess_fee = cls._parse_numeric_value(lease_data.get("Excess Mileage Fee"))
        termination_fee = cls._parse_numeric_value(lease_data.get("Early Termination Fee"))
        monthly_payment = cls._parse_numeric_value(lease_data.get("Monthly Payment"))
        interest_rate = cls._parse_numeric_value(lease_data.get("Interest Rate"))
        tenure = cls._parse_tenure_months(lease_data.get("Tenure"))
        
        # Check for missing or unparseable critical fields
        missing_fields = []
        if mileage is None:
            missing_fields.append("Allowed Mileage")
        if termination_fee is None:
            missing_fields.append("Early Termination Fee")
        if monthly_payment is None:
            missing_fields.append("Monthly Payment")
        
        # Adjust mileage to annual allowance using tenure
        annual_mileage: Optional[float]
        if mileage is not None:
            annual_mileage = mileage / (tenure / 12)
        else:
            annual_mileage = None
        
        # Score individual factors
        mileage_score = cls._score_factor(
            annual_mileage,
            cls.MILEAGE_THRESHOLDS,
            higher_is_better=True,
        )
        excess_fee_score = cls._score_factor(
            excess_fee,
            cls.EXCESS_MILEAGE_FEE_THRESHOLDS,
        )
        termination_fee_score = cls._score_factor(
            termination_fee,
            cls.TERMINATION_FEE_THRESHOLDS,
        )
        monthly_payment_score = cls._score_factor(
            monthly_payment,
            cls.MONTHLY_PAYMENT_THRESHOLDS,
        )
        interest_rate_score = cls._score_factor(
            interest_rate,
            cls.INTEREST_RATE_THRESHOLDS,
        )
        
        # Calculate weighted overall score
        overall_score = (
            termination_fee_score * cls.FACTOR_WEIGHTS["termination_fee"] +
            mileage_score * cls.FACTOR_WEIGHTS["mileage"] +
            excess_fee_score * cls.FACTOR_WEIGHTS["excess_fee"] +
            monthly_payment_score * cls.FACTOR_WEIGHTS["monthly_payment"] +
            interest_rate_score * cls.FACTOR_WEIGHTS["interest_rate"]
        )
        
        # Penalize for missing critical fields
        if missing_fields:
            overall_score += len(missing_fields) * 5
        
        # Cap at 100 and normalize to int
        overall_score_int = int(min(100, overall_score))
        risk_level = cls._score_to_risk_level(overall_score_int)
        
        # Build breakdown (explicitly distinguishing missing from zero)
        breakdown = {
            "Early Termination Fee": {
                "score": int(termination_fee_score),
                "value": f"${termination_fee:,.0f}" if termination_fee is not None else "Not specified",
                "severity": "Missing" if termination_fee is None else cls._score_to_severity(termination_fee_score),
                "weight": "40%"
            },
            "Allowed Mileage": {
                "score": int(mileage_score),
                "value": f"{annual_mileage:,.0f} mi/year" if annual_mileage is not None else "Not specified",
                "severity": "Missing" if annual_mileage is None else cls._score_to_severity(mileage_score),
                "weight": "30%"
            },
            "Excess Mileage Fee": {
                "score": int(excess_fee_score),
                "value": f"${excess_fee:.2f}/mile" if excess_fee is not None else "Not specified",
                "severity": "Missing" if excess_fee is None else cls._score_to_severity(excess_fee_score),
                "weight": "20%"
            },
            "Monthly Payment": {
                "score": int(monthly_payment_score),
                "value": f"${monthly_payment:,.0f}" if monthly_payment is not None else "Not specified",
                "severity": "Missing" if monthly_payment is None else cls._score_to_severity(monthly_payment_score),
                "weight": "5%"
            },
            "Interest Rate": {
                "score": int(interest_rate_score),
                "value": f"{interest_rate:.2f}%" if interest_rate is not None else "Not specified",
                "severity": "Missing" if interest_rate is None else cls._score_to_severity(interest_rate_score),
                "weight": "5%"
            },
        }
        
        return {
            "status": "success",
            "risk_score": overall_score_int,
            "risk_level": risk_level,
            "breakdown": breakdown,
            "missing_fields": missing_fields,
            "notes": cls._generate_risk_notes(overall_score_int, breakdown, missing_fields)
        }
    
    @staticmethod
    def _score_to_severity(score: float) -> str:
        """Convert numeric score to severity label."""
        if score <= 25:
            return "Low"
        elif score <= 50:
            return "Medium"
        elif score <= 75:
            return "High"
        else:
            return "Critical"
    
    @staticmethod
    def _generate_risk_notes(overall_score: int, breakdown: Dict, missing_fields: list) -> str:
        """Generate human-readable risk interpretation."""
        
        notes = []
        
        if overall_score <= 25:
            notes.append("✓ Low Risk - This lease appears to have favorable terms.")
        elif overall_score <= 50:
            notes.append("⚠ Medium Risk - This lease is moderately risky. Review highlighted factors before committing.")
        elif overall_score <= 75:
            notes.append("⚠ High Risk - This lease carries significant risk. Carefully negotiate the highlighted terms.")
        else:
            notes.append("⚠ Critical Risk - This lease is very risky. Consider negotiating major terms or walking away.")
        
        # Add specific warnings only for present (non-missing) numerical values
        warnings = []

        termination = breakdown["Early Termination Fee"]
        if termination["severity"] != "Missing":
            if termination["score"] > 75:
                warnings.append("High early termination fee - Breaking the lease will be very expensive")
            elif termination["score"] > 50:
                warnings.append("High early termination fee - Be cautious about breaking the lease early")

        mileage = breakdown["Allowed Mileage"]
        if mileage["severity"] != "Missing":
            if mileage["score"] > 75:
                warnings.append("Very low mileage allowance - Risky if you drive more than expected")
            elif mileage["score"] > 50:
                warnings.append("Limited mileage allowance - Track your driving to avoid overage penalties")

        excess_fee = breakdown["Excess Mileage Fee"]
        if excess_fee["severity"] != "Missing":
            if excess_fee["score"] > 75:
                warnings.append("Very high per-mile overage charges - Excess mileage will be very costly")
            elif excess_fee["score"] > 50:
                warnings.append("Significant per-mile overage charges - Manage mileage carefully")

        monthly_payment = breakdown["Monthly Payment"]
        if monthly_payment["severity"] != "Missing" and monthly_payment["score"] > 50:
            warnings.append("High monthly payment - Ensure it fits your budget comfortably")

        interest_rate = breakdown["Interest Rate"]
        if interest_rate["severity"] != "Missing" and interest_rate["score"] > 50:
            warnings.append("High interest rate - Financing cost is above typical lease rates")

        if missing_fields:
            warnings.append(f"Missing critical terms: {', '.join(missing_fields)} - Get clarification before signing")

        other_missing = [
            name
            for name, details in breakdown.items()
            if details["severity"] == "Missing" and name not in missing_fields
        ]
        if other_missing:
            warnings.append(f"Missing information: {', '.join(other_missing)} - Verify these terms before signing")
        
        if not warnings:
            warnings.append("✓ No major red flags detected in this lease's key terms")
        
        notes.extend(warnings)
        
        # Join with newlines for display
        return "\n".join(notes)
