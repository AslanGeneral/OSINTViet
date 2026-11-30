"""Trading Economics scraper for stock indices and macro indicators.

The scraper never serves bundled synthetic numbers.  A country response is
labelled with ``data_source``:

* ``live`` - freshly parsed from the Trading Economics page in this call;
* ``cache`` - a previous successful live scrape held in memory;
* ``unavailable`` - nothing has been fetched yet (empty lists plus an error).

Numeric values are parsed from the page table.  If the table or expected rows
cannot be found, the scrape fails explicitly and the caller sees the failure
instead of fabricated data.
"""

from __future__ import annotations

import copy
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from bs4 import BeautifulSoup

from app.scrapers.base_crawler import BaseChromiumCrawler

_COUNTRY_META: Dict[str, Dict[str, str]] = {
    "us": {
        "country_name": "Mỹ",
        "currency": "USD",
        "te_slug": "united-states",
        "index_symbol": "S&P 500",
        "index_name": "S&P 500 Index",
    },
    "uk": {
        "country_name": "Anh",
        "currency": "GBP",
        "te_slug": "united-kingdom",
        "index_symbol": "FTSE 100",
        "index_name": "FTSE 100 Index",
    },
    "china": {
        "country_name": "TQ",
        "currency": "CNY",
        "te_slug": "china",
        "index_symbol": "SSEC",
        "index_name": "Shanghai Composite",
    },
    "vietnam": {
        "country_name": "Việt Nam",
        "currency": "VND",
        "te_slug": "vietnam",
        "index_symbol": "VN-INDEX",
        "index_name": "VN-Index (HOSE)",
    },
}

_COUNTRY_KEY_MAP = {
    "my": "us",
    "mỹ": "us",
    "us": "us",
    "usa": "us",
    "anh": "uk",
    "uk": "uk",
    "united kingdom": "uk",
    "tq": "china",
    "trung quốc": "china",
    "trung quoc": "china",
    "china": "china",
    "cn": "china",
    "vietnam": "vietnam",
    "việt nam": "vietnam",
    "viet nam": "vietnam",
    "vn": "vietnam",
}

# (substring in the Trading Economics label, code, Vietnamese label, unit)
_INDICATOR_SPECS: List[Tuple[str, str, str, str]] = [
    ("gdp growth", "GDP", "Tăng trưởng GDP YoY", "%"),
    ("gdp annual growth", "GDP", "Tăng trưởng GDP YoY", "%"),
    ("inflation rate", "CPI", "Lạm phát CPI YoY", "%"),
    ("interest rate", "INTEREST", "Lãi suất điều hành", "%"),
    ("unemployment rate", "UNEMP", "Tỷ lệ thất nghiệp", "%"),
    ("government debt to gdp", "DEBT_GDP", "Nợ công / GDP", "%"),
    ("balance of trade", "TRADE_BALANCE", "Cán cân thương mại", "USD"),
    ("current account", "CURRENT_ACCOUNT", "Cán cân vãng lai", "USD"),
    ("currency", "FX", "Tỷ giá", ""),
]

_NUMBER_RE = re.compile(r"[-+]?\d[\d,]*(?:\.\d+)?")


def _normalize_country(country: str) -> str:
    return _COUNTRY_KEY_MAP.get((country or "").strip().lower(), "vietnam")


def _parse_number(text: str) -> Optional[float]:
    match = _NUMBER_RE.search((text or "").replace("\u2212", "-"))
    if match is None:
        return None
    raw = match.group(0).replace(",", "")
    try:
        value = float(raw)
    except ValueError:
        return None
    if value != value or value in (float("inf"), float("-inf")):
        return None
    return value


def _find_column(headers: List[str], *candidates: str) -> Optional[int]:
    for index, header in enumerate(headers):
        normalized = header.strip().lower()
        if any(candidate == normalized for candidate in candidates):
            return index
    for index, header in enumerate(headers):
        normalized = header.strip().lower()
        if any(candidate in normalized for candidate in candidates):
            return index
    return None


def _trend(current: Optional[float], previous: Optional[float]) -> str:
    if current is None or previous is None or current == previous:
        return "flat"
    return "up" if current > previous else "down"


def _parse_tables(html: str, country_key: str) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Parse indicator and stock rows from Trading Economics HTML tables."""
    soup = BeautifulSoup(html, "html.parser")
    meta = _COUNTRY_META[country_key]
    indicators: Dict[str, Dict[str, Any]] = {}
    stocks: Dict[str, Dict[str, Any]] = {}

    for table in soup.find_all("table"):
        raw_headers = [
            th.get_text(" ", strip=True) for th in table.find_all("th")
        ]
        if not raw_headers:
            continue
        headers = [header.lower() for header in raw_headers]
        name_col = _find_column(headers, "indicator", "name", "market")
        last_col = _find_column(headers, "last", "value", "price")
        if name_col is None or last_col is None:
            # Common layout has no header row: name in col 0, last in col 1.
            name_col, last_col = 0, 1
        previous_col = _find_column(headers, "previous")
        highest_col = _find_column(headers, "highest", "high")
        lowest_col = _find_column(headers, "lowest", "low")
        unit_col = _find_column(headers, "unit")
        date_col = _find_column(headers, "date")

        for row in table.find_all("tr"):
            cells = [td.get_text(" ", strip=True) for td in row.find_all("td")]
            if len(cells) <= max(name_col, last_col):
                continue
            name = cells[name_col]
            normalized_name = name.strip().lower()
            if not normalized_name:
                continue
            current = _parse_number(cells[last_col])
            if current is None:
                continue
            previous = (
                _parse_number(cells[previous_col])
                if previous_col is not None and previous_col < len(cells)
                else None
            )

            if "stock" in normalized_name or "index" in normalized_name:
                symbol = meta["index_symbol"]
                if symbol not in stocks:
                    stocks[symbol] = {
                        "symbol": symbol,
                        "name": meta["index_name"],
                        "value": current,
                        "change": (
                            round(current - previous, 4)
                            if previous is not None
                            else None
                        ),
                        "pct_change": (
                            round((current / previous - 1.0) * 100.0, 4)
                            if previous not in (None, 0)
                            else None
                        ),
                        "high": (
                            _parse_number(cells[highest_col])
                            if highest_col is not None and highest_col < len(cells)
                            else None
                        ),
                        "low": (
                            _parse_number(cells[lowest_col])
                            if lowest_col is not None and lowest_col < len(cells)
                            else None
                        ),
                        "trend": _trend(current, previous),
                    }
                continue

            for needle, code, label_vi, default_unit in _INDICATOR_SPECS:
                if needle not in normalized_name:
                    continue
                if code in indicators:
                    break
                unit = default_unit
                if unit_col is not None and unit_col < len(cells) and cells[unit_col]:
                    unit = cells[unit_col]
                indicators[code] = {
                    "name": label_vi,
                    "code": code,
                    "value": current,
                    "unit": unit,
                    "previous": previous,
                    "frequency": "",
                    "date": (
                        cells[date_col]
                        if date_col is not None and date_col < len(cells)
                        else ""
                    ),
                    "trend": _trend(current, previous),
                }
                break

    return list(stocks.values()), list(indicators.values())


class TradingEconomicsScraper(BaseChromiumCrawler):
    """Playwright crawler for Trading Economics country indicator pages."""

    def __init__(self, headless: bool = True):
        super().__init__(headless=headless)
        # Successful live snapshots only.  Empty until a scrape succeeds.
        self._snapshots: Dict[str, Dict[str, Any]] = {}
        self._last_errors: Dict[str, str] = {}

    def _result(
        self,
        country_key: str,
        data_source: str,
        *,
        error: str = "",
    ) -> Dict[str, Any]:
        meta = _COUNTRY_META[country_key]
        snapshot = self._snapshots.get(country_key)
        stocks = copy.deepcopy(snapshot["stocks"]) if snapshot else []
        indicators = copy.deepcopy(snapshot["indicators"]) if snapshot else []
        fetched_at = snapshot["fetched_at"] if snapshot else ""
        payload: Dict[str, Any] = {
            "country_key": country_key,
            "country_name": meta["country_name"],
            "currency": meta["currency"],
            "stocks": stocks,
            "indicators": indicators,
            "source": f"https://tradingeconomics.com/{meta['te_slug']}/indicators",
            "orchestrated": data_source == "live",
            "engine": "Playwright Headless Chromium" if snapshot else "",
            "data_source": data_source,
            "last_updated": fetched_at,
            "fetched_at": fetched_at,
        }
        if error:
            payload["error"] = error
        return payload

    def get_parameters_for_country(self, country: str) -> Dict[str, Any]:
        """Return the latest successful snapshot, or an explicit empty state."""
        norm_key = _normalize_country(country)
        if norm_key in self._snapshots:
            return self._result(norm_key, "cache")
        error = self._last_errors.get(
            norm_key,
            "Chưa có dữ liệu live. Hãy chạy cào dữ liệu Trading Economics.",
        )
        return self._result(norm_key, "unavailable", error=error)

    def get_all_countries(self) -> Dict[str, Any]:
        return {
            country_key: self.get_parameters_for_country(country_key)
            for country_key in ("us", "uk", "china", "vietnam")
        }

    async def scrape_live_country(self, country_key: str) -> Dict[str, Any]:
        """Fetch and parse the country page; never returns synthetic values."""
        norm_key = _normalize_country(country_key)
        url = (
            f"https://tradingeconomics.com/"
            f"{_COUNTRY_META[norm_key]['te_slug']}/indicators"
        )
        page = None
        try:
            page = await self.get_page()
            response = await page.goto(
                url, wait_until="domcontentloaded", timeout=25000
            )
            if response is not None and response.status >= 400:
                raise RuntimeError(f"HTTP {response.status} từ {url}")
            html = await page.content()
            stocks, indicators = _parse_tables(html, norm_key)
            if not indicators and not stocks:
                raise RuntimeError(
                    "Không tìm thấy bảng chỉ số hoặc cổ phiếu trên trang "
                    "Trading Economics."
                )

            fetched_at = datetime.now(timezone.utc).isoformat()
            self._snapshots[norm_key] = {
                "stocks": stocks,
                "indicators": indicators,
                "fetched_at": fetched_at,
            }
            self._last_errors.pop(norm_key, None)
            return self._result(norm_key, "live")
        except Exception as exc:
            message = f"{type(exc).__name__}: {exc}"
            self._last_errors[norm_key] = message
            print(f"[*] Trading Economics fetch failed for {norm_key}: {message}")
            data_source = "cache" if norm_key in self._snapshots else "unavailable"
            return self._result(norm_key, data_source, error=message)
        finally:
            if page is not None:
                try:
                    await page.close()
                except Exception:
                    pass


# Singleton instance shared across FastAPI routers.
trading_economics_scraper = TradingEconomicsScraper(headless=True)
