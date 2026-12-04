# mcp-finviz

An **MCP** (Model Context Protocol) server that lets Claude or any other MCP client read [finviz.com](https://finviz.com): stock and ETF data, heatmaps, news, sector performance (with **conversion to UCITS ETFs**) and insider trading. No API key needed.

> Educational, unofficial project. Not affiliated with FINVIZ. It provides information, not financial advice.

## What it can do

| Area | Tool | What it's for |
|---|---|---|
| Stock info | `get_stock_info` | Price, sector/industry, description, all fundamental and technical metrics, analyst rating changes, why it is moving, peers, ETFs holding it |
| ETF info | `get_etf_info` | Category, sponsor, index, expense ratio, AUM, holdings count, returns, flows, technicals; UCITS equivalent for US sector ETFs |
| Maps → Index | `get_index_map` | S&P 500, Dow Jones, Nasdaq 100, Russell 1000/2000, full market or world: performance by sector (or by industry inside a sector), best, worst and largest stocks |
| Maps → ETF → Major ETFs (US) | `get_etf_map` | Performance of US sectors over several time ranges at once; also the other blocks of the map (international, fixed income, commodity…) |
| News | `get_news` | Market news, blogs, stock / ETF / crypto news, or the news of one ticker |
| Groups → sector performance | `get_sector_performance` | Sectors, industries, countries or market-cap segments: performance, overview or valuation |
| ↳ Conversion to UCITS | `get_sector_performance(to_ucits=True)`, `get_ucits_equivalent` | UCITS ETFs (ISIN, London ticker, index) for each US sector or sector ETF |
| Insider | `get_insider_trading` | SEC Form 4 trades: latest, largest of the week, or per ticker |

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

- `server.py`: a single function, `fetch()`, talks to finviz. Pages are parsed with BeautifulSoup; maps use the JSON that finviz's own map page loads. Each function decorated with `@tool` is an MCP tool, and **its docstring is what the model reads**. Failures come back as `{"error": …}`.
- `ucits.py`: the table that maps each US sector to its UCITS ETFs. ISINs were checked against Finect and London tickers against Yahoo Finance (December 2026). Funds can be renamed, merged or closed: verify before investing.

## Responsible use

- The server identifies itself honestly (`mcp-finviz/0.1`), without posing as a browser.
- It only requests paths that finviz's [robots.txt](https://finviz.com/robots.txt) allows: no `/export`, `/screener`, `/chart` or `/search`.
- It waits at least 0.5 s between requests and caches answers (60 s for quotes, news, groups and insiders; 5 min for map performance; 24 h for map composition).
- Meant for personal, low-volume use. For bulk data or redistribution, use the official options of [FINVIZ Elite](https://finviz.com/elite).

## Limitations

- There is no official free API: **a redesign of finviz can break a tool**. Run `test_mcp.py` to find which one.
- Quotes are delayed. Metrics that require FINVIZ Elite come back empty and are omitted.
- finviz covers US-listed securities: UCITS ETFs themselves are not on it. The UCITS conversion identifies the equivalent fund; it does not give the fund's own returns.
- ETF holdings are not included.
- Group and sector figures in `get_index_map` and `get_etf_map` are computed by this server (weighted by current market cap or assets), so they can differ from other sources. Raw finviz values for tiny stocks can include extreme figures (e.g. after reverse splits).
- In `get_etf_map`, leveraged and inverse ETFs are excluded by default, detected by their name.
