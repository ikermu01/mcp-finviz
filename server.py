"""finviz.com MCP server: stock and ETF info, maps, news, sector groups and insider trading.

Design (same as mcp-investing / mi-yahoo-finance):
  - one function decorated with @mcp.tool() = one tool; its docstring is what the model reads;
  - compact JSON responses, errors returned as {"error": ...} so the model can react;
  - a single function, fetch(), talks to finviz: honest User-Agent, cache and a minimum
    pause between requests. It only requests paths that finviz's robots.txt allows
    (never /export, /screener, /chart, /search...).
Pages are parsed from HTML (maps come as JSON), so a redesign of finviz can break a tool.
"""
import json
import re
import time
from functools import wraps
from typing import Annotated, Literal
from urllib.parse import urljoin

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


def fetch(path: str, ttl: int = TTL_LIVE) -> str:
    global _last_request
    hit = _cache.get(path)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    time.sleep(max(0.0, _last_request + MIN_INTERVAL - time.monotonic()))
    try:
        r = httpx.get(BASE + path, headers=HEADERS, timeout=30, follow_redirects=True)
    except httpx.HTTPError as e:
        raise FinvizError(f"Network error calling finviz: {e}") from None
    finally:
        _last_request = time.monotonic()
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


@tool
def get_stock_info(
    ticker: Annotated[str, Field(description=TICKER_DESC)],
    analyst_ratings: Annotated[int, Field(ge=0, le=30, description="Recent analyst rating changes to include")] = 10,
) -> str:
    """Stock overview from finviz: price, sector/industry, description, all fundamental and
    technical metrics (P/E, EPS growth, margins, debt, insider/institutional ownership, short
    float, RSI, SMAs, performance, target price...), analyst rating changes, why it is moving,
    peers and ETFs holding it. For ETFs use get_etf_info."""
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
    info.update(related(soup))
    return info


@tool
def get_etf_info(
    ticker: Annotated[str, Field(description="US-listed ETF ticker: SPY, QQQ, XLK, VWO, TLT")],
) -> str:
    """ETF overview from finviz: price, category, sponsor, index tracked, expense ratio, AUM,
    number of holdings, dividend, returns, fund flows, performance, technicals, description and
    similar ETFs. For US sector ETFs it also gives the UCITS equivalent. finviz covers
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
    sector = ucits.find_sector(info["ticker"]) or _sector_of_etf(info["ticker"])
    if sector:
        info["ucits_equivalent"] = _ucits_entry(sector, info["ticker"])
    return info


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


@tool
def get_index_map(
    index: Annotated[Literal["sp500", "dow_jones", "nasdaq100", "russell1000", "russell2000",
                             "full_market", "world"], Field(description="Which finviz map; world = foreign ADRs by country")] = "sp500",
    period: Annotated[Period, Field(description="Time range of the performance")] = "1d",
    sector: Annotated[str, Field(description="Optional: zoom into one sector (or region for 'world'), e.g. 'Technology'; returns its industries and stocks")] = "",
    top: Annotated[int, Field(ge=1, le=50, description="Number of best/worst/largest stocks to list")] = 10,
    min_cap_musd: Annotated[float, Field(ge=0, description="Minimum market cap (USD millions) to appear in best/worst; 0 = no filter. Group figures always include every stock")] = 300,
) -> str:
    """The finviz stock map (heatmap) of an index as data: performance of the index and its sectors
    (or of the industries inside one sector) plus the best, worst and largest stocks (micro caps
    are left out of best/worst, see min_cap_musd). reference_etf is the real return of an ETF
    tracking the index or S&P 500 sector. Where no ETF exists, estimated_* figures are computed
    from market caps: rough, only good for comparing. The Dow Jones is price-weighted, so its
    groups list their stocks instead. Performance figures are percentages (price return)."""
    map_type = INDEX_MAPS[index]
    tree, perf = map_tree(map_type), map_perf(map_type, period)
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
    estimate = index not in PRICE_WEIGHTED
    etf_perf = map_perf("etf", period) if index in BENCHMARKS else {}

    def reference(ticker):
        return {"ticker": ticker, "perf_pct": etf_perf.get(ticker)}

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


def _sector_of_etf(ticker: str) -> str | None:
    """finviz sector name for any ETF listed under 'US Sector' in the Major ETFs map."""
    try:
        for sub, items in etf_group("US Sector").items():
            if any(leaf["name"] == ticker for leaf in items):
                return ucits.find_sector(sub)
    except FinvizError:
        pass
    return None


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
    Sector SPDR as reference, and the largest ETFs. Figures are percentages in USD."""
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
            entry["reference_etf"] = {"ticker": ref, "perf_pct": {p: perf[p].get(ref) for p in periods}}
            entry["ucits"] = [f"{u['lse_ticker']} ({u['isin']})" for u in ucits.SECTORS[sector]["ucits"]]
        largest = sorted(items, key=lambda x: x.get("value", 0), reverse=True)[:etfs_per_subgroup]
        if largest:
            entry["largest_etfs"] = [row(x) for x in largest]
        result.append(entry)
    first = periods[0]
    def sort_key(entry):
        value = entry.get("reference_etf", {}).get("perf_pct", {}).get(first)
        if value is None:
            value = entry["weighted_perf_pct"][first]
        return float("-inf") if value is None else value

    result.sort(key=sort_key, reverse=True)
    return {"map": "Major ETFs (US)", "group": group, "sorted_by": first,
            "leveraged_included": include_leveraged, "subgroups": result}


# ---------------------------------------------------------------------------
# STEP 5. News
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
    (with the day's move of each ticker), or the news of one ticker. Titles and links only."""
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
# STEP 6. Groups (sector performance) and conversion to UCITS
# ---------------------------------------------------------------------------
GROUP_VIEWS = {"performance": 140, "overview": 110, "valuation": 120}
SORT_COLUMNS = {"1d": "Change %", "1w": "Perf Week", "1m": "Perf Month", "3m": "Perf Quart",
                "6m": "Perf Half", "1y": "Perf Year", "ytd": "Perf YTD"}


def number(value: str) -> float:
    try:
        return float(value.rstrip("%").replace(",", ""))
    except ValueError:
        return float("-inf")


def _ucits_entry(sector: str, requested: str = "") -> dict:
    s = ucits.SECTORS[sector]
    entry = {"sector": sector, "us_reference_etf": s["us_etf"], "ucits": s["ucits"], "note": ucits.NOTE}
    if requested and requested != s["us_etf"]:
        entry["warning"] = (f"{requested} is not {s['us_etf']}: same sector but a different index, "
                            "so holdings and returns differ.")
    return entry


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
    result = {"group": group, "view": view, "sector": sector or None, "rows": rows[:limit]}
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
    query: Annotated[str, Field(description="US sector ETF (XLK, VGT, SOXX...) or sector name ('Technology', 'Financial'). Empty = full table")] = "",
) -> str:
    """Conversion to UCITS: which UCITS ETFs (ISIN, London ticker, index) replace a US sector or
    US sector ETF for a European investor. Only covers the 11 US stock market sectors."""
    if not query.strip():
        return {"sectors": [{"sector": k, "us_reference_etf": v["us_etf"], "ucits": v["ucits"]}
                            for k, v in ucits.SECTORS.items()], "note": ucits.NOTE}
    name = ucits.find_sector(query)
    if name:
        asked = query.strip().upper()
        return _ucits_entry(name, asked if asked == ucits.SECTORS[name]["us_etf"] else "")
    ticker = normalize(query)
    name = _sector_of_etf(ticker)
    if not name:
        raise FinvizError(f"No UCITS mapping for '{query}'. Only US sectors and sector ETFs: "
                          + ", ".join(f"{k} ({v['us_etf']})" for k, v in ucits.SECTORS.items()))
    return _ucits_entry(name, ticker)


# ---------------------------------------------------------------------------
# STEP 7. Insider trading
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
