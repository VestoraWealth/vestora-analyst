"""Industry groups: a finer split than NSE's 20 sectors (e.g. Private vs PSU banks,
Pharma vs API & CRAMS, Hospitals vs Diagnostics, Auto OEM vs Auto Ancillary vs Tyres).

How a stock gets its group, first match wins:
  1. `industries.overrides` in config.yaml  (SYMBOL: Group name) — your own corrections
  2. the built-in symbol lists below          (well-known companies in each niche)
  3. Yahoo Finance's industry for the stock   (mapped to our groups by YAHOO_MAP)
  4. the stock's NSE sector                   (so nothing is ever left unclassified)

Yahoo's industry is looked up once per stock and kept in state/industries.json.
"""
from __future__ import annotations

import logging
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date

from .universe import short_sector, yahoo_symbol

log = logging.getLogger("vestora")

# --------------------------------------------------------------------------- symbol lists
_GROUPS = {
    "PSU Banks": "SBIN BANKBARODA PNB CANBK UNIONBANK INDIANB BANKINDIA MAHABANK CENTRALBK UCOBANK IOB PSB",
    "Small Finance Banks": "AUBANK EQUITASBNK UJJIVANSFB SURYODAY CAPITALSFB ESAFSFB JSFB UTKARSHBNK",
    "Home Finance": "LICHSGFIN PNBHOUSING CANFINHOME AAVAS APTUS HOMEFIRST BAJAJHFL INDIASHLTR AADHARHFC SAMMAANCAP REPCOHOME HUDCO",
    "Microfinance": "CREDITACC SPANDANA FUSION SATIN MUTHOOTMF",
    "Capital Markets": "BSE MCX CDSL NSDL CAMS KFINTECH ANGELONE MOTILALOFS 360ONE NUVAMA ANANDRATHI GROWW IEX",
    "Asset Management": "HDFCAMC NAM-INDIA UTIAMC ABSLAMC",
    "Rating Agencies": "CRISIL ICRA CARERATING",
    "Life Insurance": "HDFCLIFE SBILIFE ICICIPRULI LICI MAXFIN",
    "General Insurance": "ICICIGI NIACL GICRE STARHEALTH GODIGIT NIVABUPA",
    "Holding Companies": "BAJAJHLDNG TATAINVEST JSWHL KICL BAJAJFINSV",
    "Pharma - API & CRAMS": "DIVISLAB LAURUSLABS SYNGENE PPLPHARMA GRANULES NEULANDLAB COHANCE ACUTAAS SAILIFE "
                            "AARTIDRUGS SOLARA JUBLPHARMA ANTHEM BLUEJET SUVENPHAR",
    "Diagnostics": "LALPATHLAB METROPOLIS VIJAYA THYROCARE",
    "Tyres": "MRF APOLLOTYRE CEATLTD JKTYRE BALKRISIND TVSSRICHAK",
    "Bearings": "TIMKEN SKFINDIA SCHAEFFLER NRBBEARING",
    "Batteries": "EXIDEIND ARE&M",
    "Defence": "HAL BEL BDL MAZDOCK COCHINSHIP GRSE DATAPATTNS SOLARINDS ASTRAMICRO PARAS ZENTEC BEML MTARTECH IDEAFORGE",
    "Railways": "IRCTC RVNL IRCON IRFC RAILTEL TITAGARH JWL TEXRAIL RITES CONCOR",
    "Transformers": "POWERINDIA TARIL VOLTAMP GET&D",
    "Electrical Equipment": "CGPOWER BHEL SCHNEIDER APARINDS",
    "NBFC": "JIOFIN",
    "REITs & InvITs": "EMBASSY BIRET MINDSPACE NXST BAGMANE PGINVIT INDIGRID IRBINVIT",
    "Solar & Wind Equipment": "WAAREEENER PREMIERENE SUZLON INOXWIND VIKRAMSOLR EMMVEE WEBELSOLAR",
    "Wires & Cables": "POLYCAB KEI RRKABEL FINCABLES UNIVCABLES DIACABS",
    "Electronics Manufacturing (EMS)": "DIXON KAYNES SYRMA AMBER AVALON PGEL CYIENTDLM CENTUM CPPLUS",
    "Electrical Appliances": "HAVELLS CROMPTON VOLTAS BLUESTARCO WHIRLPOOL VGUARD BAJAJELEC ORIENTELEC SYMPHONY "
                             "IFBIND TTKPRESTIG HAWKINCOOK",
    "Communication Equipment": "HFCL TEJASNET ITI STLTECH",
    "Tiles & Sanitaryware": "KAJARIACER CERA SOMANYCERA",
    "Paints": "ASIANPAINT BERGEPAINT KANSAINER INDIGOPNTS AKZOINDIA",
    "Plywood & Laminates": "CENTURYPLY GREENPLY GREENPANEL",
    "Plastic Pipes": "ASTRAL SUPREMEIND FINPIPE PRINCEPIPE",
    "Metal Pipes": "APLAPOLLO JINDALSAW WELCORP RATNAMANI MANINDS",
    "Fertilizers": "CHAMBLFERT COROMANDEL RCF FACT DEEPAKFERT GSFC PARADEEP NFL GNFC",
    "Agro Chemicals": "UPL PIIND DHANUKA RALLIS BAYERCROP SUMICHEM BHARATRAS",
    "Alkali Chemicals": "TATACHEM GHCL DCW",
    "Dyes & Pigments": "SUDARSCHEM",
    "Packaging": "EPL UFLEX COSMOFIRST JINDALPOLY POLYPLEX TCPLPACK AGI",
    "Dairy": "HATSUN DODLA HERITGFOOD PARAGMILK",
    "Sugar": "BALRAMCHIN TRIVENI EIDPARRY RENUKA BAJAJHIND DALMIASUG",
    "Alcoholic Beverages": "UNITDSPR RADICO UBL TI GLOBUSSPR SOMDISTL",
    "QSR": "JUBLFOOD DEVYANI WESTLIFE SAPPHIRE RBA",
    "Jewellery": "TITAN KALYANKJIL SENCO PNGJL THANGAMAYL",
    "Innerwear": "PAGEIND RUPA LUXIND DOLLAR",
    "Footwear": "BATAINDIA RELAXO METROBRAND CAMPUS",
    "Retail Chains": "TRENT DMART VMART SHOPERSTOP VMM ABFRL",
    "Aviation": "INDIGO SPICEJET GMRAIRPORT",
    "Logistics & Shipping": "BLUEDART DELHIVERY TCI ALLCARGO GATEWAY ADANIPORTS JSWINFRA SCI GESHIP",
    "City Gas": "IGL MGL GUJGASLTD ATGL",
    "Gas Transmission": "GAIL PETRONET GSPL",
    "Oil & Gas Upstream": "ONGC OIL",
    "Telecom": "BHARTIARTL IDEA INDUSTOWER TATACOMM BHARTIHEXA",
    "Internet & E-commerce": "ETERNAL SWIGGY NYKAA NAUKRI PAYTM POLICYBZR MEESHO LENSKART CARTRADE INDIAMART "
                             "JUSTDIAL MAPMYINDIA FIRSTCRY URBANCO",
}
SYMBOL_GROUP = {s: g for g, syms in _GROUPS.items() for s in syms.split()}

# --------------------------------------------------------------------------- Yahoo industry -> group
YAHOO_MAP = {
    "Banks - Regional": "Private Banks", "Banks - Diversified": "Private Banks",
    "Credit Services": "NBFC", "Mortgage Finance": "Home Finance",
    "Insurance - Life": "Life Insurance", "Insurance - Property & Casualty": "General Insurance",
    "Insurance - Diversified": "General Insurance", "Insurance - Specialty": "General Insurance",
    "Insurance - Reinsurance": "General Insurance", "Insurance Brokers": "General Insurance",
    "Asset Management": "Asset Management", "Capital Markets": "Capital Markets",
    "Financial Data & Stock Exchanges": "Capital Markets",
    "Financial Conglomerates": "Holding Companies", "Shell Companies": "Holding Companies",
    "Conglomerates": "Diversified",
    "Drug Manufacturers - Specialty & Generic": "Pharma", "Drug Manufacturers - General": "Pharma",
    "Biotechnology": "Pharma", "Pharmaceutical Retailers": "Pharma",
    "Medical Care Facilities": "Hospitals", "Diagnostics & Research": "Diagnostics",
    "Medical Instruments & Supplies": "Medical Devices", "Medical Devices": "Medical Devices",
    "Medical Distribution": "Medical Devices", "Health Information Services": "Business Services",
    "Information Technology Services": "IT Services",
    "Software - Application": "IT - Products & Platforms", "Software - Infrastructure": "IT - Products & Platforms",
    "Internet Content & Information": "Internet & E-commerce", "Internet Retail": "Internet & E-commerce",
    "Auto Manufacturers": "Auto OEM", "Recreational Vehicles": "Auto OEM",
    "Farm & Heavy Construction Machinery": "Industrial Machinery", "Auto Parts": "Auto Ancillary",
    "Auto & Truck Dealerships": "Auto Ancillary",
    "Aerospace & Defense": "Defence", "Railroads": "Railways",
    "Utilities - Regulated Electric": "Power", "Utilities - Independent Power Producers": "Power",
    "Utilities - Renewable": "Power", "Utilities - Diversified": "Power",
    "Utilities - Regulated Gas": "City Gas", "Utilities - Regulated Water": "Power",
    "Solar": "Solar & Wind Equipment",
    "Electrical Equipment & Parts": "Electrical Equipment",
    "Electronic Components": "Electronics Manufacturing (EMS)",
    "Electronics & Computer Distribution": "Electronics Manufacturing (EMS)",
    "Scientific & Technical Instruments": "Electronics Manufacturing (EMS)",
    "Semiconductors": "Electronics Manufacturing (EMS)", "Computer Hardware": "Electronics Manufacturing (EMS)",
    "Communication Equipment": "Communication Equipment", "Telecom Services": "Telecom",
    "Furnishings, Fixtures & Appliances": "Electrical Appliances", "Consumer Electronics": "Electrical Appliances",
    "Building Materials": "Cement", "Building Products & Equipment": "Building Products",
    "Specialty Chemicals": "Speciality Chemicals", "Chemicals": "Chemicals",
    "Agricultural Inputs": "Agro Chemicals",
    "Specialty Industrial Machinery": "Industrial Machinery", "Industrial Distribution": "Industrial Machinery",
    "Tools & Accessories": "Industrial Machinery", "Metal Fabrication": "Industrial Machinery",
    "Pollution & Treatment Controls": "Industrial Machinery", "Diversified Industrials": "Industrial Machinery",
    "Engineering & Construction": "Infrastructure & EPC", "Infrastructure Operations": "Infrastructure & EPC",
    "Real Estate - Development": "Real Estate", "Real Estate - Diversified": "Real Estate",
    "Real Estate Services": "Real Estate",
    "Steel": "Metals & Mining", "Aluminum": "Metals & Mining", "Copper": "Metals & Mining",
    "Other Industrial Metals & Mining": "Metals & Mining", "Industrial Metals & Minerals": "Metals & Mining",
    "Gold": "Metals & Mining", "Silver": "Metals & Mining", "Coking Coal": "Metals & Mining",
    "Thermal Coal": "Metals & Mining", "Other Precious Metals & Mining": "Metals & Mining",
    "Oil & Gas Refining & Marketing": "Oil Refining & Marketing", "Oil & Gas Integrated": "Oil Refining & Marketing",
    "Oil & Gas E&P": "Oil & Gas Upstream", "Oil & Gas Midstream": "Gas Transmission",
    "Oil & Gas Equipment & Services": "Oil & Gas Services",
    "Packaged Foods": "FMCG", "Confectioners": "FMCG", "Household & Personal Products": "FMCG",
    "Beverages - Non-Alcoholic": "FMCG", "Tobacco": "FMCG", "Food Distribution": "FMCG",
    "Farm Products": "Agri Products",
    "Beverages - Wineries & Distilleries": "Alcoholic Beverages", "Beverages - Brewers": "Alcoholic Beverages",
    "Restaurants": "QSR", "Lodging": "Hospitality", "Resorts & Casinos": "Hospitality",
    "Travel Services": "Hospitality", "Leisure": "Hospitality",
    "Airlines": "Aviation", "Airports & Air Services": "Aviation",
    "Integrated Freight & Logistics": "Logistics & Shipping", "Marine Shipping": "Logistics & Shipping",
    "Trucking": "Logistics & Shipping",
    "Textile Manufacturing": "Textiles & Apparel", "Apparel Manufacturing": "Textiles & Apparel",
    "Apparel Retail": "Retail Chains", "Footwear & Accessories": "Footwear", "Luxury Goods": "Jewellery",
    "Department Stores": "Retail Chains", "Specialty Retail": "Retail Chains", "Discount Stores": "Retail Chains",
    "Home Improvement Retail": "Retail Chains", "Grocery Stores": "Retail Chains",
    "Entertainment": "Media & Entertainment", "Broadcasting": "Media & Entertainment",
    "Publishing": "Media & Entertainment", "Advertising Agencies": "Media & Entertainment",
    "Electronic Gaming & Multimedia": "Media & Entertainment", "Gambling": "Media & Entertainment",
    "Packaging & Containers": "Packaging", "Paper & Paper Products": "Paper & Board",
    "Lumber & Wood Production": "Plywood & Laminates", "Waste Management": "Recycling",
    "Staffing & Employment Services": "Business Services", "Consulting Services": "Business Services",
    "Specialty Business Services": "Business Services", "Education & Training Services": "Business Services",
    "Rental & Leasing Services": "Business Services", "Security & Protection Services": "Business Services",
    "Personal Services": "Business Services", "Business Equipment & Supplies": "FMCG",
}

LARGE_CAP_CR = 150000   # Rs 1.5 lakh crore
MID_CAP_CR = 25000
_NIFTY50 = None


def _is_nifty50(symbol: str) -> bool:
    global _NIFTY50
    if _NIFTY50 is None:
        from .universe import FALLBACK_NIFTY50
        _NIFTY50 = {s for s, _, _ in FALLBACK_NIFTY50}
    return symbol in _NIFTY50


def classify(symbol: str, nse_sector: str, info: dict | None, overrides: dict | None = None) -> str:
    """Industry group for one stock."""
    if overrides and symbol in overrides:
        return str(overrides[symbol])
    group = SYMBOL_GROUP.get(symbol)
    if group is None and info:
        group = YAHOO_MAP.get((info.get("yi") or "").strip())
    if group == "IT Services":
        mcap = (info or {}).get("mcap")
        if mcap is None:
            group = "IT Services - Large Cap" if _is_nifty50(symbol) else "IT Services - Mid Cap"
        elif mcap >= LARGE_CAP_CR:
            group = "IT Services - Large Cap"
        elif mcap >= MID_CAP_CR:
            group = "IT Services - Mid Cap"
        else:
            group = "IT Services - Small Cap"
    return group or short_sector(nse_sector)


def refresh_cache(symbols: list[str], cache: dict, today: date, max_new: int = 600,
                  max_age_days: int = 45, workers: int = 4) -> dict:
    """Look up Yahoo's industry and market cap for stocks missing (or stale) in cache."""
    todo = []
    for s in symbols:
        hit = cache.get(s)
        if not hit or not hit.get("yi"):
            todo.append(s)
        else:
            try:
                if (today - date.fromisoformat(hit.get("at", "2000-01-01"))).days > max_age_days:
                    todo.append(s)
            except ValueError:
                todo.append(s)
    todo = todo[:max_new]
    if not todo:
        return cache
    import yfinance as yf

    def one(sym):
        for attempt in range(2):
            try:
                info = yf.Ticker(yahoo_symbol(sym)).info or {}
                mcap = info.get("marketCap")
                return sym, {"yi": info.get("industry") or "", "ys": info.get("sector") or "",
                             "mcap": round(mcap / 1e7) if mcap else None, "at": today.isoformat()}
            except Exception as exc:
                if attempt:
                    log.warning("  industry lookup failed for %s: %s", sym, exc)
                time.sleep(2)
        return sym, None

    log.info("Industry lookup: %d stocks", len(todo))
    found = 0
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for sym, rec in pool.map(one, todo):
            if rec and rec["yi"]:
                cache[sym] = rec
                found += 1
            elif rec and sym not in cache:
                cache[sym] = rec  # remember the empty answer, retried next time
    log.info("Industry lookup: %d found", found)
    return cache


def build_map(constituents: list[dict], cache: dict, overrides: dict | None = None) -> dict:
    return {c["symbol"]: classify(c["symbol"], c["sector"], cache.get(c["symbol"]), overrides)
            for c in constituents}
