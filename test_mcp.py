"""Live smoke test: starts the server as an MCP client would and calls every tool.

    uv run python test_mcp.py            # summary
    uv run python test_mcp.py -v         # also print the answers (truncated)
"""
import asyncio
import json
import sys
from datetime import date

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

# (tool, arguments, key that must come back non-empty, or a check of the whole answer)
CALLS = [
    ("get_stock_info", {"ticker": "AAPL"}, "institutional_ownership"),
    ("get_stock_info", {"ticker": "AAPL"}, "revenue_breakdown"),
    ("get_stock_info", {"ticker": "AAPL"},
     lambda a: a["metrics"]["EPS growth next Y"].endswith("%") and not a["metrics"]["EPS next Y"].endswith("%")),
    ("get_stock_info", {"ticker": "AAPL"},
     lambda a: "Payout (last fiscal year)" in a["metrics"] and "Payout" not in a["metrics"]),
    *[("get_financials", {"ticker": "AAPL", "statement": s, "frequency": f, "periods": 3},
       lambda a: len(a["periods"]) == 3 and len(a["rows"]) > 10)
      for s in ("income", "balance", "cashflow") for f in ("annual", "quarterly")],
    ("get_market_overview", {}, lambda a: all(a.get(k) for k in ("indices", "breadth", "signals", "patterns", "headlines"))),
    ("get_calendar", {}, lambda a: a["entries"] and a["returned"] == a["total"] and all("event" in e for e in a["entries"])),
    ("get_calendar", {"min_importance": 3}, lambda a: all(e["importance"] == 3 for e in a["entries"])),
    ("get_calendar", {"kind": "earnings", "day": "2026-10-29", "limit": 5},
     lambda a: a["total"] > 50 and a["from"] == "2026-10-29"
     and [e["market_cap_musd"] for e in a["entries"]] == sorted((e["market_cap_musd"] for e in a["entries"]), reverse=True)),
    ("get_calendar", {"kind": "earnings_season", "limit": 5}, "entries"),
    ("get_calendar", {"kind": "dividends", "day": "2026-12-14", "limit": 5}, "entries"),
    ("get_calendar", {"day": "yesterday"}, "error"),
    ("get_calendar", {"kind": "earnings_season", "day": "2035-01-08"}, "error"),
    ("get_stock_history", {"ticker": "TSM", "section": "dividends"},
     lambda a: a["last_ex_date"] <= date.today().isoformat()
     and (a["next_ex_date"] is None or a["next_ex_date"] > date.today().isoformat())),
    ("get_financials", {"ticker": "SPY"}, "error"),
    ("get_stock_history", {"ticker": "AAPL", "periods": 4},
     lambda a: len(a["quarters"]) == 4 and a["quarters"][0]["period_end"] > a["quarters"][1]["period_end"]
     and "eps_actual" in a["quarters"][0] and "reaction_day_pct" in a["quarters"][0]),
    ("get_stock_history", {"ticker": "AAPL", "section": "forecast", "periods": 3},
     lambda a: a["target_price"]["mean"] and a["recommendations"] and a["next_quarters"]
     and all("eps_actual" not in q for q in a["next_quarters"])),
    ("get_stock_history", {"ticker": "AAPL", "section": "dividends"}, "payments"),
    ("get_stock_history", {"ticker": "AAPL", "section": "short_interest", "periods": 3},
     lambda a: len(a["reports"]) == 3 and 0 < a["reports"][0]["short_float_pct"] < 100),
    ("get_stock_history", {"ticker": "SPY", "section": "earnings"}, "error"),
    ("get_index_map", {"metric": "pe", "top": 3}, lambda a: 5 < a["median"] < 100 and a["groups"] and a["highest"]),
    ("get_index_map", {"index": "dow_jones", "metric": "dividend_yield", "top": 3}, lambda a: 0 < a["median"] < 10),
    ("get_index_map", {"sector": "Technology", "metric": "analyst_recommendation", "top": 3},
     lambda a: 1 <= a["median"] <= 5),
    *[("get_screener_signal", {"signal": s}, lambda a: a["returned"] == len(a["stocks"]) <= 12 and a["total"] <= 1000)
      for s in ("top_gainers", "most_active", "upgrades", "oversold", "double_bottom")],
    *[("get_markets", {"market": m}, "rows") for m in ("futures", "forex", "crypto")],
    ("get_markets", {"group": "metals", "sort_by": "ytd"}, lambda a: all(r["group"] == "METALS" for r in a["rows"])),
    ("get_markets", {"market": "forex", "group": "METALS"}, "error"),
    ("get_stock_info", {"ticker": "AAPL"}, "industry"),
    ("get_stock_info", {"ticker": "BRK.B"}, "metrics"),
    ("get_etf_info", {"ticker": "XLK"}, "ucits_equivalent"),
    ("get_etf_info", {"ticker": "SPY"}, "metrics"),
    *[("get_index_map", {"index": i, "period": "ytd", "top": 3}, "reference_etf")
      for i in ("sp500", "dow_jones", "nasdaq100", "russell1000", "russell2000", "full_market")],
    ("get_index_map", {"index": "world", "period": "ytd", "top": 3}, "groups"),
    ("get_index_map", {"sector": "Technology", "period": "1m", "top": 3}, "reference_etf"),
    ("get_etf_map", {}, "subgroups"),
    ("get_etf_map", {"subgroup": "Technology", "periods": ["ytd", "5y"]}, "subgroups"),
    ("get_etf_map", {"group": "Fixed Income", "periods": ["1m"]}, "subgroups"),
    *[("get_news", {"category": c, "limit": 3}, "news") for c in ("market", "blogs", "stocks", "etfs", "crypto")],
    ("get_news", {"ticker": "MSFT", "limit": 3}, "news"),
    ("get_sector_performance", {"to_ucits": True}, "rows"),
    ("get_sector_performance", {"group": "industry", "sector": "Technology", "limit": 3}, "rows"),
    ("get_sector_performance", {"view": "valuation", "limit": 3}, "rows"),
    ("get_sector_performance", {"group": "industry"}, lambda a: a["returned"] == 50 < a["total"]),
    ("get_sector_performance", {"group": "country", "view": "overview", "limit": 3}, "rows"),
    ("get_ucits_equivalent", {}, "sectors"),
    ("get_ucits_equivalent", {"query": "SOXX"}, "ucits"),
    ("get_ucits_equivalent", {"query": "XLK"}, "ucits"),
    ("get_ucits_equivalent", {"query": "Technology"}, "us_reference_etf"),
    ("get_etf_info", {"ticker": "IBB"}, "ucits_equivalent"),
    ("get_insider_trading", {"limit": 3}, "trades"),
    ("get_insider_trading", {"transaction": "buys", "view": "top_week", "limit": 3}, "trades"),
    ("get_insider_trading", {"view": "top_10pct_owner_week", "limit": 3}, "trades"),
    ("get_insider_trading", {"ticker": "AAPL", "transaction": "sales", "limit": 3}, "trades"),
    ("get_insider_trading", {"transaction": "proposed_sales", "limit": 3}, "trades"),
    # these must fail cleanly
    ("get_stock_info", {"ticker": "ZZZZQQ"}, "error"),
    ("get_etf_info", {"ticker": "AAPL"}, "error"),
]


async def main(verbose: bool) -> int:
    failures = 0
    server = StdioServerParameters(command=sys.executable, args=["server.py"])
    async with stdio_client(server) as (read, write), ClientSession(read, write) as session:
        await session.initialize()
        print("tools:", ", ".join(t.name for t in (await session.list_tools()).tools))
        for name, args, key in CALLS:
            result = await session.call_tool(name, args)
            body = result.content[0].text
            try:
                answer = json.loads(body)
                ok = not result.isError and bool(key(answer) if callable(key) else answer.get(key))
            except (ValueError, KeyError, TypeError):
                ok = False
            failures += not ok
            print(f"{'OK  ' if ok else 'FAIL'} {name} {args} ({len(body)} chars)")
            if verbose or not ok:
                print("    ", body[:1500])
    print(f"{len(CALLS) - failures}/{len(CALLS)} passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(asyncio.run(main("-v" in sys.argv)))
