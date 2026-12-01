import json
import math
import os
import tempfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Lock

import requests
import pandas as pd
from pathlib import Path
from datetime import date, datetime, timedelta, timezone

TZ = timezone(timedelta(hours=3, minutes=30))
PROJECT_DIR = Path(__file__).resolve().parent
DATA_DIR = PROJECT_DIR / "data"
CSV_PATH = DATA_DIR / "gold_funds.csv"
HISTORY_CSV_PATH = DATA_DIR / "gold_funds_history.csv"
REFRESH_STATUS_PATH = DATA_DIR / "refresh_status.json"
_refresh_lock = Lock()
COL_ORDER = [
    "symbol",
    "fund_name",
    "observed_at",
    "market_date",
    "last_price",
    "nav",
    "nav_bubble",
]

TSETMC_BASE = "https://cdn.tsetmc.com/api"
HEADERS = {"User-Agent": "Mozilla/5.0"}

symbols = {
    "طلا": "46700660505281786" , "آلتون": "28374437855144739", "زر": "33254899395816171", "درنا": "17248898258246807", "گلدیس": "68376789401977331", "لیان": "6362118829011821",
    "ناب": "30582275818828857", "گوهر": "12390706505809150", "آتش": "56987424987755487", "قیراط": "6237807001018762", "زرگر": "16817885126368964",
    "زروان": "28255729477187163", "مثقال": "32469128621155736", "نفیس": "4626686276232042", "امرالد": "30895446582685604", "زرفام": "33144542989832366", "درخشان": "61805666737517582",
    "تابش": "9089296888187061", "ریتون": "14035144070182412", "جواهر": "38544104313215500", "زمرد": "64795751499397128", "عیار": "34144395039913458", "گنج": "58514988269776425",
    "گلدا": "48968268685622891", "کهربا": "25559236668122210", "جام طلا": "35389487611786089", "میراث": "53633583359422860", "نگین فارس": "53514992320442853", 
    "همیان": "50072269736641214", "رزگلد": "17244733069907210", "رز ترنج": "20244389840999638"
}

# Long legal/display names copied from the Bourseview fund titles.
FUND_NAMES = {
    "طلا": "صندوق س. کالای پارسیان",
    "گوهر": "صندوق س.کالای کیان",
    "عیار": "صندوق طلای عیار مفید",
    "کهربا": "صندوق س. کالای کهربا",
    "مثقال": "صندوق س.کالای آگاه",
    "زرفام": "صندوق س.کالای آشنا",
    "نفیس": "صندوق س.کالای صبا",
    "گنج": "صندوق س. سیمای کاردان",
    "ناب": "صندوق س.پشتوانه طلا نهایت نگر",
    "آلتون": "صندوق س. کالای آسمان",
    "جواهر": "صندوق س.کالای دنای زاگرس",
    "تابش": "صندوق س.کالای تابان تمدن",
    "زروان": "صندوق س.کالای ویستا",
    "درخشان": "صندوق س.کالای آبان",
    "لیان": "صندوق س.کالای دیبای معیار",
    "آتش": "صندوق س.کالای کهکشان فیروزه",
    "قیراط": "صندوق س.کالای درفش دماوند",
    "زمرد": "صندوق س.کالای زمرد بیدار",
    "امرالد": "صندوق س. کالای کیمیا",
    "گلدیس": "صندوق س.پشتوانه طلا گلدیس نوین",
    "رز ترنج": "صندوق س.کالای ترنج",
    "درنا": "صندوق س.پشتوانه طلای درنا",
    "زرگر": "صندوق س.کالای کارآمد",
    "ریتون": "صندوق س. کالای پاسارگاد",
    "گلدا": "صندوق س.کالای پاداش",
    "رزگلد": "صندوق س. کالای آرمان آتی",
    "جام طلا": "صندوق س.مبتنی بر کالای فارابی",
    "نگین فارس": "صندوق س.طلا زردیس خلیج فارس",
    "همیان": "صندوق س.پشتوانه طلا همیان سپهر",
    "میراث": "صندوق س.کالای کوروش",
    "زر": "صندوق س.کالای امید ثروت ایران",
}


def _get_tsetmc(path: str) -> dict:
    url = f"{TSETMC_BASE}/{path}"
    for attempt in range(2):
        try:
            response = requests.get(url, headers=HEADERS, timeout=(5, 15))
            response.raise_for_status()
            return response.json()
        except (requests.Timeout, requests.ConnectionError):
            if attempt:
                raise


def _fetch_price_info(idx: str) -> dict:
    data = _get_tsetmc(f"ClosingPrice/GetClosingPriceInfo/{idx}")["closingPriceInfo"]
    market_date = data.get("dEven") or data.get("finalLastDate")
    if not market_date:
        raise ValueError("TSETMC did not return a market date")
    price = float(data["pDrCotVal"])
    if not math.isfinite(price) or price <= 0:
        raise ValueError("TSETMC did not return a valid last price")
    session_date = date.fromisoformat(str(market_date))
    return {"last_price": price, "market_date": session_date.isoformat()}


def _fetch_nav(idx: str) -> float:
    etf = _get_tsetmc(f"Fund/GetETFByInsCode/{idx}").get("etf") or {}
    for field in ("pRedTran", "pSubTran"):
        nav = float(etf.get(field) or 0)
        if math.isfinite(nav) and nav > 0:
            return nav
    raise ValueError("TSETMC did not return a valid NAV")


def _collect_one_fund(key: str, idx: str) -> dict:
    row = {"symbol": key, "fund_name": FUND_NAMES[key]}
    row.update(_fetch_price_info(idx))
    row["nav"] = _fetch_nav(idx)
    row["observed_at"] = datetime.now(TZ)
    row["nav_bubble"] = (row["last_price"] - row["nav"]) / row["nav"] * 100
    return row


def normalize_snapshot(frame: pd.DataFrame) -> pd.DataFrame:
    """Use market session dates; migrate legacy ``created_at`` CSVs on read."""
    normalized = frame.copy()
    if "observed_at" not in normalized.columns:
        normalized["observed_at"] = normalized["created_at"]
    observed_at = pd.to_datetime(normalized["observed_at"], format="mixed", utc=True)
    normalized["observed_at"] = observed_at.dt.tz_convert(TZ)

    if "market_date" not in normalized.columns:
        normalized["market_date"] = normalized["observed_at"].dt.strftime("%Y-%m-%d")
    else:
        market_dates = pd.to_datetime(
            normalized["market_date"].astype(str), format="mixed", errors="coerce"
        )
        normalized["market_date"] = market_dates.dt.strftime("%Y-%m-%d")
        if normalized["market_date"].isna().any():
            raise ValueError("TSETMC returned an invalid market date")

    if "fund_name" not in normalized.columns:
        normalized.insert(1, "fund_name", normalized["symbol"].map(FUND_NAMES))
    else:
        normalized["fund_name"] = normalized["fund_name"].fillna(
            normalized["symbol"].map(FUND_NAMES)
        )
    return normalized[COL_ORDER]


def collect_gold_funds_data() -> pd.DataFrame:
    rows = []
    with ThreadPoolExecutor(max_workers=min(8, len(symbols))) as executor:
        futures = {
            key: executor.submit(_collect_one_fund, key, idx)
            for key, idx in symbols.items()
        }
        for key, idx in symbols.items():
            try:
                rows.append(futures[key].result())
            except Exception as error:
                print(f"Skipping {key} ({idx}): {error}")
    return pd.DataFrame(rows, columns=COL_ORDER)


@contextmanager
def _atomic_writer(path: Path):
    """Keep the previous file available to readers until the new one is complete."""
    # Use a unique temporary file: multiple Streamlit sessions can refresh at
    # the same time, and sharing one ``.tmp`` path can interleave their writes.
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", newline="", dir=path.parent,
            prefix=f".{path.name}.", suffix=".tmp", delete=False,
        ) as handle:
            temporary_path = Path(handle.name)
            yield handle
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_path, path)
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


def write_csv_atomic(frame: pd.DataFrame, path: Path) -> None:
    with _atomic_writer(path) as handle:
        frame.to_csv(handle, index=False)


def append_daily_snapshot(snapshot: pd.DataFrame) -> pd.DataFrame:
    """Keep the latest snapshot for each fund in each TSETMC market session."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    current = normalize_snapshot(snapshot)
    if HISTORY_CSV_PATH.exists() and HISTORY_CSV_PATH.stat().st_size:
        history = pd.concat(
            [normalize_snapshot(pd.read_csv(HISTORY_CSV_PATH)), current], ignore_index=True
        )
    else:
        history = current
    history = (
        history.sort_values("observed_at")
        .drop_duplicates(["symbol", "market_date"], keep="last")
        .sort_values(["symbol", "market_date", "observed_at"])
        .reset_index(drop=True)
    )
    write_csv_atomic(history, HISTORY_CSV_PATH)
    return history


def refresh_gold_funds() -> dict:
    """Refresh all funds and carry forward the last known quote for failed symbols."""
    # Streamlit sessions share these files. Publish one refresh at a time so a
    # slower request cannot overwrite another session's newer quote or history.
    with _refresh_lock:
        fresh = collect_gold_funds_data()
        cached = None
        if not fresh.empty:
            fresh = normalize_snapshot(fresh)
            for path in (CSV_PATH, HISTORY_CSV_PATH):
                if path.exists() and path.stat().st_size:
                    cached = normalize_snapshot(pd.read_csv(path))
                    break
            if cached is not None:
                # The exchange can return an older session than one we already have.
                saved_dates = fresh["symbol"].map(cached.groupby("symbol")["market_date"].max())
                fresh = fresh[fresh["market_date"].ge(saved_dates.fillna(""))]

        if not fresh.empty:
            observations = fresh
            if cached is not None and CSV_PATH.exists():
                # Include any snapshot-only observations with their original dates.
                observations = pd.concat([cached, fresh], ignore_index=True)
            history = append_daily_snapshot(observations)
            latest = history[history["symbol"].isin(symbols)].drop_duplicates("symbol", keep="last")
            write_csv_atomic(latest, CSV_PATH)

        updated = set(fresh["symbol"])
        failed = [symbol for symbol in symbols if symbol not in updated]
        status = {
            "mode": "cached" if fresh.empty else ("partial" if failed else "live"),
            "last_attempt_at": datetime.now(TZ).isoformat(),
            "funds": len(fresh),
            "failed_symbols": failed,
        }
        with _atomic_writer(REFRESH_STATUS_PATH) as handle:
            json.dump(status, handle, ensure_ascii=False)
        return status


def main() -> int:
    status = refresh_gold_funds()
    print(f"Updated {status['funds']}/{len(symbols)} gold funds.")
    return 1 if status["failed_symbols"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
