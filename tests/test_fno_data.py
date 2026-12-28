"""F&O, delivery and corporate-action data: parsing, storage, rollover, splits, renames,
gaps. Files are small synthetic copies of the real NSE layouts."""

import datetime as dt
import io
import math
import zipfile

import numpy as np
import pandas as pd
import pytest

from backend.core.config import AppConfig
from backend.core.db import make_engine, upgrade_db
from backend.data.coverage import build_coverage
from backend.data.fno_store import FnoStore
from backend.data.fno_updater import FnoReport, FnoUpdater
from backend.data.providers import nse_archive as nse
from backend.data.providers.nse_archive import RawFile
from backend.data.store import PriceStore

D = dt.date


# ------------------------------------------------------------------ synthetic NSE files
def zipped(name: str, text: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(name, text)
    return buf.getvalue()


def fo_old(day: D, rows: list[tuple]) -> bytes:
    """rows: symbol, expiry, close, contracts, lot, oi, chg"""
    out = ["INSTRUMENT,SYMBOL,EXPIRY_DT,STRIKE_PR,OPTION_TYP,OPEN,HIGH,LOW,CLOSE,SETTLE_PR,"
           "CONTRACTS,VAL_INLAKH,OPEN_INT,CHG_IN_OI,TIMESTAMP,"]
    stamp = day.strftime("%d-%b-%Y").upper()
    for s, e, c, n, lot, oi, chg in rows:
        out.append(f"FUTSTK,{s},{e:%d-%b-%Y},0,XX,{c},{c * 1.01},{c * .99},{c},{c},{n},"
                   f"{n * lot * c / 1e5:.2f},{oi},{chg},{stamp},")
        out.append(f"OPTSTK,{s},{e:%d-%b-%Y},100,CE,1,1,1,1,1,5,1,999,0,{stamp},")
    return zipped("fo.csv", "\n".join(out))


def fo_new(day: D, rows: list[tuple]) -> bytes:
    """rows: symbol, expiry, close, contracts, lot, oi"""
    out = ["TradDt,BizDt,Sgmt,Src,FinInstrmTp,FinInstrmId,ISIN,TckrSymb,SctySrs,XpryDt,"
           "FininstrmActlXpryDt,StrkPric,OptnTp,FinInstrmNm,OpnPric,HghPric,LwPric,ClsPric,"
           "LastPric,PrvsClsgPric,UndrlygPric,SttlmPric,OpnIntrst,ChngInOpnIntrst,"
           "TtlTradgVol,TtlTrfVal,TtlNbOfTxsExctd,SsnId,NewBrdLotQty"]
    for s, e, c, n, lot, oi in rows:
        for kind, q in (("STF", oi), ("STO", 777)):
            out.append(f"{day},{day},FO,NSE,{kind},1,,{s},,{e},{e},,,X,{c},{c * 1.01},"
                       f"{c * .99},{c},{c},{c},{c},{c},{q},0,{n},{n * lot * c},1,F1,{lot}")
    return zipped("fo.csv", "\n".join(out))


def bundle(day: D, prices: list[tuple], actions: list[tuple] = (), meetings: str = "") -> bytes:
    """prices: symbol, open, high, low, close, prev, volume; actions: symbol, ex, purpose"""
    p = ["MKT,SERIES,SYMBOL,SECURITY,PREV_CL_PR,OPEN_PRICE,HIGH_PRICE,LOW_PRICE,CLOSE_PRICE,"
         "NET_TRDVAL,NET_TRDQTY,IND_SEC,CORP_IND,TRADES,HI_52_WK,LO_52_WK"]
    p += [f"N,EQ,{s},{s} LTD,{pc},{o},{h},{lo},{c},{c * v},{v},N, ,10,1,1"
          for s, o, h, lo, c, pc, v in prices]
    a = ["SERIES,SYMBOL,SECURITY,RECORD_DT,BC_STRT_DT,BC_END_DT,EX_DT,ND_STRT_DT,ND_END_DT,"
         "PURPOSE"] + [f"EQ,{s},X,,,,{e:%d/%m/%Y},,,{w}" for s, e, w in actions]
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(f"Pd{day:%d%m%y}.csv", "\n".join(p))
        z.writestr(f"Bc{day:%d%m%y}.csv", "\n".join(a))
        z.writestr(f"Bm{day:%d%m%y}.txt", "COMPANY NAME    SYMBOL     : BM DATE    : BM PURPOSE\n"
                   + meetings)
    return buf.getvalue()


def delivery(day: D, rows: list[tuple]) -> bytes:
    out = ["SYMBOL, SERIES, DATE1, PREV_CLOSE, OPEN_PRICE, HIGH_PRICE, LOW_PRICE, LAST_PRICE, "
           "CLOSE_PRICE, AVG_PRICE, TTL_TRD_QNTY, TURNOVER_LACS, NO_OF_TRADES, DELIV_QTY, "
           "DELIV_PER"]
    out += [f"{s}, {ser}, {day:%d-%b-%Y}, 1, 1, 1, 1, 1, 1, 1, {q}, 1, 1, {dq}, 1"
            for s, ser, q, dq in rows]
    return "\n".join(out).encode()


def ban(day: D, syms: list[str]) -> bytes:
    head = f"Securities in Ban For Trade Date {day.strftime('%d-%b-%Y').upper()}:"
    return "\n".join([head if syms else head + " NIL",
                      *[f"{i},{s}" for i, s in enumerate(syms, 1)]]).encode()


class FakeArchive:
    """Serves the files given to it; everything else is a 404."""

    def __init__(self, files: dict) -> None:
        self.files, self.calls = files, []

    def fetch(self, source, day):
        self.calls.append((source, day))
        f = self.files.get((source, day), RawFile("missing", "", detail="NSE has no such file"))
        return f if isinstance(f, RawFile) else RawFile("ok", f"{source}-{day}", f)

    def fetch_symbol_changes(self):
        return RawFile("ok", "symbolchange.csv", self.files.get(
            "changes", b"NAME,OLD SYMBOL,NEW SYMBOL,EFFECTIVE DATE\nX,OLDX,NEWX,01-JAN-2010\n"))


@pytest.fixture
def cfg(tmp_path):
    c = AppConfig()
    c.data.universes_dir = str(tmp_path / "uni")
    c.fno.history_years = 0.05
    c.fno.min_members = 1
    return c


@pytest.fixture
def store():
    eng = make_engine("sqlite:///:memory:")
    upgrade_db(eng)
    return PriceStore(eng)


@pytest.fixture
def fno(store):
    return FnoStore(store.engine)


def fut(rows):
    """rows: symbol, expiry, oi"""
    return pd.DataFrame([{"symbol": s, "expiry": pd.Timestamp(e), "open": 100.0, "high": 101.0,
                          "low": 99.0, "close": 100.0, "settle": 100.0, "contracts": 10,
                          "value": 1e6, "oi": oi, "lot": 100} for s, e, oi in rows])


def save_fut(fno, day, rows):
    fno.save_futures(day, fut(rows))
    fno.log_file("fo", day, "ok", len(rows))


# ------------------------------------------------------------------ parsing
E1, E2 = D(2024, 1, 25), D(2024, 2, 29)


def test_old_and_new_fo_formats_give_the_same_rows():
    day = D(2024, 1, 2)
    old = nse.parse_fo(fo_old(day, [("ABC", E1, 200.0, 400, 250, 50000, 1250),
                                    ("ABC", E2, 201.0, 30, 250, 5250, 250)]), day)
    new = nse.parse_fo(fo_new(day, [("ABC", E1, 200.0, 400, 250, 50000),
                                    ("ABC", E2, 201.0, 30, 250, 5250)]), day)
    # the old format prints value in lakh with two decimals, i.e. to the nearest 1,000 rupees
    pd.testing.assert_frame_equal(old, new, check_dtype=False, rtol=1e-3)
    assert old["oi"].tolist() == [50000, 5250]  # shares, futures only: options are ignored
    assert old["lot"].tolist() == [250, 250]
    assert old["value"].iloc[0] == 400 * 250 * 200


def test_lot_is_derived_only_when_one_answer_fits():
    # OI 50,000 and change 1,250: lot divides both; value says about 250 shares a contract
    assert nse.derive_lot(400 * 250 * 200.0, 400, 202, 198, 50000, 1250) == 250
    # a wide price range leaves several candidates (100, 125...): unknown, not a guess
    assert nse.derive_lot(2 * 110 * 100.0, 2, 130, 80, 1000, 0) is None
    assert nse.derive_lot(0, 0, 100, 100, 1000, 0) is None  # nothing traded
    assert nse.derive_lot(1e6, 10, 100, 99, 0, 0) is None  # no open interest


@pytest.mark.parametrize("maker,parser", [
    (lambda d: fo_new(d, [("ABC", E1, 200.0, 4, 250, 500)]), nse.parse_fo),
    (lambda d: delivery(d, [("ABC", "EQ", 100, 40)]), nse.parse_delivery),
    (lambda d: ban(d, ["ABC"]), nse.parse_ban),
])
def test_a_file_for_another_day_is_refused(maker, parser):
    with pytest.raises(nse.WrongDay):
        parser(maker(D(2024, 1, 2)), D(2024, 1, 3))


def test_garbage_is_a_parse_error_not_data():
    for parser in (nse.parse_fo, nse.parse_delivery, nse.parse_bundle, nse.parse_ban):
        with pytest.raises(nse.ParseError):
            parser(b"<html>Not found</html>", D(2024, 1, 2))


def test_delivery_old_and_new_formats():
    day = D(2016, 12, 13)
    mto = (b"Security Wise Delivery Position - Compulsory Rolling Settlement\n10,MTO,13122016,1,1\n"
           b"Trade Date <13-DEC-2016>,Settlement Type <N>\nRecord Type,Sr No\n"
           b"20,1,ABC,EQ,1000,400,40\n20,2,ABC,N1,5,5,100\n20,3,XYZ,BE,10,10,100\n")
    a = nse.parse_delivery(mto, day)
    assert a.to_dict("records") == [{"symbol": "ABC", "traded_qty": 1000, "deliv_qty": 400},
                                    {"symbol": "XYZ", "traded_qty": 10, "deliv_qty": 10}]
    # "-" means NSE gives no delivery figure: the row is left out, not zero
    b = nse.parse_delivery(delivery(day, [("ABC", "EQ", 1000, 400), ("NOP", "BE", 50, "-")]), day)
    assert b["symbol"].tolist() == ["ABC"]


@pytest.mark.parametrize("text,kind,factor", [
    ("BONUS 1:2", "bonus", 1.5),
    ("BONUS 3:1", "bonus", 4.0),
    ("FV SPLT FRM RS 10 TO RS 2", "split", 5.0),
    ("FVSPLT FRM RS 5 TO RE 1", "split", 5.0),
    ("Face Value Split (Sub-Division) - From Rs 10/- Per Share To Rs 2/- Per Share", "split", 5.0),
    ("FV SPLIT RS.10 TO RS.5 AND BONUS 1:1", "split+bonus", 4.0),
    ("INTERIM DIVIDEND - RS 5 PER SHARE", "dividend", None),
    ("DEMERGER", "demerger", None),
    ("DE-MERGER", "demerger", None),
    ("SCH AGMT-BONUS NCRPS 4:1", "other", None),  # preference shares, not ordinary ones
    ("ANNUAL GENERAL MEETING", "other", None),
])
def test_corporate_action_wording(text, kind, factor):
    k, f = nse.classify_action(text)
    assert k == kind
    assert f == factor or f == pytest.approx(factor)


def test_file_names_identify_source_and_day():
    assert nse.identify("fo05JUL2024bhav.csv.zip") == ("fo", D(2024, 7, 5))
    assert nse.identify("BhavCopy_NSE_FO_0_0_0_20240708_F_0000.csv.zip") == ("fo", D(2024, 7, 8))
    assert nse.identify("PR241226.zip") == ("bundle", D(2026, 12, 24))
    assert nse.identify("MTO_13122016.DAT") == ("delivery", D(2016, 12, 13))
    assert nse.identify("holiday.csv") is None
    # every generated URL ends in a name that maps back to the same source and day
    for src in nse.SOURCES:
        for day in (D(2017, 3, 1), D(2024, 7, 5), D(2026, 12, 24)):
            for url in nse.candidate_urls(src, day):
                assert nse.identify(url.rsplit("/", 1)[-1]) == (src, day)


# ------------------------------------------------------------------ open interest
def test_expiry_and_rollover_do_not_look_like_falling_oi(fno):
    """Traders roll 700 of 1,000 shares into the next month, 300 simply expire."""
    near, nxt, far = D(2024, 1, 25), D(2024, 2, 29), D(2024, 3, 28)
    save_fut(fno, D(2024, 1, 24), [("ABC", near, 1000), ("ABC", nxt, 200)])
    save_fut(fno, D(2024, 1, 25), [("ABC", near, 300), ("ABC", nxt, 900)])  # expiry day
    save_fut(fno, D(2024, 1, 29), [("ABC", nxt, 990), ("ABC", far, 0)])
    oi = fno.open_interest("ABC")
    assert oi["oi"].tolist() == [1200, 1200, 990]
    assert math.isnan(oi["oi_chg_pct"].iloc[0])
    assert oi["oi_chg_pct"].iloc[1] == pytest.approx(0)  # pure rollover: unchanged
    # the 300 expired shares are gone from both sides: 990 against 900, not against 1,200
    assert oi["oi_chg_pct"].iloc[2] == pytest.approx(10)


def test_split_does_not_look_like_an_oi_or_volume_jump(fno):
    """1:1 bonus on 3 Jan: price halves, shares and open interest double."""
    e = D(2024, 1, 25)
    for day, px, vol, oi in [(D(2024, 1, 1), 200, 1000, 5000), (D(2024, 1, 2), 202, 1000, 5000),
                             (D(2024, 1, 3), 101, 2000, 10500)]:
        fno.save_cash(day, pd.DataFrame([{"symbol": "ABC", "open": px, "high": px, "low": px,
                                          "close": px, "prev_close": px, "volume": vol,
                                          "turnover": 1.0}]))
        save_fut(fno, day, [("ABC", e, oi)])
    acts = pd.DataFrame([
        # the same bonus spelled twice must count once
        {"symbol": "ABC", "ex_date": pd.Timestamp(2024, 1, 3), "purpose": "BONUS 1:1",
         "kind": "bonus", "factor": 2.0},
        {"symbol": "ABC", "ex_date": pd.Timestamp(2024, 1, 3), "purpose": "BONUS  1:1 ",
         "kind": "bonus", "factor": 2.0},
        # announced, but the price never moved that way (postponed): must be ignored
        {"symbol": "ABC", "ex_date": pd.Timestamp(2024, 1, 2), "purpose": "FV SPLIT 10 TO 1",
         "kind": "split", "factor": 10.0}])
    fno.save_actions(acts)
    assert fno.split_factors("ABC").to_dict() == {pd.Timestamp(2024, 1, 3): 2.0}
    c = fno.cash("ABC")
    assert c["close"].tolist() == [100, 101, 101]
    assert c["volume"].tolist() == [2000, 2000, 2000]
    assert fno.cash("ABC", adjusted=False)["close"].tolist() == [200, 202, 101]
    oi = fno.open_interest("ABC")
    assert oi["oi"].tolist() == [10000, 10000, 10500]
    assert oi["oi_chg_pct"].iloc[2] == pytest.approx(5)


def _bars_and_oi(fno, rows):
    """rows: day, price, open interest"""
    for day, px, oi in rows:
        fno.save_cash(day, pd.DataFrame([{"symbol": "ABC", "open": px, "high": px, "low": px,
                                          "close": px, "prev_close": px, "volume": 100,
                                          "turnover": 1.0}]))
        save_fut(fno, day, [("ABC", D(2025, 1, 30), oi)])


def test_split_that_nse_never_listed_is_found_from_price_and_oi(fno):
    """Shriram Finance, 10 Jan 2025: 5-for-1, absent from every corporate-action file."""
    _bars_and_oi(fno, [(D(2025, 1, 8), 2800, 1000), (D(2025, 1, 9), 2800, 1000),
                       (D(2025, 1, 10), 560, 5100)])
    t = fno.split_table("ABC")
    assert t["factor"].tolist() == [5.0] and t["source"].tolist() == ["detected"]
    assert fno.open_interest("ABC")["oi_chg_pct"].iloc[2] == pytest.approx(2)


def test_a_crash_to_half_is_not_taken_for_a_split(fno):
    _bars_and_oi(fno, [(D(2025, 1, 8), 200, 1000), (D(2025, 1, 9), 200, 1000),
                       (D(2025, 1, 10), 100, 1100)])
    assert fno.split_table("ABC").empty  # open interest did not double
    assert fno.cash("ABC")["close"].tolist() == [200, 200, 100]


def test_a_demerger_is_not_taken_for_a_split(fno):
    """Raymond, 14 May 2025: a third of the price was left after Raymond Realty split off."""
    _bars_and_oi(fno, [(D(2025, 5, 12), 1560, 10), (D(2025, 5, 13), 1560, 10),
                       (D(2025, 5, 14), 520, 30)])
    fno.save_actions(pd.DataFrame([{"symbol": "ABC", "ex_date": pd.Timestamp(2025, 5, 14),
                                    "purpose": "DEMERGER", "kind": "demerger", "factor": None}]))
    assert fno.split_table("ABC").empty


def test_unlisted_split_with_a_wild_open_is_found_through_yahoo(fno, store):
    days = [D(2023, 3, 1), D(2023, 3, 2)]
    for d, o, c in zip(days, (1730, 490), (1772, 441), strict=True):
        fno.save_cash(d, pd.DataFrame([{"symbol": "ABC", "open": o, "high": o, "low": c,
                                        "close": c, "prev_close": c, "volume": 9,
                                        "turnover": 1.0}]))
    assert fno.split_table("ABC").empty
    y = pd.DataFrame({"open": 443.0, "high": 443.0, "low": 441.0, "close": [443.0, 441.0],
                      "adj_close": [443.0, 441.0], "volume": 9}, index=pd.DatetimeIndex(days))
    store.upsert_prices("ABC", y)
    assert fno.split_factors("ABC").tolist() == [4.0]


def test_demerger_day_has_no_oi_change(fno):
    _bars_and_oi(fno, [(D(2025, 1, 3), 480, 1000), (D(2025, 1, 6), 455, 400),
                       (D(2025, 1, 7), 455, 440)])
    fno.save_actions(pd.DataFrame([{"symbol": "ABC", "ex_date": pd.Timestamp(2025, 1, 6),
                                    "purpose": "DEMERGER", "kind": "demerger", "factor": None}]))
    chg = fno.open_interest("ABC")["oi_chg_pct"]
    assert math.isnan(chg.iloc[1]) and chg.iloc[2] == pytest.approx(10)


def test_misprinted_nse_headers_are_still_read():
    mto = (b"Security Wise Delivery Position\n10,MTO,28032019,1,1\n"
           b"rade Date <28-MAR-2019>,Settlement Type <N>\n20,1,ABC,EQ,100,40,40.00\n")
    assert nse.parse_delivery(mto, D(2019, 3, 28))["deliv_qty"].tolist() == [40]
    text = b"Securities in Ban For Trade Date 01-JUNE-2017:\n1,RCOM\n"
    assert nse.parse_ban(text, D(2017, 6, 1)) == ["RCOM"]
    with pytest.raises(nse.WrongDay):
        nse.parse_ban(text, D(2017, 6, 2))


def test_excel_file_named_csv_falls_back_to_the_other_delivery_file(monkeypatch):
    a = nse.NSEArchive()
    got = {"sec_bhavdata_full_08082022.csv": RawFile("ok", "sec_bhavdata_full_08082022.csv", b"PK"),
           "MTO_08082022.DAT": RawFile("ok", "MTO_08082022.DAT", b"x")}
    monkeypatch.setattr(a, "_get", lambda url: got[url.rsplit("/", 1)[-1]])
    assert a.fetch("delivery", D(2022, 8, 8)).name == "MTO_08082022.DAT"
    got["MTO_08082022.DAT"] = RawFile("missing", "")
    assert a.fetch("delivery", D(2022, 8, 8)).status == "error"


def test_comma_inside_a_corporate_action_does_not_lose_the_file():
    day = D(2024, 8, 21)
    b = nse.parse_bundle(bundle(day, [("ABC", 1, 1, 1, 1, 1, 1)], [
        ("SURYAROSNI", D(2024, 8, 23), "DIV - RS 2,50 PER SH"),
        ("ABC", D(2024, 8, 23), "BONUS 1:1")]), day)
    assert b.actions["purpose"].tolist() == ["DIV - RS 2,50 PER SH", "BONUS 1:1"]


def test_stock_missing_from_the_bundle_gets_its_price_from_the_delivery_file(store, fno, cfg):
    d = D(2024, 1, 9)
    files = day_files(d)
    files["bundle", d] = bundle(d, [("NOTFNO", 9, 9, 9, 9, 9, 9)])
    make_updater(store, cfg, files).update(start=d, end=d)
    assert fno.cash("ABC")["volume"].tolist() == [5000]
    files["bundle", d] = day_files(d)["bundle", d]
    make_updater(store, cfg, files).update(start=d, end=d, refetch=True)
    assert fno.cash("ABC")["close"].tolist() == [200]  # the bundle's own price wins


def test_weekend_session_is_found_without_the_index_calendar(store, fno, cfg):
    fri, sat, mon = D(2024, 1, 5), D(2024, 1, 6), D(2024, 1, 8)
    files = {**day_files(fri, 1000), **day_files(sat, 1500), **day_files(mon, 1500)}
    make_updater(store, cfg, files).update(start=fri, end=mon)
    assert {status_of(fno)[s, 6] for s in nse.SOURCES} == {"ok"}
    assert fno.open_interest("ABC")["oi_chg_pct"].tolist()[1:] == [pytest.approx(50), 0]


def test_old_delivery_file_with_another_days_data_is_a_final_gap(store, fno, cfg):
    d = D(2024, 1, 2)
    files = day_files(d)
    files["delivery", d] = delivery(D(2024, 1, 1), [("ABC", "EQ", 7, 7)])
    up = make_updater(store, cfg, files)
    up.update(start=d, end=d)
    assert status_of(fno)["delivery", 2] == "missing" and fno.delivery("ABC").empty
    n = len(up.archive.calls)
    up.update(start=d, end=d)
    assert len(up.archive.calls) == n


def test_bundle_with_another_years_prices_is_replaced(store, fno, cfg):
    """2 Jan 2018: NSE's bundle holds the prices of 2 Jan 2019."""
    d, names = D(2024, 1, 2), [f"S{i}" for i in range(25)]
    files = day_files(d)
    files["fo", d] = fo_new(d, [(n, E1, 200.0, 40, 250, 1000) for n in names])
    files["bundle", d] = bundle(d, [(n, 120, 120, 120, 120, 120, 50) for n in names])
    up = make_updater(store, cfg, files)
    csv = "SYMBOL,SERIES,OPEN,HIGH,LOW,CLOSE,LAST,PREVCLOSE,TOTTRDQTY,TOTTRDVAL,TIMESTAMP\n"
    csv += "".join(f"{n},EQ,199,199,199,199,199,198,60,11940,02-JAN-2024\n" for n in names)
    up.archive.fetch_plain_prices = lambda day: RawFile("ok", "cm02JAN2024bhav.csv", csv.encode())
    up.update(start=d, end=d)
    assert status_of(fno)["bundle", 2] == "ok"
    assert fno.cash("S3")["close"].tolist() == [199]

    up.archive.fetch_plain_prices = lambda day: RawFile("missing", "")
    up.update(start=d, end=d, refetch=True)
    assert status_of(fno)["bundle", 2] == "error"


def test_small_bonus_and_a_notice_listed_with_two_ratios(fno):
    """City Union Bank, Jul 2017 and Jul 2018."""
    _bars_and_oi(fno, [(D(2017, 7, 12), 183, 10), (D(2017, 7, 13), 173, 11),
                       (D(2018, 7, 9), 187, 10), (D(2018, 7, 10), 183, 11)])
    ex1, ex2 = pd.Timestamp(2017, 7, 13), pd.Timestamp(2018, 7, 10)
    fno.save_actions(pd.DataFrame([
        {"symbol": "ABC", "ex_date": ex1, "purpose": "BONUS 1:1", "kind": "bonus", "factor": 2.0},
        {"symbol": "ABC", "ex_date": ex1, "purpose": "BONUS 1:10", "kind": "bonus", "factor": 1.1},
        {"symbol": "ABC", "ex_date": ex2, "purpose": "BONUS 1:10", "kind": "bonus", "factor": 1.1},
    ]))
    assert fno.split_factors("ABC").to_dict() == {ex1: 1.1, ex2: 1.1}


def test_prices_after_a_stock_left_fno_are_kept(store, cfg, tmp_path):
    """OLD had futures on 8 Jan and none from 9 Jan; its 9 Jan price must still load."""
    d1, d2 = D(2024, 1, 8), D(2024, 1, 9)
    files = {**day_files(d1), **day_files(d2)}
    files["bundle", d2] = bundle(d2, [("ABC", 5, 5, 5, 5, 5, 5), ("OLD", 7, 7, 7, 7, 7, 7)])
    fno = FnoStore(store.engine)
    make_updater(store, cfg, files).update(start=d1, end=d2)
    assert fno.cash("OLD").empty  # nothing says OLD was ever in F&O
    (tmp_path / "uni" / "fno_past.txt").write_text("OLD\n")
    make_updater(store, cfg, files).update(start=d1, end=d2, refetch=True)
    assert fno.cash("OLD")["close"].tolist() == [7]
    assert (tmp_path / "uni" / "fno_past.txt").read_text().split() == ["ABC", "OLD"]


def test_oi_change_is_unknown_after_a_missing_day(fno):
    e = D(2024, 1, 25)
    save_fut(fno, D(2024, 1, 1), [("ABC", e, 1000)])
    fno.log_file("fo", D(2024, 1, 2), "missing")
    save_fut(fno, D(2024, 1, 3), [("ABC", e, 2000)])
    save_fut(fno, D(2024, 1, 4), [("ABC", e, 2100)])
    save_fut(fno, D(2024, 1, 5), [("OTHER", e, 1)])  # ABC absent for a day
    save_fut(fno, D(2024, 1, 8), [("ABC", e, 2100)])
    chg = fno.open_interest("ABC")["oi_chg_pct"].tolist()
    assert [math.isnan(x) for x in chg] == [True, True, False, True]
    assert chg[2] == pytest.approx(5)


def test_later_files_do_not_change_earlier_oi_or_membership(fno):
    rng = np.random.default_rng(1)
    days = [d.date() for d in pd.bdate_range("2024-01-01", periods=40)]
    exp = [D(2024, 1, 25), D(2024, 2, 29), D(2024, 3, 28)]
    part = None
    for i, day in enumerate(days):
        save_fut(fno, day, [("ABC", e, int(rng.integers(1000, 9000))) for e in exp if e >= day])
        fno.clear_cache()
        if i == 24:
            part = fno.open_interest("ABC"), fno.membership()
    full = fno.open_interest("ABC")
    pd.testing.assert_frame_equal(part[0], full.iloc[:25])
    pd.testing.assert_frame_equal(part[1], fno.membership().iloc[:25])


# ------------------------------------------------------------------ universe and renames
def test_universe_is_the_list_of_that_day(fno):
    save_fut(fno, D(2020, 1, 1), [("GONE", D(2020, 1, 30), 10), ("STAYS", D(2020, 1, 30), 10)])
    save_fut(fno, D(2024, 1, 1), [("STAYS", E1, 10), ("JOINED", E1, 10)])
    assert fno.members(D(2020, 1, 1)) == ["GONE", "STAYS"]
    assert fno.members(D(2024, 1, 1)) == ["JOINED", "STAYS"]
    assert fno.members(D(2022, 1, 1)) == []  # no file: no list, never a neighbouring day's
    assert fno.current_members() == ["JOINED", "STAYS"]


def test_renamed_stock_keeps_one_history_and_reused_symbol_does_not_leak(fno):
    fno.save_symbol_changes(pd.DataFrame(
        [("OLD", "MID", pd.Timestamp(2020, 6, 1)), ("MID", "NEW", pd.Timestamp(2022, 6, 1))],
        columns=["old", "new", "date"]))

    def bar(day, sym, px):
        fno.save_cash(day, pd.DataFrame([{"symbol": sym, "open": px, "high": px, "low": px,
                                          "close": px, "prev_close": px, "volume": 1,
                                          "turnover": 1.0}]))
    bar(D(2020, 5, 1), "OLD", 1.0)
    bar(D(2021, 5, 3), "MID", 2.0)
    bar(D(2023, 5, 2), "NEW", 3.0)
    bar(D(2023, 5, 2), "OLD", 99.0)  # another company got the freed symbol
    assert fno.cash("NEW")["close"].tolist() == [1, 2, 3]
    assert fno.canonical("OLD", D(2020, 5, 1)) == "NEW"
    assert fno.canonical("OLD", D(2023, 5, 2)) == "OLD"
    assert fno.alias_names(["NEW"]) == {"OLD", "MID", "NEW"}


# ------------------------------------------------------------------ updater
NOW = dt.datetime(2024, 1, 10, 20, 0, tzinfo=dt.UTC)  # Thu 11 Jan, 01:30 IST


def day_files(day: D, oi=1000) -> dict:
    return {
        ("fo", day): fo_new(day, [("ABC", E1, 200.0, 40, 250, oi)]),
        ("bundle", day): bundle(day, [("ABC", 199, 202, 198, 200, 199, 5000),
                                      ("NOTFNO", 9, 9, 9, 9, 9, 9)],
                                meetings="ABC Ltd ABC : 19-JAN-2024 : Financial Results"),
        ("delivery", day): delivery(day, [("ABC", "EQ", 5000, 2000), ("NOTFNO", "EQ", 9, 9)]),
        ("ban", day): ban(day, ["ABC"] if day.day == 9 else []),
    }


def make_updater(store, cfg, files, now=NOW):
    return FnoUpdater(store, cfg, archive=FakeArchive(files), now=now)


def status_of(fno) -> dict:
    return {(f.source, f.date.day): f.status for f in fno.files().itertuples()}


def test_update_stores_logs_gaps_and_resumes(store, fno, cfg):
    cfg.fno.history_years = 13 / 365.25
    days = [D(2024, 1, d) for d in (1, 2, 3, 4, 5, 8, 9, 10)]
    files = {k: v for d in days for k, v in day_files(d).items()}
    del files["delivery", D(2024, 1, 2)]  # NSE lost this one long ago
    del files["delivery", D(2024, 1, 10)]  # last night's is not out yet
    files["fo", D(2024, 1, 4)] = RawFile("error", "x", detail="HTTP 503")
    for s in ("fo", "bundle", "delivery", "ban"):  # 3 Jan is a holiday...
        files.pop((s, D(2024, 1, 3)))
    files["delivery", D(2024, 1, 3)] = delivery(D(2024, 1, 2), [("ABC", "EQ", 7, 7)])  # ...reposted

    up = make_updater(store, cfg, files)
    rep = up.update(start=D(2024, 1, 1))
    st = status_of(fno)
    assert st["delivery", 2] == "missing" and st["delivery", 10] == "pending"
    assert st["fo", 4] == "error" and any("503" in p for p in rep.problems)
    assert {st[s, 3] for s in nse.SOURCES} == {"holiday"}
    assert fno.members(D(2024, 1, 9)) == ["ABC"] and fno.banned(D(2024, 1, 9)) == ["ABC"]
    assert fno.delivery("ABC").loc["2024-01-09"] == pytest.approx(40)
    assert fno.cash("NOTFNO").empty  # only F&O and Nifty 500 stocks are kept
    assert {st[x, 6] for x in nse.SOURCES} == {"holiday"}  # an ordinary Saturday...
    assert [c for c in up.archive.calls if c[1] == D(2024, 1, 6)] == [("fo", D(2024, 1, 6))]

    # second run: only the unfinished pairs are asked for again, and they fill in
    files["delivery", D(2024, 1, 10)] = day_files(D(2024, 1, 10))["delivery", D(2024, 1, 10)]
    files["fo", D(2024, 1, 4)] = day_files(D(2024, 1, 4))["fo", D(2024, 1, 4)]
    up = make_updater(store, cfg, files)
    up.update(start=D(2024, 1, 1))
    assert sorted(up.archive.calls) == [("delivery", D(2024, 1, 10)), ("fo", D(2024, 1, 4))]
    st = status_of(fno)
    assert st["delivery", 10] == st["fo", 4] == "ok"

    r = fno.results_dates("ABC")
    assert r["meeting_date"].tolist() == [D(2024, 1, 19)]
    assert r["announced"].tolist() == [D(2024, 1, 1)]  # the first notice, so no hindsight


def test_yesterday_without_files_waits_instead_of_becoming_a_holiday(store, fno, cfg):
    up = make_updater(store, cfg, {})
    up.update(start=D(2024, 1, 10))
    assert set(status_of(fno).values()) == {"pending"}


def test_time_budget_stops_early_and_says_what_is_left(store, cfg):
    cfg.fno.history_years = 1
    rep = make_updater(store, cfg, {}).update(budget_min=0)
    assert rep.left > 900 and not rep.counts


def test_manual_import(store, fno, cfg, tmp_path):
    folder = tmp_path / "in"
    folder.mkdir()
    d = D(2024, 1, 9)
    f = day_files(d)
    (folder / "BhavCopy_NSE_FO_0_0_0_20240109_F_0000.csv.zip").write_bytes(f["fo", d])
    (folder / "sec_bhavdata_full_09012024.csv").write_bytes(f["delivery", d])
    (folder / "sec_bhavdata_full_10012024.csv").write_bytes(f["delivery", d])  # stale repost
    (folder / "notes.txt").write_text("hello")
    rep = make_updater(store, cfg, {}).import_path(folder)
    assert rep.counts["ok"] == 2
    assert len(rep.problems) == 2  # the stale file and notes.txt are reported, not loaded
    got = fno.files()
    assert set(got["origin"]) == {"manual"} and len(got) == 2
    assert (tmp_path / "uni" / "fno.csv").read_text().splitlines()[1].split(",")[2] == "ABC"


def test_downloader_tells_missing_from_failed():
    class Resp:
        def __init__(self, code, content=b""):
            self.status_code, self.content = code, content

    class Http:
        def __init__(self, answers):
            self.answers, self.n = answers, 0

        def get(self, url, **kw):
            self.n += 1
            return self.answers[min(self.n - 1, len(self.answers) - 1)]

    def run(*answers):
        h = Http(answers)
        a = nse.NSEArchive(1000, session=h, sleep=lambda s: None)
        return a.fetch("fo", D(2026, 12, 24)), h.n

    assert run(Resp(404))[0].status == "missing"
    assert run(Resp(302))[0].status == "missing"  # NSE's "page not found" redirect
    f, n = run(Resp(503))
    assert (f.status, f.detail, n) == ("error", "HTTP 503", 3)
    assert run(Resp(200, b"<html>blocked</html>"))[0].status == "error"
    assert run(Resp(503), Resp(200, b"PK.."))[0].status == "ok"


# ------------------------------------------------------------------ coverage page
def test_coverage_counts_gaps_by_day_and_source(store, fno, cfg):
    cfg.fno.history_years = 9 / 365.25
    days = [D(2024, 1, d) for d in (2, 3, 4, 5, 8, 9, 10)]
    files = {k: v for d in days for k, v in day_files(d).items()}
    del files["delivery", D(2024, 1, 4)]
    make_updater(store, cfg, files).update()
    # Yahoo has the index on every day but the 8th, and no VIX at all
    px = pd.DataFrame({c: 1.0 for c in ("open", "high", "low", "close", "adj_close", "volume")},
                      index=pd.DatetimeIndex([d for d in days if d.day != 8]))
    store.upsert_prices("^NSEI", px)
    c = build_coverage(store, cfg, now=NOW)
    by = {s["key"]: s for s in c["sources"]}
    assert (by["fo"]["ok"], by["fo"]["gaps"], by["fo"]["last"]) == (7, 0, "2024-01-10")
    assert (by["delivery"]["ok"], by["delivery"]["gaps"]) == (6, 1)
    assert by["^NSEI"]["gaps"] == 1 and by["^INDIAVIX"]["not_loaded"] == 7
    assert {(g["date"], g["source"]) for g in c["gaps"]} == {
        ("2024-01-04", "delivery"), ("2024-01-08", "^NSEI")}
    assert c["fno"]["count"] == 1 and c["grid"]["fo"]["2024"]["ok"] == 7
    assert FnoReport().summary().startswith("NSE files: 0 stored")
