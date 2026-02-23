"""
Tests for the Mortgage Max Agent Service.

Covers:
  - Core calculation logic in MortgageMaxAgentService
  - Input validation (invalid values)
  - Credit-score boundary conditions and interest-rate mapping
  - DTI limiting-factor detection (front-end vs. back-end)
  - FastAPI endpoint via TestClient
"""

import pytest
from fastapi.testclient import TestClient

from core.mortgage_agent import (
    MortgageMaxAgentService,
    _annual_rate_for_score,
    _loan_amount_from_payment,
    _MIN_CREDIT_SCORE,
)


# ---------------------------------------------------------------------------
# Helpers / fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def service() -> MortgageMaxAgentService:
    return MortgageMaxAgentService()


# ---------------------------------------------------------------------------
# Unit tests: helper functions
# ---------------------------------------------------------------------------

class TestAnnualRateForScore:
    def test_excellent_credit(self):
        assert _annual_rate_for_score(800) == 0.065

    def test_score_exactly_760(self):
        assert _annual_rate_for_score(760) == 0.065

    def test_score_720(self):
        assert _annual_rate_for_score(720) == 0.0675

    def test_score_680(self):
        assert _annual_rate_for_score(680) == 0.070

    def test_score_640(self):
        assert _annual_rate_for_score(640) == 0.075

    def test_score_620(self):
        assert _annual_rate_for_score(620) == 0.080


class TestLoanAmountFromPayment:
    def test_zero_rate_returns_payment_times_n(self):
        """Zero rate edge case: P = M * n."""
        result = _loan_amount_from_payment(1000.0, 0.0, 360)
        assert result == pytest.approx(360_000.0)

    def test_known_payment_roundtrip(self):
        """
        For a 30-year loan at 7 % annual rate and $1000/month payment,
        the principal should be ≈ $150,307.54.
        """
        monthly_rate = 0.07 / 12
        n = 360
        principal = _loan_amount_from_payment(1000.0, monthly_rate, n)
        assert principal == pytest.approx(150_307.54, rel=1e-4)


# ---------------------------------------------------------------------------
# Unit tests: MortgageMaxAgentService.calculate()
# ---------------------------------------------------------------------------

class TestMortgageMaxCalculate:
    def test_basic_30_year(self, service):
        """Standard 30-year loan: sanity-check output shape and constraints."""
        result = service.calculate(
            annual_income=120_000,
            monthly_debts=500,
            credit_score=740,
            down_payment=50_000,
            loan_term_years=30,
        )
        assert result.max_loan_amount > 0
        assert result.monthly_payment > 0
        assert result.loan_term_years == 30
        assert result.annual_interest_rate == pytest.approx(0.0675)
        assert result.limiting_factor in ("front_end_dti", "back_end_dti")

    def test_15_year_loan(self, service):
        result = service.calculate(
            annual_income=120_000,
            monthly_debts=0,
            credit_score=760,
            down_payment=0,
            loan_term_years=15,
        )
        assert result.loan_term_years == 15
        # 15-year loan gives lower max because monthly payment is higher per dollar
        result_30 = service.calculate(
            annual_income=120_000,
            monthly_debts=0,
            credit_score=760,
            down_payment=0,
            loan_term_years=30,
        )
        assert result.max_loan_amount < result_30.max_loan_amount

    def test_no_existing_debts_back_end_is_not_binding(self, service):
        """With no existing debts the front-end rule is always the binding constraint."""
        result = service.calculate(
            annual_income=100_000,
            monthly_debts=0,
            credit_score=760,
            down_payment=0,
            loan_term_years=30,
        )
        assert result.limiting_factor == "front_end_dti"

    def test_high_debts_back_end_becomes_binding(self, service):
        """With large existing debts the back-end rule should limit the loan."""
        result = service.calculate(
            annual_income=100_000,
            monthly_debts=3_000,   # $3,000/month out of $4,333 total 43% budget
            credit_score=760,
            down_payment=0,
            loan_term_years=30,
        )
        assert result.limiting_factor == "back_end_dti"

    def test_back_end_payment_floored_at_zero(self, service):
        """When debts exceed the full back-end budget, max loan is 0."""
        result = service.calculate(
            annual_income=100_000,
            monthly_debts=10_000,  # exceeds 43 % of gross monthly income
            credit_score=760,
            down_payment=0,
            loan_term_years=30,
        )
        assert result.max_loan_amount == pytest.approx(0.0)
        assert result.back_end_max_payment == pytest.approx(0.0)

    def test_details_audit_trail_present(self, service):
        result = service.calculate(
            annual_income=80_000,
            monthly_debts=200,
            credit_score=700,
            down_payment=20_000,
            loan_term_years=30,
        )
        details = result.details
        assert "gross_monthly_income" in details
        assert "annual_interest_rate_pct" in details
        assert "loan_term_months" in details
        assert "total_loan_plus_down_payment" in details
        assert details["loan_term_months"] == 360

    def test_down_payment_reflected_in_details(self, service):
        down = 40_000
        result = service.calculate(
            annual_income=100_000,
            monthly_debts=0,
            credit_score=760,
            down_payment=down,
            loan_term_years=30,
        )
        assert result.details["total_loan_plus_down_payment"] == pytest.approx(
            result.max_loan_amount + down, rel=1e-6
        )

    # ------------------------------------------------------------------
    # Input validation
    # ------------------------------------------------------------------

    def test_rejects_zero_income(self, service):
        with pytest.raises(ValueError, match="annual_income"):
            service.calculate(0, 0, 740, 0, 30)

    def test_rejects_negative_income(self, service):
        with pytest.raises(ValueError, match="annual_income"):
            service.calculate(-1, 0, 740, 0, 30)

    def test_rejects_negative_monthly_debts(self, service):
        with pytest.raises(ValueError, match="monthly_debts"):
            service.calculate(100_000, -100, 740, 0, 30)

    def test_rejects_credit_score_below_300(self, service):
        with pytest.raises(ValueError, match="credit_score"):
            service.calculate(100_000, 0, 299, 0, 30)

    def test_rejects_credit_score_above_850(self, service):
        with pytest.raises(ValueError, match="credit_score"):
            service.calculate(100_000, 0, 851, 0, 30)

    def test_rejects_credit_score_below_minimum(self, service):
        with pytest.raises(ValueError, match=str(_MIN_CREDIT_SCORE)):
            service.calculate(100_000, 0, _MIN_CREDIT_SCORE - 1, 0, 30)

    def test_rejects_negative_down_payment(self, service):
        with pytest.raises(ValueError, match="down_payment"):
            service.calculate(100_000, 0, 740, -1, 30)

    def test_rejects_invalid_loan_term(self, service):
        with pytest.raises(ValueError, match="loan_term_years"):
            service.calculate(100_000, 0, 740, 0, 20)


# ---------------------------------------------------------------------------
# Integration tests: FastAPI endpoint
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def client():
    """
    Create a TestClient without starting the full lifespan (no SBERT model needed).
    We patch the lifespan startup so that heavy ML models are not loaded.
    """
    import unittest.mock as mock
    from contextlib import asynccontextmanager
    from fastapi import FastAPI

    # Build a minimal app that only mounts the mortgage endpoint
    import importlib, sys

    # Temporarily replace lifespan with a no-op so TestClient doesn't attempt
    # to load the SBERT model or a .env file during tests.
    import main as main_module

    @asynccontextmanager
    async def noop_lifespan(app):
        yield

    original_lifespan = main_module.app.router.lifespan_context
    main_module.app.router.lifespan_context = noop_lifespan

    with TestClient(main_module.app, raise_server_exceptions=True) as tc:
        yield tc

    main_module.app.router.lifespan_context = original_lifespan


class TestMortgageEndpoint:
    def test_valid_request_returns_200(self, client):
        response = client.post(
            "/mortgage/max-amount",
            json={
                "annual_income": 120000,
                "monthly_debts": 500,
                "credit_score": 740,
                "down_payment": 50000,
                "loan_term_years": 30,
            },
        )
        assert response.status_code == 200
        data = response.json()
        assert data["max_loan_amount"] > 0
        assert data["loan_term_years"] == 30
        assert data["limiting_factor"] in ("front_end_dti", "back_end_dti")

    def test_invalid_credit_score_below_minimum_returns_400(self, client):
        response = client.post(
            "/mortgage/max-amount",
            json={
                "annual_income": 100000,
                "monthly_debts": 0,
                "credit_score": 580,
                "down_payment": 0,
                "loan_term_years": 30,
            },
        )
        assert response.status_code == 400
        assert "620" in response.json()["detail"]

    def test_invalid_loan_term_returns_400(self, client):
        response = client.post(
            "/mortgage/max-amount",
            json={
                "annual_income": 100000,
                "monthly_debts": 0,
                "credit_score": 740,
                "down_payment": 0,
                "loan_term_years": 20,
            },
        )
        assert response.status_code == 400

    def test_pydantic_validation_error_on_invalid_credit_score_returns_422(self, client):
        """Credit score above 850 should be rejected by Pydantic (422)."""
        response = client.post(
            "/mortgage/max-amount",
            json={
                "annual_income": 100000,
                "monthly_debts": 0,
                "credit_score": 900,   # > 850
                "down_payment": 0,
                "loan_term_years": 30,
            },
        )
        assert response.status_code == 422

    def test_default_loan_term_is_30(self, client):
        response = client.post(
            "/mortgage/max-amount",
            json={
                "annual_income": 80000,
                "monthly_debts": 0,
                "credit_score": 720,
                "down_payment": 10000,
            },
        )
        assert response.status_code == 200
        assert response.json()["loan_term_years"] == 30

    def test_15_year_request(self, client):
        response = client.post(
            "/mortgage/max-amount",
            json={
                "annual_income": 120000,
                "monthly_debts": 0,
                "credit_score": 760,
                "down_payment": 30000,
                "loan_term_years": 15,
            },
        )
        assert response.status_code == 200
        assert response.json()["loan_term_years"] == 15

    def test_response_schema_has_required_fields(self, client):
        response = client.post(
            "/mortgage/max-amount",
            json={
                "annual_income": 100000,
                "monthly_debts": 300,
                "credit_score": 700,
                "down_payment": 20000,
                "loan_term_years": 30,
            },
        )
        assert response.status_code == 200
        data = response.json()
        required_fields = {
            "max_loan_amount",
            "monthly_payment",
            "annual_interest_rate",
            "loan_term_years",
            "limiting_factor",
            "front_end_max_payment",
            "back_end_max_payment",
            "details",
        }
        assert required_fields.issubset(data.keys())
