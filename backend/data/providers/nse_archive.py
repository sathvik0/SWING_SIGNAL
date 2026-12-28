"""NSE daily archive files: F&O bhavcopy, delivery, F&O ban list, and the "PR" bundle
(cash prices, corporate actions, board meetings).

This is the second data source, beside the DataProvider used for adjusted daily prices.
It works per *day and file* rather than per symbol, because that is how NSE publishes.

Nothing here guesses: a file NSE does not have is reported as `missing`, a failed request
as `error`, and a value that is not in the file is returned as None.
"""

from __future__ import annotations

import datetime as dt
import io
import logging
import math
import re
import time
import zipfile
from dataclasses import dataclass

import pandas as pd
import requests

from backend.data.ratelimit import TokenBucket

log = logging.getLogger(__name__)

HOST = "https://nsearchives.nseindia.com"
MIRROR = "https://archives.nseindia.com"
HEADERS = {"User-Agent": "Mozilla/5.0 (swing-scanner)"}

SOURCES = ("fo", "delivery", "bundle", "ban")
SOURCE_LABEL = {
    "fo": "Futures prices and open interest",
    "delivery": "Delivery %",
    "bundle": "Cash prices, corporate actions, board meetings",
    "ban": "F&O ban list",
}
# NSE replaced the old F&O bhavcopy with the UDiFF format after this day
FO_OLD_LAST = dt.date(2024, 7, 5)
# before this day delivery comes from the older MTO files
DELIVERY_FULL_FROM = dt.date(2020, 1, 1)
CASH_SERIES = ("EQ", "BE", "BZ")  # in order of preference


class ParseError(ValueError):
    """The file arrived but does not look like the expected NSE file."""


class WrongDay(ParseError):
    """The file holds another day's data. On holidays NSE puts the previous session's file
    up again under the holiday's name; using it would double a day."""


@dataclass(frozen=True)
class RawFile:
    status: str  # ok | missing | error
    name: str
    content: bytes = b""
    detail: str = ""


def candidate_urls(source: str, day: dt.date) -> list[str]:
    """Where NSE keeps this file, in the order to try."""
    mon = day.strftime("%b").upper()
    dmy = day.strftime("%d%m%Y")
    if source == "fo":
        old = (f"{HOST}/content/historical/DERIVATIVES/{day:%Y}/{mon}/"
               f"fo{day:%d}{mon}{day:%Y}bhav.csv.zip")
        new = f"{HOST}/content/fo/BhavCopy_NSE_FO_0_0_0_{day:%Y%m%d}_F_0000.csv.zip"
        return [old, new] if day <= FO_OLD_LAST else [new]
    if source == "delivery":
        full = f"{HOST}/products/content/sec_bhavdata_full_{dmy}.csv"
        mto = f"{MIRROR}/archives/equities/mto/MTO_{dmy}.DAT"
        return [full, mto] if day >= DELIVERY_FULL_FROM else [mto, full]
    if source == "bundle":
        return [f"{HOST}/archives/equities/bhavcopy/pr/PR{day:%d%m%y}.zip"]
    if source == "ban":
        return [f"{HOST}/archives/fo/sec_ban/fo_secban_{dmy}.csv"]
    raise ValueError(f"unknown source {source!r}")


# names people get when they download the files by hand -> (source, date format)
_NAME_PATTERNS = [
    ("fo", re.compile(r"^fo(\d{2}[A-Z]{3}\d{4})bhav\.csv(\.zip)?$", re.I), "%d%b%Y"),
    ("fo", re.compile(r"^BhavCopy_NSE_FO_0_0_0_(\d{8})_F_0000\.csv(\.zip)?$", re.I), "%Y%m%d"),
    ("delivery", re.compile(r"^sec_bhavdata_full_(\d{8})\.csv$", re.I), "%d%m%Y"),
    ("delivery", re.compile(r"^MTO_(\d{8})\.DAT$", re.I), "%d%m%Y"),
    ("bundle", re.compile(r"^PR(\d{6})\.zip$", re.I), "%d%m%y"),
    ("bundle", re.compile(r"^cm(\d{2}[A-Z]{3}\d{4})bhav\.csv(\.zip)?$", re.I), "%d%b%Y"),
    ("ban", re.compile(r"^fo_secban_(\d{8})\.csv$", re.I), "%d%m%Y"),
]


def identify(name: str) -> tuple[str, dt.date] | None:
    """(source, day) for an NSE file name, or None if it is not one we use."""
    for source, pat, fmt in _NAME_PATTERNS:
        if m := pat.match(name):
            try:
                return source, dt.datetime.strptime(m.group(1), fmt).date()
            except ValueError:
                return None
    return None


class NSEArchive:
    """Throttled downloader. Thread-safe: all threads share one rate limit."""

    def __init__(self, requests_per_second: float = 3.0, max_retries: int = 3,
                 timeout: float = 30.0, session=None, sleep=time.sleep) -> None:
        self.bucket = TokenBucket(requests_per_second, capacity=1.0)
        self.max_retries = max_retries
        self.timeout = timeout
        self.http = session or requests.Session()
        self.sleep = sleep

    def fetch(self, source: str, day: dt.date) -> RawFile:
        odd = None
        for url in candidate_urls(source, day):
            f = self._get(url)
            if f.status == "ok" and f.name.endswith(".csv") and f.content.startswith(b"PK"):
                # 8 Aug 2022: an Excel file under a .csv name; the other format is fine
                odd = RawFile("error", f.name, detail="an Excel file, not a CSV")
            elif f.status != "missing":
                return f
        return odd or RawFile("missing", "", detail="NSE has no such file")

    def fetch_plain_prices(self, day: dt.date) -> RawFile:
        """NSE's older cash bhavcopy: prices only. Stands in for a bundle with wrong contents."""
        mon = day.strftime("%b").upper()
        return self._get(f"{HOST}/content/historical/EQUITIES/{day:%Y}/{mon}/"
                         f"cm{day:%d}{mon}{day:%Y}bhav.csv.zip")

    def fetch_symbol_changes(self) -> RawFile:
        return self._get(f"{HOST}/content/equities/symbolchange.csv")

    def _get(self, url: str) -> RawFile:
        name = url.rsplit("/", 1)[-1]
        detail = ""
        for attempt in range(self.max_retries):
            self.bucket.acquire()
            try:
                # NSE answers a missing file with 404, or a redirect to its 404 page
                r = self.http.get(url, headers=HEADERS, timeout=self.timeout,
                                  allow_redirects=False)
            except requests.RequestException as e:
                detail = f"{type(e).__name__}"
            else:
                if r.status_code == 200 and r.content:
                    if name.endswith(".zip") and not r.content.startswith(b"PK"):
                        detail = "not a zip file"
                    else:
                        return RawFile("ok", name, r.content)
                elif r.status_code in (301, 302, 404):
                    return RawFile("missing", name, detail="NSE has no such file")
                else:
                    detail = f"HTTP {r.status_code}"
            if attempt + 1 < self.max_retries:
                self.sleep(2.0 * (attempt + 1))
        return RawFile("error", name, detail=detail)


# ------------------------------------------------------------------------- parsing
FUT_COLUMNS = ["symbol", "expiry", "open", "high", "low", "close", "settle",
               "contracts", "value", "oi", "lot"]


def _open_table(content: bytes, name: str, only: bytes | None = None) -> pd.DataFrame:
    """`only` keeps the header and the lines containing it: 95% of an F&O file is options,
    and skipping them before parsing is several times faster."""
    if content.startswith(b"PK"):
        try:
            z = zipfile.ZipFile(io.BytesIO(content))
            content = z.read(next(n for n in z.namelist() if n.lower().endswith(".csv")))
        except (zipfile.BadZipFile, StopIteration) as e:
            raise ParseError(f"{name}: unreadable zip") from e
    if only:
        head, _, rest = content.partition(b"\n")
        content = b"\n".join([head, *[ln for ln in rest.split(b"\n") if only in ln]])
    try:
        df = pd.read_csv(io.BytesIO(content), low_memory=False, encoding="latin1",
                         skipinitialspace=True)
    except (pd.errors.ParserError, pd.errors.EmptyDataError) as e:
        raise ParseError(f"{name}: unreadable csv") from e
    df.columns = [str(c).strip() for c in df.columns]
    return df


def _dates(s: pd.Series) -> pd.Series:
    """Old files say 29-Dec-2016, new ones 2026-12-29."""
    s = s.astype(str).str.strip()
    out = pd.to_datetime(s, format="%Y-%m-%d", errors="coerce")
    return out.fillna(pd.to_datetime(s, format="%d-%b-%Y", errors="coerce"))


def parse_fo(content: bytes, day: dt.date, name: str = "fo bhavcopy") -> pd.DataFrame:
    """Stock-futures rows, one per contract. `oi` is in shares and `value` in rupees in
    both formats. `lot` comes from the file (new format) or is derived (old format)."""
    d = _open_table(content, name, only=b",STF,")
    if "INSTRUMENT" in d.columns:
        d = _open_table(content, name, only=b"FUTSTK")
    if "FinInstrmTp" in d.columns:  # UDiFF
        d = d[d["FinInstrmTp"].astype(str).str.strip() == "STF"]
        names = {"TckrSymb": "symbol", "XpryDt": "expiry", "OpnPric": "open", "HghPric": "high",
                 "LwPric": "low", "ClsPric": "close", "SttlmPric": "settle",
                 "TtlTradgVol": "contracts", "TtlTrfVal": "value", "OpnIntrst": "oi",
                 "NewBrdLotQty": "lot", "TradDt": "day"}
        lakh = 1.0
    elif "INSTRUMENT" in d.columns:
        d = d[d["INSTRUMENT"].astype(str).str.strip() == "FUTSTK"]
        names = {"SYMBOL": "symbol", "EXPIRY_DT": "expiry", "OPEN": "open", "HIGH": "high",
                 "LOW": "low", "CLOSE": "close", "SETTLE_PR": "settle", "CONTRACTS": "contracts",
                 "VAL_INLAKH": "value", "OPEN_INT": "oi", "CHG_IN_OI": "chg", "TIMESTAMP": "day"}
        lakh = 1e5
    else:
        raise ParseError(f"{name}: not an F&O bhavcopy")
    if missing := set(names) - set(d.columns):
        raise ParseError(f"{name}: columns missing {sorted(missing)}")
    d = d.rename(columns=names)
    if d.empty:
        raise ParseError(f"{name}: no stock futures in the file")
    stamp = _dates(d["day"].iloc[:1]).iloc[0]
    if pd.isna(stamp):
        raise ParseError(f"{name}: no date in the file")
    if stamp.date() != day:
        raise WrongDay(f"{name}: file is for {stamp:%Y-%m-%d}, expected {day}")
    d["symbol"] = d["symbol"].astype(str).str.strip()
    d["expiry"] = _dates(d["expiry"])
    num = ["open", "high", "low", "close", "settle", "contracts", "value", "oi"]
    d[num] = d[num].apply(pd.to_numeric, errors="coerce")
    d["value"] *= lakh
    d = d[d["expiry"].notna() & d["close"].gt(0) & d["oi"].ge(0)]
    if "lot" in d.columns:
        d["lot"] = pd.to_numeric(d["lot"], errors="coerce")
    else:
        d["lot"] = [derive_lot(*x) for x in
                    zip(d["value"], d["contracts"], d["high"], d["low"], d["oi"],
                        pd.to_numeric(d["chg"], errors="coerce"), strict=True)]
    return d[FUT_COLUMNS].drop_duplicates(["symbol", "expiry"]).reset_index(drop=True)


def derive_lot(value: float, contracts: float, high: float, low: float,
               oi: float, chg: float) -> float | None:
    """Lot size for the old format, which does not print it.

    value / contracts / price gives it approximately, because the average traded price is
    somewhere between low and high; and it must divide both the open interest and its
    change exactly. Returned only when exactly one whole number fits both.
    """
    if not (contracts and contracts > 0 and oi and oi > 0 and low and low > 0):
        return None
    g = math.gcd(int(oi), abs(int(chg)) if chg == chg else 0)
    per_contract = value / contracts
    # value is printed in lakh with 2 decimals: +-500 rupees over all contracts
    slack = 500 / contracts
    lo, hi = (per_contract - slack) / high, (per_contract + slack) / low
    ks = range(max(1, math.ceil(g / hi - 1e-9)), math.floor(g / lo + 1e-9) + 1)
    fits = {g // k for k in ks if g % k == 0} if len(ks) < 5000 else set()
    return float(fits.pop()) if len(fits) == 1 else None


def parse_delivery(content: bytes, day: dt.date, name: str = "delivery") -> pd.DataFrame:
    """symbol, traded_qty, deliv_qty. Stocks without a delivery figure are left out."""
    text = content.decode("latin1")
    if "DELIV_QTY" in text[:600]:
        d = _open_table(content, name)
        stamp = _dates(d["DATE1"].iloc[:1]).iloc[0]
        d = d.rename(columns={"SYMBOL": "symbol", "SERIES": "series",
                              "TTL_TRD_QNTY": "traded_qty", "DELIV_QTY": "deliv_qty"})
    elif "Delivery Position" in text[:300]:
        # the header record "10,MTO,28032019,..."; the wordier date line is often misprinted
        m = re.search(r"^10,MTO,(\d{8}),", text[:600], re.M)
        stamp = pd.to_datetime(m.group(1), format="%d%m%Y") if m else pd.NaT
        rows = [x for x in (ln.split(",") for ln in text.splitlines() if ln.startswith("20,"))
                if len(x) >= 6]
        d = pd.DataFrame([(x[2], x[3], x[4], x[5]) for x in rows],
                         columns=["symbol", "series", "traded_qty", "deliv_qty"])
    else:
        raise ParseError(f"{name}: not a delivery file")
    if pd.isna(stamp):
        raise ParseError(f"{name}: no date in the file")
    if stamp.date() != day:
        raise WrongDay(f"{name}: file is for {stamp:%Y-%m-%d}, expected {day}")
    d = _one_series(d)
    for c in ("traded_qty", "deliv_qty"):
        d[c] = pd.to_numeric(d[c], errors="coerce")
    d = d[d["traded_qty"].gt(0) & d["deliv_qty"].ge(0) & d["deliv_qty"].le(d["traded_qty"])]
    return d[["symbol", "traded_qty", "deliv_qty"]].reset_index(drop=True)


def parse_delivery_prices(content: bytes, name: str = "delivery") -> pd.DataFrame | None:
    """Cash prices from the newer delivery file, for stocks NSE left out of the PR bundle
    (it happens). None for the old format, which has no prices."""
    if b"DELIV_QTY" not in content[:600]:
        return None
    d = _open_table(content, name).rename(columns={
        "SYMBOL": "symbol", "SERIES": "series", "PREV_CLOSE": "prev_close", "OPEN_PRICE": "open",
        "HIGH_PRICE": "high", "LOW_PRICE": "low", "CLOSE_PRICE": "close",
        "TTL_TRD_QNTY": "volume", "TURNOVER_LACS": "turnover"})
    cols = ["open", "high", "low", "close", "prev_close", "volume", "turnover"]
    d = _one_series(d)
    d[cols] = d[cols].apply(pd.to_numeric, errors="coerce")
    d["turnover"] *= 1e5
    return d.loc[d["close"].gt(0) & d["volume"].gt(0), ["symbol", *cols]].reset_index(drop=True)


def _one_series(d: pd.DataFrame) -> pd.DataFrame:
    """Keep ordinary shares only, one row per symbol (EQ before BE before BZ)."""
    d = d.copy()
    d["symbol"] = d["symbol"].astype(str).str.strip()
    d["series"] = d["series"].astype(str).str.strip()
    d = d[d["series"].isin(CASH_SERIES)]
    order = d["series"].map({s: i for i, s in enumerate(CASH_SERIES)})
    return d.assign(_o=order).sort_values(["symbol", "_o"]).drop_duplicates("symbol").drop(
        columns="_o")


def parse_ban(content: bytes, day: dt.date, name: str = "ban list") -> list[str]:
    """Symbols in the F&O ban period on trade date `day` (NSE publishes it the evening
    before, so it is known before that day's open)."""
    lines = [ln.strip() for ln in content.decode("latin1").splitlines() if ln.strip()]
    # the month is sometimes written out ("01-JUNE-2017")
    m = re.search(r"Trade Date (\d{2}-[A-Z]{3})[A-Z]*(-\d{4})", lines[0], re.I) if lines else None
    if not m:
        raise ParseError(f"{name}: not a ban list")
    stamp = "".join(m.groups()).title()
    if dt.datetime.strptime(stamp, "%d-%b-%Y").date() != day:
        raise WrongDay(f"{name}: file is for {stamp}, expected {day}")
    return [p[1].strip() for ln in lines[1:] if len(p := ln.split(",")) >= 2 and p[1].strip()]


def _bundle_member(z: zipfile.ZipFile, prefix: str) -> bytes | None:
    pat = re.compile(rf"^{prefix}\d+\.(csv|txt)$", re.I)
    n = next((n for n in z.namelist() if pat.match(n.rsplit("/", 1)[-1])), None)
    return z.read(n) if n else None


@dataclass
class Bundle:
    prices: pd.DataFrame  # symbol, open, high, low, close, prev_close, volume, turnover
    actions: pd.DataFrame  # symbol, ex_date, purpose, kind, factor
    meetings: pd.DataFrame  # symbol, meeting_date, purpose, results


def parse_plain_prices(content: bytes, day: dt.date, name: str = "bhavcopy") -> Bundle:
    """The older cash bhavcopy (cmDDMMMYYYYbhav.csv): prices, no corporate actions."""
    d = _open_table(content, name).rename(columns={
        "SYMBOL": "symbol", "SERIES": "series", "PREVCLOSE": "prev_close", "OPEN": "open",
        "HIGH": "high", "LOW": "low", "CLOSE": "close", "TOTTRDQTY": "volume",
        "TOTTRDVAL": "turnover"})
    if "TIMESTAMP" not in d.columns or d.empty:
        raise ParseError(f"{name}: unexpected price columns")
    stamp = _dates(d["TIMESTAMP"].iloc[:1]).iloc[0]
    if pd.isna(stamp) or stamp.date() != day:
        raise WrongDay(f"{name}: file is for {stamp}, expected {day}")
    cols = ["open", "high", "low", "close", "prev_close", "volume", "turnover"]
    d = _one_series(d)
    d[cols] = d[cols].apply(pd.to_numeric, errors="coerce")
    d = d[d["close"].gt(0) & d["volume"].gt(0)]
    return Bundle(prices=d[["symbol", *cols]].reset_index(drop=True),
                  actions=pd.DataFrame(columns=["symbol", "ex_date", "purpose", "kind", "factor"]),
                  meetings=pd.DataFrame(columns=["symbol", "meeting_date", "purpose", "results"]))


def parse_bundle(content: bytes, day: dt.date, name: str = "PR bundle") -> Bundle:
    if name.lower().startswith("cm"):
        return parse_plain_prices(content, day, name)
    try:
        z = zipfile.ZipFile(io.BytesIO(content))
    except zipfile.BadZipFile as e:
        raise ParseError(f"{name}: unreadable zip") from e
    pd_raw = _bundle_member(z, "pd")
    if pd_raw is None:
        raise ParseError(f"{name}: no price file inside")
    d = _open_table(pd_raw, name).rename(columns={
        "SYMBOL": "symbol", "SERIES": "series", "PREV_CL_PR": "prev_close",
        "OPEN_PRICE": "open", "HIGH_PRICE": "high", "LOW_PRICE": "low", "CLOSE_PRICE": "close",
        "NET_TRDQTY": "volume", "NET_TRDVAL": "turnover"})
    cols = ["open", "high", "low", "close", "prev_close", "volume", "turnover"]
    if not {"symbol", "series", *cols} <= set(d.columns):
        raise ParseError(f"{name}: unexpected price columns")
    d = _one_series(d)
    d[cols] = d[cols].apply(pd.to_numeric, errors="coerce")
    d = d[d["close"].gt(0) & d["volume"].gt(0)]
    bc, bm = _bundle_member(z, "bc"), _bundle_member(z, "bm")
    return Bundle(
        prices=d[["symbol", *cols]].reset_index(drop=True),
        actions=_parse_actions(bc, name) if bc else pd.DataFrame(
            columns=["symbol", "ex_date", "purpose", "kind", "factor"]),
        meetings=_parse_meetings(bm) if bm else pd.DataFrame(
            columns=["symbol", "meeting_date", "purpose", "results"]),
    )


def _parse_actions(content: bytes, name: str) -> pd.DataFrame:
    # the free-text purpose is the last column and sometimes contains a comma ("RS 2,50")
    lines = content.decode("latin1").splitlines()
    head = [h.strip() for h in lines[0].split(",")] if lines else []
    rows = [ln.split(",", len(head) - 1) for ln in lines[1:] if ln.strip()]
    d = pd.DataFrame([x for x in rows if len(x) == len(head)], columns=head)
    if not {"SYMBOL", "SERIES", "EX_DT", "PURPOSE"} <= set(d.columns):
        raise ParseError(f"{name}: unexpected corporate-action columns")
    d = d[d["SERIES"].astype(str).str.strip().isin(CASH_SERIES)]
    ex = d["EX_DT"].astype(str).str.strip()
    ex_date = pd.to_datetime(ex, format="%d/%m/%Y", errors="coerce").fillna(
        pd.to_datetime(ex, format="%Y-%m-%d", errors="coerce"))
    out = pd.DataFrame({"symbol": d["SYMBOL"].astype(str).str.strip(), "ex_date": ex_date,
                        "purpose": d["PURPOSE"].astype(str).str.strip()})
    out = out[out["ex_date"].notna()].drop_duplicates(["symbol", "ex_date", "purpose"])
    parsed = [classify_action(p) for p in out["purpose"]]
    out["kind"] = [k for k, _ in parsed]
    out["factor"] = [f for _, f in parsed]
    return out.reset_index(drop=True)


_NUM = r"(\d+(?:\.\d+)?)"


def classify_action(purpose: str) -> tuple[str, float | None]:
    """(kind, share multiplier). A 1:1 bonus gives 2.0, a face-value split 10 -> 2 gives 5.0:
    each old share became that many new ones. None when there is no multiplier."""
    p = purpose.upper()
    factor, kind = 1.0, None
    # bonus debentures or preference shares leave the number of ordinary shares unchanged
    m = re.search(rf"BON\w*\D{{0,20}}{_NUM}\s*:\s*{_NUM}", p)
    if m and not re.search("DEB|PREF|NCRPS", p):
        a, b = float(m.group(1)), float(m.group(2))
        if a > 0 and b > 0:
            factor, kind = factor * (a + b) / b, "bonus"
    if re.search(r"SPL|SUB.?DIV|CONSOL", p):
        # amounts after "Rs"/"Re", e.g. FV SPLT FRM RS 10 TO RS 2
        m = re.search(rf"R[SE]\.?\s*{_NUM}.*?\bTO\b.*?R[SE]\.?\s*{_NUM}", p) or re.search(
            rf"{_NUM}[^\d]{{0,20}}\bTO\b[^\d]{{0,12}}{_NUM}", p)
        if m and float(m.group(1)) > 0 and float(m.group(2)) > 0:
            factor *= float(m.group(1)) / float(m.group(2))
            kind = "split" if kind is None else "split+bonus"
    if kind and factor != 1.0:
        return kind, round(factor, 6)
    if re.search(r"DE-?MERG|SCHEME|ARRANGEMENT|SPIN", p):
        return "demerger", None
    if "RIGHT" in p:
        return "rights", None
    if "DIV" in p:
        return "dividend", None
    return "other", None


def _parse_meetings(content: bytes) -> pd.DataFrame:
    """`<company name> <SYMBOL> : <date> : <purpose>`, one meeting per line."""
    rows = []
    pat = re.compile(r"^(?P<head>.+?)\s*:\s*(?P<day>\d{2}-[A-Z]{3}-\d{4})\s*:\s*(?P<why>.*)$", re.I)
    for ln in content.decode("latin1").splitlines():
        if not (m := pat.match(ln.strip())):
            continue
        sym = m.group("head").split()[-1]
        why = m.group("why").strip()
        rows.append((sym, dt.datetime.strptime(m.group("day").title(), "%d-%b-%Y"), why[:300],
                     bool(re.search(r"result", why, re.I))))
    return pd.DataFrame(rows, columns=["symbol", "meeting_date", "purpose", "results"])


def parse_symbol_changes(content: bytes) -> pd.DataFrame:
    """old, new, date: NSE's list of renamed symbols."""
    rows = []
    for ln in content.decode("latin1").splitlines():
        p = [x.strip() for x in ln.rsplit(",", 3)]
        if len(p) != 4:
            continue
        d = pd.to_datetime(p[3], format="%d-%b-%Y", errors="coerce")
        if pd.notna(d) and p[1] and p[2] and p[1] != p[2]:
            rows.append((p[1], p[2], d))
    if not rows:
        raise ParseError("symbol changes: no rows")
    return pd.DataFrame(rows, columns=["old", "new", "date"]).drop_duplicates()
