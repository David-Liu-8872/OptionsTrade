"""One shared set of observations per run. All timestamps refer to receipt, not exchange time."""
from __future__ import annotations

import logging
import math
import time
from dataclasses import dataclass, field
from datetime import date, datetime
from functools import lru_cache
from zoneinfo import ZoneInfo

import exchange_calendars as xc
import yfinance as yf

from app.providers.market_data import fetch_batch_snapshots, fetch_ticker_snapshot

ET = ZoneInfo("America/New_York")
MAX_AGE_SECONDS = 300


@lru_cache(maxsize=1)
def calendar():
    return xc.get_calendar("XNYS")


def session_end(day: date) -> datetime | None:
    c = calendar()
    return c.session_close(day.isoformat()).astimezone(ET) if c.is_session(day.isoformat()) else None


def fresh(stamp: str | None, now: datetime) -> bool:
    if not stamp:
        return False
    try:
        age = (now - datetime.fromisoformat(stamp)).total_seconds()
        return 0 <= age <= MAX_AGE_SECONDS
    except (ValueError, TypeError):
        return False


def valid_spot(value) -> bool:
    return isinstance(value, (int, float)) and math.isfinite(value) and value > 0


def chain_lookup(chain):
    return {
        (kind, float(row["strike"])): (row["bid"], row["ask"], row.get("lastPrice", 0))
        for kind, key in (("PUT", "puts"), ("CALL", "calls"))
        for row in chain.get(key, [])
    }


def snapshot_issue(snap, now):
    if not snap:
        return "missing response"
    if snap.get("data_source") != "yfinance_live":
        return "unexpected provider"
    if snap.get("spot_date") != now.date().isoformat():
        return "spot date differs from current ET date"
    if not valid_spot(snap.get("spot_price")):
        return "invalid spot price"
    if not fresh(snap.get("received_at"), now):
        return "invalid or stale receipt time"
    return None


@dataclass
class MarketRound:
    clock: datetime
    snapshots: dict[str, dict] = field(default_factory=dict)
    quotes: dict[tuple[str, str], tuple[dict, str]] = field(default_factory=dict)
    closes: dict[tuple[str, str], float | None] = field(default_factory=dict)

    @classmethod
    def capture(cls, cfg, *, spy_retry_delays=()):
        # Always use the same provider across all experiment arms. OpenD comparison is read-only.
        rows = fetch_batch_snapshots(list(dict.fromkeys(["SPY", *cfg.watchlist])),
                                     cfg.entry_min_dte, cfg.entry_max_dte, prefer_moomoo=False)
        # Retry only the missing benchmark, before any ledger can be changed.
        by_symbol = {row["symbol"]: row for row in rows}
        for delay in spy_retry_delays:
            issue = snapshot_issue(by_symbol.get("SPY"), datetime.now(ET))
            if not issue:
                break
            logging.warning("SPY: %s. Retrying in %ss", issue, delay)
            time.sleep(delay)
            try:
                by_symbol["SPY"] = fetch_ticker_snapshot(
                    "SPY", cfg.entry_min_dte, cfg.entry_max_dte,
                    prefer_moomoo=False, bypass_cache=True)
            except Exception as exc:
                logging.warning("SPY retry failed (%s)", type(exc).__name__)
        # Recheck the whole batch against the post-retry clock.
        result = cls(datetime.now(ET))
        for symbol, snap in by_symbol.items():
            issue = snapshot_issue(snap, result.clock)
            if issue:
                logging.warning("Rejected %s snapshot (%s)", symbol, issue)
                continue
            result.snapshots[symbol] = snap
            for chain in snap["chains"]:
                key = (symbol, chain["expiration"])
                stamp = chain.get("received_at")
                result.quotes[key] = (chain_lookup(chain) if fresh(stamp, result.clock) else {}, stamp)
        return result

    def book(self, symbol, expiry, loader):
        key = (symbol, expiry)
        if key not in self.quotes:
            # Positions can leave the entry DTE window. Cache failures as well as successes.
            lookup = loader(symbol, expiry)
            self.quotes[key] = (lookup, datetime.now(ET).isoformat())
        return self.quotes[key]

    def settlement(self, symbol: str, expiry: str) -> float | None:
        key = (symbol, expiry)
        if key not in self.closes:
            self.closes[key] = None
            try:
                daily = yf.Ticker(symbol).history(start=expiry, auto_adjust=False)
                value = float(daily.loc[expiry, "Close"])
                if valid_spot(value):
                    self.closes[key] = value
            except (KeyError, IndexError, TypeError, ValueError, RuntimeError, OSError):
                pass
        return self.closes[key]
