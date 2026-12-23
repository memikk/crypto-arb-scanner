"""9-Exchange Live Spot Orderbook & 3-Source Verified Contract / Transfer-Status Registry.

100% public unauthenticated REST APIs (ZERO API keys required):
  Global CEX (6):
    - Binance : bid/ask + 24h volume
    - Bybit   : bid/ask + 24h turnover
    - OKX     : bid/ask + 24h volume
    - Gate.io : bid/ask + 24h volume + verified contracts & deposit/withdraw status
    - KuCoin  : bid/ask + 24h volume + verified contracts, deposit/withdraw status & withdraw fees
    - Bitget  : bid/ask + 24h volume + verified contracts, deposit/withdraw status, withdraw fees & congestion
    - MEXC    : bid/ask + 24h volume
  Turkish CEX (2):
    - BtcTurk : direct *_USDT pairs + *_TRY pairs converted via live USDT/TRY bid/ask
    - Paribu  : direct *_USDT pairs + *_TL pairs converted via live USDT/TL bid/ask
"""

from __future__ import annotations

import concurrent.futures
import json
import urllib.request
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple


USER_AGENT = "Mozilla/5.0 (compatible; CryptoArbTerminal/2.0)"

CHAIN_NORMALIZE: Dict[str, str] = {
    "bsc": "bsc",
    "bep20": "bsc",
    "bep-20": "bsc",
    "bnb": "bsc",
    "bnb smart chain": "bsc",
    "sol": "solana",
    "solana": "solana",
    "spl": "solana",
    "arb": "arbitrum",
    "arbitrum": "arbitrum",
    "arbitrum one": "arbitrum",
    "arbevm": "arbitrum",
    "arbitrumone": "arbitrum",
    "base": "base",
    "baseevm": "base",
    "eth": "ethereum",
    "erc20": "ethereum",
    "erc-20": "ethereum",
    "ethereum": "ethereum",
    "matic": "polygon",
    "polygon": "polygon",
    "pol": "polygon",
    "avaxc": "avalanche",
    "avax": "avalanche",
    "avax-c": "avalanche",
    "avalanche": "avalanche",
    "c-chain": "avalanche",
}

CHAIN_GAS_USD: Dict[str, float] = {
    "bsc": 0.15,
    "solana": 0.02,
    "base": 0.05,
    "arbitrum": 0.08,
    "polygon": 0.05,
    "avalanche": 0.10,
    "ethereum": 3.50,
}

CHAIN_SPEED_SCORE: Dict[str, int] = {
    "solana": 10,
    "base": 9,
    "arbitrum": 9,
    "bsc": 8,
    "polygon": 8,
    "avalanche": 8,
    "ethereum": 4,
}

CEX_TAKER_FEE_PCT: Dict[str, float] = {
    "binance": 0.10,
    "bybit": 0.10,
    "okx": 0.10,
    "gate": 0.15,
    "kucoin": 0.10,
    "bitget": 0.10,
    "mexc": 0.05,
    "btcturk": 0.20,
    "btcturk_try": 0.30,  # includes TRY <-> USDT leg
    "paribu": 0.25,
    "paribu_try": 0.35,   # includes TL <-> USDT leg
}


def http_json(url: str, timeout: int = 12) -> object:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


@dataclass
class CexQuote:
    exchange: str
    symbol: str          # Base symbol, e.g. "SOL"
    bid: float           # Effective USD bid
    ask: float           # Effective USD ask
    bid_usd: float       # Top-of-book bid depth in USD (0 if unavailable)
    ask_usd: float       # Top-of-book ask depth in USD (0 if unavailable)
    vol24h_usd: float
    url: str
    raw_pair: str = ""   # Native exchange pair identifier for L2 orderbook verification


@dataclass
class ChainStatus:
    chain: str
    contract: str
    deposit_enabled: Optional[bool] = None
    withdraw_enabled: Optional[bool] = None
    withdraw_fee_tokens: float = 0.0
    source_exchange: str = ""


@dataclass
class MarketSnapshot:
    # {base_symbol: {exchange: CexQuote}}
    quotes: Dict[str, Dict[str, CexQuote]] = field(default_factory=dict)
    # {base_symbol: {chain: ChainStatus}}
    contracts: Dict[str, Dict[str, ChainStatus]] = field(default_factory=dict)
    # {exchange: {base_symbol: {chain: (dep_ok, wd_ok, wd_fee_tokens)}}}
    exchange_chain_status: Dict[str, Dict[str, Dict[str, Tuple[bool, bool, float]]]] = field(default_factory=dict)
    # Live USDT/TRY rates across exchanges: {"btcturk": (bid, ask), "paribu": (bid, ask), "binance": (bid, ask)}
    usdt_try_rates: Dict[str, Tuple[float, float]] = field(default_factory=dict)
    errors: List[str] = field(default_factory=list)


def _norm_chain(raw: str) -> Optional[str]:
    if not raw:
        return None
    return CHAIN_NORMALIZE.get(raw.strip().lower())


def _is_valid_contract(chain: str, addr: str) -> bool:
    if not addr:
        return False
    addr = addr.strip()
    if chain == "solana":
        return 32 <= len(addr) <= 48 and not addr.startswith("0x")
    return addr.startswith("0x") and len(addr) == 42


def _fetch_binance() -> Tuple[Dict[str, CexQuote], Optional[Tuple[float, float]], Optional[str]]:
    out: Dict[str, CexQuote] = {}
    usdt_try: Optional[Tuple[float, float]] = None
    try:
        books = http_json("https://api.binance.com/api/v3/ticker/bookTicker")
        stats = http_json("https://api.binance.com/api/v3/ticker/24hr")
        vol_map: Dict[str, float] = {}
        if isinstance(stats, list):
            for st in stats:
                sym = st.get("symbol", "")
                if sym.endswith("USDT"):
                    vol_map[sym] = float(st.get("quoteVolume") or 0)
        if isinstance(books, list):
            for b in books:
                sym = b.get("symbol", "")
                bid = float(b.get("bidPrice") or 0)
                ask = float(b.get("askPrice") or 0)
                if sym == "USDTTRY" and bid > 0 and ask > 0:
                    usdt_try = (bid, ask)
                    continue
                if not sym.endswith("USDT") or bid <= 0 or ask <= 0:
                    continue
                base = sym[:-4]
                bqty = float(b.get("bidQty") or 0)
                aqty = float(b.get("askQty") or 0)
                out[base] = CexQuote(
                    exchange="binance",
                    symbol=base,
                    bid=bid,
                    ask=ask,
                    bid_usd=bid * bqty,
                    ask_usd=ask * aqty,
                    vol24h_usd=vol_map.get(sym, 0.0),
                    url=f"https://www.binance.com/en/trade/{base}_USDT",
                    raw_pair=sym,
                )
        return out, usdt_try, None
    except Exception as e:
        return out, usdt_try, f"binance: {e}"


def _fetch_bybit() -> Tuple[Dict[str, CexQuote], Optional[str]]:
    out: Dict[str, CexQuote] = {}
    try:
        resp = http_json("https://api.bybit.com/v5/market/tickers?category=spot")
        for it in ((resp or {}).get("result") or {}).get("list") or []:
            sym = it.get("symbol", "")
            if not sym.endswith("USDT"):
                continue
            base = sym[:-4]
            bid = float(it.get("bid1Price") or 0)
            ask = float(it.get("ask1Price") or 0)
            if bid <= 0 or ask <= 0:
                continue
            bqty = float(it.get("bid1Size") or 0)
            aqty = float(it.get("ask1Size") or 0)
            out[base] = CexQuote(
                exchange="bybit",
                symbol=base,
                bid=bid,
                ask=ask,
                bid_usd=bid * bqty,
                ask_usd=ask * aqty,
                vol24h_usd=float(it.get("turnover24h") or 0),
                url=f"https://www.bybit.com/en/trade/spot/{base}/USDT",
                raw_pair=sym,
            )
        return out, None
    except Exception as e:
        return out, f"bybit: {e}"


def _fetch_okx() -> Tuple[Dict[str, CexQuote], Optional[str]]:
    out: Dict[str, CexQuote] = {}
    try:
        resp = http_json("https://www.okx.com/api/v5/market/tickers?instType=SPOT")
        for it in (resp or {}).get("data") or []:
            inst = it.get("instId", "")
            if not inst.endswith("-USDT"):
                continue
            base = inst[:-5]
            bid = float(it.get("bidPx") or 0)
            ask = float(it.get("askPx") or 0)
            if bid <= 0 or ask <= 0:
                continue
            bqty = float(it.get("bidSz") or 0)
            aqty = float(it.get("askSz") or 0)
            out[base] = CexQuote(
                exchange="okx",
                symbol=base,
                bid=bid,
                ask=ask,
                bid_usd=bid * bqty,
                ask_usd=ask * aqty,
                vol24h_usd=float(it.get("volCcy24h") or 0),
                url=f"https://www.okx.com/trade-spot/{base.lower()}-usdt",
                raw_pair=inst,
            )
        return out, None
    except Exception as e:
        return out, f"okx: {e}"


def _fetch_gate() -> Tuple[Dict[str, CexQuote], Optional[str]]:
    out: Dict[str, CexQuote] = {}
    try:
        items = http_json("https://api.gateio.ws/api/v4/spot/tickers")
        if isinstance(items, list):
            for it in items:
                pair = it.get("currency_pair", "")
                if not pair.endswith("_USDT"):
                    continue
                base = pair[:-5]
                bid = float(it.get("highest_bid") or 0)
                ask = float(it.get("lowest_ask") or 0)
                if bid <= 0 or ask <= 0:
                    continue
                out[base] = CexQuote(
                    exchange="gate",
                    symbol=base,
                    bid=bid,
                    ask=ask,
                    bid_usd=0.0,
                    ask_usd=0.0,
                    vol24h_usd=float(it.get("quote_volume") or 0),
                    url=f"https://www.gate.io/trade/{base}_USDT",
                    raw_pair=pair,
                )
        return out, None
    except Exception as e:
        return out, f"gate: {e}"


def _fetch_kucoin() -> Tuple[Dict[str, CexQuote], Optional[str]]:
    out: Dict[str, CexQuote] = {}
    try:
        resp = http_json("https://api.kucoin.com/api/v1/market/allTickers")
        for it in ((resp or {}).get("data") or {}).get("ticker") or []:
            sym = it.get("symbol", "")
            if not sym.endswith("-USDT"):
                continue
            base = sym[:-5]
            bid = float(it.get("buy") or 0)
            ask = float(it.get("sell") or 0)
            if bid <= 0 or ask <= 0:
                continue
            bqty = float(it.get("bestBidSize") or 0)
            aqty = float(it.get("bestAskSize") or 0)
            out[base] = CexQuote(
                exchange="kucoin",
                symbol=base,
                bid=bid,
                ask=ask,
                bid_usd=bid * bqty,
                ask_usd=ask * aqty,
                vol24h_usd=float(it.get("volValue") or 0),
                url=f"https://www.kucoin.com/trade/{base}-USDT",
                raw_pair=sym,
            )
        return out, None
    except Exception as e:
        return out, f"kucoin: {e}"


def _fetch_bitget() -> Tuple[Dict[str, CexQuote], Optional[str]]:
    out: Dict[str, CexQuote] = {}
    try:
        resp = http_json("https://api.bitget.com/api/v2/spot/market/tickers")
        for it in (resp or {}).get("data") or []:
            sym = it.get("symbol", "")
            if not sym.endswith("USDT"):
                continue
            base = sym[:-4]
            bid = float(it.get("bidPr") or 0)
            ask = float(it.get("askPr") or 0)
            if bid <= 0 or ask <= 0:
                continue
            bqty = float(it.get("bidSz") or 0)
            aqty = float(it.get("askSz") or 0)
            out[base] = CexQuote(
                exchange="bitget",
                symbol=base,
                bid=bid,
                ask=ask,
                bid_usd=bid * bqty,
                ask_usd=ask * aqty,
                vol24h_usd=float(it.get("usdtVolume") or it.get("quoteVolume") or 0),
                url=f"https://www.bitget.com/spot/{base}USDT",
                raw_pair=sym,
            )
        return out, None
    except Exception as e:
        return out, f"bitget: {e}"


def _fetch_mexc() -> Tuple[Dict[str, CexQuote], Optional[str]]:
    out: Dict[str, CexQuote] = {}
    try:
        books = http_json("https://api.mexc.com/api/v3/ticker/bookTicker")
        stats = http_json("https://api.mexc.com/api/v3/ticker/24hr")
        vol_map: Dict[str, float] = {}
        if isinstance(stats, list):
            for st in stats:
                sym = st.get("symbol", "")
                if sym.endswith("USDT"):
                    vol_map[sym] = float(st.get("quoteVolume") or 0)
        if isinstance(books, list):
            for b in books:
                sym = b.get("symbol", "")
                if not sym.endswith("USDT"):
                    continue
                base = sym[:-4]
                bid = float(b.get("bidPrice") or 0)
                ask = float(b.get("askPrice") or 0)
                if bid <= 0 or ask <= 0:
                    continue
                bqty = float(b.get("bidQty") or 0)
                aqty = float(b.get("askQty") or 0)
                out[base] = CexQuote(
                    exchange="mexc",
                    symbol=base,
                    bid=bid,
                    ask=ask,
                    bid_usd=bid * bqty,
                    ask_usd=ask * aqty,
                    vol24h_usd=vol_map.get(sym, 0.0),
                    url=f"https://www.mexc.com/exchange/{base}_USDT",
                    raw_pair=sym,
                )
        return out, None
    except Exception as e:
        return out, f"mexc: {e}"


def _fetch_btcturk() -> Tuple[Dict[str, CexQuote], Dict[str, CexQuote], Optional[Tuple[float, float]], Optional[str]]:
    out_usdt: Dict[str, CexQuote] = {}
    out_try: Dict[str, CexQuote] = {}
    usdt_try_rate: Optional[Tuple[float, float]] = None
    try:
        resp = http_json("https://api.btcturk.com/api/v2/ticker", timeout=12)
        items = (resp or {}).get("data") or []
        ut = next((d for d in items if d.get("pair") == "USDTTRY"), None)
        u_bid = float(ut.get("bid") or 0) if ut else 0.0
        u_ask = float(ut.get("ask") or 0) if ut else 0.0
        if u_bid > 0 and u_ask > 0:
            usdt_try_rate = (u_bid, u_ask)

        for it in items:
            denom = it.get("denominatorSymbol", "")
            base = (it.get("numeratorSymbol") or "").upper()
            bid = float(it.get("bid") or 0)
            ask = float(it.get("ask") or 0)
            vol_base = float(it.get("volume") or 0)
            pair_code = it.get("pair", f"{base}{denom}")
            if not base or bid <= 0 or ask <= 0:
                continue

            if denom == "USDT":
                mid = 0.5 * (bid + ask)
                out_usdt[base] = CexQuote(
                    exchange="btcturk",
                    symbol=base,
                    bid=bid,
                    ask=ask,
                    bid_usd=0.0,
                    ask_usd=0.0,
                    vol24h_usd=vol_base * mid,
                    url=f"https://kripto.btcturk.com/pro/al-sat/{base}_USDT",
                    raw_pair=pair_code,
                )
            elif denom == "TRY" and base != "USDT" and u_bid > 0 and u_ask > 0:
                bid_usd = bid / u_ask
                ask_usd = ask / u_bid
                mid_usd = 0.5 * (bid_usd + ask_usd)
                out_try[base] = CexQuote(
                    exchange="btcturk_try",
                    symbol=base,
                    bid=bid_usd,
                    ask=ask_usd,
                    bid_usd=0.0,
                    ask_usd=0.0,
                    vol24h_usd=vol_base * mid_usd,
                    url=f"https://kripto.btcturk.com/pro/al-sat/{base}_TRY",
                    raw_pair=pair_code,
                )
        return out_usdt, out_try, usdt_try_rate, None
    except Exception as e:
        return out_usdt, out_try, usdt_try_rate, f"btcturk: {e}"


def _fetch_paribu() -> Tuple[Dict[str, CexQuote], Dict[str, CexQuote], Optional[Tuple[float, float]], Optional[str]]:
    out_usdt: Dict[str, CexQuote] = {}
    out_try: Dict[str, CexQuote] = {}
    usdt_try_rate: Optional[Tuple[float, float]] = None
    try:
        data = http_json("https://www.paribu.com/ticker", timeout=12)
        if not isinstance(data, dict):
            return out_usdt, out_try, None, "paribu: unexpected payload"
        ut = data.get("USDT_TL") or {}
        u_bid = float(ut.get("highestBid") or 0)
        u_ask = float(ut.get("lowestAsk") or 0)
        if u_bid > 0 and u_ask > 0:
            usdt_try_rate = (u_bid, u_ask)

        for pair_key, it in data.items():
            if not isinstance(it, dict) or "_" not in pair_key:
                continue
            base, denom = pair_key.split("_", 1)
            base = base.upper()
            bid = float(it.get("highestBid") or 0)
            ask = float(it.get("lowestAsk") or 0)
            vol_base = float(it.get("volume") or 0)
            if not base or bid <= 0 or ask <= 0:
                continue

            if denom == "USDT":
                mid = 0.5 * (bid + ask)
                out_usdt[base] = CexQuote(
                    exchange="paribu",
                    symbol=base,
                    bid=bid,
                    ask=ask,
                    bid_usd=0.0,
                    ask_usd=0.0,
                    vol24h_usd=vol_base * mid,
                    url=f"https://www.paribu.com/markets/{base.lower()}_usdt",
                    raw_pair=pair_key,
                )
            elif denom == "TL" and base != "USDT" and u_bid > 0 and u_ask > 0:
                bid_usd = bid / u_ask
                ask_usd = ask / u_bid
                mid_usd = 0.5 * (bid_usd + ask_usd)
                out_try[base] = CexQuote(
                    exchange="paribu_try",
                    symbol=base,
                    bid=bid_usd,
                    ask=ask_usd,
                    bid_usd=0.0,
                    ask_usd=0.0,
                    vol24h_usd=vol_base * mid_usd,
                    url=f"https://www.paribu.com/markets/{base.lower()}_tl",
                    raw_pair=pair_key,
                )
        return out_usdt, out_try, usdt_try_rate, None
    except Exception as e:
        return out_usdt, out_try, usdt_try_rate, f"paribu: {e}"


def _fetch_kucoin_chains() -> Tuple[Dict[str, Dict[str, ChainStatus]], Dict[str, Dict[str, Tuple[bool, bool, float]]], Optional[str]]:
    contracts: Dict[str, Dict[str, ChainStatus]] = {}
    status_map: Dict[str, Dict[str, Tuple[bool, bool, float]]] = {}
    try:
        resp = http_json("https://api.kucoin.com/api/v3/currencies", timeout=15)
        for cur in (resp or {}).get("data") or []:
            sym = (cur.get("currency") or "").upper()
            if not sym:
                continue
            for ch in cur.get("chains") or []:
                chain = _norm_chain(ch.get("chainId") or ch.get("chainName") or "")
                addr = (ch.get("contractAddress") or "").strip()
                dep = bool(ch.get("isDepositEnabled"))
                wd = bool(ch.get("isWithdrawEnabled"))
                fee = float(ch.get("withdrawalMinFee") or ch.get("withdrawMinFee") or 0)
                if not chain:
                    continue
                status_map.setdefault(sym, {})[chain] = (dep, wd, fee)
                if _is_valid_contract(chain, addr):
                    contracts.setdefault(sym, {})[chain] = ChainStatus(
                        chain=chain,
                        contract=addr,
                        deposit_enabled=dep,
                        withdraw_enabled=wd,
                        withdraw_fee_tokens=fee,
                        source_exchange="kucoin",
                    )
        return contracts, status_map, None
    except Exception as e:
        return contracts, status_map, f"kucoin_chains: {e}"


def _fetch_gate_chains() -> Tuple[Dict[str, Dict[str, ChainStatus]], Dict[str, Dict[str, Tuple[bool, bool, float]]], Optional[str]]:
    contracts: Dict[str, Dict[str, ChainStatus]] = {}
    status_map: Dict[str, Dict[str, Tuple[bool, bool, float]]] = {}
    try:
        items = http_json("https://api.gateio.ws/api/v4/spot/currencies", timeout=15)
        if isinstance(items, list):
            for cur in items:
                if cur.get("delisted") or cur.get("trade_disabled"):
                    continue
                sym = (cur.get("currency") or "").upper()
                if not sym or "_" in sym:
                    continue
                top_dep = not bool(cur.get("deposit_disabled"))
                top_wd = not bool(cur.get("withdraw_disabled"))
                for ch in cur.get("chains") or []:
                    chain = _norm_chain(ch.get("name") or "")
                    addr = (ch.get("addr") or "").strip()
                    dep = top_dep and (not bool(ch.get("deposit_disabled")))
                    wd = top_wd and (not bool(ch.get("withdraw_disabled")))
                    if not chain:
                        continue
                    status_map.setdefault(sym, {})[chain] = (dep, wd, 0.0)
                    if _is_valid_contract(chain, addr):
                        contracts.setdefault(sym, {})[chain] = ChainStatus(
                            chain=chain,
                            contract=addr,
                            deposit_enabled=dep,
                            withdraw_enabled=wd,
                            withdraw_fee_tokens=0.0,
                            source_exchange="gate",
                        )
        return contracts, status_map, None
    except Exception as e:
        return contracts, status_map, f"gate_chains: {e}"


def _fetch_bitget_chains() -> Tuple[Dict[str, Dict[str, ChainStatus]], Dict[str, Dict[str, Tuple[bool, bool, float]]], Optional[str]]:
    contracts: Dict[str, Dict[str, ChainStatus]] = {}
    status_map: Dict[str, Dict[str, Tuple[bool, bool, float]]] = {}
    try:
        resp = http_json("https://api.bitget.com/api/v2/spot/public/coins", timeout=15)
        for cur in (resp or {}).get("data") or []:
            sym = (cur.get("coin") or "").upper()
            if not sym:
                continue
            for ch in cur.get("chains") or []:
                chain = _norm_chain(ch.get("chain") or "")
                addr = (ch.get("contractAddress") or "").strip()
                dep = str(ch.get("rechargeable", "")).lower() == "true"
                wd = str(ch.get("withdrawable", "")).lower() == "true"
                fee = float(ch.get("withdrawFee") or 0)
                if not chain:
                    continue
                status_map.setdefault(sym, {})[chain] = (dep, wd, fee)
                if _is_valid_contract(chain, addr):
                    contracts.setdefault(sym, {})[chain] = ChainStatus(
                        chain=chain,
                        contract=addr,
                        deposit_enabled=dep,
                        withdraw_enabled=wd,
                        withdraw_fee_tokens=fee,
                        source_exchange="bitget",
                    )
        return contracts, status_map, None
    except Exception as e:
        return contracts, status_map, f"bitget_chains: {e}"


def fetch_market_snapshot(include_chain_registry: bool = True) -> MarketSnapshot:
    """Fetch all 9 exchanges (6 Global + BtcTurk + Paribu) and 3-source contract registries in parallel."""
    snap = MarketSnapshot()
    with concurrent.futures.ThreadPoolExecutor(max_workers=12) as ex:
        f_bn = ex.submit(_fetch_binance)
        f_bb = ex.submit(_fetch_bybit)
        f_ok = ex.submit(_fetch_okx)
        f_gt = ex.submit(_fetch_gate)
        f_kc = ex.submit(_fetch_kucoin)
        f_bg = ex.submit(_fetch_bitget)
        f_mx = ex.submit(_fetch_mexc)
        f_bt = ex.submit(_fetch_btcturk)
        f_pb = ex.submit(_fetch_paribu)
        f_kc_ch = ex.submit(_fetch_kucoin_chains) if include_chain_registry else None
        f_gt_ch = ex.submit(_fetch_gate_chains) if include_chain_registry else None
        f_bg_ch = ex.submit(_fetch_bitget_chains) if include_chain_registry else None

        bn_q, bn_try, bn_err = f_bn.result()
        if bn_err:
            snap.errors.append(bn_err)
        if bn_try:
            snap.usdt_try_rates["binance"] = bn_try
        for sym, q in bn_q.items():
            snap.quotes.setdefault(sym, {})[q.exchange] = q

        for fut in (f_bb, f_ok, f_gt, f_kc, f_bg, f_mx):
            qmap, err = fut.result()
            if err:
                snap.errors.append(err)
            for sym, q in qmap.items():
                snap.quotes.setdefault(sym, {})[q.exchange] = q

        bt_u, bt_t, bt_rate, bt_err = f_bt.result()
        if bt_err:
            snap.errors.append(bt_err)
        if bt_rate:
            snap.usdt_try_rates["btcturk"] = bt_rate
        for qmap in (bt_u, bt_t):
            for sym, q in qmap.items():
                snap.quotes.setdefault(sym, {})[q.exchange] = q

        pb_u, pb_t, pb_rate, pb_err = f_pb.result()
        if pb_err:
            snap.errors.append(pb_err)
        if pb_rate:
            snap.usdt_try_rates["paribu"] = pb_rate
        for qmap in (pb_u, pb_t):
            for sym, q in qmap.items():
                snap.quotes.setdefault(sym, {})[q.exchange] = q

        if f_kc_ch and f_gt_ch and f_bg_ch:
            kc_c, kc_st, kc_err = f_kc_ch.result()
            gt_c, gt_st, gt_err = f_gt_ch.result()
            bg_c, bg_st, bg_err = f_bg_ch.result()
            for e in (kc_err, gt_err, bg_err):
                if e:
                    snap.errors.append(e)
            snap.exchange_chain_status["kucoin"] = kc_st
            snap.exchange_chain_status["gate"] = gt_st
            snap.exchange_chain_status["bitget"] = bg_st

            # Majority / consensus merge across 3 independent exchange contract registries
            all_syms = set(kc_c.keys()) | set(gt_c.keys()) | set(bg_c.keys())
            for sym in all_syms:
                all_chains = (
                    set(kc_c.get(sym, {}).keys())
                    | set(gt_c.get(sym, {}).keys())
                    | set(bg_c.get(sym, {}).keys())
                )
                for chain in all_chains:
                    cands = [
                        m[sym][chain]
                        for m in (kc_c, bg_c, gt_c)
                        if sym in m and chain in m[sym]
                    ]
                    if len(cands) == 1:
                        snap.contracts.setdefault(sym, {})[chain] = cands[0]
                    else:
                        # Pick contract address agreed upon by >= 2 sources (strict anti-spoof!)
                        counts: Dict[str, List[ChainStatus]] = {}
                        for c in cands:
                            counts.setdefault(c.contract.lower(), []).append(c)
                        best_group = max(counts.values(), key=len)
                        if len(best_group) >= 2:
                            snap.contracts.setdefault(sym, {})[chain] = best_group[0]

    return snap
