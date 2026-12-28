"""Strategy framework.

A strategy is one module in backend/strategies/ defining a subclass of `Strategy`.
The registry discovers it automatically; nothing else needs to change.

No-lookahead contract: `scan(df, ctx)` receives bars up to and including the signal
day T only (df.index[-1] == T), and `ctx` is truncated to the same date. A returned
Signal is acted on from T+1.
"""

from __future__ import annotations

import datetime as dt
from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass, field
from typing import Any, ClassVar, Literal

import pandas as pd

Category = Literal["trend", "mean_reversion"]


@dataclass(frozen=True)
class ExitPlan:
    """How a position opened from a signal is managed (executed by the backtest engine)."""

    kind: str  # "trend" | "mean_reversion" | strategy-specific, e.g. "darvas"
    target1_r: float | None = 2.0  # book `partial_pct` at entry + target1_r * R
    target2_r: float | None = 3.0
    partial_pct: float = 50.0
    trail: str | None = "ema20"  # trailing rule for the remainder
    time_stop_days: int | None = None
    disaster_stop_atr: float | None = None
    limit_target: bool = False  # exit everything at target1 (limit order), e.g. a gap fill


TREND_EXIT = ExitPlan(kind="trend")
MEAN_REVERSION_EXIT = ExitPlan(
    kind="mean_reversion", target1_r=None, target2_r=None, partial_pct=0.0, trail=None,
    time_stop_days=10, disaster_stop_atr=3.0,
)


@dataclass
class Signal:
    ticker: str
    date: dt.date
    strategy: str
    category: Category
    entry_trigger: float  # buy-stop level for T+1 (or reference price for market-on-open)
    stop: float
    target1: float | None
    target2: float | None
    exit_rule: str
    rationale: str
    entry_type: Literal["stop", "open", "close"] = "stop"
    valid_days: int = 1
    features: dict[str, Any] = field(default_factory=dict)
    direction: Literal["long", "short"] = "long"

    @property
    def side(self) -> int:
        return 1 if self.direction == "long" else -1

    @property
    def risk_per_share(self) -> float:
        return (self.entry_trigger - self.stop) * self.side

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["date"] = self.date.isoformat()
        return d


@dataclass
class ScanContext:
    """Everything besides the stock's own bars, truncated to the signal date."""

    symbol: str
    bench_close: pd.Series | None = None  # Nifty 50 closes up to T
    sector: str | None = None
    anomaly_dates: tuple[pd.Timestamp, ...] = ()
    universes: tuple[str, ...] = ()  # index memberships, e.g. ("nifty100", "nifty500")
    # cross-sectional percentile (0-100) of return vs Nifty over 63 / 126 days, as of T
    rs_rank_3m: float | None = None
    rs_rank_6m: float | None = None

    @property
    def market_above_200dma(self) -> bool | None:
        b = self.bench_close
        if b is None or len(b) < 200:
            return None
        return bool(b.iloc[-1] > b.iloc[-200:].mean())


@dataclass
class SeriesContext:
    """Whole-history context for vectorised backtest hooks, aligned to the stock's dates.

    Values on day t use information up to t only (same contract as ScanContext)."""

    symbol: str
    market_bull: pd.Series  # bool: Nifty 50 close > its 200-day average
    rs_rank_3m: pd.Series  # float percentile 0-100 (NaN when unknown)
    rs_rank_6m: pd.Series
    universes: tuple[str, ...] = ()


class Strategy(ABC):
    """Base class. Subclasses set the class attributes and implement `scan`."""

    number: ClassVar[int]  # display order, matching the numbering in docs/PLAN.md
    key: ClassVar[str]  # stable id used in config.yaml and URLs, e.g. "darvas_box"
    name: ClassVar[str]
    category: ClassVar[Category]
    # "cash": shares, long only, tested by backtest/engine.py on daily share prices.
    # "futures": F&O stocks, long and short, tested by backtest/futures.py (see fno_base.py)
    market: ClassVar[Literal["cash", "futures"]] = "cash"
    description: ClassVar[str]
    rules: ClassVar[list[str]] = []
    default_params: ClassVar[dict[str, Any]] = {}
    min_bars: ClassVar[int] = 252  # bars of history needed before a signal is possible
    lookback_bars: ClassVar[int] = 60  # window that must be free of data anomalies

    def __init__(self, params: dict[str, Any] | None = None) -> None:
        unknown = set(params or {}) - set(self.default_params)
        if unknown:
            raise ValueError(f"{self.key}: unknown params {sorted(unknown)}")
        self.params = {**self.default_params, **(params or {})}

    def exit_plan(self) -> ExitPlan:
        return TREND_EXIT if self.category == "trend" else MEAN_REVERSION_EXIT

    @abstractmethod
    def scan(self, df: pd.DataFrame, ctx: ScanContext) -> Signal | None:
        """Return a Signal for the last bar of df, or None."""

    # ---------------------------------------------------------- backtest hooks
    def candidates(self, f: pd.DataFrame, sctx: SeriesContext) -> pd.Series | None:
        """Vectorised pre-filter for the backtest: a bool Series that is True on every day
        `scan` could fire (a superset; `scan` still decides). None = test every day.
        `f` is `common.frame(df)` over the whole history; the result must be causal."""
        return None

    def exit_signal(self, f: pd.DataFrame) -> pd.Series | None:
        """Close-based rule exit (filled at the next open), e.g. close > 5 DMA. None = none."""
        return None

    def trail_stop(self, f: pd.DataFrame, stop: float, entry: float) -> float | None:
        """Optional trailing stop, evaluated at each close on bars up to that day."""
        return None

    def info(self) -> dict[str, Any]:
        return {
            "number": self.number, "key": self.key, "name": self.name, "category": self.category,
            "market": self.market, "description": self.description,
            "rules": self.rules, "params": self.params,
            "exit_plan": asdict(self.exit_plan()),
        }
