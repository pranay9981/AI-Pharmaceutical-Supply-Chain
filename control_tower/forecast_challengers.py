"""Optional fixed-origin ARIMA, pooled LightGBM and damped smoothing forecasts."""

import math
import warnings
from importlib.metadata import version

CHALLENGERS = ("ARIMA", "LIGHTGBM", "ETS_DAMPED", "HOLT_WINTERS_DAMPED")
LAGS = (1, 2, 4, 8, 13, 26, 52)
LIGHTGBM_PARAMS = {
    "objective": "regression", "learning_rate": 0.05, "num_leaves": 15,
    "min_data_in_leaf": 20, "lambda_l2": 1.0, "seed": 42,
    "num_threads": 1, "deterministic": True, "force_col_wise": True,
    "verbosity": -1,
}
BOOST_ROUNDS = 120


def dependencies():
    try:
        import numpy as np
        import lightgbm as lgb
        from statsmodels.tsa.arima.model import ARIMA
    except ImportError as exc:
        raise ValueError("Challengers require: python -m pip install -r requirements-forecast.txt") from exc
    return np, lgb, ARIMA


def provenance():
    dependencies()
    return {
        "implementation_version": "1.1.0",
        "packages": {name: version(name) for name in ("numpy", "scipy", "statsmodels", "lightgbm")},
        "ARIMA": {"order": [1, 1, 1], "trend": "t", "annual_fourier_pairs": 1,
                  "optimizer_policy": "L-BFGS (300 iterations), then Powell (1000) only on non-convergence",
                  "fit": "per series; maximum likelihood; no order search"},
        "ETS_DAMPED": {"trend": "add", "damped_trend": True, "seasonal": None},
        "HOLT_WINTERS_DAMPED": {"trend": "add", "damped_trend": True,
                                "seasonal": "add", "seasonal_periods": 52},
        "LIGHTGBM": {"parameters": LIGHTGBM_PARAMS, "boost_rounds": BOOST_ROUNDS,
                     "lags": LAGS, "rolling_windows": [4, 13],
                     "fit": "pooled; categorical SKU and market; recursive forecast"},
    }


def annual_features(index):
    angle = math.tau * (index % 52) / 52
    return [math.sin(angle), math.cos(angle)]


def exponential_smoothing(history, horizon, seasonal=False):
    np, _, _ = dependencies()
    from statsmodels.tsa.holtwinters import ExponentialSmoothing
    from statsmodels.tools.sm_exceptions import ConvergenceWarning
    if seasonal and len(history) < 104:
        raise ValueError("Seasonal Holt-Winters requires 104 training weeks (two annual cycles)")
    if max(history) == min(history):
        return [float(history[-1])] * horizon
    scale = max(1.0, float(np.mean(history)))
    specification = ExponentialSmoothing(
        np.asarray(history) / scale, trend="add", damped_trend=True,
        seasonal="add" if seasonal else None, seasonal_periods=52 if seasonal else None,
        initialization_method="estimated",
    )
    with warnings.catch_warnings():
        warnings.simplefilter("error", ConvergenceWarning)
        try:
            fitted = specification.fit(optimized=True, method="L-BFGS-B",
                                       minimize_kwargs={"options": {"maxiter": 1000}})
        except ConvergenceWarning as exc:
            raise ValueError("Exponential smoothing failed to converge") from exc
    return checked(fitted.forecast(horizon) * scale, horizon)


def checked(values, horizon):
    values = [float(value) for value in values]
    if len(values) != horizon or not all(math.isfinite(value) for value in values):
        raise ValueError("Forecast model returned non-finite values or an incorrect horizon")
    return [max(0.0, value) for value in values]


def arima(history, horizon):
    np, _, model = dependencies()
    from statsmodels.tools.sm_exceptions import ConvergenceWarning

    # Constant demand is an exact degenerate fit, including all-zero histories.
    if max(history) == min(history):
        return [float(history[-1])] * horizon
    # Scale using training data only to improve numerical conditioning.
    scale = max(1.0, float(np.mean(history)))
    exog = np.asarray([annual_features(i) for i in range(len(history))])
    specification = model(np.asarray(history) / scale, exog=exog, order=(1, 1, 1), trend="t")
    for optimizer, iterations in (("lbfgs", 300), ("powell", 1000)):
        with warnings.catch_warnings():
            warnings.simplefilter("error", ConvergenceWarning)
            try:
                fitted = specification.fit(method_kwargs={"method": optimizer, "maxiter": iterations})
                break
            except ConvergenceWarning as exc:
                if optimizer == "powell":
                    raise ValueError("ARIMA did not converge with either optimizer; no fallback model was substituted") from exc
    future = np.asarray([annual_features(i) for i in range(len(history), len(history) + horizon)])
    return checked(fitted.forecast(steps=horizon, exog=future) * scale, horizon)


def lag_features(history, index, sku_code, market_code):
    """Only values before index enter this row; recursive history contains predictions."""
    past = history[:index]
    lags = [past[-lag] if len(past) >= lag else float("nan") for lag in LAGS]
    rolling = []
    for window in (4, 13):
        tail = past[-window:]
        mean = math.fsum(tail) / len(tail)
        rolling.extend((mean, math.sqrt(math.fsum((x - mean) ** 2 for x in tail) / len(tail))))
    return [sku_code, market_code, index / 52, *annual_features(index), *lags, *rolling]


def lightgbm(history, horizon):
    np, lgb, _ = dependencies()
    pairs = sorted(history)
    skus = {sku: i for i, sku in enumerate(sorted({pair[0] for pair in pairs}))}
    markets = {market: i for i, market in enumerate(sorted({pair[1] for pair in pairs}))}
    features, targets = [], []
    for sku, market in pairs:
        series = history[sku, market]
        for index in range(13, len(series)):
            features.append(lag_features(series, index, skus[sku], markets[market]))
            targets.append(series[index])
    training = lgb.Dataset(np.asarray(features), label=np.asarray(targets), categorical_feature=[0, 1])
    fitted = lgb.train(LIGHTGBM_PARAMS, training, num_boost_round=BOOST_ROUNDS)
    buffers = {pair: list(history[pair]) for pair in pairs}
    result = {pair: [] for pair in pairs}
    for _ in range(horizon):
        rows = [lag_features(buffers[sku, market], len(buffers[sku, market]), skus[sku], markets[market])
                for sku, market in pairs]
        predictions = checked(fitted.predict(np.asarray(rows), num_threads=1), len(pairs))
        for pair, value in zip(pairs, predictions, strict=True):
            buffers[pair].append(value)
            result[pair].append(value)
    return result


def predict(model, history, horizon):
    if horizon < 1 or not history or any(len(series) < 52 for series in history.values()):
        raise ValueError("Challengers need at least 52 training weeks and a positive horizon")
    if any(not math.isfinite(value) or value < 0 for series in history.values() for value in series):
        raise ValueError("Demand history must be finite and non-negative")
    if model == "LIGHTGBM":
        return lightgbm(history, horizon)
    if model in ("ARIMA", "ETS_DAMPED", "HOLT_WINTERS_DAMPED"):
        result = {}
        for pair, series in history.items():
            try:
                result[pair] = (arima(series, horizon) if model == "ARIMA" else
                                exponential_smoothing(series, horizon, model == "HOLT_WINTERS_DAMPED"))
            except ValueError as exc:
                raise ValueError(f"{model} failed for {pair}: {exc}") from exc
        return result
    raise ValueError(f"Unknown challenger: {model}")
