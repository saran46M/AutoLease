"""
Pydantic schema for validated AI-extracted car lease fields.

Preserves all 20 legacy field names from backend/main.py plus additional
key financial/vehicle fields (Down Payment, Vehicle Year, Acquisition Fee,
Disposition Fee, Residual Value).

Each extracted field can carry:
- value: parsed/normalized value (or None when missing/invalid)
- raw_value: original value returned by the LLM (if any)
- unit: normalized unit string (e.g., "USD/month", "USD/mile", "miles/year", "months", "percent")
- source_page: 1-indexed page number if matched in extracted pages, else None
- evidence: short excerpt from the source document, else None
- status: "valid" | "missing" | "invalid" | "ambiguous"
"""

from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional, Union
from pydantic import BaseModel, Field

FieldValidationStatus = Literal["valid", "missing", "invalid", "ambiguous"]

# Exact 20 legacy field names requested in backend/main.py
LEGACY_LEASE_FIELDS: List[str] = [
    "Agreement Number",
    "Date of Agreement",
    "Lessor Name",
    "Lessor Contact",
    "Lessee Name",
    "Lessee Contact",
    "Vehicle Brand",
    "Vehicle Model",
    "Vehicle VIN",
    "Lease Amount",
    "Monthly Payment",
    "Interest Rate",
    "Tenure",
    "Allowed Mileage",
    "Excess Mileage Fee",
    "Insurance Requirement",
    "Maintenance Responsibility",
    "Early Termination Fee",
    "Signatures",
    "Notes",
]

# Additional important fields introduced in Stage 1 Task 3
EXTENDED_LEASE_FIELDS: List[str] = [
    "Vehicle Year",
    "Down Payment",
    "Acquisition Fee",
    "Disposition Fee",
    "Residual Value",
]

ALL_LEASE_FIELDS: List[str] = LEGACY_LEASE_FIELDS + EXTENDED_LEASE_FIELDS

# Alias mapping from alternate LLM keys to canonical field names
FIELD_ALIASES: Dict[str, str] = {
    "vehicle make": "Vehicle Brand",
    "make": "Vehicle Brand",
    "brand": "Vehicle Brand",
    "vin": "Vehicle VIN",
    "model": "Vehicle Model",
    "year": "Vehicle Year",
    "model year": "Vehicle Year",
    "apr": "Interest Rate",
    "lease term": "Tenure",
    "term": "Tenure",
    "mileage allowance": "Allowed Mileage",
    "annual mileage": "Allowed Mileage",
    "overage fee": "Excess Mileage Fee",
    "excess mileage charge": "Excess Mileage Fee",
    "termination fee": "Early Termination Fee",
}


class ExtractedField(BaseModel):
    """Validated metadata wrapper for a single extracted lease field."""

    value: Optional[Union[str, int, float]] = None
    raw_value: Optional[Any] = None
    unit: Optional[str] = None
    source_page: Optional[int] = None
    evidence: Optional[str] = None
    status: FieldValidationStatus = "missing"
    notes: Optional[str] = None


class LeaseExtractionSchema(BaseModel):
    """Complete structured and validated representation of an extracted lease."""

    # Agreement & Parties
    agreement_number: ExtractedField = Field(default_factory=ExtractedField)
    date_of_agreement: ExtractedField = Field(default_factory=ExtractedField)
    lessor_name: ExtractedField = Field(default_factory=ExtractedField)
    lessor_contact: ExtractedField = Field(default_factory=ExtractedField)
    lessee_name: ExtractedField = Field(default_factory=ExtractedField)
    lessee_contact: ExtractedField = Field(default_factory=ExtractedField)

    # Vehicle
    vehicle_brand: ExtractedField = Field(default_factory=ExtractedField)
    vehicle_model: ExtractedField = Field(default_factory=ExtractedField)
    vehicle_year: ExtractedField = Field(default_factory=ExtractedField)
    vehicle_vin: ExtractedField = Field(default_factory=ExtractedField)

    # Financial & Terms
    lease_amount: ExtractedField = Field(default_factory=ExtractedField)
    down_payment: ExtractedField = Field(default_factory=ExtractedField)
    monthly_payment: ExtractedField = Field(default_factory=ExtractedField)
    interest_rate: ExtractedField = Field(default_factory=ExtractedField)
    tenure: ExtractedField = Field(default_factory=ExtractedField)
    allowed_mileage: ExtractedField = Field(default_factory=ExtractedField)
    excess_mileage_fee: ExtractedField = Field(default_factory=ExtractedField)
    acquisition_fee: ExtractedField = Field(default_factory=ExtractedField)
    disposition_fee: ExtractedField = Field(default_factory=ExtractedField)
    residual_value: ExtractedField = Field(default_factory=ExtractedField)
    early_termination_fee: ExtractedField = Field(default_factory=ExtractedField)

    # Legal / Responsibilities
    insurance_requirement: ExtractedField = Field(default_factory=ExtractedField)
    maintenance_responsibility: ExtractedField = Field(default_factory=ExtractedField)
    signatures: ExtractedField = Field(default_factory=ExtractedField)
    notes: ExtractedField = Field(default_factory=ExtractedField)

    def to_flat_dict(self) -> Dict[str, Any]:
        """
        Convert back to the flat dictionary expected by the existing frontend
        and downstream endpoints (including backend/risk_scorer.py).

        For Allowed Mileage, when the unit is already annual ("miles/year"),
        returns the equivalent total-lease mileage ONLY when Tenure is known?
        No — instead, we return the explicit normalized string with unit
        (e.g., "12000 miles/year" or "36000 miles") for display, and a helper
        method `to_risk_scorer_dict()` handles exact total-mileage compatibility
        WITHOUT modifying risk_scorer.py or falsely annualizing an annual figure!
        """
        mapping = self._field_map()
        flat: Dict[str, Any] = {}
        for display_name in ALL_LEASE_FIELDS:
            field = mapping[display_name]
            if field.status == "missing" or field.value is None:
                flat[display_name] = None
            elif field.unit and isinstance(field.value, (int, float)):
                if field.unit == "percent":
                    flat[display_name] = f"{field.value}%"
                elif field.unit == "USD":
                    flat[display_name] = f"${field.value:,.2f}" if isinstance(field.value, float) and not field.value.is_integer() else f"${int(field.value):,}"
                elif field.unit == "USD/month":
                    flat[display_name] = f"${field.value:,.2f}/month" if isinstance(field.value, float) and not field.value.is_integer() else f"${int(field.value):,}/month"
                elif field.unit == "USD/mile":
                    flat[display_name] = f"${field.value:.2f}/mile"
                else:
                    num = int(field.value) if isinstance(field.value, float) and field.value.is_integer() else field.value
                    flat[display_name] = f"{num} {field.unit}"
            else:
                flat[display_name] = field.value
        return flat

    def to_risk_scorer_dict(self) -> Dict[str, Any]:
        """
        Return a flat dict strictly compatible with LeaseRiskScorer.calculate_lease_risk().

        Crucial rule: LeaseRiskScorer currently divides Allowed Mileage by (tenure / 12).
        If the extracted Allowed Mileage is already expressed as "miles/year", we
        multiply by (tenure_months / 12) so risk_scorer.py does NOT double-annualize it,
        and we preserve explicit zero values (e.g. 0) without converting them to None.
        """
        data = self.to_flat_dict()
        # Preserve explicit zero/numeric values in clean numeric strings for risk_scorer
        for key, field in (
            ("Early Termination Fee", self.early_termination_fee),
            ("Excess Mileage Fee", self.excess_mileage_fee),
            ("Monthly Payment", self.monthly_payment),
            ("Interest Rate", self.interest_rate),
        ):
            if field.status == "valid" and isinstance(field.value, (int, float)):
                data[key] = str(field.value)
            elif field.status != "valid":
                data[key] = None

        # Tenure
        tenure_months: Optional[float] = None
        if self.tenure.status == "valid" and isinstance(self.tenure.value, (int, float)):
            tenure_months = float(self.tenure.value)
            data["Tenure"] = f"{int(round(tenure_months))} months"
        else:
            data["Tenure"] = None

        # Allowed Mileage: avoid double-annualizing values already in miles/year
        if self.allowed_mileage.status == "valid" and isinstance(self.allowed_mileage.value, (int, float)):
            val = float(self.allowed_mileage.value)
            if self.allowed_mileage.unit == "miles/year":
                if tenure_months and tenure_months > 0:
                    data["Allowed Mileage"] = str(round(val * (tenure_months / 12.0)))
                else:
                    # Default tenure assumed by LeaseRiskScorer is 36 months (3 years)
                    data["Allowed Mileage"] = str(round(val * 3.0))
            else:
                # Total lease mileage (or explicit 0)
                data["Allowed Mileage"] = str(val)
        else:
            data["Allowed Mileage"] = None

        return data

    def _field_map(self) -> Dict[str, ExtractedField]:
        return {
            "Agreement Number": self.agreement_number,
            "Date of Agreement": self.date_of_agreement,
            "Lessor Name": self.lessor_name,
            "Lessor Contact": self.lessor_contact,
            "Lessee Name": self.lessee_name,
            "Lessee Contact": self.lessee_contact,
            "Vehicle Brand": self.vehicle_brand,
            "Vehicle Model": self.vehicle_model,
            "Vehicle Year": self.vehicle_year,
            "Vehicle VIN": self.vehicle_vin,
            "Lease Amount": self.lease_amount,
            "Down Payment": self.down_payment,
            "Monthly Payment": self.monthly_payment,
            "Interest Rate": self.interest_rate,
            "Tenure": self.tenure,
            "Allowed Mileage": self.allowed_mileage,
            "Excess Mileage Fee": self.excess_mileage_fee,
            "Acquisition Fee": self.acquisition_fee,
            "Disposition Fee": self.disposition_fee,
            "Residual Value": self.residual_value,
            "Early Termination Fee": self.early_termination_fee,
            "Insurance Requirement": self.insurance_requirement,
            "Maintenance Responsibility": self.maintenance_responsibility,
            "Signatures": self.signatures,
            "Notes": self.notes,
        }


class LeaseExtractionResult(BaseModel):
    """Top-level result returned by the modular lease_extractor service."""

    status: Literal["success", "error"]
    lease: Optional[LeaseExtractionSchema] = None
    data: Optional[Dict[str, Any]] = None
    risk_data: Optional[Dict[str, Any]] = None
    attempts: int = 1
    warnings: List[str] = Field(default_factory=list)
    error_type: Optional[str] = None
    error_message: Optional[str] = None
    raw_output: Optional[str] = None
