#!/usr/bin/env python3
"""Regression tests for the Phase 4 mathematical and contract fixes.

Run:
    .venv/bin/python tests/test_phase4_math_fixes.py
"""

from __future__ import annotations

import json
import math
import sys
import unittest
from dataclasses import replace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np
import pandas as pd

from app.math_engine.arima_garch_pipeline import MacroQuantitativeEngine
from app.math_engine.clio_cusp.contracts import (
    CLIOExogenous,
    EventInput,
    EventInputs,
)
from app.math_engine.clio_cusp.subsystems import event_layer
from app.math_engine.macro_stress_v57.calibration import (
    TAIL_SIGNS,
    _fit_var,
    calibrate_panel,
)
from app.math_engine.macro_stress_v57.simulation import (
    run_counterfactual_simulation,
)
from app.math_engine.micro_household.buffer_stock_egm_hank_vep import (
    BufferStockEGMAndVulnerabilityEngine,
)
from app.math_engine.micro_household.coli_quaids_equivalence import (
    CostOfLivingAndEquivalenceEngine,
)
from app.pipeline_v2.contracts import (
    HouseholdProfile,
    _to_float,
    parse_household_numbers,
)
from app.pipeline_v2.macro_adapter import _micro_payload
from app.pipeline_v2.micro_engine import MicroChannelEngine
from app.services.macro_stress import PANEL_SERIES, _transform_value

REPO_ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = REPO_ROOT / "config" / "micro_household.json"


def _household_config() -> dict:
    return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))


def _egm_engine() -> BufferStockEGMAndVulnerabilityEngine:
    cfg = _household_config()
    return BufferStockEGMAndVulnerabilityEngine(
        n_grid=int(cfg["egm_n_grid"]),
        a_max=float(cfg["egm_a_max"]),
        mpc_by_regime=tuple(cfg["mpc_by_regime"]),
        liquid_buffer_threshold_months=float(
            cfg["liquid_buffer_threshold_months"]
        ),
        mdsr_threshold=float(cfg["mdsr_threshold"]),
        vep_vulnerable_threshold=float(cfg["vep_vulnerable_threshold"]),
        vep_high_fragility_threshold=float(
            cfg["vep_high_fragility_threshold"]
        ),
    )


def _synthetic_calibration():
    rng = np.random.default_rng(11)
    n_dates, n_series = 45, 36
    values = rng.normal(5.0, 1.0, (n_dates, n_series))
    values[:, 0] = 6.0 + rng.normal(0.0, 0.5, n_dates)
    values[:, 1] = 3.0 + rng.normal(0.0, 0.5, n_dates)
    values[:, 2] = 2.0 + rng.normal(0.0, 0.5, n_dates)
    values[:, 3] = 7.0 + rng.normal(0.0, 0.5, n_dates)
    values[:, 4] = 50.0 + rng.normal(0.0, 1.0, n_dates)
    values[:, 5] = 2.0 + rng.normal(0.0, 0.2, n_dates)
    codes = [f"S{index}" for index in range(n_series)]
    return calibrate_panel(
        codes=codes,
        names_vi=codes,
        units=[""] * n_series,
        dates=[f"{2000 + index}-12-31" for index in range(n_dates)],
        values=values,
        n_factors=5,
        lags=5,
        seed=3,
    )


class QuaidsTests(unittest.TestCase):
    def test_zero_price_change_preserves_observed_base_shares(self) -> None:
        engine = CostOfLivingAndEquivalenceEngine(_household_config())
        w_base = np.array([[0.45, 0.25, 0.12, 0.18]], dtype=float)
        p_0 = np.ones(4, dtype=float)
        result = engine.evaluate_quaids_and_superlative_indices(
            x_nominal=np.array([20.0]),
            w_base=w_base,
            p_0=p_0,
            p_1=p_0[None, :],
            d_equiv=np.array([[1.5]]),
            d_equiv_base=np.array([1.5]),
        )
        # The old code added the full post-shock expenditure term to the
        # observed share, so an unchanged price vector still moved w_base.
        np.testing.assert_allclose(
            result["w_post_quaids"][0, 0], w_base[0], atol=1e-12
        )


class CarrollTocheTests(unittest.TestCase):
    def test_target_has_no_arbitrary_floor(self) -> None:
        engine = _egm_engine()
        result = engine.compute_carroll_toche_target_buffer(
            np.array([2.5]),
            np.array([1.01]),
            np.array([0.985]),
            np.array([1.005]),
            np.array([0.05]),
        )
        self.assertTrue(bool(result["target_defined"][0]))
        self.assertIn("denominator", result)
        # The old denominator floor of 0.02 capped the target at 51.  The
        # unfloored reference calibration is above that cap.
        self.assertGreater(float(result["m_target_ratio"][0]), 51.0)

    def test_failed_growth_impatience_returns_undefined_target(self) -> None:
        engine = _egm_engine()
        result = engine.compute_carroll_toche_target_buffer(
            np.array([2.5]),
            np.array([1.30]),
            np.array([0.985]),
            np.array([1.005]),
            np.array([0.05]),
        )
        self.assertFalse(bool(result["target_defined"][0]))
        self.assertTrue(math.isinf(float(result["m_target_ratio"][0])))

    def test_zero_unemployment_probability_is_rejected(self) -> None:
        engine = _egm_engine()
        with self.assertRaises(ValueError):
            engine.compute_carroll_toche_target_buffer(
                np.array([2.5]),
                np.array([1.01]),
                np.array([0.985]),
                np.array([1.005]),
                np.array([0.0]),
            )


class HankTests(unittest.TestCase):
    def test_negative_equity_forces_liquidity_constrained(self) -> None:
        engine = _egm_engine()
        common = dict(
            b_liquid=np.array([1000.0]),
            a_illiquid=np.array([0.0]),
            E_sub_floor=np.array([1.0]),
            debt_service=np.array([0.0]),
            x_nominal=np.array([10.0]),
            rho=np.array([2.5]),
            equity_risk_premium=np.array([0.06]),
            return_variance=np.array([0.03]),
        )
        without_debt = engine.classify_two_asset_hank_and_merton_share(**common)
        self.assertEqual(int(without_debt["hank_regime_code"][0, 0]), 0)

        with_debt = engine.classify_two_asset_hank_and_merton_share(
            **common, debt_balance=np.array([2000.0])
        )
        self.assertTrue(bool(with_debt["negative_equity"][0, 0]))
        self.assertEqual(int(with_debt["hank_regime_code"][0, 0]), 2)
        self.assertAlmostEqual(
            float(with_debt["debt_to_assets_ratio"][0, 0]), 2.0
        )


class SavingsChannelTests(unittest.TestCase):
    def test_stress_branch_uses_its_own_cpi_and_rate(self) -> None:
        engine = MicroChannelEngine()
        profile = HouseholdProfile(liquid_assets_million_vnd=120.0)
        snapshot = {
            "core_series": {"IB_RATE": 5.0, "CPI_YOY": 3.0},
            "active": {
                "interbank_mean_pct": 9.0,
                "cpi_yoy_mean_pct": 7.0,
            },
        }
        chain = engine._savings(profile, snapshot, "sha")
        self.assertEqual(chain.magnitude_status, "computed")
        # (9 - 7) - (5 - 3) = 0.  The old code reused baseline CPI for the
        # stress branch and would report a positive real-return gain.
        self.assertEqual(chain.direction, "none")
        self.assertIn("CPI_stress=7.000", chain.magnitude_value or "")

    def test_missing_stress_cpi_fails_closed(self) -> None:
        engine = MicroChannelEngine()
        profile = HouseholdProfile(liquid_assets_million_vnd=120.0)
        chain = engine._savings(
            profile,
            {
                "core_series": {"IB_RATE": 5.0, "CPI_YOY": 3.0},
                "active": {"interbank_mean_pct": 9.0},
            },
            "sha",
        )
        self.assertEqual(chain.magnitude_status, "not_estimated")
        self.assertIsNone(chain.magnitude_value)


class PanelTransformTests(unittest.TestCase):
    def test_credit_growth_uses_nominal_credit_stock(self) -> None:
        value = _transform_value(
            "credit_growth",
            2020,
            {2019: 90.0, 2020: 100.0},
            {"NY.GDP.MKTP.CD": {2019: 1000.0, 2020: 1100.0}},
        )
        self.assertAlmostEqual(float(value), 22.2222222222, places=6)
        self.assertIsNone(
            _transform_value(
                "credit_growth",
                2020,
                {2019: 90.0, 2020: 100.0},
                {"NY.GDP.MKTP.CD": {2020: 1100.0}},
            )
        )

    def test_financial_account_is_converted_to_net_inflows(self) -> None:
        value = _transform_value("negate_divide_1e9", 2020, {2020: 5e9})
        self.assertAlmostEqual(float(value), -5.0)
        self.assertEqual(TAIL_SIGNS["CURRENT_ACCOUNT"], -1)
        self.assertEqual(TAIL_SIGNS["FINANCIAL_ACCOUNT"], -1)
        transforms = {spec["code"]: spec["transform"] for spec in PANEL_SERIES}
        self.assertEqual(transforms["CREDIT_GROWTH"], "credit_growth")
        self.assertEqual(
            transforms["FINANCIAL_ACCOUNT"], "negate_divide_1e9"
        )


class VarInterceptTests(unittest.TestCase):
    def test_var_intercept_is_recovered_on_shifted_process(self) -> None:
        rng = np.random.default_rng(5)
        transition = np.diag([0.20, 0.15])
        intercept = np.array([10.0, -5.0])
        n = 2000
        factors = np.zeros((n, 2), dtype=float)
        factors[0] = np.linalg.solve(
            np.eye(2) - transition, intercept
        )
        for index in range(1, n):
            factors[index] = (
                intercept
                + transition @ factors[index - 1]
                + rng.normal(0.0, 1.0, 2)
            )
        a_lags, _, _, fitted_intercept = _fit_var(
            factors, lags=1, ridge=1e-10
        )
        # The old zero-mean assumption forced the intercept to zero.  A
        # non-zero level process must recover a level close to c instead.
        np.testing.assert_allclose(fitted_intercept, intercept, atol=1.0)
        np.testing.assert_allclose(a_lags[0], transition, atol=0.08)

        # The returned intercept must match an explicit OLS with intercept,
        # which is the estimator the old code omitted.
        design = np.column_stack([np.ones(n - 1), factors[:-1]])
        explicit = np.linalg.lstsq(design, factors[1:], rcond=None)[0]
        np.testing.assert_allclose(fitted_intercept, explicit[0], atol=1e-8)

    def test_calibration_and_simulation_use_intercept_anchors_and_haar(self) -> None:
        calib = _synthetic_calibration()
        self.assertEqual(calib.var_intercept.shape, (5,))
        self.assertIn("var_intercept", calib.diagnostics)

        baseline = run_counterfactual_simulation(
            calib,
            initial_state=calib.last_state,
            adversarial={},
            n_particles=64,
            horizon=2,
            seed=3,
        )
        self.assertAlmostEqual(
            baseline["policy_anchors"]["anchor_ib"],
            float(np.mean(calib.y[:, calib.core_index["IB_RATE"]])),
            places=10,
        )
        self.assertAlmostEqual(
            baseline["policy_anchors"]["anchor_fx"],
            float(np.mean(calib.y[:, calib.core_index["FX_DEPREC"]])),
            places=10,
        )
        self.assertEqual(
            baseline["haar_index_assignment"], list(range(64))
        )

        no_intercept = run_counterfactual_simulation(
            replace(calib, var_intercept=np.zeros_like(calib.var_intercept)),
            initial_state=calib.last_state,
            adversarial={},
            n_particles=64,
            horizon=2,
            seed=3,
        )
        self.assertFalse(
            np.allclose(
                baseline["branch_paths"]["baseline"],
                no_intercept["branch_paths"]["baseline"],
            )
        )

        identity_bank = np.broadcast_to(
            np.eye(calib.n_factors),
            calib.haar_bank.shape,
        ).copy()
        no_haar = run_counterfactual_simulation(
            replace(calib, haar_bank=identity_bank),
            initial_state=calib.last_state,
            adversarial={},
            n_particles=64,
            horizon=2,
            seed=3,
        )
        self.assertFalse(
            np.allclose(
                baseline["branch_paths"]["baseline"],
                no_haar["branch_paths"]["baseline"],
            )
        )


class MicroPayloadTests(unittest.TestCase):
    def _artifact(self, **updates):
        from app.math_engine.macro_stress_v57.contracts import (
            MacroStressArtifact,
        )

        payload = {
            "status": "OK",
            "wasserstein": {
                "F_medoids_terminal": np.zeros((8, 5)).tolist(),
                "cluster_weights": (np.ones(8) / 8.0).tolist(),
            },
            "optimal_policy_u": [1.0, -2.0, 3.0],
            "pi_stress_regime2": 0.4,
        }
        payload.update(updates)
        return MacroStressArtifact(**payload)

    def test_policy_and_stress_fields_are_forwarded(self) -> None:
        payload, warnings = _micro_payload(self._artifact())
        self.assertEqual(payload["optimal_policy_u"], [1.0, -2.0, 3.0])
        self.assertAlmostEqual(payload["pi_stress_regime2"], 0.4)
        self.assertEqual(warnings, [])

    def test_missing_policy_field_fails_closed(self) -> None:
        from app.pipeline_v2.errors import MacroEngineError

        with self.assertRaises(MacroEngineError):
            _micro_payload(self._artifact(optimal_policy_u=None))
        with self.assertRaises(MacroEngineError):
            _micro_payload(self._artifact(pi_stress_regime2=None))


class ArimaGarchTests(unittest.TestCase):
    def test_psi_weights_match_arma_reduced_form(self) -> None:
        ar = MacroQuantitativeEngine._psi_weights(
            np.array([0.5]), np.array([]), 0, 5
        )
        np.testing.assert_allclose(ar, 0.5 ** np.arange(5), atol=1e-12)

        arma = MacroQuantitativeEngine._psi_weights(
            np.array([0.5]), np.array([0.3]), 0, 3
        )
        np.testing.assert_allclose(
            arma, np.array([1.0, 0.8, 0.4]), atol=1e-12
        )

        random_walk = MacroQuantitativeEngine._psi_weights(
            np.array([]), np.array([]), 1, 4
        )
        np.testing.assert_allclose(random_walk, np.ones(4), atol=1e-12)

    def test_cumulative_variance_uses_all_psi_lags(self) -> None:
        psi = np.array([1.0, 0.5, 0.25])
        variances = np.full(3, 4.0)
        cumulative = MacroQuantitativeEngine._cumulative_forecast_variance(
            psi, variances
        )
        np.testing.assert_allclose(
            cumulative, np.array([4.0, 5.0, 5.25]), atol=1e-12
        )
        with self.assertRaises(ValueError):
            MacroQuantitativeEngine._cumulative_forecast_variance(
                np.ones(2), np.ones(3)
            )

    def test_forecast_bounds_use_cumulative_volatility(self) -> None:
        rng = np.random.default_rng(7)
        n = 120
        eps = np.zeros(n)
        variance = np.zeros(n)
        variance[0] = 1.0
        for index in range(1, n):
            variance[index] = (
                0.05
                + 0.08 * eps[index - 1] ** 2
                + 0.85 * variance[index - 1]
            )
            eps[index] = rng.normal(0.0, math.sqrt(variance[index]))
        values = np.zeros(n)
        for index in range(1, n):
            values[index] = 0.4 * values[index - 1] + eps[index]
        dates = pd.date_range("2000-01-01", periods=n, freq="YS")
        result = MacroQuantitativeEngine(forecast_steps=4).fit_and_forecast(
            list(dates), list(values), "phase4"
        )
        self.assertEqual(len(result.diagnostics.selected_order), 3)
        self.assertTrue(math.isfinite(result.diagnostics.persistence))
        volatilities = [point.volatility for point in result.forecast_data]
        self.assertTrue(all(value > 0.0 for value in volatilities))
        self.assertTrue(
            all(
                volatilities[index] <= volatilities[index + 1] + 1e-9
                for index in range(len(volatilities) - 1)
            )
        )


class HouseholdParserTests(unittest.TestCase):
    def test_mixed_separators_do_not_change_scale(self) -> None:
        self.assertAlmostEqual(_to_float("1,200.5"), 1200.5)
        self.assertAlmostEqual(_to_float("1.200,5"), 1200.5)
        self.assertAlmostEqual(_to_float("1.200.000"), 1_200_000.0)
        self.assertAlmostEqual(_to_float("1,5"), 1.5)

    def test_debt_service_is_not_parsed_as_debt_balance(self) -> None:
        profile = parse_household_numbers(
            "Tôi trả nợ 3 triệu mỗi tháng, dư nợ 500 triệu"
        )
        self.assertAlmostEqual(profile.monthly_debt_service_million_vnd, 3.0)
        self.assertAlmostEqual(profile.debt_balance_million_vnd, 500.0)

        only_service = parse_household_numbers("trả nợ 3 triệu")
        self.assertAlmostEqual(
            only_service.monthly_debt_service_million_vnd, 3.0
        )
        self.assertIsNone(only_service.debt_balance_million_vnd)


class ClioDelayTests(unittest.TestCase):
    def _bias(self, delay_days: float) -> float:
        event = EventInput(
            day=1,
            event_type="PROTEST",
            mode="demonstrate",
            context="policy",
            headcount=500_000,
            damage=10.0,
            new_shares_per_day=10_000.0,
            delay_days=delay_days,
        )
        params = CLIOExogenous(
            events=EventInputs(
                events=[event], theta_bias=0.5, delay_rate=0.2
            )
        )
        result = event_layer(
            events=params.events.events,
            day=1,
            params=params,
            sclerosis=0.0,
            omega_total=0.0,
            previous_penalty=0.0,
            previous_bias=0.0,
            penalty_cpt=2.25,
        )
        return float(result["bias"])

    def test_event_delay_changes_accumulated_bias(self) -> None:
        self.assertEqual(self._bias(0.0), 0.0)
        self.assertGreater(self._bias(10.0), self._bias(1.0))
        self.assertGreater(self._bias(1.0), 0.0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
