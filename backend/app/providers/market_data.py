from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
import logging
import math
import time
from typing import Any

import numpy as np
import pandas as pd
import yfinance as yf

from app.providers.moomoo_client import moomoo_client
from app.providers.presets import TICKER_META



_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_HISTORY_CACHE: dict[str, tuple[float, list[dict[str, Any]]]] = {}
CACHE_TTL_SECONDS = 240.0


def _compute_rsi(series: pd.Series, period: int = 14) -> float:
    if len(series) < period + 2:
        return 50.0
    delta = series.diff()
    gain = delta.clip(lower=0.0).rolling(window=period).mean()
    loss = (-delta.clip(upper=0.0)).rolling(window=period).mean()
    last_gain = float(gain.iloc[-1] or 0.0)
    last_loss = float(loss.iloc[-1] or 0.0)
    if last_loss <= 1e-9:
        return 85.0
    rs = last_gain / last_loss
    return float(100.0 - (100.0 / (1.0 + rs)))


def _safe_float(val: Any, default: float = 0.0) -> float:
    try:
        f = float(val)
        return default if (math.isnan(f) or math.isinf(f)) else f
    except (TypeError, ValueError):
        return default


def _safe_int(val: Any, default: int = 0) -> int:
    try:
        f = float(val)
        return default if (math.isnan(f) or math.isinf(f)) else int(f)
    except (TypeError, ValueError):
        return default


def fetch_ticker_snapshot(
    symbol: str,
    min_dte: int = 20,
    max_dte: int = 48,
    prefer_moomoo: bool = True,
    *, bypass_cache: bool = False,
) -> dict[str, Any]:
    """Fetch underlying technicals, HV, earnings date, and live option chains."""
    clean_sym = symbol.upper().replace("US.", "").strip()
    cache_key = f"{clean_sym}:{min_dte}:{max_dte}:{prefer_moomoo and moomoo_client.is_port_open()}"
    now = time.time()
    if not bypass_cache and cache_key in _CACHE:
        ts, cached_val = _CACHE[cache_key]
        if now - ts < CACHE_TTL_SECONDS:
            return cached_val

    tk = yf.Ticker(clean_sym)
    hist = tk.history(period="1y", auto_adjust=True)
    spot_received_at = datetime.now(ZoneInfo("America/New_York")).isoformat()
    if hist is None or len(hist) < 30:
        raise ValueError(f"{clean_sym} 行情不可用")

    closes = hist["Close"].dropna()
    spot = float(closes.iloc[-1])
    sma_50 = float(closes.rolling(min(50, len(closes))).mean().iloc[-1])
    sma_200 = float(closes.rolling(min(200, len(closes))).mean().iloc[-1])
    rsi_14 = _compute_rsi(closes, 14)

    log_ret = np.log(closes / closes.shift(1)).dropna()
    hv_20 = float(log_ret.tail(20).std() * math.sqrt(252) * 100.0) if len(log_ret) >= 15 else 20.0

    if spot > sma_50 > sma_200:
        trend_status = "strong_uptrend"
    elif spot > sma_200:
        trend_status = "uptrend"
    elif spot > sma_50:
        trend_status = "neutral"
    else:
        trend_status = "downtrend"

    # Cache price history for probability cone visualization
    hist_tail = hist.tail(140).copy()
    hist_tail["sma50"] = closes.rolling(min(50, len(closes))).mean().tail(140)
    hist_tail["sma200"] = closes.rolling(min(200, len(closes))).mean().tail(140)
    pts = []
    for idx, r in hist_tail.iterrows():
        dt_s = idx.strftime("%Y-%m-%d") if hasattr(idx, "strftime") else str(idx)[:10]
        pts.append({
            "date": dt_s,
            "close": round(float(r["Close"]), 2),
            "high": round(float(r["High"]), 2),
            "low": round(float(r["Low"]), 2),
            "sma50": round(float(r["sma50"]), 2) if not pd.isna(r["sma50"]) else None,
            "sma200": round(float(r["sma200"]), 2) if not pd.isna(r["sma200"]) else None,
        })
    _HISTORY_CACHE[clean_sym] = (now, pts)

    # Check upcoming earnings date for individual stocks (ETFs have none)
    earnings_date_str: str | None = None
    days_to_earnings: int | None = None
    today = datetime.now(ZoneInfo("America/New_York")).date()
    name, sector = TICKER_META.get(clean_sym, (clean_sym, "美股期权标的"))
    if "ETF" not in sector:
        try:
            cal = tk.calendar
            if isinstance(cal, dict) and "Earnings Date" in cal:
                ed_list = cal["Earnings Date"]
                if ed_list:
                    ed0 = ed_list[0]
                    ed_date = ed0 if hasattr(ed0, "year") and not hasattr(ed0, "date") else ed0.date()
                    diff_days = (ed_date - today).days
                    if -2 <= diff_days <= 120:
                        earnings_date_str = ed_date.strftime("%Y-%m-%d")
                        days_to_earnings = diff_days
        except Exception:
            pass

    # 1. Try Moomoo OpenD first if requested & running
    data_source = "yfinance_live"
    chains = None
    if prefer_moomoo and moomoo_client.is_port_open():
        chains = moomoo_client.fetch_option_chains(clean_sym, spot, min_dte, max_dte)
        if chains:
            data_source = "moomoo_opend"

    # 2. Fallback to live Yahoo Finance option chains
    if not chains:
        exp_dates = list(tk.options or [])
        matched_exps: list[tuple[str, int]] = []
        for exp_s in exp_dates:
            try:
                d_obj = datetime.strptime(exp_s, "%Y-%m-%d").date()
                dte = (d_obj - today).days
                if min_dte <= dte <= max_dte:
                    matched_exps.append((exp_s, dte))
            except ValueError:
                continue

        # Keep up to 3 evenly spaced expirations in range (e.g. ~24d, ~32d, ~42d) for speed
        if len(matched_exps) > 3:
            idxs = [0, len(matched_exps) // 2, len(matched_exps) - 1]
            matched_exps = [matched_exps[i] for i in idxs]

        chains = []
        for exp_s, dte in matched_exps:
            try:
                opt_chain = tk.option_chain(exp_s)
            except Exception:
                continue
            received_at = datetime.now(ZoneInfo("America/New_York")).isoformat()
            puts_df = opt_chain.puts
            calls_df = opt_chain.calls

            puts_list: list[dict[str, Any]] = []
            if puts_df is not None and not puts_df.empty:
                # Keep ITM quotes for existing spreads even after large price moves.
                for _, pr in puts_df.iterrows():
                    strike_val = _safe_float(pr["strike"])
                    if abs(strike_val * 2.0 - round(strike_val * 2.0)) > 0.01:
                        continue
                    bid = _safe_float(pr.get("bid"), 0.0)
                    ask = _safe_float(pr.get("ask"), 0.0)
                    if bid <= 0 or ask < bid:
                        continue
                    puts_list.append({
                        "strike": _safe_float(pr["strike"]),
                        "bid": bid,
                        "ask": ask,
                        "lastPrice": _safe_float(pr.get("lastPrice")),
                        "iv": _safe_float(pr.get("impliedVolatility"), 0.0),
                        "open_interest": max(0, _safe_int(pr.get("openInterest"))),
                        "volume": _safe_int(pr.get("volume"), 0),
                    })

            calls_list: list[dict[str, Any]] = []
            if calls_df is not None and not calls_df.empty:
                near_c = calls_df[
                    (calls_df["strike"] >= spot * 0.95) & (calls_df["strike"] <= spot * 1.22)
                ]
                for _, cr in near_c.iterrows():
                    strike_val = _safe_float(cr["strike"])
                    if abs(strike_val * 2.0 - round(strike_val * 2.0)) > 0.01:
                        continue
                    bid = _safe_float(cr.get("bid"), 0.0)
                    ask = _safe_float(cr.get("ask"), 0.0)
                    if bid <= 0 or ask < bid:
                        continue
                    calls_list.append({
                        "strike": _safe_float(cr["strike"]),
                        "bid": bid,
                        "ask": ask,
                        "lastPrice": _safe_float(cr.get("lastPrice")),
                        "iv": _safe_float(cr.get("impliedVolatility"), 0.0),
                        "open_interest": max(0, _safe_int(cr.get("openInterest"))),
                        "volume": _safe_int(cr.get("volume"), 0),
                    })

            chains.append({
                "received_at": received_at,
                "expiration": exp_s,
                "dte": dte,
                "puts": puts_list,
                "calls": calls_list,
            })

    # Spot can still be used for existing positions when entry chains are absent.

    # Estimate ATM IV from nearest strike in first chain
    atm_iv_pct = hv_20 * 1.12
    first_puts = chains[0].get("puts", []) if chains else []
    if first_puts:
        nearest = min(first_puts, key=lambda x: abs(x["strike"] - spot))
        if nearest["iv"] > 0.03:
            atm_iv_pct = nearest["iv"] * 100.0

    result = {
        "spot_date": str(closes.index[-1])[:10],
        "received_at": spot_received_at,
        "symbol": clean_sym,
        "name": name,
        "sector": sector,
        "data_source": data_source,
        "spot_price": round(spot, 2),
        "sma_50": round(sma_50, 2),
        "sma_200": round(sma_200, 2),
        "trend_status": trend_status,
        "rsi_14": round(rsi_14, 1),
        "hv_20": round(hv_20, 1),
        "atm_iv": round(atm_iv_pct, 1),
        "earnings_date": earnings_date_str,
        "days_to_earnings": days_to_earnings,
        "chains": chains,
    }
    _CACHE[cache_key] = (now, result)
    return result


def fetch_batch_snapshots(
    symbols: list[str],
    min_dte: int,
    max_dte: int,
    prefer_moomoo: bool = True,
) -> list[dict[str, Any]]:
    unique_syms = list(dict.fromkeys(s.upper().strip() for s in symbols if s.strip()))[:12]
    snapshots: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=min(6, max(1, len(unique_syms)))) as pool:
        future_map = {
            pool.submit(fetch_ticker_snapshot, sym, min_dte, max_dte, prefer_moomoo): sym
            for sym in unique_syms
        }
        for fut in as_completed(future_map):
            try:
                snapshots.append(fut.result())
            except Exception as exc:
                logging.warning("Snapshot fetch failed for %s (%s)", future_map[fut], type(exc).__name__)
    return snapshots


def get_price_history(symbol: str) -> list[dict[str, Any]]:
    clean_sym = symbol.upper().replace("US.", "").strip()
    now = time.time()
    if clean_sym in _HISTORY_CACHE and (now - _HISTORY_CACHE[clean_sym][0]) < 900:
        return _HISTORY_CACHE[clean_sym][1]
    try:
        fetch_ticker_snapshot(clean_sym)
    except Exception:
        return []
    return _HISTORY_CACHE.get(clean_sym, (0.0, []))[1]
