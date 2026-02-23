"""
Mortgage Max Agent Service

Calculates the maximum mortgage loan amount a borrower qualifies for
using standard underwriting rules:

  - Front-end (housing) DTI ratio: max 28 % of gross monthly income
  - Back-end (total) DTI ratio: max 43 % of gross monthly income
  - Credit-score → interest-rate mapping (conventional loan table)
  - Monthly payment formula: P = M × [(1+r)^n − 1] / [r(1+r)^n]

The service is stateless and purely deterministic: the same inputs
always produce the same outputs, consistent with Sphota's core
design principle.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict


# ---------------------------------------------------------------------------
# Credit-score → annual interest-rate lookup (conventional 30/15-yr loans)
# Rates are approximate guidelines; update per current market conditions.
# ---------------------------------------------------------------------------
_CREDIT_SCORE_RATE_TABLE: list[tuple[int, float]] = [
    (760, 0.065),   # 760+  → 6.50 %
    (720, 0.0675),  # 720–759 → 6.75 %
    (680, 0.070),   # 680–719 → 7.00 %
    (640, 0.075),   # 640–679 → 7.50 %
    (620, 0.080),   # 620–639 → 8.00 %
]
_MIN_CREDIT_SCORE = 620         # Below this score → not approved
_MAX_FRONT_END_RATIO = 0.28     # 28 % housing-expense ratio
_MAX_BACK_END_RATIO = 0.43      # 43 % total-debt ratio


@dataclass(frozen=True)
class MortgageCalculationResult:
    """
    Outcome of a maximum-mortgage calculation.

    Attributes:
        max_loan_amount: Largest principal the borrower qualifies for (USD).
        monthly_payment: Estimated monthly P+I payment at ``max_loan_amount``.
        annual_interest_rate: Rate used in the calculation (e.g. 0.065 = 6.5 %).
        loan_term_years: Amortisation period in years.
        limiting_factor: Which underwriting rule capped the loan
            (``"front_end_dti"``, ``"back_end_dti"``, or ``"credit_score"``).
        front_end_max_payment: Maximum allowable monthly housing payment
            under the front-end rule.
        back_end_max_payment: Maximum allowable monthly housing payment
            under the back-end rule (gross income × 43 % − existing debts).
        details: Human-readable audit map for transparency.
    """

    max_loan_amount: float
    monthly_payment: float
    annual_interest_rate: float
    loan_term_years: int
    limiting_factor: str
    front_end_max_payment: float
    back_end_max_payment: float
    details: Dict[str, object]


def _annual_rate_for_score(credit_score: int) -> float:
    """Return the annual interest rate for the given credit score."""
    for min_score, rate in _CREDIT_SCORE_RATE_TABLE:
        if credit_score >= min_score:
            return rate
    # Unreachable after the _MIN_CREDIT_SCORE guard in calculate()
    raise ValueError(f"Credit score {credit_score} is below minimum {_MIN_CREDIT_SCORE}")


def _loan_amount_from_payment(monthly_payment: float, monthly_rate: float, n_payments: int) -> float:
    """
    Solve the standard amortisation formula for principal P.

    Formula: P = M × [(1+r)^n − 1] / [r × (1+r)^n]

    Args:
        monthly_payment: Maximum allowable monthly P+I payment.
        monthly_rate: Periodic (monthly) interest rate.
        n_payments: Total number of monthly payments.

    Returns:
        Maximum principal (loan amount) in USD.
    """
    if monthly_rate == 0:
        return monthly_payment * n_payments
    factor = (1 + monthly_rate) ** n_payments
    return monthly_payment * (factor - 1) / (monthly_rate * factor)


class MortgageMaxAgentService:
    """
    Stateless agent that computes the maximum mortgage a borrower qualifies for.

    Usage::

        service = MortgageMaxAgentService()
        result = service.calculate(
            annual_income=120_000,
            monthly_debts=500,
            credit_score=740,
            down_payment=50_000,
            loan_term_years=30,
        )
        print(result.max_loan_amount)
    """

    def calculate(
        self,
        annual_income: float,
        monthly_debts: float,
        credit_score: int,
        down_payment: float,
        loan_term_years: int = 30,
    ) -> MortgageCalculationResult:
        """
        Calculate the maximum mortgage loan amount for a borrower.

        Args:
            annual_income: Gross annual income in USD (must be > 0).
            monthly_debts: Total existing monthly debt obligations in USD
                (car payments, student loans, credit-card minimums, etc.).
                Must be ≥ 0.
            credit_score: FICO credit score (300–850).
                Scores below 620 are not approved.
            down_payment: Cash available for the down payment in USD (must be ≥ 0).
            loan_term_years: Amortisation term in years (15 or 30; default 30).

        Returns:
            :class:`MortgageCalculationResult` with the maximum loan amount and
            supporting audit data.

        Raises:
            ValueError: If any input fails validation.
        """
        # ------------------------------------------------------------------
        # Input validation
        # ------------------------------------------------------------------
        if annual_income <= 0:
            raise ValueError("annual_income must be greater than zero.")
        if monthly_debts < 0:
            raise ValueError("monthly_debts cannot be negative.")
        if not (300 <= credit_score <= 850):
            raise ValueError("credit_score must be between 300 and 850.")
        if credit_score < _MIN_CREDIT_SCORE:
            raise ValueError(
                f"Credit score {credit_score} is below the minimum required score "
                f"of {_MIN_CREDIT_SCORE}. Mortgage application cannot be approved."
            )
        if down_payment < 0:
            raise ValueError("down_payment cannot be negative.")
        if loan_term_years not in (15, 30):
            raise ValueError("loan_term_years must be 15 or 30.")

        # ------------------------------------------------------------------
        # Derived values
        # ------------------------------------------------------------------
        gross_monthly_income = annual_income / 12
        annual_rate = _annual_rate_for_score(credit_score)
        monthly_rate = annual_rate / 12
        n_payments = loan_term_years * 12

        # Front-end rule: housing payment ≤ 28 % of gross monthly income
        front_end_max_payment = gross_monthly_income * _MAX_FRONT_END_RATIO

        # Back-end rule: all debts ≤ 43 % of gross monthly income
        back_end_budget = gross_monthly_income * _MAX_BACK_END_RATIO
        back_end_max_payment = max(back_end_budget - monthly_debts, 0.0)

        # Effective maximum monthly housing payment
        max_monthly_payment = min(front_end_max_payment, back_end_max_payment)
        limiting_factor = (
            "front_end_dti"
            if front_end_max_payment <= back_end_max_payment
            else "back_end_dti"
        )

        # ------------------------------------------------------------------
        # Loan amount
        # ------------------------------------------------------------------
        max_loan_amount = _loan_amount_from_payment(max_monthly_payment, monthly_rate, n_payments)
        max_loan_amount = round(max(max_loan_amount, 0.0), 2)
        actual_monthly_payment = round(max_monthly_payment, 2)

        details: Dict[str, object] = {
            "gross_monthly_income": round(gross_monthly_income, 2),
            "annual_interest_rate_pct": round(annual_rate * 100, 4),
            "loan_term_months": n_payments,
            "front_end_ratio": _MAX_FRONT_END_RATIO,
            "back_end_ratio": _MAX_BACK_END_RATIO,
            "max_monthly_payment_used": actual_monthly_payment,
            "total_loan_plus_down_payment": round(max_loan_amount + down_payment, 2),
        }

        return MortgageCalculationResult(
            max_loan_amount=max_loan_amount,
            monthly_payment=actual_monthly_payment,
            annual_interest_rate=annual_rate,
            loan_term_years=loan_term_years,
            limiting_factor=limiting_factor,
            front_end_max_payment=round(front_end_max_payment, 2),
            back_end_max_payment=round(back_end_max_payment, 2),
            details=details,
        )
