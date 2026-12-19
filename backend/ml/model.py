"""Phase 2: LightGBM probability model on signal features (behind `ml.enabled`).

Predicts the same outcome as the historical hit rate: trend strategies = Target 1 reached
before the stop; mean-reversion strategies = trade closed with a profit after costs.

One pooled model for all strategies (strategy is a categorical feature), trained on every
backtest trade. Features: RSI(14), ATR%, volume ratio, distance from the 200 DMA, distance
from the 52-week high, stop distance %, 6-month RS rank, market regime and strategy.
(Sector and month of year were tried and dropped: they made the model overfit.)

Honest evaluation, walk-forward by calendar year:
  for each test year Y (from the 4th year of data on):
    train on trades that EXITED before 1 Jan Y (their outcome was known by then);
    isotonic calibration is fitted on time-ordered out-of-fold predictions within that
    training set (each chunk predicted by a model trained on the chunks before it);
    LightGBM is then refitted on the whole training set; predict every signal dated in Y.
The out-of-fold predictions give the Brier score, a calibration chart, and a check of
whether high-probability signals actually performed better (average R by quintile). The
baseline is each strategy's own past win rate; the model is only worth showing if it beats
that baseline (Brier skill > 0).

The production model is trained the same way on all data and scores today's signals.
"""

from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from backend.core.config import AppConfig

log = logging.getLogger(__name__)

MODEL_VERSION = 3
NUMERIC = ["rsi14", "atr_pct", "volume_ratio", "dist_200dma_pct", "pct_from_52w_high",
           "stop_pct", "rs6", "bull"]
CATEGORICAL = ["strategy"]
FEATURES = NUMERIC + CATEGORICAL
PARAMS = dict(objective="binary", learning_rate=0.03, n_estimators=200, num_leaves=7,
              min_child_samples=500, subsample=0.8, subsample_freq=1, colsample_bytree=0.8,
              reg_lambda=5.0, verbose=-1, n_jobs=4)
CAL_CHUNKS = 5
LABELS = {"rsi14": "RSI(14)", "atr_pct": "ATR %", "volume_ratio": "Volume ratio",
          "dist_200dma_pct": "Distance from 200 DMA", "pct_from_52w_high": "Below 52w high %",
          "stop_pct": "Stop distance %", "rs6": "6M RS rank", "bull": "Nifty above 200 DMA",
          "month": "Month", "strategy": "Strategy", "sector": "Sector"}


def available() -> bool:
    try:
        import lightgbm  # noqa: F401
        import sklearn  # noqa: F401
    except ImportError:
        return False
    return True


def outcome(category: str, exit_kind: str) -> str:
    return "hit_t1" if category == "trend" and exit_kind in ("trend", "darvas") else "win"


def _num(feats: pd.Series, key: str) -> pd.Series:
    return pd.to_numeric(feats.map(lambda d: d.get(key) if isinstance(d, dict) else None),
                         errors="coerce")


def build_frame(trades: pd.DataFrame, key: str, target: str) -> pd.DataFrame:
    """Model rows from one strategy's backtest trade list."""
    f = trades["features"]
    hi = _num(f, "pct_from_52w_high")
    out = pd.DataFrame({
        "rsi14": _num(f, "rsi14"), "atr_pct": _num(f, "atr_pct"),
        "volume_ratio": _num(f, "volume_ratio"), "dist_200dma_pct": _num(f, "dist_200dma_pct"),
        "pct_from_52w_high": hi.abs(),
        "stop_pct": trades["risk"] / trades["entry"] * 100,
        "rs6": pd.to_numeric(trades["rs6"], errors="coerce"),
        "bull": (trades["regime"] == "bull").astype(float),
        "month": pd.to_datetime(trades["signal_date"]).dt.month.astype(float),
        "strategy": key, "sector": trades["sector"].fillna("Unknown"),
        "signal_date": pd.to_datetime(trades["signal_date"]),
        "exit_date": pd.to_datetime(trades["exit_date"]),
        "y": trades[target].astype(int), "r": trades["r"].astype(float),
    })
    return out


def signal_frame(signals: list[dict], rows_by: dict, market_bull: bool,
                 sectors_of: dict) -> pd.DataFrame:
    """Model rows for today's signals (same features as training)."""
    recs = []
    for s in signals:
        f = s.get("features") or {}
        entry = s.get("entry_trigger") or 0
        row = rows_by.get(s["ticker"], {})
        hi = f.get("pct_from_52w_high")
        recs.append({
            "rsi14": f.get("rsi14"), "atr_pct": f.get("atr_pct"),
            "volume_ratio": f.get("volume_ratio"), "dist_200dma_pct": f.get("dist_200dma_pct"),
            "pct_from_52w_high": abs(hi) if hi is not None else
            (abs(row["hi52"]) if row.get("hi52") is not None else None),
            "stop_pct": (entry - s["stop"]) / entry * 100 if entry else None,
            "rs6": row.get("rs6"), "bull": float(market_bull),
            "month": float(pd.Timestamp(s["date"]).month), "strategy": s["strategy"],
            "sector": sectors_of.get(s["ticker"]) or "Unknown",
        })
    return pd.DataFrame(recs, columns=NUMERIC + CATEGORICAL)


def _prep(df: pd.DataFrame, cats: dict[str, list[str]]) -> pd.DataFrame:
    x = df[FEATURES].copy()
    for c in NUMERIC:
        x[c] = pd.to_numeric(x[c], errors="coerce").astype(float)
    for c in CATEGORICAL:
        x[c] = pd.Categorical(x[c], categories=cats[c])
    return x


class Calibrated:
    """LightGBM on all training data + isotonic regression fitted on time-ordered
    out-of-fold predictions (chunk k predicted by a model trained on chunks < k)."""

    def __init__(self, cats: dict[str, list[str]]):
        self.cats = cats
        self.model = None
        self.iso = None

    def fit(self, train: pd.DataFrame, seed: int = 0) -> Calibrated:
        import lightgbm as lgb
        from sklearn.isotonic import IsotonicRegression

        train = train.sort_values("signal_date").reset_index(drop=True)
        chunks = np.array_split(np.arange(len(train)), CAL_CHUNKS)
        raw, ys = [], []
        for k in range(1, CAL_CHUNKS):
            past = train.iloc[np.concatenate(chunks[:k])]
            nxt = train.iloc[chunks[k]]
            nxt = nxt[nxt["signal_date"] > past["exit_date"].max()] if k else nxt
            if nxt.empty or past["y"].nunique() < 2:
                continue
            m = lgb.LGBMClassifier(**PARAMS, random_state=seed + k)
            m.fit(_prep(past, self.cats), past["y"])
            raw.append(m.predict_proba(_prep(nxt, self.cats))[:, 1])
            ys.append(nxt["y"].to_numpy())
        self.model = lgb.LGBMClassifier(**PARAMS, random_state=seed)
        self.model.fit(_prep(train, self.cats), train["y"])
        self.iso = IsotonicRegression(out_of_bounds="clip", y_min=0.0, y_max=1.0)
        self.iso.fit(np.concatenate(raw), np.concatenate(ys))
        return self

    def predict(self, df: pd.DataFrame) -> np.ndarray:
        if df.empty:
            return np.array([])
        raw = self.model.predict_proba(_prep(df, self.cats))[:, 1]
        return self.iso.predict(raw)

    def importance(self) -> list[dict]:
        gain = self.model.booster_.feature_importance(importance_type="gain")
        tot = float(gain.sum()) or 1.0
        out = [{"feature": f, "label": LABELS.get(f, f), "pct": round(float(g) / tot * 100, 1)}
               for f, g in zip(FEATURES, gain, strict=True)]
        return sorted(out, key=lambda d: -d["pct"])


def brier(p: np.ndarray, y: np.ndarray) -> float:
    return float(np.mean((p - y) ** 2))


def auc(p: np.ndarray, y: np.ndarray) -> float | None:
    from sklearn.metrics import roc_auc_score

    return float(roc_auc_score(y, p)) if 0 < y.sum() < len(y) else None


def calibration_bins(p: np.ndarray, y: np.ndarray, n: int = 10) -> list[dict]:
    edges = np.linspace(0, 1, n + 1)
    out = []
    for lo, hi in zip(edges, edges[1:], strict=False):
        m = (p >= lo) & ((p < hi) if hi < 1 else (p <= hi))
        if m.sum() >= 30:
            out.append({"bin": f"{lo:.1f}-{hi:.1f}", "predicted": round(float(p[m].mean()), 3),
                        "observed": round(float(y[m].mean()), 3), "n": int(m.sum())})
    return out


def quintiles(p: np.ndarray, y: np.ndarray, r: np.ndarray) -> list[dict]:
    q = pd.qcut(pd.Series(p).rank(method="first"), 5, labels=False)
    out = []
    for k in range(5):
        m = (q == k).to_numpy()
        out.append({"quintile": k + 1, "avg_prob": round(float(p[m].mean()), 3),
                    "hit_rate": round(float(y[m].mean()) * 100, 1),
                    "avg_r": round(float(r[m].mean()), 3), "n": int(m.sum())})
    return out


def walk_forward(data: pd.DataFrame, min_train_years: int = 3) -> dict[str, Any]:
    """Yearly walk-forward evaluation; returns metrics + out-of-fold predictions."""
    cats = {c: sorted(data[c].dropna().unique().tolist()) for c in CATEGORICAL}
    years = sorted(data["signal_date"].dt.year.unique())
    first = years[0] + min_train_years
    preds, base, idx = [], [], []
    folds = []
    for yr in [y for y in years if y >= first]:
        start = pd.Timestamp(yr, 1, 1)
        train = data[data["exit_date"] < start]
        test = data[data["signal_date"].dt.year == yr]
        if len(train) < 2000 or test.empty:
            continue
        model = Calibrated(cats).fit(train, seed=yr)
        p = model.predict(test)
        rates = train.groupby("strategy")["y"].mean()
        b = test["strategy"].map(rates).fillna(train["y"].mean()).to_numpy()
        preds.append(p)
        base.append(b)
        idx.append(test.index.to_numpy())
        y = test["y"].to_numpy()
        folds.append({"year": int(yr), "train": len(train), "test": len(test),
                      "brier": round(brier(p, y), 4), "brier_base": round(brier(b, y), 4),
                      "auc": _r(auc(p, y))})
    if not folds:
        return {"folds": [], "oof": pd.DataFrame()}
    oof = data.loc[np.concatenate(idx)].assign(p=np.concatenate(preds), base=np.concatenate(base))
    return {"folds": folds, "oof": oof}


def _r(v, n=3):
    return None if v is None else round(float(v), n)


def summarize(oof: pd.DataFrame) -> dict[str, Any]:
    p, b, y, r = (oof[c].to_numpy() for c in ("p", "base", "y", "r"))
    bs, bb = brier(p, y), brier(b, y)
    per = []
    for k, g in oof.groupby("strategy"):
        gp, gb, gy, gr = (g[c].to_numpy() for c in ("p", "base", "y", "r"))
        top = gp >= np.quantile(gp, 0.8)
        per.append({"strategy": k, "n": len(g), "brier": round(brier(gp, gy), 4),
                    "brier_base": round(brier(gb, gy), 4),
                    "skill_pct": round((1 - brier(gp, gy) / brier(gb, gy)) * 100, 1)
                    if brier(gb, gy) > 0 else None,
                    "auc": _r(auc(gp, gy)), "avg_r_all": round(float(gr.mean()), 3),
                    "avg_r_top20": round(float(gr[top].mean()), 3)})
    aucs = [(d["auc"], d["n"]) for d in per if d["auc"] is not None]
    within = sum(a * n for a, n in aucs) / sum(n for _, n in aucs) if aucs else None
    return {
        "n": len(oof), "brier": round(bs, 4), "brier_base": round(bb, 4),
        "within_strategy_auc": _r(within),
        "skill_pct": round((1 - bs / bb) * 100, 2) if bb > 0 else None,
        "auc": _r(auc(p, y)), "auc_base": _r(auc(b, y)),
        "calibration": calibration_bins(p, y), "quintiles": quintiles(p, y, r),
        "per_strategy": sorted(per, key=lambda d: d["strategy"]),
        "start": str(oof["signal_date"].min().date()), "end": str(oof["signal_date"].max().date()),
    }


def ml_dir(cfg: AppConfig) -> Path:
    d = cfg.path("data/ml")
    d.mkdir(parents=True, exist_ok=True)
    return d


def train_and_score(
    cfg: AppConfig, reports: dict[str, dict], trades_by: dict[str, pd.DataFrame],
    strategies: dict, today: pd.DataFrame,
) -> tuple[dict | None, np.ndarray | None]:
    """Walk-forward report (cached on the backtest cache keys) and calibrated probabilities
    for today's signals. Returns (report, probabilities) or (None, None)."""
    if not available():
        log.info("ml: lightgbm/scikit-learn not installed; skipping")
        return None, None
    frames = []
    for k, t in trades_by.items():
        if t is None or t.empty or k not in strategies:
            continue
        s = strategies[k]
        frames.append(build_frame(t, k, outcome(s.category, s.exit_plan().kind)))
    if not frames:
        return None, None
    data = pd.concat(frames, ignore_index=True)
    data = data[data["stop_pct"] > 0].reset_index(drop=True)
    digest = hashlib.sha1(json.dumps(
        [MODEL_VERSION, sorted((k, r.get("cache_key")) for k, r in reports.items())]
    ).encode()).hexdigest()[:12]
    rep_path = ml_dir(cfg) / "report.json"
    report = None
    if rep_path.exists():
        try:
            old = json.loads(rep_path.read_text())
            report = old if old.get("digest") == digest else None
        except ValueError:
            report = None
    if report is None:
        log.info("ml: walk-forward training on %d trades", len(data))
        wf = walk_forward(data)
        if wf["oof"].empty:
            return None, None
        report = {"digest": digest, "version": MODEL_VERSION, "trades": len(data),
                  "folds": wf["folds"], **summarize(wf["oof"]), "method": __doc__}
    # production model on all data (cheap enough to refit each run)
    cats = {c: sorted(data[c].dropna().unique().tolist()) for c in CATEGORICAL}
    model = Calibrated(cats).fit(data, seed=1)
    report["importance"] = model.importance()
    report["useful"] = bool((report.get("skill_pct") or 0) > 0)
    rep_path.write_text(json.dumps(report, default=str))
    probs = model.predict(today) if not today.empty else np.array([])
    return report, probs
