"""US sector ETF -> UCITS equivalent (what a European retail investor can actually buy).

ISINs checked against Finect and London tickers against Yahoo Finance (December 2026).
Sector lines below quote in USD on the London Stock Exchange except IUSP (pence).
Industry funds (INDUSTRIES) may quote in pence or only outside London: see each ticker.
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


def _fund(name, isin, index, lse="", other=""):
    fund = {"name": name, "isin": isin, "index": index}
    fund.update({"lse_ticker": lse} if lse else {"ticker": other})
    return fund


_BIOTECH = [
    _fund("iShares Nasdaq US Biotechnology UCITS ETF (Acc)", "IE00BYXG2H39", "Nasdaq Biotechnology", "BTEC"),
    _fund("Invesco NASDAQ Biotech UCITS ETF", "IE00BQ70R696", "Nasdaq Biotechnology", "SBIO")]
_SEMIS = [
    _fund("VanEck Semiconductor UCITS ETF", "IE00BMC38736", "MVIS US Listed Semiconductor 10% Capped", "SMH"),
    _fund("iShares MSCI Global Semiconductors UCITS ETF (Acc)", "IE000I8KRLL9",
          "MSCI global semiconductors", "SEMI")]
_BANKS = [
    _fund("iShares S&P U.S. Banks UCITS ETF", "IE00BD3V0B10", "S&P 900 Banks (capped)", "BNKS"),
    _fund("Xtrackers MSCI USA Banks UCITS ETF 1D", "IE00BDVPTJ63", "MSCI USA Banks (capped)", "XUFB")]
_AEROSPACE = [
    _fund("iShares U.S. Aerospace & Defence UCITS ETF (Acc)", "IE000IR2DEM6",
          "Dow Jones U.S. Select Aerospace & Defense (capped)", other="DFCU.DE")]
_MEDICAL = [
    _fund("iShares US Medical Devices UCITS ETF (Acc)", "IE00BMX0DF60",
          "Dow Jones U.S. Select Medical Equipment (capped)", other="UMDV.AS")]
_EXPLORATION = [
    _fund("iShares Oil & Gas Exploration & Production UCITS ETF (Acc)", "IE00B6R51Z18",
          "S&P Commodity Producers Oil & Gas E&P (global)", "SPOG")]
_OIL_SERVICES = [
    _fund("VanEck Oil Services UCITS ETF", "IE000NXF88S1", "MVIS US Listed Oil Services", "OIHV")]
_MLP = [
    _fund("Invesco Morningstar US Energy Infrastructure MLP UCITS ETF", "IE00B8CJW150",
          "Morningstar MLP Composite", "MLPS")]
_MIDSTREAM = [
    _fund("Alerian Midstream Energy Dividend UCITS ETF", "IE00BKPTXQ89",
          "Alerian Midstream Energy Dividend", "MMLP")]
_MINING = [
    _fund("VanEck S&P Global Mining UCITS ETF", "IE00BDFBTQ78", "S&P Global Mining (global)", "GDIG")]
_INTERNET = [
    _fund("First Trust Dow Jones Internet UCITS ETF", "IE00BG0SSC32", "Dow Jones Internet Composite", "FDNU")]

# (US ETFs, match, UCITS funds). match: "industry" = US funds of the same industry;
# "approximate" = same theme but another universe (global, other segment or other mandate)
INDUSTRIES = [
    (("IBB", "XBI", "FBT", "PBE", "BBC"), "industry", _BIOTECH),
    (("SOXX", "SMH", "XSD"), "approximate", _SEMIS),
    (("KBWB", "KBE"), "industry", _BANKS),
    (("KRE", "IAT"), "approximate", _BANKS),          # regional banks vs banks led by the largest
    (("ITA", "PPA"), "industry", _AEROSPACE),
    (("IHI",), "industry", _MEDICAL),
    (("XOP", "IEO", "PXE", "FCG"), "approximate", _EXPLORATION),
    (("OIH", "IEZ", "XES", "PXJ"), "industry", _OIL_SERVICES),
    (("AMLP", "MLPA"), "industry", _MLP),
    (("MLPX", "EMLP"), "approximate", _MIDSTREAM),
    (("XME",), "approximate", _MINING),
    (("FDN",), "industry", _INTERNET),
    (("PNQI",), "approximate", _INTERNET),
]
BY_ETF = {t: (match, funds) for tickers, match, funds in INDUSTRIES for t in tickers}

# Broad US sector ETFs: the sector UCITS is a fair replacement (same sector, other index)
BROAD = set("""VDE FENY IYE VDC FSTA IYK VHT IYH FHLC VAW IYM FMAT VNQ SCHH IYR ICF RWR FRI
VGT IYW FTEC VIS FIDU IYJ VPU FUTY IDU VFH IYF FNCL VCR FDIS IYC VOX FCOM""".split())

MATCHES = {
    "reference": "the sector's Select Sector SPDR: the UCITS funds track the same or a very similar index",
    "same_sector": "broad ETF of the same sector with another index",
    "industry": "UCITS of the same US industry (index may differ: check it)",
    "approximate": "same theme but another universe or mandate: not a like-for-like replacement",
    "sector_only": "no UCITS for this niche or strategy is mapped: the funds are the whole sector, a much broader bet",
    "none": "no UCITS equivalent is mapped",
}


def for_etf(ticker: str, sector: str | None = None, leveraged: bool = False) -> dict:
    """{"match", "ucits"} for a US sector ETF. sector = finviz sector it belongs to, if known."""
    if leveraged:
        return {"match": "none", "ucits": []}
    if ticker in BY_ETF:
        match, funds = BY_ETF[ticker]
        return {"match": match, "ucits": funds}
    if not sector:
        return {"match": "none", "ucits": []}
    if ticker == SECTORS[sector]["us_etf"]:
        match = "reference"
    else:
        match = "same_sector" if ticker in BROAD else "sector_only"
    return {"match": match, "ucits": SECTORS[sector]["ucits"]}


def short(funds: list[dict]) -> list[str]:
    return [f"{f.get('lse_ticker') or f['ticker']} ({f['isin']})" for f in funds]


def find_sector(text: str) -> str | None:
    """Accepts a finviz sector name, the ETF-map sector name or the US Select Sector ticker."""
    t = text.strip().lower()
    for name, s in SECTORS.items():
        if t in (name.lower(), s["map_sector"].lower(), s["us_etf"].lower()):
            return name
    return None
