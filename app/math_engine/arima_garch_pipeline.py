import warnings
import numpy as np
import pandas as pd
from statsmodels.tsa.arima.model import ARIMA
from statsmodels.stats.diagnostic import het_arch
from arch import arch_model
import pmdarima as pm

from app.schemas.indicator_schema import (
    QuantitativeForecastResponse, 
    DataPoint, 
    ForecastPoint, 
    ModelDiagnostics
)
from app.math_engine.stationarity import find_differencing_order

warnings.filterwarnings("ignore")

class MacroQuantitativeEngine:
    def __init__(self, forecast_steps: int = 12):
        self.forecast_steps = forecast_steps

    @staticmethod
    def _infer_frequency(dates: pd.Series) -> str:
        """Choose a pandas offset alias from the observed spacing.

        Annual World Bank series must advance by years (YE), not by months.
        Monthly series keep month-end spacing (ME); daily/weekly/quarterly
        series are handled explicitly instead of silently assuming months.
        """
        deltas = dates.sort_values().diff().dropna().dt.days
        if deltas.empty:
            return "YE"
        median_days = float(deltas.median())
        if median_days <= 2:
            return "D"
        if median_days <= 10:
            return "W-SUN"
        if median_days <= 45:
            return "ME"
        if median_days <= 120:
            return "QE"
        return "YE"

    @staticmethod
    def _psi_weights(
        ar_params: np.ndarray,
        ma_params: np.ndarray,
        d_order: int,
        horizon: int,
    ) -> np.ndarray:
        """Return the MA(infinity) coefficients of the ARIMA reduced form.

        For ``phi(L) (1-L)^d y_t = theta(L) eps_t`` the forecast error at
        horizon ``h`` is ``sum_{j=0}^{h-1} psi_j eps_{t+h-j}``.  The returned
        vector starts at ``psi_0 = 1`` and has length ``horizon``.
        """
        ar_poly = np.r_[1.0, -np.asarray(ar_params, dtype=float)]
        for _ in range(int(d_order)):
            ar_poly = np.convolve(ar_poly, np.array([1.0, -1.0]))
        ma_poly = np.r_[1.0, np.asarray(ma_params, dtype=float)]

        psi = np.zeros(int(horizon), dtype=float)
        if psi.size == 0:
            return psi
        psi[0] = 1.0
        for j in range(1, psi.size):
            value = float(ma_poly[j]) if j < ma_poly.size else 0.0
            for i in range(1, min(j, ar_poly.size - 1) + 1):
                # (1 - phi_1 L - ...) psi(L) = theta(L), so the AR terms
                # move to the right-hand side with a minus sign.
                value -= float(ar_poly[i]) * float(psi[j - i])
            psi[j] = value
        return psi

    @staticmethod
    def _cumulative_forecast_variance(
        psi: np.ndarray,
        conditional_variances: np.ndarray,
    ) -> np.ndarray:
        """Combine GARCH conditional variances with ARIMA psi weights.

        ``conditional_variances[h-1]`` is ``E_t[sigma^2_{t+h}]``.  The
        ``h``-step forecast error variance is
        ``sum_{j=0}^{h-1} psi_j^2 * E_t[sigma^2_{t+h-j}]``.
        """
        psi = np.asarray(psi, dtype=float)
        variances = np.asarray(conditional_variances, dtype=float)
        if psi.size != variances.size:
            raise ValueError("psi and conditional_variances must have equal length")
        cumulative = np.empty_like(variances)
        for h in range(variances.size):
            cumulative[h] = sum(
                psi[j] ** 2 * variances[h - j] for j in range(h + 1)
            )
        return cumulative

    def fit_and_forecast(self, dates: list, values: list, series_name: str = "Indicator") -> QuantitativeForecastResponse:
        """
        Thực thi quy trình: Auto-ARIMA -> Residual Extraction -> GARCH(1,1) -> Forecast Bounds
        """
        df = pd.DataFrame({"ds": pd.to_datetime(dates), "y": values}).dropna()
        df = df.sort_values("ds").reset_index(drop=True)
        series = df["y"]

        if len(series) < 30:
            raise ValueError("WTF bro, chuỗi thời gian ngắn quá! Cần tối thiểu 30 điểm dữ liệu.")

        # 1. Tìm bậc sai phân d
        d_order = find_differencing_order(series)

        # 2. Auto-fit ARIMA để tìm p, q tối ưu theo AIC
        auto_model = pm.auto_arima(
            series,
            d=d_order,
            start_p=0, max_p=3,
            start_q=0, max_q=3,
            seasonal=False,
            stepwise=True,
            suppress_warnings=True,
            error_action="ignore"
        )
        p, d, q = auto_model.order
        
        # Fit lại bằng statsmodels để lấy residuals sạch.  ``resid`` chứa cả
        # các giá trị trước burn-in (và có thể là NaN); GARCH/ARCH test chỉ
        # được nhìn thấy phần hậu burn-in hữu hạn.
        arima_fitted = ARIMA(series, order=(p, d, q)).fit()
        burn = int(getattr(arima_fitted, "loglikelihood_burn", 0) or 0)
        residuals = np.asarray(arima_fitted.resid, dtype=float)
        if burn > 0:
            residuals = residuals[burn:]
        residuals = residuals[np.isfinite(residuals)]
        if residuals.size < 10:
            raise ValueError(
                "ARIMA residuals sau burn-in quá ngắn để kiểm định ARCH/GARCH."
            )

        # 3. Kiểm định ARCH Effect trên phần dư hậu burn-in
        # Lagrange Multiplier (LM) test
        lm_test = het_arch(residuals)
        arch_pvalue = float(lm_test[1])

        # 4. Dự báo Conditional Mean từ ARIMA
        mean_forecast = arima_fitted.forecast(steps=self.forecast_steps)
        
        # 5. Fit GARCH(1, 1) trên residuals để mô hình hóa Volatility
        # Nhân residuals với 100 để tránh lỗi hội tụ do scale quá bé (Standard practice trong Quantitative Finance)
        res_scaled = residuals * 100
        garch = arch_model(res_scaled, vol="Garch", p=1, q=1, mean="Zero", rescale=False)
        garch_fitted = garch.fit(disp="off")
        
        # Dự báo phương sai có điều kiện h bước tiếp theo
        garch_forecast = garch_fitted.forecast(horizon=self.forecast_steps)
        # Scale ngược lại variance
        conditional_variance = (
            garch_forecast.variance.iloc[-1].values / (100 ** 2)
        )
        # Sai số dự báo h bước là tổng có trọng số psi^2 của các phương sai
        # có điều kiện, không phải phương sai một bước.
        psi = self._psi_weights(
            arima_fitted.arparams,
            arima_fitted.maparams,
            int(d),
            self.forecast_steps,
        )
        forecast_variance = self._cumulative_forecast_variance(
            psi, conditional_variance
        )
        forecast_volatility = np.sqrt(np.maximum(forecast_variance, 1e-12))

        # Tính Persistence: alpha + beta
        alpha = garch_fitted.params.get("alpha[1]", 0.0)
        beta = garch_fitted.params.get("beta[1]", 0.0)
        persistence = float(alpha + beta)

        # 6. Tạo timeline tương lai cho forecast.  Suy ra tần suất từ khoảng
        # cách thực tế của chuỗi; dữ liệu World Bank là năm, không phải tháng.
        last_date = df["ds"].iloc[-1]
        frequency = self._infer_frequency(df["ds"])
        future_dates = pd.date_range(
            start=last_date,
            periods=self.forecast_steps + 1,
            freq=frequency,
        )[1:]

        # 7. Đóng gói kết quả theo Schema Pydantic
        historical_points = [
            DataPoint(timestamp=row["ds"].strftime("%Y-%m-%d"), value=round(float(row["y"]), 4))
            for _, row in df.iterrows()
        ]

        forecast_points = []
        for dt, mu, sigma in zip(future_dates, mean_forecast, forecast_volatility):
            mu_val = float(mu)
            sigma_val = float(sigma)
            forecast_points.append(
                ForecastPoint(
                    timestamp=dt.strftime("%Y-%m-%d"),
                    predicted_mean=round(mu_val, 4),
                    volatility=round(sigma_val, 4),
                    lower_bound_95=round(mu_val - 1.96 * sigma_val, 4),
                    upper_bound_95=round(mu_val + 1.96 * sigma_val, 4),
                )
            )

        diagnostics = ModelDiagnostics(
            selected_order=[int(p), int(d), int(q)],
            aic=round(float(arima_fitted.aic), 2),
            bic=round(float(arima_fitted.bic), 2),
            arch_effect_pvalue=round(arch_pvalue, 6),
            persistence=round(persistence, 4),
            frequency=frequency,
        )

        return QuantitativeForecastResponse(
            series_name=series_name,
            historical_data=historical_points,
            forecast_data=forecast_points,
            diagnostics=diagnostics
        )

quant_engine = MacroQuantitativeEngine(forecast_steps=6)
