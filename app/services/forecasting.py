from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

from .ingestion import get_workspace_schema, load_table_dataframe


def _moving_avg_forecast(y: np.ndarray, horizon: int, window: int = 3) -> np.ndarray:
    hist = list(y.astype(float))
    preds = []
    for _ in range(horizon):
        w = min(window, len(hist))
        nxt = float(np.mean(hist[-w:]))
        preds.append(nxt)
        hist.append(nxt)
    return np.array(preds)


def _holt_linear_forecast(y: np.ndarray, horizon: int, alpha: float = 0.45, beta: float = 0.25, phi: float = 0.9) -> np.ndarray:
    if len(y) < 2:
        return np.repeat(y[-1], horizon)
    level = float(y[0])
    trend = float(y[1] - y[0])
    for t in range(1, len(y)):
        prev_level = level
        level = alpha * float(y[t]) + (1.0 - alpha) * (level + phi * trend)
        trend = beta * (level - prev_level) + (1.0 - beta) * phi * trend
    preds = []
    damp_sum = 0.0
    for h in range(1, horizon + 1):
        damp_sum += phi ** h
        preds.append(level + damp_sum * trend)
    return np.array(preds)


def _linear_regression_forecast(y: np.ndarray, horizon: int) -> Tuple[np.ndarray, float]:
    n = len(y)
    x = np.arange(n, dtype=float)
    slope, intercept = np.polyfit(x, y, 1)
    fitted = slope * x + intercept
    resid_std = float(np.std(y - fitted, ddof=1)) if n > 2 else float(np.std(y))
    x_fut = np.arange(n, n + horizon, dtype=float)
    return slope * x_fut + intercept, resid_std


def _seasonal_trend_forecast(y: np.ndarray, horizon: int) -> np.ndarray:
    # Uses 12-month seasonal ratios + linear trend
    n = len(y)
    if n < 12:
        return _holt_linear_forecast(y, horizon)
    overall_mean = float(np.mean(y)) or 1.0
    seasonal = np.array([np.mean(y[i::12]) / overall_mean for i in range(12)])
    deseason = np.array([y[i] / max(seasonal[i % 12], 0.1) for i in range(n)])
    trend_preds = _holt_linear_forecast(deseason, horizon)
    return np.array([trend_preds[h] * seasonal[(n + h) % 12] for h in range(horizon)])


def _eval_errors(actual: np.ndarray, pred: np.ndarray) -> Dict[str, float]:
    err = actual - pred
    mae = float(np.mean(np.abs(err)))
    rmse = float(np.sqrt(np.mean(err ** 2)))
    nonzero = actual != 0
    mape = float(np.mean(np.abs(err[nonzero] / actual[nonzero])) * 100.0) if np.any(nonzero) else 0.0
    return {"mae": round(mae, 2), "rmse": round(rmse, 2), "mape": round(mape, 2)}


def generate_forecast(
    workspace_id: int,
    table_name: Optional[str] = None,
    metric: Optional[str] = None,
    horizon: int = 3,
) -> Dict[str, Any]:
    horizon = max(1, min(int(horizon), 12))
    schema = get_workspace_schema(workspace_id)
    if not schema:
        return {"ok": False, "error": "No datasets uploaded."}

    target = next((t for t in schema if t["table_name"] == table_name), None)
    if not target:
        target = next(
            (t for t in schema if any(c["type"] == "date" for c in t["columns"]) and any(c["type"] == "numeric" for c in t["columns"])),
            schema[0],
        )

    tbl = target["table_name"]
    cols = target["columns"]
    date_col = next((c["name"] for c in cols if c["type"] == "date"), None)
    if not date_col:
        return {"ok": False, "error": f"Table '{tbl}' has no date column for time-series forecasting."}

    num_cols = [c["name"] for c in cols if c["type"] == "numeric" and not c["is_primary_key"]]
    if not num_cols:
        return {"ok": False, "error": f"Table '{tbl}' has no numeric metrics."}

    if not metric or metric not in num_cols:
        metric = next((c for c in num_cols if any(k in c for k in ("revenue", "sales", "profit", "processing_time"))), num_cols[0])

    df = load_table_dataframe(workspace_id, tbl)
    df = df.dropna(subset=[date_col]).copy()
    df["_dt"] = pd.to_datetime(df[date_col], errors="coerce")
    df = df.dropna(subset=["_dt"])
    df["_ym"] = df["_dt"].dt.to_period("M")

    agg_fn = "mean" if any(k in metric for k in ("time", "duration", "rate", "price")) else "sum"
    ts = df.groupby("_ym", as_index=False)[metric].agg(agg_fn).sort_values("_ym")
    if len(ts) < 4:
        return {
            "ok": False,
            "table_name": tbl,
            "metric": metric,
            "error": f"Insufficient time-series history ({len(ts)} monthly periods). At least 4 monthly periods are required for reliable forecasting and backtesting.",
        }

    periods = ts["_ym"].astype(str).tolist()
    y = ts[metric].astype(float).values

    # Backtesting on holdout tail
    test_len = min(3, max(1, len(y) // 4))
    train_y = y[:-test_len]
    test_y = y[-test_len:]

    candidates: Dict[str, Any] = {
        "Moving Average (3M)": lambda arr, h: _moving_avg_forecast(arr, h, 3),
        "Exponential Smoothing (Holt Damped)": lambda arr, h: _holt_linear_forecast(arr, h),
        "Linear Trend Regression": lambda arr, h: _linear_regression_forecast(arr, h)[0],
    }
    if len(train_y) >= 12:
        candidates["Seasonal-Trend Decomposition"] = lambda arr, h: _seasonal_trend_forecast(arr, h)

    model_scores = []
    for name, fn in candidates.items():
        bt_preds = fn(train_y, test_len)
        metrics_dict = _eval_errors(test_y, bt_preds)
        model_scores.append({"model": name, **metrics_dict})

    model_scores.sort(key=lambda m: m["rmse"])
    best_model = model_scores[0]["model"]
    best_rmse = max(model_scores[0]["rmse"], float(np.std(y)) * 0.15, 1e-6)

    # Fit best model on full history
    fut_expected = candidates[best_model](y, horizon)
    # Build future period labels
    last_p = ts["_ym"].iloc[-1]
    fut_periods = [str(last_p + i) for i in range(1, horizon + 1)]

    forecast_rows = []
    for i in range(horizon):
        exp_val = float(fut_expected[i])
        # Widening 80% / 95% style interval based on backtest RMSE * sqrt(h)
        spread = best_rmse * np.sqrt(i + 1) * 1.28
        worst = max(0.0, exp_val - spread) if float(np.min(y)) >= 0 else exp_val - spread
        best = exp_val + spread
        forecast_rows.append(
            {
                "period": fut_periods[i],
                "expected": round(exp_val, 2),
                "worst_case": round(worst, 2),
                "best_case": round(best, 2),
                "confidence_interval": f"[{round(worst, 2):,.2f}, {round(best, 2):,.2f}]",
            }
        )

    next_month = forecast_rows[0]
    next_q_rows = forecast_rows[: min(3, len(forecast_rows))]
    if agg_fn == "sum":
        nq_exp = round(sum(r["expected"] for r in next_q_rows), 2)
        nq_worst = round(sum(r["worst_case"] for r in next_q_rows), 2)
        nq_best = round(sum(r["best_case"] for r in next_q_rows), 2)
    else:
        nq_exp = round(float(np.mean([r["expected"] for r in next_q_rows])), 2)
        nq_worst = round(float(np.mean([r["worst_case"] for r in next_q_rows])), 2)
        nq_best = round(float(np.mean([r["best_case"] for r in next_q_rows])), 2)

    return {
        "ok": True,
        "table_name": tbl,
        "metric": metric,
        "aggregation": agg_fn,
        "available_metrics": num_cols,
        "selected_model": best_model,
        "training_period": f"{periods[0]} to {periods[-1]} ({len(periods)} months)",
        "forecast_horizon": horizon,
        "model_comparison": model_scores,
        "historical": [{"period": periods[i], "value": round(float(y[i]), 2)} for i in range(len(periods))],
        "forecast": forecast_rows,
        "next_month_summary": next_month,
        "next_quarter_summary": {
            "periods": [r["period"] for r in next_q_rows],
            "expected": nq_exp,
            "worst_case": nq_worst,
            "best_case": nq_best,
        },
    }
