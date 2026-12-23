"""Multi-CEX live spot orderbook & verified chain contract/deposit-status loader.

Supported exchanges (100% public unauthenticated REST APIs, zero API keys):
  - Binance : live bid/ask + size
  - Bybit   : live bid/ask + size + 24h turnover
  - OKX     : live bid/ask + size + 24h volume
  - Gate.io : live bid/ask + 24h volume + verified chain contracts & deposit/withdraw status
  - KuCoin  : live bid/ask + 24h volume + verified chain contracts, deposit/withdraw status & withdraw fees
"""

from __future__ import annotations

import concurrent.futures
import json
import urllib.request
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple


USER_AGENT = "Mozilla/5.0 (compatible; CryptoArbScanner/1.0)"

# Normalize exchange chain names -> DexScreener chainId
CHAIN_NORMALIZE: Dict[str, str] = {
    "bsc": "bsc",
    "bep20": "bsc",
    "bnb": "bsc",
    "sol": "solana",
    "solana": "solana",
    "spl": "solana",
    "arb": "arbitrum",
    "arbitrum": "arbitrum",
    "arbitrum one": "arbitrum",
    "arbevm": "arbitrum",
    "base": "base",
    "baseevm": "base",
    "eth": "ethereum",
    "erc20": "ethereum",
    "ethereum": "ethereum",
    "matic": "polygon",
    "polygon": "polygon",
    "pol": "polygon",
    "avaxc": "avalanche",
    "avax": "avalanche",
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

CEX_TAKER_FEE_PCT: Dict[str, float] = {
    "binance": 0.10,
    "bybit": 0.10,
    "okx": 0.10,
    "gate": 0.15,
    "kucoin": 0.10,
    "btcturk": 0.20,
    "btcturk_try": 0.30,  # includes TRY <-> USDT conversion hop
}


def http_json(url: str, timeout: int = 12) -> object:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


@dataclass
class CexQuote:
    exchange: str
    symbol: str          # Base symbol, e.g. "CAKE"
    bid: float
    ask: float
    bid_usd: float       # Top-of-book bid depth in USD (0 if unavailable)
    ask_usd: float       # Top-of-book ask depth in USD (0 if unavailable)
    vol24h_usd: float
    url: str


@dataclass
class ChainStatus:
    chain: str                  # Normalized DexScreener chainId: bsc, solana, base, arbitrum, ...
    contract: str               # Verified contract address
    deposit_enabled: Optional[bool] = None
    withdraw_enabled: Optional[bool] = None
    withdraw_fee_tokens: float = 0.0
    source_exchange: str = ""


@dataclass
class MarketSnapshot:
    # {base_symbol: {exchange: CexQuote}}
    quotes: Dict[str, Dict[str, CexQuote]] = field(default_factory=dict)
    # {base_symbol: {chain: ChainStatus}} (merged verified contracts & live deposit/withdraw flags)
    contracts: Dict[str, Dict[str, ChainStatus]] = field(default_factory=dict)
    # Per-exchange chain status: {exchange: {base_symbol: {chain: (dep_ok, wd_ok, wd_fee_tokens)}}}
    exchange_chain_status: Dict[str, Dict[str, Dict[str, Tuple[bool, bool, float]]]] = field(default_factory=dict)
    errors: List[str] = field(default_factory=list)


def _norm_chain(raw: str) -> Optional[str]:
    if not raw:
        return None
    key = raw.strip().lower()
    return CHAIN_NORMALIZE.get(key)


def _is_valid_contract(chain: str, addr: str) -> bool:
    if not addr:
        return False
    addr = addr.strip()
    if chain == "solana":
        return 32 <= len(addr) <= 48 and not addr.startswith("0x")
    return addr.startswith("0x") and len(addr) == 42


def _fetch_binance() -> Tuple[Dict[str, CexQuote], Optional[str]]:
    out: Dict[str, CexQuote] = {}
    try:
        books = http_json("https://api.binance.com/api/v3/ticker/bookTicker")
        # Also pull 24h quote volume cleanly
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
                    exchange="binance",
                    symbol=base,
                    bid=bid,
                    ask=ask,
                    bid_usd=bid * bqty,
                    ask_usd=ask * aqty,
                    vol24h_usd=vol_map.get(sym, 0.0),
                    url=f"https://www.binance.com/en/trade/{base}_USDT",
                )
        return out, None
    except Exception as e:
        return out, f"binance: {e}"


def _fetch_bybit() -> Tuple[Dict[str, CexQuote], Optional[str]]:
    out: Dict[str, CexQuote] = {}
    try:
        resp = http_json("https://api.bybit.com/v5/market/tickers?category=spot")
        items = ((resp or {}).get("result") or {}).get("list") or []
        for it in items:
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
            )
        return out, None
    except Exception as e:
        return out, f"bybit: {e}"


def _fetch_okx() -> Tuple[Dict[str, CexQuote], Optional[str]]:
    out: Dict[str, CexQuote] = {}
    try:
        resp = http_json("https://www.okx.com/api/v5/market/tickers?instType=SPOT")
        items = (resp or {}).get("data") or []
        for it in items:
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
                )
        return out, None
    except Exception as e:
        return out, f"gate: {e}"


def _fetch_kucoin() -> Tuple[Dict[str, CexQuote], Optional[str]]:
    out: Dict[str, CexQuote] = {}
    try:
        resp = http_json("https://api.kucoin.com/api/v1/market/allTickers")
        items = ((resp or {}).get("data") or {}).get("ticker") or []
        for it in items:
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
            )
        return out, None
    except Exception as e:
        return out, f"kucoin: {e}"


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


def _fetch_btcturk() -> Tuple[Dict[str, CexQuote], Dict[str, CexQuote], Optional[str]]:
    """Fetch BtcTurk direct *_USDT quotes and *_TRY quotes converted via live USDT/TRY."""
    out_usdt: Dict[str, CexQuote] = {}
    out_try: Dict[str, CexQuote] = {}
    try:
        resp = http_json("https://api.btcturk.com/api/v2/ticker", timeout=12)
        items = (resp or {}).get("data") or []
        usdt_try = next((d for d in items if d.get("pair") == "USDTTRY"), None)
        u_bid = float(usdt_try.get("bid") or 0) if usdt_try else 0.0
        u_ask = float(usdt_try.get("ask") or 0) if usdt_try else 0.0

        for it in items:
            denom = it.get("denominatorSymbol", "")
            base = (it.get("numeratorSymbol") or "").upper()
            bid = float(it.get("bid") or 0)
            ask = float(it.get("ask") or 0)
            vol_base = float(it.get("volume") or 0)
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
                )
            elif denom == "TRY" and base != "USDT" and u_bid > 0 and u_ask > 0:
                # Selling coin for TRY -> buying USDT at u_ask gives effective USD bid
                # Buying coin with TRY (after selling USDT at u_bid) gives effective USD ask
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
                )
        return out_usdt, out_try, None
    except Exception as e:
        return out_usdt, out_try, f"btcturk: {e}"


def fetch_market_snapshot(include_chain_registry: bool = True) -> MarketSnapshot:
    """Fetch all 6 CEX orderbooks (Binance/Bybit/OKX/Gate/KuCoin/BtcTurk) and verified chain contracts."""
    snap = MarketSnapshot()
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
        f_bn = ex.submit(_fetch_binance)
        f_bb = ex.submit(_fetch_bybit)
        f_ok = ex.submit(_fetch_okx)
        f_gt = ex.submit(_fetch_gate)
        f_kc = ex.submit(_fetch_kucoin)
        f_bt = ex.submit(_fetch_btcturk)
        f_kc_ch = ex.submit(_fetch_kucoin_chains) if include_chain_registry else None
        f_gt_ch = ex.submit(_fetch_gate_chains) if include_chain_registry else None

        for fut in (f_bn, f_bb, f_ok, f_gt, f_kc):
            qmap, err = fut.result()
            if err:
                snap.errors.append(err)
            for sym, q in qmap.items():
                snap.quotes.setdefault(sym, {})[q.exchange] = q

        bt_usdt, bt_try, bt_err = f_bt.result()
        if bt_err:
            snap.errors.append(bt_err)
        for qmap in (bt_usdt, bt_try):
            for sym, q in qmap.items():
                snap.quotes.setdefault(sym, {})[q.exchange] = q

        if f_kc_ch is not None and f_gt_ch is not None:
            kc_c, kc_st, kc_err = f_kc_ch.result()
            gt_c, gt_st, gt_err = f_gt_ch.result()
            if kc_err:
                snap.errors.append(kc_err)
            if gt_err:
                snap.errors.append(gt_err)
            snap.exchange_chain_status["kucoin"] = kc_st
            snap.exchange_chain_status["gate"] = gt_st

            # Merge verified contracts (prefer KuCoin when both exist, fill missing from Gate)
            # Only keep contracts whose addresses agree when both exchanges list the same (sym, chain)
            all_syms = set(kc_c.keys()) | set(gt_c.keys())
            for sym in all_syms:
                kc_chains = kc_c.get(sym, {})
                gt_chains = gt_c.get(sym, {})
                for chain in set(kc_chains.keys()) | set(gt_chains.keys()):
                    c1 = kc_chains.get(chain)
                    c2 = gt_chains.get(chain)
                    if c1 and c2:
                        if c1.contract.lower() == c2.contract.lower():
                            snap.contracts.setdefault(sym, {})[chain] = c1
                    elif c1:
                        snap.contracts.setdefault(sym, {})[chain] = c1
                    elif c2:
                        snap.contracts.setdefault(sym, {})[chain] = c2

    return snap
