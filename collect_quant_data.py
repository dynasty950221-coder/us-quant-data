import json
import math
import time
from datetime import datetime, timezone
from io import StringIO
from pathlib import Path

import pandas as pd
import requests
import yfinance as yf

OUT_PATH = Path("data.json")
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}

FALLBACK_TICKERS = [
    "AAPL", "MSFT", "NVDA", "AMZN", "GOOGL", "META", "TSLA", "AVGO", "COST", "NFLX",
    "AMD", "PEP", "ADBE", "CSCO", "TMUS", "INTC", "CMCSA", "TXN", "AMGN", "HON",
    "QCOM", "ISRG", "BKNG", "VRTX", "ADP", "GILD", "MU", "LRCX", "PANW", "KLAC",
    "JPM", "BAC", "WFC", "GS", "MS", "BLK", "XOM", "CVX", "JNJ", "PG",
    "HD", "MRK", "ABBV", "KO", "CRM", "ACN", "MCD", "LIN", "PM", "UNH",
]


def _flatten_cols(df: pd.DataFrame) -> list[str]:
    if isinstance(df.columns, pd.MultiIndex):
        return [" ".join(str(x) for x in col).strip() for col in df.columns]
    return [str(col).strip() for col in df.columns]


def _find_ticker_series(tables: list[pd.DataFrame]) -> pd.Series | None:
    candidates = ("ticker", "symbol", "stock symbol")
    for df in tables:
        cols = _flatten_cols(df)
        for idx, col_name in enumerate(cols):
            low = col_name.lower()
            if any(key in low for key in candidates):
                return df.iloc[:, idx].dropna().astype(str)
    return None


def fetch_tickers() -> list[tuple[str, str]]:
    universe: dict[str, set[str]] = {}

    try:
        sp_html = requests.get(
            "https://en.wikipedia.org/wiki/List_of_S%26P_500_companies",
            headers=HEADERS,
            timeout=20,
        ).text
        sp_series = _find_ticker_series(pd.read_html(StringIO(sp_html)))
        if sp_series is not None:
            for raw in sp_series:
                t = raw.strip().replace(".", "-")
                if t and t.isalpha() or "-" in t:
                    universe.setdefault(t, set()).add("SP500")
    except Exception:
        pass

    try:
        nq_html = requests.get(
            "https://en.wikipedia.org/wiki/Nasdaq-100",
            headers=HEADERS,
            timeout=20,
        ).text
        nq_series = _find_ticker_series(pd.read_html(StringIO(nq_html)))
        if nq_series is not None:
            for raw in nq_series:
                t = raw.strip().replace(".", "-")
                if t and (t.isalpha() or "-" in t):
                    universe.setdefault(t, set()).add("NASDAQ100")
    except Exception:
        pass

    if not universe:
        for t in FALLBACK_TICKERS:
            universe.setdefault(t, set()).add("CORE")

    return sorted((t, ",".join(sorted(idx))) for t, idx in universe.items())


def safe_div(a, b):
    if a is None or b is None:
        return None
    try:
        a, b = float(a), float(b)
        if math.isnan(a) or math.isnan(b) or b == 0:
            return None
        return a / b
    except (TypeError, ValueError):
        return None


def calc_momentum_12m(ticker_obj) -> float | None:
    hist = ticker_obj.history(period="1y", interval="1d", auto_adjust=True)
    if hist is None or len(hist) < 20:
        return None
    start_price = float(hist["Close"].iloc[0])
    end_price = float(hist["Close"].iloc[-1])
    ratio = safe_div(end_price - start_price, start_price)
    return round(ratio * 100, 2) if ratio is not None else None


def extract_ebit_and_ev(ticker_obj, info: dict) -> tuple[float | None, float | None, float | None]:
    market_cap = info.get("marketCap")
    total_debt = info.get("totalDebt")
    cash = info.get("totalCash")

    ebit = info.get("ebitda")
    try:
        inc = ticker_obj.ttm_income_stmt
        if inc is not None and not inc.empty:
            for label in ("EBIT", "Operating Income"):
                if label in inc.index:
                    val = inc.loc[label].dropna()
                    if not val.empty:
                        ebit = float(val.iloc[0])
                        break
    except Exception:
        pass

    ev = info.get("enterpriseValue")
    if ev is None and market_cap is not None:
        debt_val = float(total_debt or 0)
        cash_val = float(cash or 0)
        ev = float(market_cap) + debt_val - cash_val

    ebit_ev_pct = None
    ratio = safe_div(ebit, ev)
    if ratio is not None:
        ebit_ev_pct = round(ratio * 100, 2)

    return ebit, ev, ebit_ev_pct


def main():
    tickers = fetch_tickers()
    rows = []
    errors = []

    for i, (ticker, indexes) in enumerate(tickers, start=1):
        try:
            tk = yf.Ticker(ticker)
            info = tk.info or {}
            price = info.get("currentPrice") or info.get("regularMarketPrice")
            if price is None:
                continue

            market_cap = info.get("marketCap")
            ebit, ev, ebit_ev_pct = extract_ebit_and_ev(tk, info)
            mom_12m = calc_momentum_12m(tk)

            roe_raw = info.get("returnOnEquity")
            roic_proxy = info.get("returnOnAssets")
            per = info.get("trailingPE")
            pbr = info.get("priceToBook")

            rows.append({
                "ticker": ticker,
                "name": info.get("shortName") or info.get("longName") or ticker,
                "indexes": indexes,
                "sector": info.get("sector") or "Unknown",
                "price": round(float(price), 2),
                "marketCapB": round(float(market_cap) / 1e9, 2) if market_cap else None,
                "evB": round(float(ev) / 1e9, 2) if ev else None,
                "ebitB": round(float(ebit) / 1e9, 2) if ebit else None,
                "ebitEvPct": ebit_ev_pct,
                "roicProxyPct": round(float(roic_proxy) * 100, 2) if roic_proxy is not None else None,
                "roePct": round(float(roe_raw) * 100, 2) if roe_raw is not None else None,
                "per": round(float(per), 2) if per is not None else None,
                "pbr": round(float(pbr), 2) if pbr is not None else None,
                "momentum12mPct": mom_12m,
                "eps": round(float(info["trailingEps"]), 2) if isinstance(info, dict) and info.get("trailingEps") is not None else None,
                "forwardEps": round(float(info["forwardEps"]), 2) if isinstance(info, dict) and info.get("forwardEps") is not None else None,
                "fcfYieldPct": (
                    round((float(info["freeCashflow"]) / float(info["marketCap"])) * 100, 2)
                    if isinstance(info, dict)
                    and info.get("freeCashflow") is not None
                    and isinstance(info.get("marketCap"), (int, float))
                    and info["marketCap"] > 0
                    else None
                ),
                "evEbitda": round(float(info["enterpriseToEbitda"]), 2) if isinstance(info, dict) and info.get("enterpriseToEbitda") is not None else None,
                "totalDebtB": round(float(info["totalDebt"]) / 1e9, 2) if isinstance(info, dict) and info.get("totalDebt") is not None else None,
                "totalCashB": round(float(info["totalCash"]) / 1e9, 2) if isinstance(info, dict) and info.get("totalCash") is not None else None,
            })
        except Exception as exc:
            errors.append({"ticker": ticker, "error": str(exc)})

        if i % 25 == 0:
            time.sleep(1.0)

    payload = {
        "updatedAtUtc": datetime.now(timezone.utc).isoformat(),
        "universe": "SP500+NASDAQ100",
        "count": len(rows),
        "errorCount": len(errors),
        "items": rows,
        "errors": errors[:50],
    }

    OUT_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Saved {len(rows)} items to {OUT_PATH} (errors: {len(errors)})")


if __name__ == "__main__":
    main()
