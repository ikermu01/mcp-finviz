"""finviz.com MCP server: stock and ETF info, financial statements, market overview, calendars,
maps, screener signals, news, sector groups, futures/forex/crypto and insider trading.

Design (same as mcp-investing / mi-yahoo-finance):
  - one function decorated with @mcp.tool() = one tool; its docstring is what the model reads;
  - compact JSON responses, errors returned as {"error": ...} so the model can react;
  - a single function, fetch(), talks to finviz: honest User-Agent, cache and a minimum
    pause between requests. It only requests paths that finviz's robots.txt allows
    (never /export, /chart, /search...; from /screener only the signal pages it lists, as listed).
Pages are parsed from HTML or the JSON embedded in them (maps and statements come as JSON), so a
redesign of finviz can break a tool.
"""
import html
import json
import re
import statistics
import time
from datetime import date, datetime, timedelta, timezone
from functools import wraps
from typing import Annotated, Literal
from urllib.parse import urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup
from mcp.server.fastmcp import FastMCP
from pydantic import Field

import ucits

mcp = FastMCP("mcp-finviz")

# ---------------------------------------------------------------------------
# STEP 1. Configuration
# ---------------------------------------------------------------------------
BASE = "https://finviz.com/"
# a redirect is only followed if it stays on finviz and avoids these paths
NO_FOLLOW = re.compile(r"/(export|grp_export|portfolio_export|chart|image|fut_image|fut_chart|fx_image|"
                       r"mktstats_image|publish|search|screener|store|api/v1|login|register)")
HEADERS = {"User-Agent": "mcp-finviz/0.1 (personal, educational use)"}
MIN_INTERVAL = 0.5          # seconds between two requests to finviz
TTL_LIVE = 60               # quotes, news, groups, insiders
TTL_MAP = 5 * 60            # map performance
TTL_STATIC = 24 * 3600      # map composition (which tickers, which sector, size)

Period = Literal["1d", "1w", "1m", "3m", "6m", "1y", "mtd", "qtd", "ytd", "3y", "5y", "10y"]
PERIODS = {"1d": "d1", "1w": "w1", "1m": "w4", "3m": "w13", "6m": "w26", "1y": "w52",
           "mtd": "mtd", "qtd": "qtd", "ytd": "ytd", "3y": "3y", "5y": "5y", "10y": "10y"}
DEFAULT_PERIODS = ["1d", "1w", "1m", "3m", "6m", "ytd", "1y"]
INDEX_MAPS = {"sp500": "sec", "dow_jones": "sec_dji", "nasdaq100": "sec_ndx",
              "russell1000": "sec_rui", "russell2000": "sec_rut", "full_market": "sec_all",
              "world": "geo"}
# ETF that tracks each index (world has none): its return is the reliable figure for the index
BENCHMARKS = {"sp500": "SPY", "dow_jones": "DIA", "nasdaq100": "QQQ", "russell1000": "IWB",
              "russell2000": "IWM", "full_market": "VTI"}
PRICE_WEIGHTED = {"dow_jones"}  # market caps cannot reproduce these
LONG_PERIODS = {"3y", "5y", "10y"}  # estimates drift further from reality
ETF_GROUPS = Literal["US Sector", "US Large Cap", "US Mid Cap", "US Small Cap", "US",
                     "Global", "International", "Fixed Income", "Commodity", "Strategy",
                     "Crypto", "Forex", "US Volatility"]
LEVERAGED = re.compile(r"\b[23]x\b|\bbull\b|\bbear\b|inverse|leveraged|\bdaily\b|proshares (ultra|short)",
                       re.IGNORECASE)

TICKER_DESC = "Ticker as finviz writes it (US-listed): AAPL, MSFT, BRK-B, SPY, XLK"


class FinvizError(Exception):
    pass


def out(data) -> str:
    return json.dumps(data, ensure_ascii=False)


def tool(fn):
    """Registers an MCP tool whose failures come back as {"error": ...} instead of raising."""
    @wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return out(fn(*args, **kwargs))
        except FinvizError as e:
            return out({"error": str(e)})
        except Exception as e:  # unexpected page layout, etc.
            return out({"error": f"Could not read finviz's answer ({type(e).__name__}: {e}). "
                                 "The page layout may have changed."})
    wrapper.__annotations__ = {**fn.__annotations__, "return": str}
    return mcp.tool()(wrapper)


def normalize(ticker: str) -> str:
    t = ticker.strip().upper().replace(".", "-")
    if not re.fullmatch(r"[A-Z0-9\-]{1,10}", t):
        raise FinvizError("Invalid ticker (letters, digits and '-'; e.g. AAPL, BRK-B)")
    return t


# ---------------------------------------------------------------------------
# STEP 2. One single function talks to finviz
# ---------------------------------------------------------------------------
_cache: dict[str, tuple[float, str]] = {}
_last_request = 0.0


def redirect_target(url: str, location: str) -> str:
    target = urljoin(url, location)
    parts = urlsplit(target)
    if parts.path.startswith("/elite"):
        raise FinvizError("That data is only available to FINVIZ Elite subscribers")
    if parts.scheme != "https" or parts.netloc != "finviz.com" or NO_FOLLOW.match(parts.path):
        raise FinvizError(f"finviz redirected to a page this server does not request: {target}")
    return target


def fetch(path: str, ttl: int = TTL_LIVE) -> str:
    global _last_request
    hit = _cache.get(path)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    url = BASE + path
    for _ in range(4):
        time.sleep(max(0.0, _last_request + MIN_INTERVAL - time.monotonic()))
        try:
            r = httpx.get(url, headers=HEADERS, timeout=30)
        except httpx.HTTPError as e:
            raise FinvizError(f"Network error calling finviz: {e}") from None
        finally:
            _last_request = time.monotonic()
        if not r.is_redirect:
            break
        url = redirect_target(url, r.headers.get("location", ""))
    if r.status_code == 404:
        raise FinvizError("finviz has no page for that request (unknown ticker?)")
    if r.status_code in (403, 429):
        raise FinvizError(f"finviz refused the request (HTTP {r.status_code}). Wait a few "
                          "minutes before trying again.")
    if r.status_code != 200:
        raise FinvizError(f"finviz answered HTTP {r.status_code}")
    _cache[path] = (time.time(), r.text)
    return r.text


def fetch_json(path: str, ttl: int):
    try:
        return json.loads(fetch(path, ttl))
    except ValueError:
        raise FinvizError("finviz did not answer with JSON") from None


def page(path: str) -> BeautifulSoup:
    soup = BeautifulSoup(fetch(path), "lxml")
    for logo in soup.select("span.company-ticker"):  # its fallback letter would pollute the text
        logo.decompose()
    return soup


def text(node) -> str:
    return " ".join(node.get_text(" ", strip=True).split()) if node else ""


def embedded(soup, key: str) -> dict | None:
    """The first JSON object embedded in a <script> of the page that has this key."""
    for script in soup.find_all("script"):
        body = (script.string or "").strip()
        if body.startswith("{") and f'"{key}"' in body:
            try:
                data = json.loads(body)
            except ValueError:
                continue
            if key in data:
                return data
    return None


# ---------------------------------------------------------------------------
# STEP 3. Quote page (stocks and ETFs share it)
# ---------------------------------------------------------------------------
def quote_page(ticker: str) -> BeautifulSoup:
    soup = page(f"stock?t={normalize(ticker)}")
    if not soup.select_one("table.snapshot-table2"):
        raise FinvizError(f"No data for ticker '{ticker}' on finviz")
    return soup


def snapshot(soup) -> dict:
    """The big metrics table. Empty and Elite-locked cells are dropped."""
    data: dict = {}
    for label in soup.select("table.snapshot-table2 .snapshot-td-label"):
        cell = label.find_parent("td").find_next_sibling("td")
        key, value = text(label), text(cell)
        if value in ("", "-", "- -"):
            continue
        if key == "Tags":
            data.setdefault("Tags", []).append(value)
            continue
        if key == "EPS next Y" and value.endswith("%"):
            key = "EPS growth next Y"  # finviz uses one label for the estimate and its growth
        if key == "Payout":
            key = "Payout (last fiscal year)"  # finviz calls it ttm, but it matches the last fiscal year
        n = 2
        base = key
        while key in data:  # finviz repeats some labels ("EPS next Y")
            key = f"{base} ({n})"
            n += 1
        data[key] = value
    return data


def header(soup, ticker: str) -> dict:
    info = {"ticker": normalize(ticker),
            "name": text(soup.select_one(".quote-header_ticker-wrapper_company")),
            "price": text(soup.select_one(".quote-price_price")),
            "price_time": text(soup.select_one(".quote-price_date"))}
    change = soup.select_one(".quote-price_change")
    if change:
        for hidden in change.select(".sr-only"):
            hidden.extract()
        sign = "-" if "text-negative" in change.get("class", []) else "+"
        pct = re.search(r"\(([\d.,]+%)\)", text(change))
        if pct:
            info["change_pct"] = sign + pct.group(1)
    return info


def classification(soup, prefixes: dict) -> dict:
    found = {}
    for key, prefix in prefixes.items():
        link = soup.select_one(f'a[href*="f={prefix}"]')
        if link and text(link):
            found[key] = text(link)
    return found


def related(soup) -> dict:
    block = text(soup.select_one("table.fullview-links"))
    found = {}
    for key, label in (("peers", "Peers"), ("held_by_etfs", "Held by")):
        m = re.search(label + r"\s*:\s*((?:[A-Z0-9\-.]+\s+)*[A-Z0-9\-.]+)(?=\s*(?:\||Scroll|$))", block)
        if m:
            found[key] = m.group(1).split()
    return found


def table_rows(table, limit: int) -> list[dict]:
    """Generic table -> list of {header: value}. The first row with cells is the header."""
    rows = table.find_all("tr")
    heads = [text(c) for c in (table.select("thead th") or rows[0].find_all(["th", "td"]))]
    result = []
    for tr in rows:
        cells = tr.find_all("td", recursive=False)
        if len(cells) != len(heads) or [text(c) for c in cells] == heads:
            continue
        row = {h: text(c) for h, c in zip(heads, cells) if h and text(c)}
        link = tr.select_one('a[href*="sec.gov"]')
        if link:
            row["form4_url"] = link["href"]
        result.append(row)
        if len(result) >= limit:
            break
    return result


def find_table(soup, *headings):
    """The innermost table whose first row contains all these headings."""
    for table in soup.find_all("table"):
        first = table.find("tr")
        if first and not first.find("table"):
            heads = [text(c) for c in first.find_all(["th", "td"])]
            if all(h in heads for h in headings):
                return table
    return None


def ticker_news(soup, limit: int) -> list[dict]:
    items, day = [], ""
    for tr in soup.select("#news-table tr"):
        cells, link = tr.find_all("td"), tr.select_one("a.tab-link-news")
        if not cells or not link:
            continue
        when = text(cells[0]).split()
        if len(when) > 1:
            day = when[0]  # following rows of the same day only show the time
        items.append({"date": day, "time": when[-1] if when else "", "title": text(link),
                      "source": text(tr.select_one(".news-link-right span")).strip("()"),
                      "url": urljoin(BASE, link["href"])})
        if len(items) >= limit:
            break
    return items


def ownership(soup) -> dict | None:
    data = embedded(soup, "managersOwnership")
    if not data:
        return None
    return {out_key: [{"name": o["name"], "pct": round(o["percOwnership"], 2)} for o in data.get(key) or []]
            for key, out_key in (("managersOwnership", "top_managers"), ("fundsOwnership", "top_funds"))}


def revenue_breakdown(soup) -> dict | None:
    data = (embedded(soup, "revenue") or {}).get("revenue")
    if not isinstance(data, dict):
        return None
    result = {}
    for key, out_key in (("products_and_services", "by_product"), ("segment", "by_segment"),
                         ("regions", "by_region")):
        block = data.get(key) or {}
        if block.get("revenues"):
            result["unit"] = f"{block.get('unit', 'USD')} millions, by fiscal year"
            result[out_key] = {name: {v["fiscal_year"]: round(v["value"] / 1e6, 1)
                                      for v in values if v.get("value") is not None}
                               for name, values in block["revenues"].items()}
    return result or None


@tool
def get_stock_info(
    ticker: Annotated[str, Field(description=TICKER_DESC)],
    analyst_ratings: Annotated[int, Field(ge=0, le=30, description="Recent analyst rating changes to include")] = 10,
    details: Annotated[bool, Field(description="Include top institutional holders and revenue by product, segment and region")] = True,
) -> str:
    """Stock overview from finviz: price, sector/industry, description, all fundamental and
    technical metrics (P/E, EPS growth, margins, debt, insider/institutional ownership, short
    float, RSI, SMAs, performance, target price...), analyst rating changes, why it is moving,
    top institutional holders (% owned), revenue by product/segment/region, peers and ETFs holding
    it. For full financial statements use get_financials; for ETFs use get_etf_info."""
    soup = quote_page(ticker)
    info = header(soup, ticker)
    info.update(classification(soup, {"sector": "sec_", "industry": "industry_",
                                      "country": "geo_", "exchange": "exch_"}))
    info["description"] = text(soup.select_one(".quote_profile-bio"))
    why = soup.select_one("script#why-stock-moving-init-data-0")
    if why and why.string:
        moving = json.loads(why.string).get("whyMoving") or {}
        if moving.get("headline"):
            info["why_moving"] = {"date": moving.get("dateTime", "")[:10], "headline": moving["headline"]}
    info["metrics"] = snapshot(soup)
    if "AUM" in info["metrics"]:
        info["note"] = "This ticker is an ETF: get_etf_info gives a better view."
    ratings = find_table(soup, "Date", "Action", "Analyst")
    if ratings and analyst_ratings:
        info["analyst_ratings"] = table_rows(ratings, analyst_ratings)
    if details:
        for key, value in (("institutional_ownership", ownership(soup)),
                           ("revenue_breakdown", revenue_breakdown(soup))):
            if value:
                info[key] = value
    info.update(related(soup))
    return info


@tool
def get_etf_info(
    ticker: Annotated[str, Field(description="US-listed ETF ticker: SPY, QQQ, XLK, VWO, TLT")],
) -> str:
    """ETF overview from finviz: price, category, sponsor, index tracked, expense ratio, AUM,
    number of holdings, dividend, returns, fund flows, performance, technicals, description and
    similar ETFs. For US sector and industry ETFs it also gives the UCITS equivalent. finviz covers
    US-listed ETFs only (not UCITS)."""
    soup = quote_page(ticker)
    metrics = snapshot(soup)
    if "AUM" not in metrics and "Total Holdings" not in metrics:
        raise FinvizError(f"{ticker} does not look like an ETF: use get_stock_info")
    info = header(soup, ticker)
    info.update(classification(soup, {"exchange": "exch_"}))
    info["description"] = text(soup.select_one(".quote_profile-bio"))
    info["metrics"] = metrics
    info.update(related(soup))
    equivalent = _ucits_for_etf(info["ticker"], info["name"])
    if equivalent:
        info["ucits_equivalent"] = equivalent
    return info


STATEMENTS = {"income": "I", "balance": "B", "cashflow": "C"}


@tool
def get_financials(
    ticker: Annotated[str, Field(description="US-listed stock ticker: AAPL, JPM, TSM")],
    statement: Annotated[Literal["income", "balance", "cashflow"], Field(description="Which statement")] = "income",
    frequency: Annotated[Literal["annual", "quarterly"], Field(description="Fiscal years or quarters")] = "annual",
    periods: Annotated[int, Field(ge=1, le=20, description="Number of most recent columns (annual income and cash flow start with TTM)")] = 5,
) -> str:
    """Financial statements of a company from finviz: income statement, balance sheet or cash flow,
    annual or quarterly, newest first, including the ratios finviz lists with each one. Monetary
    figures and share counts are in millions; per-share values, ratios, margins (%) and headcount
    are not. Line names are finviz's: for some foreign companies (e.g. TSM) the cash flow
    'Net Income' is close to pre-tax income, so take net income from the income statement."""
    symbol = normalize(ticker)
    code = STATEMENTS[statement] + ("A" if frequency == "annual" else "Q")
    data = fetch_json(f"api/statement?t={symbol}&so=F&s={code}", TTL_STATIC)
    table = data.get("data")
    if not table or "Period" not in table:
        raise FinvizError(f"No financial statements for '{ticker}' (unknown ticker or an ETF)")
    rows = {name: values[:periods] for name, values in table.items()
            if name not in ("Period", "Period End Date", "Period Length") and any(values[:periods])}
    return {"ticker": symbol, "statement": statement, "frequency": frequency,
            "currency": data.get("currency"), "periods": table["Period"][:periods],
            "period_end": table.get("Period End Date", [])[:periods], "rows": rows}


def millions(value):
    return None if value is None else round(value, 1)


def surprise(actual, estimate):
    if actual is None or not estimate:
        return None
    return round(100 * (actual - estimate) / abs(estimate), 2)


def present(entry: dict) -> dict:
    return {k: v for k, v in entry.items() if v is not None}


def earnings_row(e: dict) -> dict:
    return present({"fiscal_period": e["fiscalPeriod"], "period_end": e.get("fiscalEndDate"),
                    "report_date": (e.get("earningsDate") or "")[:10] or None,
                    "eps_estimate": rounded(e.get("epsEstimate"), 4), "eps_actual": rounded(e.get("epsActual"), 4),
                    "eps_surprise_pct": surprise(e.get("epsActual"), e.get("epsEstimate")),
                    "sales_estimate_musd": millions(e.get("salesEstimate")),
                    "sales_actual_musd": millions(e.get("salesActual")),
                    "sales_surprise_pct": surprise(e.get("salesActual"), e.get("salesEstimate")),
                    "eps_analysts": e.get("epsAnalysts")})


def split_periods(entries: list, periods: int) -> tuple[list, list]:
    """(last reported, newest first; next estimated, nearest first). finviz does not send them sorted."""
    ordered = sorted(entries, key=lambda e: e.get("fiscalEndDate") or "")
    reported = [e for e in ordered if e.get("epsActual") is not None]
    last = reported[-1].get("fiscalEndDate") or "" if reported else ""
    upcoming = [e for e in ordered if e.get("epsActual") is None and (e.get("fiscalEndDate") or "") > last]
    return reported[::-1][:periods], upcoming[:periods]


def earnings_history(data: dict, periods: int) -> dict:
    reactions = {r["fiscalPeriod"]: r["reactions"] for r in data.get("priceReactionData") or []}
    quarters, _ = split_periods(data.get("earningsData") or [], periods)
    years, _ = split_periods(data.get("earningsAnnualData") or [], periods)
    rows = []
    for e in quarters:
        row = earnings_row(e)
        reaction = reactions.get(e["fiscalPeriod"]) or {}
        opened, closed = reaction.get("open") or {}, reaction.get("close") or {}
        row.update(present({"open_gap_pct": rounded(opened.get("priceDiff")),
                            "reaction_day_pct": rounded(closed.get("priceDiff")),
                            "spy_same_day_pct": rounded(closed.get("spyPriceDiff"))}))
        rows.append(row)
    return {"last_report": (data.get("earningsDate") or "")[:10] or None, "quarters": rows,
            "years": [earnings_row(e) for e in years]} if rows or years else {}


def forecast_history(data: dict, periods: int) -> dict:
    if not data.get("targetPrice"):
        return {}
    close = data.get("lastClose")
    target = {"mean": data["targetPrice"], "low": data.get("targetPriceLow"), "high": data.get("targetPriceHigh"),
              "analysts": data.get("targetPriceAnalysts"), "last_close": rounded(close),
              "upside_pct": round(100 * (data["targetPrice"] / close - 1), 2) if close else None}
    history = sorted(data.get("recommendationsData") or [], key=lambda r: r["recomDate"])
    recommendations = []
    if history:
        latest = date.fromisoformat(history[-1]["recomDate"][:10])
        for label, days in (("latest", 0), ("1m_before", 30), ("3m_before", 91), ("1y_before", 365)):
            cutoff = (latest - timedelta(days=days)).isoformat()
            older = [r for r in history if r["recomDate"][:10] <= cutoff]
            if older:
                r = older[-1]
                recommendations.append({"when": label, "date": r["recomDate"][:10],
                                        **{k: r.get(k) for k in ("buy", "overweight", "hold", "underweight", "sell")}})
    _, quarters = split_periods(data.get("earningsData") or [], periods)
    _, years = split_periods(data.get("earningsAnnualData") or [], periods)
    return {"target_price": target, "recommendations": recommendations,
            "next_quarters": [earnings_row(e) for e in quarters], "next_years": [earnings_row(e) for e in years]}


def dividend_history(data: dict, periods: int) -> dict:
    payments = sorted(data.get("dividendsData") or [], key=lambda d: d["Exdate"], reverse=True)
    if not payments:
        return {}
    annual = sorted(data.get("dividendsAnnualData") or [], key=lambda d: d["FiscalPeriod"])
    paid = [d for d in annual if not d.get("Estimate")][-periods:]
    expected = [d for d in annual if d.get("Estimate")][:periods]
    # finviz's dividendExDate may be a declared date that has not arrived yet
    today = date.today().isoformat()
    ex_dates = {d["Exdate"][:10] for d in payments} | {(data.get("dividendExDate") or "")[:10]} - {""}
    return {"ttm": rounded(data.get("dividendTTM"), 4), "next_year_estimate": rounded(data.get("dividendEstimate"), 4),
            "last_ex_date": max((d for d in ex_dates if d <= today), default=None),
            "next_ex_date": min((d for d in ex_dates if d > today), default=None),
            "payments": [present({"ex_date": d["Exdate"], "ordinary": d.get("Ordinary"),
                                  "special": d.get("Special") or None}) for d in payments[:periods]],
            "years": [present({"fiscal_period": d["FiscalPeriod"], "amount": rounded(d.get("Amount"), 4),
                               "yield_pct": rounded(d.get("Yield")), "payout_pct": rounded(d.get("Payout")),
                               "estimate": bool(d.get("Estimate"))}) for d in paid + expected]}


def short_history(data: list, periods: int) -> dict:
    rows = []
    for e in sorted(data, key=lambda e: e["timestamp"], reverse=True)[:periods]:
        short, shares, volume = e.get("shortInterest"), e.get("sharesFloat"), e.get("averageVolume")
        rows.append(present({
            "date": datetime.fromtimestamp(e["timestamp"], timezone.utc).date().isoformat(),
            "short_interest_mshares": rounded(short, 3), "float_mshares": rounded(shares, 1),
            "short_float_pct": round(100 * short / shares, 2) if short is not None and shares else None,
            "avg_volume": round(volume) if volume else None,
            "days_to_cover": round(short * 1e6 / volume, 2) if short is not None and volume else None}))
    return {"reports": rows} if rows else {}


HISTORY = {"earnings": ("ea", earnings_history), "forecast": ("fc", forecast_history),
           "dividends": ("dv", dividend_history), "short_interest": ("si", short_history)}


@tool
def get_stock_history(
    ticker: Annotated[str, Field(description=TICKER_DESC)],
    section: Annotated[Literal["earnings", "forecast", "dividends", "short_interest"], Field(description="earnings = reported results vs estimates and price reaction; forecast = analyst target price, recommendations and future estimates; dividends = payments and per year; short_interest = report history")] = "earnings",
    periods: Annotated[int, Field(ge=1, le=40, description="Number of quarters, years, payments or reports")] = 8,
) -> str:
    """History of one stock from finviz: earnings and sales against estimates (with the share price
    reaction), analyst forecasts, dividends or short interest. EPS and dividends are per share;
    *_musd are USD millions; *_mshares are millions of shares. Newest first, except estimates and
    dividend years."""
    symbol = normalize(ticker)
    code, build = HISTORY[section]
    node = page(f"stock?t={symbol}&ty={code}").select_one("script#route-init-data")
    if not node or not node.string:
        raise FinvizError(f"No {section} data for '{ticker}' on finviz")
    data = json.loads(node.string)
    result = build(data, periods) if data else {}
    if not result:
        raise FinvizError(f"finviz has no {section} data for '{ticker}' (normal for ETFs, tiny companies or non-payers)")
    return {"ticker": symbol, "section": section, **result}


# ---------------------------------------------------------------------------
# STEP 4. Maps (finviz serves them as JSON: composition + performance)
# ---------------------------------------------------------------------------
def map_tree(map_type: str) -> dict:
    return fetch_json(f"api/maps/base/{map_type}", TTL_STATIC)


def map_perf(map_type: str, period: str) -> dict:
    return fetch_json(f"api/map_perf?t={map_type}&st={PERIODS[period]}", TTL_MAP)["nodes"]


def leaves(node, path=()):
    """(names of the groups above, leaf) for every ticker of a map tree."""
    for child in node.get("children", []):
        if "children" in child:
            yield from leaves(child, path + (child["name"],))
        else:
            yield path, child


def weighted(items: list[tuple[float, float | None]]) -> float | None:
    """Return of a group from (current size, performance %) pairs. Each member is weighted by its
    size at the start of the period, size / (1 + perf): today's size already contains the move,
    so weighting by it would overstate the group's return."""
    valid = [(w / (1 + p / 100), p) for w, p in items if p is not None and w and p > -100]
    total = sum(w for w, _ in valid)
    return round(sum(w * p for w, p in valid) / total, 2) if total else None


# our name -> finviz key. Closed list on purpose: finviz answers the 1-day performance, without any
# error, to a key it does not know.
MAP_METRICS = {"pe": "pe", "forward_pe": "fpe", "peg": "peg", "ps": "ps", "pb": "pb", "pfcf": "pfcf",
               "ev_ebitda": "evebitda", "ev_sales": "evsales", "dividend_yield": "div",
               "eps_growth_this_year": "epsthisyear", "eps_growth_next_year": "epsnextyear",
               "eps_growth_next_5y": "epsnext5y", "eps_qoq": "epsqoq", "sales_qoq": "salesqoq",
               "roa": "roa", "roe": "roe", "roic": "roic", "gross_margin": "grossmargin",
               "operating_margin": "operatingmargin", "net_margin": "netmargin", "debt_equity": "debteq",
               "short_float": "short", "analyst_recommendation": "rec", "relative_volume": "relvol",
               "insider_transactions": "insidertrans", "from_52w_high": "h52wrel", "from_52w_low": "l52wrel",
               "earnings_reaction": "earnperf"}
Metric = Literal[("performance", *MAP_METRICS)]


def map_metric(map_type: str, metric: str) -> dict:
    values = fetch_json(f"api/map_perf?t={map_type}&st={MAP_METRICS[metric]}", TTL_MAP)["nodes"]
    daily = map_perf(map_type, "1d")
    common = [t for t, v in values.items() if v is not None and daily.get(t) is not None]
    if len(common) > 20 and sum(abs(values[t] - daily[t]) < 0.05 for t in common) > 0.8 * len(common):
        raise FinvizError(f"finviz no longer provides '{metric}' for maps (it answered the 1-day performance)")
    return values


def median(members: list) -> float | None:
    values = [s["value"] for s in members if s["value"] is not None]
    return round(statistics.median(values), 2) if values else None


def metric_summary(stocks: list, groups: dict, top: int, min_cap_musd: float) -> dict:
    summary = [{"name": name, "stocks": len(members),
                "with_data": sum(s["value"] is not None for s in members), "median": median(members)}
               for name, members in groups.items()]
    summary.sort(key=lambda g: float("-inf") if g["median"] is None else g["median"], reverse=True)

    def brief(s):
        return {"ticker": s["ticker"], "name": s["name"], "value": s["value"], "market_cap_musd": s["cap"]}

    ranked = sorted((s for s in stocks if s["value"] is not None and s["cap"] >= min_cap_musd),
                    key=lambda s: s["value"], reverse=True)
    return {"stocks": len(stocks), "with_data": sum(s["value"] is not None for s in stocks),
            "median": median(stocks), "groups": summary, "best_worst_min_cap_musd": min_cap_musd,
            "highest": [brief(s) for s in ranked[:top]], "lowest": [brief(s) for s in ranked[::-1][:top]],
            "largest": [brief(s) for s in sorted(stocks, key=lambda s: s["cap"], reverse=True)[:top]],
            "note": "Medians of the stocks that have the figure (e.g. no P/E for loss makers). Yields, growth, "
                    "returns on capital, margins, short float, insider transactions, 52-week distances and "
                    "earnings reaction are percentages; analyst_recommendation goes from 1 (strong buy) to 5 "
                    "(strong sell)."}


@tool
def get_index_map(
    index: Annotated[Literal["sp500", "dow_jones", "nasdaq100", "russell1000", "russell2000",
                             "full_market", "world"], Field(description="Which finviz map; world = foreign ADRs by country")] = "sp500",
    period: Annotated[Period, Field(description="Time range of the performance")] = "1d",
    sector: Annotated[str, Field(description="Optional: zoom into one sector (or country for 'world'), e.g. 'Technology'; returns its industries and stocks")] = "",
    top: Annotated[int, Field(ge=1, le=50, description="Number of best/worst/largest stocks to list")] = 10,
    min_cap_musd: Annotated[float, Field(ge=0, description="Minimum market cap (USD millions) to appear in best/worst; 0 = no filter. Group figures always include every stock")] = 300,
    metric: Annotated[Metric, Field(description="What the map shows. Anything but 'performance' ignores 'period' and returns medians per group plus the highest and lowest stocks")] = "performance",
) -> str:
    """The finviz stock map (heatmap) of an index as data: performance of the index and its sectors
    (or of the industries inside one sector) plus the best, worst and largest stocks (micro caps
    are left out of best/worst, see min_cap_musd). reference_etf is the real return of an ETF
    tracking the index or S&P 500 sector. Where no ETF exists, estimated_* figures are computed
    from market caps: rough, only good for comparing. The Dow Jones is price-weighted, so its
    groups list their stocks instead. Performance figures are percentages (price return). With
    'metric' the same map shows valuation, growth, margins, short float, etc."""
    map_type = INDEX_MAPS[index]
    tree = map_tree(map_type)
    perf = map_perf(map_type, period) if metric == "performance" else map_metric(map_type, metric)
    stocks = [{"ticker": leaf["name"], "name": leaf.get("description", ""), "path": path,
               "cap": leaf.get("value", 0), "perf": perf.get(leaf["name"])}
              for path, leaf in leaves(tree)]
    # the world map hangs everything from one "World" block: skip it
    while len({s["path"][:1] for s in stocks}) == 1 and all(len(s["path"]) > 1 for s in stocks):
        for s in stocks:
            s["path"] = s["path"][1:]
    level = 0
    if sector:
        wanted = sector.strip().lower()
        names = sorted({s["path"][0] for s in stocks if s["path"]})
        stocks = [s for s in stocks if s["path"] and s["path"][0].lower() == wanted]
        if not stocks:
            raise FinvizError(f"Unknown sector '{sector}'. Options: {', '.join(names)}")
        level = 1
    groups: dict[str, list] = {}
    for s in stocks:
        if len(s["path"]) > level:
            groups.setdefault(s["path"][level], []).append(s)
    if metric != "performance":
        for s in stocks:
            s["value"] = s["perf"]
        return {"index": index, "metric": metric, "sector": sector or None,
                **metric_summary(stocks, groups, top, min_cap_musd)}
    estimate = index not in PRICE_WEIGHTED
    etf_perf = map_perf("etf", period) if index in BENCHMARKS else {}

    def reference(ticker):
        entry = {"ticker": ticker, "perf_pct": etf_perf.get(ticker)}
        name = ucits.find_sector(ticker)
        if name:
            entry["ucits"] = ucits.short(ucits.SECTORS[name]["ucits"])
        return entry

    total_cap = sum(s["cap"] for s in stocks) or 1
    summary = []
    for name, members in groups.items():
        if estimate:
            group = {"name": name,
                     "weight_pct": round(100 * sum(s["cap"] for s in members) / total_cap, 1),
                     "stocks": len(members)}
            sector_name = ucits.find_sector(name) if index == "sp500" and not level else None
            if sector_name:
                group["reference_etf"] = reference(ucits.SECTORS[sector_name]["us_etf"])
            else:
                group["estimated_perf_pct"] = weighted([(s["cap"], s["perf"]) for s in members])
        else:
            group = {"name": name, "stocks": len(members),
                     "members": [{"ticker": s["ticker"], "perf_pct": s["perf"]} for s in members]}
        summary.append(group)

    def order(group):
        value = group.get("reference_etf", {}).get("perf_pct")
        if value is None:
            value = group.get("estimated_perf_pct")
        return float("-inf") if value is None else value

    if estimate:
        summary.sort(key=order, reverse=True)

    def brief(s):
        return {"ticker": s["ticker"], "name": s["name"], "perf_pct": s["perf"],
                "market_cap_musd": s["cap"]}

    ranked = sorted((s for s in stocks if s["perf"] is not None and s["cap"] >= min_cap_musd),
                    key=lambda s: s["perf"], reverse=True)
    result = {"index": index, "period": period, "sector": sector or None}
    if not sector and index in BENCHMARKS:
        result["reference_etf"] = reference(BENCHMARKS[index])
    elif sector and index == "sp500":
        name = ucits.find_sector(sector)
        if name:
            result["reference_etf"] = reference(ucits.SECTORS[name]["us_etf"])
    if estimate and "reference_etf" not in result:
        result["estimated_total_perf_pct"] = weighted([(s["cap"], s["perf"]) for s in stocks])
    estimated = "estimated_total_perf_pct" in result or any("estimated_perf_pct" in g for g in summary)
    notes = []
    if "reference_etf" in result or any("reference_etf" in g for g in summary):
        notes.append("reference_etf is the price return of an ETF tracking that index or sector.")
    if estimated:
        notes.append("estimated_* figures are computed here (estimated start-of-period market cap, today's "
                     "members, no index float or capping rules): rough, use them to compare, not as official returns.")
    if not estimate:
        notes.append("This index is price-weighted: no group estimate is computed from market caps.")
    if estimated and period in LONG_PERIODS:
        result["warning"] = (f"Over {period} the estimated_* figures can be far from reality: index members "
                             "and share counts have changed a lot. Do not rely on them.")
    result.update({"groups": summary,
                   "best_worst_min_cap_musd": min_cap_musd,
                   "best": [brief(s) for s in ranked[:top]],
                   "worst": [brief(s) for s in ranked[::-1][:top]],
                   "largest": [brief(s) for s in sorted(stocks, key=lambda s: s["cap"], reverse=True)[:top]],
                   "note": " ".join(notes)})
    return result


def etf_group(group: str) -> dict[str, list]:
    """{subgroup: [leaf, ...]} for one top-level block of the Major ETFs map."""
    for block in map_tree("etf")["children"]:
        if block["name"] == group:
            return {sub["name"]: [leaf for _, leaf in leaves(sub)] for sub in block["children"]}
    raise FinvizError(f"The ETF map has no group '{group}'")


def _in_sector_map(ticker: str) -> tuple[str | None, str] | None:
    """(finviz sector name or None, ETF name) for an ETF under 'US Sector' in the Major ETFs map."""
    try:
        for sub, items in etf_group("US Sector").items():
            for leaf in items:
                if leaf["name"] == ticker:
                    return ucits.find_sector(sub), leaf.get("description", "")
    except FinvizError:
        pass
    return None


def _ucits_for_etf(ticker: str, name: str = "") -> dict | None:
    """UCITS conversion of one US sector or industry ETF; None if it is neither."""
    found = _in_sector_map(ticker)
    if found is None and ticker not in ucits.BY_ETF:
        sector = ucits.find_sector(ticker)  # a Select Sector SPDR, should the map fail
        if not sector:
            return None
        found = sector, ""
    sector, map_name = found or (None, "")
    leveraged = bool(LEVERAGED.search(map_name or name))
    entry = {"etf": ticker, "sector": sector, **ucits.for_etf(ticker, sector, leveraged)}
    entry["match_meaning"] = ("leveraged or inverse ETF: no UCITS equivalent is given" if leveraged
                              else ucits.MATCHES[entry["match"]])
    entry["note"] = ucits.NOTE
    return entry


@tool
def get_etf_map(
    periods: Annotated[list[Period], Field(description="Time ranges to compare (one request each)")] = DEFAULT_PERIODS,
    group: Annotated[ETF_GROUPS, Field(description="Block of the Major ETFs (US) map")] = "US Sector",
    subgroup: Annotated[str, Field(description="Optional: only one sector/subgroup, e.g. 'Technology'; lists all its ETFs")] = "",
    etfs_per_subgroup: Annotated[int, Field(ge=0, le=40, description="Largest ETFs (by AUM) listed per subgroup")] = 3,
    include_leveraged: Annotated[bool, Field(description="Include leveraged and inverse ETFs")] = False,
) -> str:
    """finviz 'Major ETFs (US)' map: performance of US sectors (default) or other ETF blocks over
    several time ranges at once. For each sector: AUM-weighted average of its ETFs, the US Select
    Sector SPDR as reference, and the largest ETFs. In 'US Sector' every ETF carries its UCITS
    equivalent (ucits) and how close it is (ucits_match, explained in ucits_matches). Figures are
    percentages in USD."""
    periods = list(dict.fromkeys(periods)) or DEFAULT_PERIODS
    subgroups = etf_group(group)
    if subgroup:
        match = [k for k in subgroups if k.lower() == subgroup.strip().lower()]
        if not match:
            raise FinvizError(f"Unknown subgroup '{subgroup}'. Options: {', '.join(subgroups)}")
        subgroups = {match[0]: subgroups[match[0]]}
        etfs_per_subgroup = 40
    perf = {p: map_perf("etf", p) for p in periods}

    def row(leaf):
        return {"ticker": leaf["name"], "name": leaf.get("description", ""),
                # the map's size is the square root of the assets under management
                "aum_busd": round(leaf.get("value", 0) ** 2 / 1e9, 2),
                "perf_pct": {p: perf[p].get(leaf["name"]) for p in periods}}

    result = []
    for name, items in subgroups.items():
        if not include_leveraged:
            items = [x for x in items if not LEVERAGED.search(x.get("description", ""))]
        if not items:
            continue
        entry = {"subgroup": name, "etfs_counted": len(items),
                 "weighted_perf_pct": {p: weighted([(x.get("value", 0) ** 2, perf[p].get(x["name"]))
                                                    for x in items]) for p in periods}}
        sector = ucits.find_sector(name) if group == "US Sector" else None
        if sector:
            ref = ucits.SECTORS[sector]["us_etf"]
            entry["reference_etf"] = {"ticker": ref, "perf_pct": {p: perf[p].get(ref) for p in periods},
                                      "ucits": ucits.short(ucits.SECTORS[sector]["ucits"])}
        largest = sorted(items, key=lambda x: x.get("value", 0), reverse=True)[:etfs_per_subgroup]
        if largest:
            entry["largest_etfs"] = [row(x) for x in largest]
            if group == "US Sector":
                for r in entry["largest_etfs"]:
                    found = ucits.for_etf(r["ticker"], sector, bool(LEVERAGED.search(r["name"])))
                    r["ucits"], r["ucits_match"] = ucits.short(found["ucits"]), found["match"]
        result.append(entry)
    first = periods[0]
    def sort_key(entry):
        value = entry.get("reference_etf", {}).get("perf_pct", {}).get(first)
        if value is None:
            value = entry["weighted_perf_pct"][first]
        return float("-inf") if value is None else value

    result.sort(key=sort_key, reverse=True)
    answer = {"map": "Major ETFs (US)", "group": group, "sorted_by": first,
              "leveraged_included": include_leveraged, "subgroups": result}
    if group == "US Sector":
        answer["ucits_matches"], answer["ucits_note"] = ucits.MATCHES, ucits.NOTE
    return answer


# ---------------------------------------------------------------------------
# STEP 5. Market overview, calendars, screener signals and other markets
# ---------------------------------------------------------------------------
def signal_row(row: dict) -> dict:
    tip = row["ticker"].get("tooltip") or {}
    return {"ticker": row["ticker"]["symbol"], "signal": row["signal"]["title"]["long"],
            "last": row["last"], "change_pct": row["change"]["text"], "volume": row["volume"],
            "market_cap": tip.get("value")}


@tool
def get_market_overview() -> str:
    """Snapshot of the US market today from the finviz home page: main indices, why the market is
    moving, breadth (advancing/declining, new highs/lows, above/below SMA50 and SMA200), stocks
    flagged by signals (top gainers and losers, new highs, most volatile...), chart patterns, tickers
    with major news, main headlines, futures and forex. Many flagged stocks are tiny: check
    market_cap. For more on one signal use get_screener_signal."""
    soup = page("")
    home = embedded(soup, "marketStatsBars")
    if not home:
        raise FinvizError("Market data not found on the finviz home page")
    result: dict = {}
    indices = soup.select_one("script#js-indices")
    if indices and indices.string:
        names = {"DJI": "Dow Jones", "COMP": "Nasdaq Composite", "SPX": "S&P 500", "IWM": "Russell 2000 (IWM ETF)"}
        result["indices"] = [{"name": names.get(k, k), "last": round(v["lastClose"], 2), "change_pct": v["perfDayPct"]}
                             for k, v in json.loads(indices.string).items()]
    why = soup.select_one("script#why-stock-moving-init-data")
    if why and why.string:
        moving = json.loads(why.string).get("whyMoving") or {}
        if moving.get("headline"):
            summary = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", moving.get("summary") or "").replace("**", "")
            result["why_market_moving"] = {"time": moving.get("dateTime", "")[:16], "headline": moving["headline"],
                                           "summary": summary}
    result["breadth"] = [{b["leftTitle"]: b["leftCount"], b["rightTitle"]: b["rightCount"],
                          f"{b['leftTitle']} pct": b["leftPercent"], **({"measure": b["middleTitle"]} if b.get("middleTitle") else {})}
                         for b in home["marketStatsBars"]]
    result["signals"] = [signal_row(r) for side in ("left", "right") for r in home["signalCard"][side]["rows"]]
    result["patterns"] = {row["signal"]["title"]["long"]: [t["symbol"] for t in row["tickers"]]
                          for table in home.get("patternTables") or [] for row in table["rows"]}
    result["major_news_movers"] = {c["ticker"]["symbol"]: c["change"]["text"]
                                   for c in (home.get("majorNews") or {}).get("cells", [])}
    result["headlines"] = [{k: h[k] for k in ("time", "title", "url")} for h in home.get("headlines") or []]
    for key, out_key in (("futures", "futures"), ("forexAndBonds", "forex_and_bonds")):
        result[out_key] = [{"name": r["label"], "last": r["last"], "change_pct": r["changePercent"]}
                           for r in (home.get(key) or {}).get("rows", [])]
    return result


def rounded(value, digits: int = 2):
    return round(value, digits) if isinstance(value, float) else value


def compact(entry: dict, fields: dict) -> dict:
    return {out_key: rounded(entry[key], 4) for key, out_key in fields.items() if entry.get(key) not in (None, "")}


ECONOMIC_FIELDS = {"date": "time", "event": "event", "reference": "reference", "actual": "actual",
                   "forecast": "forecast", "previous": "previous", "importance": "importance"}
EARNINGS_FIELDS = {"ticker": "ticker", "company": "company", "earningsDate": "time",
                   "isEarningDateEstimate": "date_is_estimate", "marketCap": "market_cap_musd",
                   "epsEstimate": "eps_estimate", "epsActual": "eps_actual", "epsSurprise": "eps_surprise_pct",
                   "salesEstimate": "sales_estimate_musd", "salesActual": "sales_actual_musd",
                   "salesSurprise": "sales_surprise_pct", "oneDayPriceReaction": "price_reaction_pct"}
DIVIDEND_FIELDS = {"ticker": "ticker", "company": "company", "exdate": "ex_date", "ordinary": "ordinary",
                   "special": "special", "yield": "yield_pct"}


@tool
def get_calendar(
    kind: Annotated[Literal["economic", "earnings", "earnings_season", "dividends"], Field(description="economic = US macro releases of one week; earnings = companies reporting on one day; earnings_season = largest upcoming reports; dividends = ex-dividend on one day")] = "economic",
    day: Annotated[str, Field(description="YYYY-MM-DD; empty = today")] = "",
    min_importance: Annotated[int, Field(ge=1, le=3, description="Only for economic: 1 = all, 3 = market movers")] = 1,
    limit: Annotated[int | None, Field(ge=1, le=200, description="Maximum entries; empty = 200 for economic (the whole week), 50 for the rest")] = None,
) -> str:
    """finviz calendars: economic releases (actual, forecast, previous, importance 1-3), earnings
    (EPS and sales vs estimates, price reaction), the upcoming earnings season, or ex-dividend
    dates. Times are US Eastern. earnings lists the 50 largest companies of the day and dividends
    the 50 highest yields; total says how many there are. earnings_season only covers the season
    finviz is showing: for dates beyond it use earnings, one day at a time. The top yields are
    usually weekly-pay option ETFs with annualized figures in the hundreds: not ordinary dividends."""
    query = ""
    if day.strip():
        try:
            query = f"dateFrom={date.fromisoformat(day.strip()).isoformat()}"
        except ValueError:
            raise FinvizError("'day' must be YYYY-MM-DD") from None
    path, key, sort = {"economic": ("calendar/economic", "economic", ""),
                       "earnings": ("calendar/earnings", "earnings", "sort=-marketCap"),
                       "earnings_season": ("calendar/earnings/season-preview", "earningsSeasonPreview", ""),
                       "dividends": ("calendar/dividends", "dividends", "sort=-yield")}[kind]
    params = "&".join(p for p in (query, sort) if p)
    data = embedded(page(f"{path}?{params}" if params else path), key)
    if not data or data[key] is None:
        raise FinvizError("Calendar data not found on finviz")
    block = data[key]
    entries = block["entries"]
    total = None
    if isinstance(entries, dict):  # paginated calendars
        total, entries = entries.get("totalItemsCount"), entries["items"]
    if kind == "economic":
        entries = sorted((e for e in entries if e.get("importance", 0) >= min_importance), key=lambda e: e["date"])
        fields = ECONOMIC_FIELDS
    elif kind == "dividends":
        fields = DIVIDEND_FIELDS
    else:
        if kind == "earnings_season":
            # for some dates finviz answers an empty week, for others it ignores the date
            start = (block.get("initialDateFrom") or "")[:10]
            if query and (not entries or
                          start and abs((date.fromisoformat(start) - date.fromisoformat(day.strip())).days) > 7):
                raise FinvizError(f"finviz's earnings season preview has nothing for the week of {day.strip()}. "
                                  "That does not mean nobody reports: use kind='earnings' with a single day.")
            total = block.get("totalCount")
            entries = sorted(entries, key=lambda e: e.get("marketCap") or 0, reverse=True)
        fields = EARNINGS_FIELDS
    if limit is None:  # a cut economic week would silently drop its last days
        limit = 200 if kind == "economic" else 50
    rows = [compact(e, fields) for e in entries[:limit]]
    return {"kind": kind, "from": block.get("initialDateFrom"),
            "total": len(entries) if total is None else total, "returned": len(rows), "entries": rows}


# name -> (view, signal): exactly the screener pages that finviz's robots.txt allows, one by one.
# f_ssr and f_halted are allowed too but left out: finviz ignores them and lists every stock.
SIGNALS = {name: (view, code) for view, codes in {
    340: {"top_gainers": "ta_topgainers", "top_losers": "ta_toplosers", "new_high": "ta_newhigh",
          "new_low": "ta_newlow", "upgrades": "n_upgrades", "downgrades": "n_downgrades",
          "earnings_before_open": "n_earningsbefore", "earnings_after_close": "n_earningsafter",
          "insider_buying": "it_latestbuys", "insider_selling": "it_latestsales"},
    320: {"most_volatile": "ta_mostvolatile", "most_active": "ta_mostactive",
          "unusual_volume": "ta_unusualvolume", "major_news": "n_majornews"},
    210: {"overbought": "ta_overbought", "oversold": "ta_oversold",
          "trendline_support": "ta_p_tlsupport", "trendline_resistance": "ta_p_tlresistance",
          "horizontal_sr": "ta_p_horizontal", "wedge_up": "ta_p_wedgeup", "wedge": "ta_p_wedge",
          "wedge_down": "ta_p_wedgedown", "triangle_ascending": "ta_p_wedgeresistance",
          "triangle_descending": "ta_p_wedgesupport", "channel_up": "ta_p_channelup",
          "channel": "ta_p_channel", "channel_down": "ta_p_channeldown", "double_top": "ta_p_doubletop",
          "multiple_top": "ta_p_multipletop", "double_bottom": "ta_p_doublebottom",
          "multiple_bottom": "ta_p_multiplebottom", "head_and_shoulders": "ta_p_headandshoulders",
          "inverse_head_and_shoulders": "ta_p_headandshouldersinv"},
}.items() for name, code in codes.items()}
Signal = Literal[tuple(SIGNALS)]
MAX_SIGNAL_MATCHES = 1000  # real signals match a few hundred at most
SCREENER_NUMBERS = {"price": "price", "change": "change_pct", "volume": "volume", "averageVolume": "avg_volume",
                    "marketCap": "market_cap_musd", "PE": "pe", "forwardPE": "forward_pe",
                    "shortInterestShare": "short_float_pct", "high52w": "from_52w_high_pct",
                    "recom": "analyst_recommendation", "targetPrice": "target_price"}


@tool
def get_screener_signal(
    signal: Annotated[Signal, Field(description="finviz signal or chart pattern")] = "top_gainers",
) -> str:
    """Stocks that finviz's screener flags with one signal: gainers/losers, new highs/lows, unusual
    volume, upgrades/downgrades, earnings, insider activity, overbought/oversold or chart patterns.
    Only the first page (10-12 stocks, in finviz's default order) is available: total says how many
    match. No custom filters. Chart-pattern and overbought/oversold signals give only company,
    industry, country and market cap."""
    view, code = SIGNALS[signal]
    data = embedded(page(f"screener/stocks?v={view}&s={code}"), "screenerType")
    if not data:
        raise FinvizError("Screener data not found on finviz")
    stocks = []
    if view == 210:
        block = data["charts"]
        total = block.get("totalCount")
        for chart in block.get("charts") or []:
            company, _, rest = (chart.get("boxoverHtml") or "").partition("<br>")
            fields = [html.unescape(x).strip() for x in rest.split("•")]
            stocks.append(present({"ticker": chart["ticker"],
                                   "company": html.unescape(re.sub(r"<[^>]+>", "", company)),
                                   **dict(zip(("industry", "country", "market_cap"), fields))}))
    else:
        block = data.get("data") or {}
        total = block.get("totalCount", 0)
        reasons = (data.get("blocks") or {}).get("wiims") or {}
        for row in block.get("rows") or []:
            info, numbers = row["text"], row["numbers"]
            ticker = info["ticker"]
            stocks.append(present({"ticker": ticker, "company": info.get("company"),
                                   "industry": info.get("industry"), "country": info.get("country"),
                                   **{out_key: rounded(numbers.get(key)) for key, out_key in SCREENER_NUMBERS.items()},
                                   "why_moving": (reasons.get(ticker) or {}).get("headline")}))
    if (total or 0) > MAX_SIGNAL_MATCHES:  # an unknown signal gets the unfiltered list, without any error
        raise FinvizError(f"finviz no longer applies the signal '{signal}' (it listed {total} stocks)")
    for stock in stocks:
        if "avg_volume" in stock:
            stock["avg_volume"] = round(stock["avg_volume"])
    return {"signal": signal, "total": total, "returned": len(stocks), "stocks": stocks}


MARKET_PERIODS = {"5min": "perf5minPct", "1h": "perfHourPct", "1d": "perfDayPct", "1w": "perfWeekPct",
                  "1m": "perfMonthPct", "mtd": "perfMtdPct", "3m": "perfQuarterPct",
                  "6m": "perfHalfYearPct", "ytd": "perfYtdPct", "1y": "perfYearPct"}


@tool
def get_markets(
    market: Annotated[Literal["futures", "forex", "crypto"], Field(description="Which market")] = "futures",
    sort_by: Annotated[Literal["5min", "1h", "1d", "1w", "1m", "mtd", "3m", "6m", "ytd", "1y"], Field(description="Sort by this performance, best first")] = "1d",
    group: Annotated[str, Field(description="Only futures: INDICES, ENERGY, METALS, GRAINS, SOFTS, RATES or CURRENCIES")] = "",
) -> str:
    """Futures (indices, energy, metals, agriculture, rates, currencies), forex pairs or
    cryptocurrencies from finviz: last price and percentage performance from 5 minutes to 1 year.
    For rate futures such as '10 Year Yield' the figure is the relative change of the value."""
    rows = fetch_json(f"api/{market}/performance", TTL_LIVE).get("rows")
    if not rows:
        raise FinvizError(f"No {market} data from finviz")
    if group:
        names = sorted({r["group"] for r in rows if r.get("group")})
        if group.strip().upper() not in names:
            raise FinvizError("'group' only applies to futures. Options: " + ", ".join(names or ["(none)"]))
        rows = [r for r in rows if r.get("group") == group.strip().upper()]
    key = MARKET_PERIODS[sort_by]
    rows = sorted(rows, key=lambda r: float("-inf") if r.get(key) is None else r[key], reverse=True)
    return {"market": market, "sorted_by": sort_by, "rows": [
        present({"ticker": r["ticker"], "name": r.get("label"), "group": r.get("group"), "last": r.get("last"),
                 "perf_pct": {p: r.get(k) for p, k in MARKET_PERIODS.items()}}) for r in rows]}


# ---------------------------------------------------------------------------
# STEP 6. News
# ---------------------------------------------------------------------------
def news_rows(rows, limit: int) -> list[dict]:
    items = []
    for tr in rows:
        link = tr.select_one("a.nn-tab-link")
        if not link:
            continue
        item = {"when": text(tr.select_one("td.news_date-cell")), "title": text(link),
                "url": urljoin(BASE, link["href"])}
        source = tr.select_one("span.news_date-cell")
        if source:
            item["source"] = text(source)
        tickers = [text(a) for a in tr.select("a.stock-news-label")]
        if tickers:
            item["tickers"] = tickers
        items.append(item)
        if len(items) >= limit:
            break
    return items


@tool
def get_news(
    category: Annotated[Literal["market", "blogs", "stocks", "etfs", "crypto"], Field(description="Used when no ticker is given")] = "market",
    ticker: Annotated[str, Field(description="Optional: news of one stock or ETF")] = "",
    limit: Annotated[int, Field(ge=1, le=100)] = 25,
) -> str:
    """Latest headlines from finviz: general market news, blogs, news tagged with stocks/ETFs/crypto
    (with the tickers of each item and, when finviz shows it, their move today), or the news of one ticker. Titles and links only."""
    if ticker.strip():
        return {"ticker": normalize(ticker), "news": ticker_news(quote_page(ticker), limit)}
    if category in ("market", "blogs"):
        tables = page("news?v=1").select("table.styled-table-new")
        index = 0 if category == "market" else 1
        if len(tables) <= index:
            raise FinvizError("News table not found on finviz")
        items = news_rows(tables[index].select("tr.news_table-row"), limit)
    else:
        view = {"stocks": 3, "etfs": 4, "crypto": 5}[category]
        items = news_rows(page(f"news?v={view}").select("tr.news_table-row"), limit)
    if not items:
        raise FinvizError("No news found (page layout may have changed)")
    return {"category": category, "news": items}


# ---------------------------------------------------------------------------
# STEP 7. Groups (sector performance) and conversion to UCITS
# ---------------------------------------------------------------------------
GROUP_VIEWS = {"performance": 140, "overview": 110, "valuation": 120}
SORT_COLUMNS = {"1d": "Change %", "1w": "Perf Week", "1m": "Perf Month", "3m": "Perf Quart",
                "6m": "Perf Half", "1y": "Perf Year", "ytd": "Perf YTD"}


def number(value: str) -> float:
    try:
        return float(value.rstrip("%").replace(",", ""))
    except ValueError:
        return float("-inf")


def _ucits_entry(sector: str) -> dict:
    s = ucits.SECTORS[sector]
    return {"sector": sector, "us_reference_etf": s["us_etf"], "ucits": s["ucits"], "note": ucits.NOTE}


@tool
def get_sector_performance(
    group: Annotated[Literal["sector", "industry", "country", "capitalization"], Field(description="How stocks are grouped")] = "sector",
    view: Annotated[Literal["performance", "overview", "valuation"], Field(description="performance = week to year; overview = size, P/E, dividend; valuation = multiples and growth")] = "performance",
    sector: Annotated[str, Field(description="Only with group='industry': limit to one sector, e.g. 'Technology'")] = "",
    sort_by: Annotated[Literal["1d", "1w", "1m", "3m", "6m", "1y", "ytd"], Field(description="Sort order (performance view)")] = "ytd",
    to_ucits: Annotated[bool, Field(description="With group='sector': add the UCITS ETFs of each sector and the return of the equivalent US sector ETF")] = False,
    limit: Annotated[int, Field(ge=1, le=200)] = 50,
) -> str:
    """finviz 'Groups': performance (or valuation) of sectors, industries, countries or market-cap
    segments of all US-listed stocks. Set to_ucits=True to convert sector performance into
    UCITS ETFs that a European investor can buy."""
    query = f"groups?g={group}&v={GROUP_VIEWS[view]}"
    if sector:
        name = ucits.find_sector(sector)
        if group != "industry" or not name:
            raise FinvizError("'sector' only works with group='industry'. Options: " + ", ".join(ucits.SECTORS))
        query += "&sg=" + name.lower().replace(" ", "")
    table = page(query).select_one("table.groups_table")
    if not table:
        raise FinvizError("Groups table not found on finviz")
    rows = table_rows(table, 500)
    for r in rows:
        r.pop("No.", None)
    column = SORT_COLUMNS[sort_by]
    if view == "performance":
        rows.sort(key=lambda r: number(r.get(column, "")), reverse=True)
    result = {"group": group, "view": view, "sector": sector or None,
              "total": len(rows), "returned": len(rows[:limit]), "rows": rows[:limit]}
    if to_ucits:
        if group != "sector":
            raise FinvizError("to_ucits only applies to group='sector' (use get_ucits_equivalent for one sector)")
        periods = ["1w", "1m", "3m", "6m", "ytd", "1y"]
        perf = {p: map_perf("etf", p) for p in periods}
        for r in result["rows"]:
            name = ucits.find_sector(r.get("Name", ""))
            if name:
                s = ucits.SECTORS[name]
                r["us_reference_etf"] = {"ticker": s["us_etf"],
                                         "perf_pct": {p: perf[p].get(s["us_etf"]) for p in periods}}
                r["ucits"] = s["ucits"]
        result["ucits_note"] = (ucits.NOTE + " The group columns cover every US-listed stock of the "
                                "sector; us_reference_etf is the S&P 500 sector ETF, a closer proxy "
                                "(price return) for the UCITS funds.")
    return result


@tool
def get_ucits_equivalent(
    query: Annotated[str, Field(description="US sector or industry ETF (XLK, VGT, SOXX, IBB, ITA...) or sector name ('Technology', 'Financial'). Empty = the 11 sectors")] = "",
) -> str:
    """Conversion to UCITS: which UCITS ETFs (ISIN, ticker, index) replace a US sector, sector ETF
    or industry ETF for a European investor. For an ETF, 'match' says how close the replacement is
    (from 'reference' to 'none'): always tell the user when it is not like-for-like."""
    if not query.strip():
        return {"sectors": [{"sector": k, "us_reference_etf": v["us_etf"], "ucits": v["ucits"]}
                            for k, v in ucits.SECTORS.items()], "note": ucits.NOTE}
    name = ucits.find_sector(query)
    if name and query.strip().upper() != ucits.SECTORS[name]["us_etf"]:
        return _ucits_entry(name)
    ticker = normalize(query)
    entry = _ucits_for_etf(ticker)
    if not entry:
        raise FinvizError(f"No UCITS mapping for '{query}'. Only US sectors and sector/industry ETFs: "
                          + ", ".join(f"{k} ({v['us_etf']})" for k, v in ucits.SECTORS.items()))
    return entry


# ---------------------------------------------------------------------------
# STEP 8. Insider trading
# ---------------------------------------------------------------------------
TRANSACTIONS = {"buys": "Buy", "sales": "Sale", "proposed_sales": "Proposed Sale"}
INSIDER_COLUMNS = {"Insider Trading": "Owner", "SEC Form 4": "Filed", "form4_url": "filing_url"}
PROPOSED_NOTE = ("'Proposed Sale' rows are Form 144 notices of an intention to sell, not executed trades; "
                 "the same shares may appear again as a 'Sale'. Do not add them up.")


def insider_result(info: dict, rows: list[dict], transaction: str, limit: int) -> dict:
    """Same keys for ticker and market tables, filtered to the exact kind of transaction."""
    if transaction != "all":
        rows = [r for r in rows if r.get("Transaction") == TRANSACTIONS[transaction]]
    trades = [{INSIDER_COLUMNS.get(k, k): v for k, v in r.items()} for r in rows[:limit]]
    result = {**info, "transaction": transaction, "trades": trades}
    if any(t.get("Transaction") == "Proposed Sale" for t in trades):
        result["note"] = PROPOSED_NOTE
    return result


@tool
def get_insider_trading(
    ticker: Annotated[str, Field(description="Optional: insiders of one company")] = "",
    transaction: Annotated[Literal["all", "buys", "sales", "proposed_sales"], Field(description="Kind of transaction. sales = executed; proposed_sales = Form 144 notices")] = "all",
    view: Annotated[Literal["latest", "top_week", "top_10pct_owner_week"], Field(description="Used when no ticker is given: latest filings or largest of the last week")] = "latest",
    limit: Annotated[int, Field(ge=1, le=200)] = 30,
) -> str:
    """Insider trading from finviz: executed trades (SEC Form 4) and proposed sales (Form 144):
    who, role, date, price, shares, value and link to the filing. For the whole US market or for
    one ticker."""
    if ticker.strip():
        table = find_table(quote_page(ticker), "Insider Trading", "Relationship", "Transaction")
        if not table:
            return {"ticker": normalize(ticker), "trades": [], "note": "No insider trades listed (normal for ETFs)"}
        return insider_result({"ticker": normalize(ticker)}, table_rows(table, 500), transaction, limit)
    code = {"all": 7, "buys": 1, "sales": 2, "proposed_sales": 2}[transaction]
    query = {"latest": f"tc={code}",
             "top_week": f"or=-10&tv=100000&tc={code}&o=-transactionValue",
             "top_10pct_owner_week": f"or=10&tv=1000000&tc={code}&o=-transactionValue"}[view]
    table = page(f"insidertrading?{query}").select_one("#insider-table")
    if not table:
        raise FinvizError("Insider table not found on finviz")
    return insider_result({"view": view}, table_rows(table, 500), transaction, limit)


if __name__ == "__main__":
    mcp.run()
