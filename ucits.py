"""US sector ETF -> UCITS equivalent (what a European retail investor can actually buy).

ISINs checked against Finect and London tickers against Yahoo Finance (December 2026).
All lines below quote in USD on the London Stock Exchange except IUSP (pence).
The same fund has other tickers on Xetra, Borsa Italiana, etc.: search by ISIN.
"""

_SPDR = "State Street SPDR S&P U.S. {} Select Sector UCITS ETF"
_ISH = "iShares S&P 500 {} Sector UCITS ETF (Acc)"


def _spdr(name, isin, ticker):
    return {"name": _SPDR.format(name), "isin": isin, "lse_ticker": ticker,
            "index": f"S&P {name} Select Sector (capped)"}


def _ish(name, isin, ticker):
    return {"name": _ISH.format(name), "isin": isin, "lse_ticker": ticker,
            "index": f"S&P 500 {name} (capped)"}


# key: sector name as finviz writes it in Groups
SECTORS = {
    "Basic Materials": {"us_etf": "XLB", "map_sector": "Basic Materials", "ucits": [
        _spdr("Materials", "IE00BWBXM831", "SXLB"), _ish("Materials", "IE00B4MKCJ84", "IUMS")]},
    "Communication Services": {"us_etf": "XLC", "map_sector": "Telecommunications", "ucits": [
        _spdr("Communication Services", "IE00BFWFPX50", "SXLC"),
        _ish("Communication Services", "IE00BDDRF478", "IUCM")]},
    "Consumer Cyclical": {"us_etf": "XLY", "map_sector": "Consumer Cyclicals", "ucits": [
        _spdr("Consumer Discretionary", "IE00BWBXM278", "SXLY"),
        _ish("Consumer Discretionary", "IE00B4MCHD36", "IUCD")]},
    "Consumer Defensive": {"us_etf": "XLP", "map_sector": "Consumer Non-cyclicals", "ucits": [
        _spdr("Consumer Staples", "IE00BWBXM385", "SXLP"),
        _ish("Consumer Staples", "IE00B40B8R38", "IUCS")]},
    "Energy": {"us_etf": "XLE", "map_sector": "Energy", "ucits": [
        _spdr("Energy", "IE00BWBXM492", "SXLE"), _ish("Energy", "IE00B42NKQ00", "IUES")]},
    "Financial": {"us_etf": "XLF", "map_sector": "Financials", "ucits": [
        _spdr("Financials", "IE00BWBXM500", "SXLF"), _ish("Financials", "IE00B4JNQZ49", "IUFS")]},
    "Healthcare": {"us_etf": "XLV", "map_sector": "Health Care", "ucits": [
        _spdr("Health Care", "IE00BWBXM617", "SXLV"), _ish("Health Care", "IE00B43HR379", "IUHC")]},
    "Industrials": {"us_etf": "XLI", "map_sector": "Industrials", "ucits": [
        _spdr("Industrials", "IE00BWBXM724", "SXLI"), _ish("Industrials", "IE00B4LN9N13", "IUIS")]},
    "Real Estate": {"us_etf": "XLRE", "map_sector": "Real Estate", "ucits": [
        {"name": "Invesco Real Estate S&P US Select Sector UCITS ETF", "isin": "IE00BYM8JD58",
         "lse_ticker": "XRES", "index": "S&P Select Sector Real Estate (capped)"},
        {"name": "iShares US Property Yield UCITS ETF (Dist)", "isin": "IE00B1FZSF77",
         "lse_ticker": "IUSP", "index": "FTSE EPRA/NAREIT US Dividend+ (different index)"}]},
    "Technology": {"us_etf": "XLK", "map_sector": "Technology", "ucits": [
        _spdr("Technology", "IE00BWBXM948", "SXLK"),
        _ish("Information Technology", "IE00B3WJKG14", "IUIT")]},
    "Utilities": {"us_etf": "XLU", "map_sector": "Utilities", "ucits": [
        _spdr("Utilities", "IE00BWBXMB69", "SXLU"), _ish("Utilities", "IE00B4KBBD01", "IUUS")]},
}

NOTE = (
    "US ETFs usually can't be bought by EU retail investors (no PRIIPs KID); these UCITS funds "
    "track a similar S&P 500 sector index, not necessarily the identical one (UCITS capping "
    "rules). Returns are in USD: an EUR investor also carries currency risk. Check KID, TER "
    "and listing at your broker."
)


def find_sector(text: str) -> str | None:
    """Accepts a finviz sector name, the ETF-map sector name or the US Select Sector ticker."""
    t = text.strip().lower()
    for name, s in SECTORS.items():
        if t in (name.lower(), s["map_sector"].lower(), s["us_etf"].lower()):
            return name
    return None
