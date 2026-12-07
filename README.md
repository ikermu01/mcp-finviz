# mcp-finviz

An **MCP** (Model Context Protocol) server that lets Claude or any other MCP client read [finviz.com](https://finviz.com): stock and ETF data, financial statements, market overview, calendars, screener signals, futures/forex/crypto, heatmaps, news, sector performance (with **conversion to UCITS ETFs**) and insider trading. No API key needed.

> Educational, unofficial project. Not affiliated with FINVIZ. It provides information, not financial advice.

## What it can do

| Area | Tool | What it's for |
|---|---|---|
| Stock info | `get_stock_info` | Price, sector/industry, description, all fundamental and technical metrics, analyst rating changes, why it is moving, top institutional holders, revenue by product/segment/region, peers, ETFs holding it |
| Stock history | `get_stock_history` | Earnings vs estimates with price reaction, analyst forecasts, dividends, short interest |
| Financial statements | `get_financials` | Income statement, balance sheet and cash flow, annual or quarterly |
| Market overview | `get_market_overview` | Indices, why the market is moving, breadth, signals (gainers, losers, new highs…), chart patterns, headlines |
| Calendars | `get_calendar` | Economic releases, earnings (day or season) and ex-dividend dates |
| Screener signals | `get_screener_signal` | Gainers, new highs, unusual volume, upgrades, overbought/oversold, chart patterns… |
| Futures, forex, crypto | `get_markets` | Performance from 5 minutes to 1 year |
| ETF info | `get_etf_info` | Category, sponsor, index, expense ratio, AUM, holdings count, returns, flows, technicals; UCITS equivalent for US sector and industry ETFs |
| Maps → Index | `get_index_map` | S&P 500, Dow Jones, Nasdaq 100, Russell 1000/2000, full market or world: return of the tracking ETF, performance by sector (or by industry inside a sector), best, worst and largest stocks; or the same map by P/E, dividend yield, margins, short float… (`metric`) |
| Maps → ETF → Major ETFs (US) | `get_etf_map` | Performance of US sectors over several time ranges at once; also the other blocks of the map (international, fixed income, commodity…) |
| News | `get_news` | Market news, blogs, stock / ETF / crypto news, or the news of one ticker |
| Groups → sector performance | `get_sector_performance` | Sectors, industries, countries or market-cap segments: performance, overview or valuation |
| ↳ Conversion to UCITS | `get_sector_performance(to_ucits=True)`, `get_ucits_equivalent` | UCITS ETFs (ISIN, ticker, index) for each US sector, sector ETF or industry ETF, with how close the match is |
| Insider | `get_insider_trading` | Executed trades (SEC Form 4) and proposed sales (Form 144): latest, largest of the week, or per ticker |

Time ranges for maps: `1d, 1w, 1m, 3m, 6m, 1y, mtd, qtd, ytd, 3y, 5y, 10y`.

Example prompts:

- *"Which US sectors did best this year and over the last month? Give me the UCITS ETF for the top three."*
- *"Show me the Nasdaq 100 map for the last week, then zoom into Technology."*
- *"Which were the biggest insider buys last week?"*

## Installation

Requirements: Python 3.10+ and [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/ikermu01/mcp-finviz.git
cd mcp-finviz
uv sync
```

## Connect it to your client

Replace `/path/to/mcp-finviz` with the folder of this project (on Windows use `/`, e.g. `C:/Users/your-user/mcp-finviz`).

### Claude Code

```bash
claude mcp add mcp-finviz -s user -- uv --directory /path/to/mcp-finviz run server.py
```

### OpenCode

```json
{
  "$schema": "https://opencode.ai/config.json",
  "mcp": {
    "mcp-finviz": {
      "type": "local",
      "command": ["uv", "--directory", "/path/to/mcp-finviz", "run", "server.py"],
      "enabled": true
    }
  }
}
```

### Other clients (e.g. Claude Desktop)

```json
{
  "mcpServers": {
    "mcp-finviz": {
      "command": "uv",
      "args": ["--directory", "/path/to/mcp-finviz", "run", "server.py"]
    }
  }
}
```

## Testing

```bash
uv run python test_mcp.py        # calls every tool against the live site
uv run python test_mcp.py -v     # also prints the answers
npx @modelcontextprotocol/inspector uv --directory . run server.py
```

## How it works

- `server.py`: a single function, `fetch()`, talks to finviz. Pages are parsed with BeautifulSoup (HTML tables or the JSON embedded in them); maps and financial statements use the JSON that finviz's own pages load. Redirects are checked before following them. Each function decorated with `@tool` is an MCP tool, and **its docstring is what the model reads**. Failures come back as `{"error": …}`.
- `ucits.py`: the tables that map each US sector and industry ETF to its UCITS ETFs. ISINs were checked against Finect and London tickers against Yahoo Finance (December 2026). Funds can be renamed, merged or closed: verify before investing.

## Responsible use

- The server identifies itself honestly (`mcp-finviz/0.1`), without posing as a browser.
- It only requests paths that finviz's [robots.txt](https://finviz.com/robots.txt) allows: no `/export`, `/chart` or `/search`, and from `/screener` only the signal pages it lists one by one (no custom filters, no pagination).
- It waits at least 0.5 s between requests and caches answers (60 s for quotes, news, groups and insiders; 5 min for map performance; 24 h for map composition).
- Meant for personal, low-volume use. For bulk data or redistribution, use the official options of [FINVIZ Elite](https://finviz.com/elite).

## Limitations

- There is no official free API: **a redesign of finviz can break a tool**. Run `test_mcp.py` to find which one.
- Quotes are delayed. Metrics that require FINVIZ Elite come back empty and are omitted.
- finviz covers US-listed securities: UCITS ETFs themselves are not on it. The UCITS conversion identifies the equivalent fund; it does not give the fund's own returns.
- ETF holdings are not included (FINVIZ Elite only).
- `get_screener_signal` gives only the first page of a signal (10-12 stocks).
- `get_calendar` returns the first page finviz serves: the 50 largest companies for a day's earnings, the 50 highest yields for dividends (dominated by weekly-pay option ETFs; ordinary companies may be left out on busy days).
- finviz answers headless browsers with an anti-bot challenge; this server does not try to get around it.
- In `get_index_map`, the return of an index is `reference_etf` (SPY, DIA, QQQ, IWB, IWM, VTI; price return), and each S&P 500 sector shows its Select Sector SPDR. Estimates appear only where there is no such ETF (industries, countries, sectors of other indices, the `world` map), with a `warning` on 3, 5 and 10 year ranges.
- `estimated_*` figures in `get_index_map`, and `weighted_perf_pct` in `get_etf_map`, are computed by this server, weighting by the estimated size at the start of the period (current market cap or assets divided by 1 + return). They are for comparing, not official returns: they use today's members (index changes and recent listings distort them), ignore float adjustments, capping rules, share issuance, reverse splits and fund flows. Checked against ETFs, index totals matched within about 0.2 points over one month except the Nasdaq 100 (about 2 points), but year to date Nasdaq 100, Russell 2000 and full market were off by 3 to 6 points, and over 10 years the S&P 500 by about 40.
- The Dow Jones is price-weighted, which market caps cannot reproduce: its groups list each stock's return instead of an estimate.
- Raw finviz values for tiny stocks can include extreme figures (e.g. after reverse splits): `get_index_map` leaves stocks under USD 300 M out of best/worst (`min_cap_musd`).
- `Proposed Sale` rows in insider data are announced intentions, not executed trades.
- In `get_etf_map`, leveraged and inverse ETFs are excluded by default, detected by their name.
