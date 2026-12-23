"""Multi-Chain DEX Pool <-> Multi-CEX & Cross-CEX Arbitrage Engine.

Features:
  - Auto-selects top active verified tokens across BSC, Solana, Base, Arbitrum,
    Polygon, Avalanche, Ethereum (strictly by verified contract address — zero fake-ticker risk).
  - Pulls live DEX pools from DexScreener in parallel (small batches so no pools are dropped).
  - Computes real estimated AMM price impact for user-specified trade size (e.g. $500):
      price_impact_pct ~= (trade_usd / (pool_liquidity_usd / 2)) * 100
  - Deducts DEX swap fee (0.25%), CEX taker fee (0.10%-0.15%), network gas, and
    known withdrawal fees to report TRUE NET PROFIT ($ and %).
  - Automatically checks live deposit/withdrawal status on KuCoin & Gate.io to flag
    the #1 arbitrage trap (suspended deposits/withdrawals!).
  - Also scans Cross-CEX (Binance <-> Bybit <-> OKX <-> Gate <-> KuCoin) spreads.
"""

from __future__ import annotations

import concurrent.futures
import time
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Set, Tuple

from src.cex_feeds import (
    CEX_TAKER_FEE_PCT,
    CHAIN_GAS_USD,
    CexQuote,
    ChainStatus,
    MarketSnapshot,
    fetch_market_snapshot,
    http_json,
)


DEXSCREENER_TOKENS_URL = "https://api.dexscreener.com/latest/dex/tokens/"

# Exclude stablecoins / wrapped native base assets from altcoin pool scan
SKIP_SYMBOLS: Set[str] = {
    "USDT", "USDC", "FDUSD", "BUSD", "TUSD", "USDP", "DAI", "USDE", "USDD",
    "EUR", "EURI", "EURC", "AEUR", "TRY", "GBP", "WBTC", "WETH", "STETH",
}

DEFAULT_CHAINS: Tuple[str, ...] = ("bsc", "solana", "base", "arbitrum")


@dataclass
class DexCexOpportunity:
    symbol: str
    chain: str
    dex_id: str
    cex_exchange: str
    direction: str          # "DEX -> CEX" or "CEX -> DEX"
    dex_price: float
    cex_price: float        # CEX bid (if DEX->CEX) or CEX ask (if CEX->DEX)
    gross_spread_pct: float
    slippage_pct: float
    total_fee_pct: float
    net_spread_pct: float
    net_profit_usd: float
    trade_size_usd: float
    pool_liquidity_usd: float
    pool_vol24h_usd: float
    cex_vol24h_usd: float
    contract: str
    transfer_status: str    # "OPEN_VERIFIED", "SUSPENDED_TRAP", "VERIFY_ON_EXCHANGE"
    dex_url: str
    cex_url: str
    warning: str = ""


@dataclass
class CexCexOpportunity:
    symbol: str
    buy_exchange: str
    sell_exchange: str
    buy_ask: float
    sell_bid: float
    gross_spread_pct: float
    net_spread_pct: float
    net_profit_usd: float
    trade_size_usd: float
    min_vol24h_usd: float
    common_chains: List[str]
    transfer_status: str    # "OPEN_VERIFIED", "SUSPENDED_TRAP", "VERIFY_ON_EXCHANGE"
    buy_url: str
    sell_url: str
    warning: str = ""


def _fetch_dex_chunk(
    chunk: Sequence[Tuple[str, str, str]],
    min_liquidity_usd: float,
) -> Dict[Tuple[str, str], dict]:
    """Fetch best USD-priced DEX pool per (chain, contract_lower) for 3 contracts."""
    out: Dict[Tuple[str, str], dict] = {}
    addrs = [c[2] for c in chunk]
    expected = {(c[1].lower(), c[2].lower()): c[0] for c in chunk}
    url = DEXSCREENER_TOKENS_URL + ",".join(addrs)
    try:
        resp = http_json(url, timeout=10)
    except Exception:
        return out
    pairs = resp.get("pairs") if isinstance(resp, dict) else None
    if not pairs:
        return out

    for p in pairs:
        chain = (p.get("chainId") or "").lower()
        base_addr = ((p.get("baseToken") or {}).get("address") or "").lower()
        key = (chain, base_addr)
        if key not in expected:
            continue
        liq = float(((p.get("liquidity") or {}).get("usd")) or 0)
        vol24 = float(((p.get("volume") or {}).get("h24")) or 0)
        price_usd = float(p.get("priceUsd") or 0)
        if liq < min_liquidity_usd or price_usd <= 0:
            continue
        prev = out.get(key)
        if prev is None or liq > prev["liquidity_usd"]:
            out[key] = {
                "dex_id": p.get("dexId", "?"),
                "price_usd": price_usd,
                "liquidity_usd": liq,
                "vol24h_usd": vol24,
                "url": p.get("url", ""),
            }
    return out


def select_top_verified_contracts(
    snap: MarketSnapshot,
    chains: Sequence[str] = DEFAULT_CHAINS,
    max_contracts: int = 90,
    min_cex_vol_usd: float = 500_000.0,
) -> List[Tuple[str, str, str, float]]:
    """Select top liquid CEX-listed tokens that have verified contracts on target chains."""
    chain_set = {c.lower() for c in chains}
    candidates: List[Tuple[str, str, str, float]] = []

    for sym, ex_quotes in snap.quotes.items():
        if sym in SKIP_SYMBOLS:
            continue
        # Must trade on at least 2 exchanges (or Binance) with decent volume
        max_vol = max((q.vol24h_usd for q in ex_quotes.values()), default=0.0)
        if max_vol < min_cex_vol_usd:
            continue
        sym_contracts = snap.contracts.get(sym, {})
        for chain, cinfo in sym_contracts.items():
            if chain not in chain_set:
                continue
            candidates.append((sym, chain, cinfo.contract, max_vol))

    # Prioritize highest CEX volume tokens (most liquid & real)
    candidates.sort(key=lambda x: x[3], reverse=True)
    return candidates[:max_contracts]


def _evaluate_transfer_status(
    snap: MarketSnapshot,
    exchange: str,
    symbol: str,
    chain: str,
    direction: str,
) -> Tuple[str, float, str]:
    """Check known live deposit/withdraw status for (exchange, symbol, chain).

    Returns (status_code, withdraw_fee_tokens, warning_msg).
    """
    ex_registry = snap.exchange_chain_status.get(exchange)
    if ex_registry is not None:
        ex_chains = ex_registry.get(symbol, {})
        st = ex_chains.get(chain)
        if st is None:
            return "SUSPENDED_TRAP", 0.0, f"{exchange.upper()} uzerinde {chain.upper()} agi YOK / DESTEKLENMIYOR (TUZAK!)"
        dep_ok, wd_ok, wd_fee = st
        if direction == "DEX -> CEX":
            if not dep_ok:
                return "SUSPENDED_TRAP", 0.0, f"{exchange.upper()} {chain.upper()} YATIRMA KAPALI (TUZAK!)"
            return "OPEN_VERIFIED", 0.0, ""
        else:
            if not wd_ok:
                return "SUSPENDED_TRAP", wd_fee, f"{exchange.upper()} {chain.upper()} CEKME KAPALI (TUZAK!)"
            return "OPEN_VERIFIED", wd_fee, ""

    # Exchange doesn't publish unauthenticated per-chain status (Binance/Bybit/OKX)
    return (
        "VERIFY_ON_EXCHANGE",
        0.0,
        f"{exchange.upper()} uzerinde {chain.upper()} agi yatirma/cekme durumunu kontrol et.",
    )


def scan_all_arbitrage(
    chains: Sequence[str] = DEFAULT_CHAINS,
    max_contracts: int = 90,
    trade_size_usd: float = 500.0,
    min_liquidity_usd: float = 100_000.0,
    min_cex_vol_usd: float = 500_000.0,
    dex_swap_fee_pct: float = 0.25,
    hide_suspended: bool = False,
    cached_snapshot: Optional[MarketSnapshot] = None,
) -> Tuple[List[DexCexOpportunity], List[CexCexOpportunity], dict]:
    t0 = time.time()
    snap = cached_snapshot if cached_snapshot is not None else fetch_market_snapshot(include_chain_registry=True)

    # 1. Select verified contracts & fetch live DEX pools in parallel
    selected = select_top_verified_contracts(
        snap,
        chains=chains,
        max_contracts=max_contracts,
        min_cex_vol_usd=min_cex_vol_usd,
    )
    chunks = [selected[i : i + 3] for i in range(0, len(selected), 3)]
    dex_pools: Dict[Tuple[str, str], dict] = {}

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
        futs = [
            ex.submit(_fetch_dex_chunk, [(c[0], c[1], c[2]) for c in ch], min_liquidity_usd)
            for ch in chunks
        ]
        for fut in concurrent.futures.as_completed(futs):
            dex_pools.update(fut.result())

    dex_opps: List[DexCexOpportunity] = []
    for sym, chain, contract, _max_vol in selected:
        pool = dex_pools.get((chain.lower(), contract.lower()))
        if not pool:
            continue
        dex_p = pool["price_usd"]
        liq = pool["liquidity_usd"]
        vol24_dex = pool["vol24h_usd"]

        # Conservative constant-product AMM price impact for trade_size_usd
        # Half of TVL is quote reserve => impact ~= trade_size / (liq / 2)
        slippage_pct = (trade_size_usd / max(liq * 0.5, 1.0)) * 100.0
        gas_pct = (CHAIN_GAS_USD.get(chain, 0.25) / max(trade_size_usd, 1.0)) * 100.0

        ex_quotes = snap.quotes.get(sym, {})
        for ex_name, q in ex_quotes.items():
            ex_min_vol = max(50_000.0, min_cex_vol_usd * 0.15) if ex_name.startswith("btcturk") else min_cex_vol_usd * 0.4
            if q.vol24h_usd < ex_min_vol:
                continue
            # Filter obvious ticker/contract mismatches (>25% price gap is almost always wrong token or frozen bridge)
            ratio = dex_p / q.bid if q.bid > 0 else 0
            if ratio < 0.80 or ratio > 1.25:
                continue

            cex_fee = CEX_TAKER_FEE_PCT.get(ex_name, 0.10)

            # Check BOTH directions and keep the better one
            gross_d2c = (q.bid - dex_p) / dex_p * 100.0
            gross_c2d = (dex_p - q.ask) / q.ask * 100.0

            if gross_d2c >= gross_c2d:
                direction = "DEX -> CEX"
                gross = gross_d2c
                cex_ref = q.bid
            else:
                direction = "CEX -> DEX"
                gross = gross_c2d
                cex_ref = q.ask

            t_status, wd_fee_tokens, warn = _evaluate_transfer_status(snap, ex_name, sym, chain, direction)
            if hide_suspended and t_status == "SUSPENDED_TRAP":
                continue

            wd_fee_pct = ((wd_fee_tokens * cex_ref) / max(trade_size_usd, 1.0)) * 100.0 if direction == "CEX -> DEX" else 0.0
            total_fee_pct = dex_swap_fee_pct + cex_fee + gas_pct + wd_fee_pct
            net_pct = gross - slippage_pct - total_fee_pct
            net_usd = trade_size_usd * (net_pct / 100.0)

            if gross >= 2.5 and t_status != "SUSPENDED_TRAP":
                extra = "YUKSEK MAKAS: Yatirma/cekme acik mi & transfer vergisi var mi MUTLAKA kontrol et!"
                warn = f"{warn} | {extra}".strip(" |")

            dex_opps.append(
                DexCexOpportunity(
                    symbol=sym,
                    chain=chain,
                    dex_id=pool["dex_id"],
                    cex_exchange=ex_name,
                    direction=direction,
                    dex_price=dex_p,
                    cex_price=cex_ref,
                    gross_spread_pct=gross,
                    slippage_pct=slippage_pct,
                    total_fee_pct=total_fee_pct,
                    net_spread_pct=net_pct,
                    net_profit_usd=net_usd,
                    trade_size_usd=trade_size_usd,
                    pool_liquidity_usd=liq,
                    pool_vol24h_usd=vol24_dex,
                    cex_vol24h_usd=q.vol24h_usd,
                    contract=contract,
                    transfer_status=t_status,
                    dex_url=pool["url"],
                    cex_url=q.url,
                    warning=warn,
                )
            )

    # Deduplicate to best CEX opportunity per (symbol, chain) so the list stays clean
    best_dex_by_pair: Dict[Tuple[str, str], DexCexOpportunity] = {}
    for o in dex_opps:
        key = (o.symbol, o.chain)
        prev = best_dex_by_pair.get(key)
        # Prefer non-suspended over suspended, then higher net_spread_pct
        if prev is None or (
            (o.transfer_status != "SUSPENDED_TRAP", o.net_spread_pct)
            > (prev.transfer_status != "SUSPENDED_TRAP", prev.net_spread_pct)
        ):
            best_dex_by_pair[key] = o

    dex_ranked = sorted(
        best_dex_by_pair.values(),
        key=lambda o: (o.transfer_status != "SUSPENDED_TRAP", o.net_spread_pct),
        reverse=True,
    )

    # 2. Cross-CEX Arbitrage Scan across all 6 exchanges (Binance, Bybit, OKX, Gate, KuCoin, BtcTurk)
    cex_opps: List[CexCexOpportunity] = []
    for sym, ex_map in snap.quotes.items():
        if sym in SKIP_SYMBOLS or len(ex_map) < 2:
            continue
        valid_ex = [
            q
            for q in ex_map.values()
            if q.vol24h_usd >= (max(50_000.0, min_cex_vol_usd * 0.15) if q.exchange.startswith("btcturk") else min_cex_vol_usd)
        ]
        if len(valid_ex) < 2:
            continue

        # Find lowest ask (buy) and highest bid (sell) across DIFFERENT exchanges
        best_pair: Optional[Tuple[CexQuote, CexQuote, float]] = None
        for q_buy in valid_ex:
            for q_sell in valid_ex:
                if q_buy.exchange == q_sell.exchange:
                    continue
                if q_buy.exchange.startswith("btcturk") and q_sell.exchange.startswith("btcturk"):
                    continue
                if q_sell.bid / q_buy.ask > 1.35:
                    continue
                gross_val = (q_sell.bid - q_buy.ask) / q_buy.ask * 100.0
                if best_pair is None or gross_val > best_pair[2]:
                    best_pair = (q_buy, q_sell, gross_val)

        if best_pair is None:
            continue
        best_buy, best_sell, gross = best_pair
        if gross < 0.25:
            continue

        buy_fee = CEX_TAKER_FEE_PCT.get(best_buy.exchange, 0.10)
        sell_fee = CEX_TAKER_FEE_PCT.get(best_sell.exchange, 0.10)
        # Check common verified chains & live deposit/withdraw status where available
        sym_chains = list(snap.contracts.get(sym, {}).keys())
        buy_st_map = snap.exchange_chain_status.get(best_buy.exchange, {}).get(sym, {})
        sell_st_map = snap.exchange_chain_status.get(best_sell.exchange, {}).get(sym, {})

        t_status = "VERIFY_ON_EXCHANGE"
        warn = ""
        wd_fee_pct = 0.05  # default rough transfer fee %

        if buy_st_map or sell_st_map:
            any_open = False
            any_blocked = False
            for ch in set(buy_st_map.keys()) | set(sell_st_map.keys()):
                b_ok = buy_st_map[ch][1] if ch in buy_st_map else True  # withdraw on buy ex
                s_ok = sell_st_map[ch][0] if ch in sell_st_map else True  # deposit on sell ex
                if b_ok and s_ok:
                    any_open = True
                    if ch in buy_st_map and buy_st_map[ch][2] > 0:
                        wd_fee_pct = min(wd_fee_pct, (buy_st_map[ch][2] * best_buy.ask) / max(trade_size_usd, 1.0) * 100.0)
                else:
                    any_blocked = True
            if not any_open and any_blocked:
                t_status = "SUSPENDED_TRAP"
                warn = "Yatirma veya cekme kapali (TUZAK!)"
            elif any_open and buy_st_map and sell_st_map:
                t_status = "OPEN_VERIFIED"

        if hide_suspended and t_status == "SUSPENDED_TRAP":
            continue

        net_pct = gross - buy_fee - sell_fee - wd_fee_pct
        if net_pct < 0.05 and t_status != "SUSPENDED_TRAP":
            continue

        if gross >= 2.0 and not warn:
            warn = "Yuksek makas: iki borsada ayni agin yatirma/cekmesinin acik oldugunu dogrula!"

        cex_opps.append(
            CexCexOpportunity(
                symbol=sym,
                buy_exchange=best_buy.exchange,
                sell_exchange=best_sell.exchange,
                buy_ask=best_buy.ask,
                sell_bid=best_sell.bid,
                gross_spread_pct=gross,
                net_spread_pct=net_pct,
                net_profit_usd=trade_size_usd * (net_pct / 100.0),
                trade_size_usd=trade_size_usd,
                min_vol24h_usd=min(best_buy.vol24h_usd, best_sell.vol24h_usd),
                common_chains=sym_chains[:4],
                transfer_status=t_status,
                buy_url=best_buy.url,
                sell_url=best_sell.url,
                warning=warn,
            )
        )

    cex_opps.sort(
        key=lambda o: (o.transfer_status != "SUSPENDED_TRAP", o.net_spread_pct),
        reverse=True,
    )

    meta = {
        "elapsed_sec": time.time() - t0,
        "timestamp": time.strftime("%H:%M:%S"),
        "cex_symbols_loaded": len(snap.quotes),
        "verified_contracts_total": sum(len(v) for v in snap.contracts.values()),
        "contracts_scanned": len(selected),
        "dex_pools_matched": len(dex_pools),
        "errors": snap.errors,
    }
    return dex_ranked, cex_opps, meta
