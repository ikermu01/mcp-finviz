"""Live smoke test: starts the server as an MCP client would and calls every tool.

    uv run python test_mcp.py            # summary
    uv run python test_mcp.py -v         # also print the answers (truncated)
"""
import asyncio
import json
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

# (tool, arguments, key that must come back non-empty)
CALLS = [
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
    ("get_sector_performance", {"group": "country", "view": "overview", "limit": 3}, "rows"),
    ("get_ucits_equivalent", {}, "sectors"),
    ("get_ucits_equivalent", {"query": "SOXX"}, "warning"),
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
                ok = not result.isError and bool(json.loads(body).get(key))
            except ValueError:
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
