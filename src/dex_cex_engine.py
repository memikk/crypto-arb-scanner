"""Pro-Grade Multi-Chain DEX Pool <-> 8-CEX & Cross-CEX Arbitrage Engine (v3.0).

Features:
  - 8 live exchanges: Binance, Bybit, OKX, Gate.io, KuCoin, Bitget, MEXC, BtcTurk (USDT+TRY).
  - Dedicated contract selection for BtcTurk tokens across ALL 7 chains
    (BSC, Solana, Base, Arbitrum, Polygon, Avalanche, Ethereum) so DEX <-> BtcTurk
    opportunities are never starved out.
  - Preserves per-exchange rows (no silent deletion of BtcTurk when another CEX is slightly higher).
  - Live Level-2 Order-Book VWAP & depth verification on top candidates across all 8 exchanges.
  - Strict profitable-only filtering (net_spread_pct > 0, net_profit_usd > 0, traps excluded).
  - Quant Quality Score (0-100) and Grade (A+, A, B, C, TUZAK) per opportunity.
"""

from __future__ import annotations

import concurrent.futures
import time
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Set, Tuple

from src.cex_feeds import (
    CEX_TAKER_FEE_PCT,
    CHAIN_GAS_USD,
    CHAIN_SPEED_SCORE,
    CexQuote,
    MarketSnapshot,
    fetch_market_snapshot,
    http_json,
)
from src.orderbook_verifier import DepthCheck, verify_orderbooks_batch


DEXSCREENER_TOKENS_V1_URL = "https://api.dexscreener.com/tokens/v1/"
DEXSCREENER_BATCH_SIZE = 30

SKIP_SYMBOLS: Set[str] = {
    "USDT", "USDC", "FDUSD", "BUSD", "TUSD", "USDP", "DAI", "USDE", "USDD",
    "EUR", "EURI", "EURC", "AEUR", "TRY", "GBP", "WBTC", "WETH", "STETH",
}

DEFAULT_CHAINS: Tuple[str, ...] = ("solana", "bsc", "base", "arbitrum", "polygon", "avalanche", "ethereum")


@dataclass
class DexCexOpportunity:
    symbol: str
    chain: str
    dex_id: str
    cex_exchange: str
    direction: str          # "DEX -> CEX" or "CEX -> DEX"
    dex_price: float
    cex_price: float        # Executable VWAP if book_verified else top-of-book
    gross_spread_pct: float
    dex_slippage_pct: float
    cex_slippage_pct: float
    total_fee_pct: float
    net_spread_pct: float
    net_profit_usd: float
    trade_size_usd: float
    pool_liquidity_usd: float
    pool_vol24h_usd: float
    cex_vol24h_usd: float
    book_verified: bool
    book_depth_usd: float
    book_sufficient: bool
    contract: str
    transfer_status: str    # "OPEN_VERIFIED", "SUSPENDED_TRAP", "THIN_BOOK", "VERIFY_ON_EXCHANGE"
    score: int              # 0..100 Quant Quality Score
    grade: str              # "A+", "A", "B", "C", "TUZAK"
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
    book_slippage_pct: float
    net_spread_pct: float
    net_profit_usd: float
    trade_size_usd: float
    min_vol24h_usd: float
    book_verified: bool
    min_book_depth_usd: float
    book_sufficient: bool
    common_chains: List[str]
    transfer_status: str    # "OPEN_VERIFIED", "SUSPENDED_TRAP", "THIN_BOOK", "VERIFY_ON_EXCHANGE"
    score: int
    grade: str
    buy_url: str
    sell_url: str
    warning: str = ""
    total_fee_pct: float = 0.0


def _score_and_grade(
    net_pct: float,
    transfer_status: str,
    book_verified: bool,
    book_sufficient: bool,
    book_depth_usd: float,
    trade_size_usd: float,
    pool_liq_usd: float = 1_000_000.0,
    chain: str = "solana",
) -> Tuple[int, str]:
    if transfer_status in ("SUSPENDED_TRAP", "THIN_BOOK"):
        return 0, "TUZAK"
    if book_verified and not book_sufficient and (net_pct < 10.0 or book_depth_usd < 50.0):
        return 0, "TUZAK"

    score = 0
    # Profit contribution (up to 40 pts)
    if net_pct >= 25.0:
        score += 40
    elif net_pct >= 10.0:
        score += 36
    elif net_pct >= 2.0:
        score += 30
    elif net_pct >= 0.8:
        score += 24
    elif net_pct >= 0.2:
        score += 15
    elif net_pct > 0:
        score += 8

    # Transfer verification (up to 25 pts)
    if transfer_status == "OPEN_VERIFIED":
        score += 25
    else:
        score += 10

    # Real L2 orderbook verification (up to 20 pts)
    if book_verified:
        if book_sufficient and book_depth_usd >= trade_size_usd * 3:
            score += 20
        elif book_sufficient:
            score += 15
        elif book_depth_usd >= 100.0:
            score += 8
        else:
            score += 4
    else:
        score += 6

    # Liquidity & speed (up to 15 pts)
    if pool_liq_usd >= 500_000:
        score += 8
    elif pool_liq_usd >= 100_000:
        score += 6
    else:
        score += 3
    score += int(CHAIN_SPEED_SCORE.get(chain, 7) * 0.7)

    score = max(0, min(100, score))

    # Unverified extreme spreads (>5%) require manual deposit/withdraw check -> cap at B
    if net_pct > 5.0 and transfer_status != "OPEN_VERIFIED":
        capped = min(score, 64)
        return capped, ("B" if capped >= 55 else "C")

    if score >= 82 and net_pct >= 0.40:
        return score, "A+"
    if score >= 68 and net_pct >= 0.20:
        return score, "A"
    if score >= 50 and net_pct > 0:
        return score, "B"
    return score, "C"


def _fetch_dex_chunk(
    chunk: Sequence[Tuple[str, str, str]],
    min_liquidity_usd: float,
) -> Dict[Tuple[str, str], dict]:
    """Fetch up to 30 token pools for a single chain via DexScreener v1 batch endpoint."""
    out: Dict[Tuple[str, str], dict] = {}
    if not chunk:
        return out
    chain_id = chunk[0][1].lower()
    addrs = [c[2] for c in chunk]
    expected = {(c[1].lower(), c[2].lower()): c[0] for c in chunk}
    url = f"{DEXSCREENER_TOKENS_V1_URL}{chain_id}/" + ",".join(addrs)
    try:
        resp = http_json(url, timeout=10)
    except Exception:
        return out
    if isinstance(resp, list):
        pairs = resp
    elif isinstance(resp, dict):
        pairs = resp.get("pairs")
    else:
        pairs = None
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


def select_verified_contracts(
    snap: MarketSnapshot,
    chains: Sequence[str] = DEFAULT_CHAINS,
    max_contracts: int = 750,
    min_cex_vol_usd: float = 50_000.0,
) -> List[Tuple[str, str, str, float]]:
    """Select verified contracts with dedicated BtcTurk slots and balanced per-chain coverage."""
    chain_order = [c.lower() for c in chains]
    chain_set = set(chain_order)
    tr_candidates: List[Tuple[str, str, str, float]] = []
    by_chain: Dict[str, List[Tuple[str, str, str, float]]] = {ch: [] for ch in chain_order}

    for sym, ex_quotes in snap.quotes.items():
        if sym in SKIP_SYMBOLS:
            continue
        sym_contracts = snap.contracts.get(sym, {})
        if not sym_contracts:
            continue

        tr_vol = max(
            (q.vol24h_usd for ex, q in ex_quotes.items() if ex.startswith("btcturk")),
            default=0.0,
        )
        global_vol = max((q.vol24h_usd for q in ex_quotes.values()), default=0.0)

        for chain, cinfo in sym_contracts.items():
            if chain not in chain_set:
                continue
            if tr_vol >= 25_000.0:
                tr_candidates.append((sym, chain, cinfo.contract, tr_vol))
            elif global_vol >= min_cex_vol_usd:
                by_chain[chain].append((sym, chain, cinfo.contract, global_vol))

    tr_candidates.sort(key=lambda x: x[3], reverse=True)
    for ch in by_chain:
        by_chain[ch].sort(key=lambda x: x[3], reverse=True)

    # Reserve up to 35% of slots for BtcTurk-listed tokens across all chains
    tr_quota = min(len(tr_candidates), int(max_contracts * 0.35))
    chosen: List[Tuple[str, str, str, float]] = tr_candidates[:tr_quota]
    seen: Set[Tuple[str, str]] = {(c[0], c[1]) for c in chosen}

    # Round-robin across all requested chains (Solana, BSC, Base, Arbitrum, Polygon, Avalanche, Ethereum)
    # so no single chain can starve Solana or other active chains.
    cursors: Dict[str, int] = {ch: 0 for ch in chain_order}
    while len(chosen) < max_contracts:
        added_in_round = False
        for ch in chain_order:
            if len(chosen) >= max_contracts:
                break
            pool = by_chain[ch]
            idx = cursors[ch]
            while idx < len(pool) and (pool[idx][0], pool[idx][1]) in seen:
                idx += 1
            if idx < len(pool):
                cand = pool[idx]
                chosen.append(cand)
                seen.add((cand[0], cand[1]))
                cursors[ch] = idx + 1
                added_in_round = True
            else:
                cursors[ch] = idx
        if not added_in_round:
            break

    return chosen


def _count_suspended_registries(
    snap: MarketSnapshot,
    symbol: str,
    chain: str,
    direction: str,
) -> int:
    """Count how many verified exchange registries report this (symbol, chain) as suspended/missing."""
    closed = 0
    for ex_registry in snap.exchange_chain_status.values():
        if symbol not in ex_registry:
            continue
        st = ex_registry[symbol].get(chain)
        if st is None:
            closed += 1
        else:
            dep_ok, wd_ok, _fee = st
            if (direction == "DEX -> CEX" and not dep_ok) or (direction == "CEX -> DEX" and not wd_ok):
                closed += 1
    return closed


def _evaluate_transfer_status(
    snap: MarketSnapshot,
    exchange: str,
    symbol: str,
    chain: str,
    direction: str,
) -> Tuple[str, float, str]:
    ex_registry = snap.exchange_chain_status.get(exchange)
    if ex_registry is not None:
        ex_chains = ex_registry.get(symbol, {})
        st = ex_chains.get(chain)
        if st is None:
            return "SUSPENDED_TRAP", 0.0, f"{exchange.upper()} uzerinde {chain.upper()} agi YOK (TUZAK!)"
        dep_ok, wd_ok, wd_fee = st
        if direction == "DEX -> CEX":
            if not dep_ok:
                return "SUSPENDED_TRAP", 0.0, f"{exchange.upper()} {chain.upper()} YATIRMA KAPALI (TUZAK!)"
            return "OPEN_VERIFIED", 0.0, ""
        else:
            if not wd_ok:
                return "SUSPENDED_TRAP", wd_fee, f"{exchange.upper()} {chain.upper()} CEKME KAPALI (TUZAK!)"
            return "OPEN_VERIFIED", wd_fee, ""

    suspended_elsewhere = _count_suspended_registries(snap, symbol, chain, direction)
    if suspended_elsewhere >= 2:
        return (
            "VERIFY_ON_EXCHANGE",
            0.0,
            f"DIKKAT: {chain.upper()} agi diger borsalarda kapali (migrasyon/eski kontrat olabilir) — {exchange.upper()} yatirma/cekme ve kontrati kontrol et!",
        )
    return (
        "VERIFY_ON_EXCHANGE",
        0.0,
        f"{exchange.upper()} uzerinde {chain.upper()} yatirma/cekme acikligini ve kontrati kontrol et.",
    )


def _passes_min_net(net_pct: float, min_net_pct: float) -> bool:
    if min_net_pct > 0.0:
        return net_pct >= min_net_pct
    return net_pct > 0.0


def scan_all_arbitrage(
    chains: Sequence[str] = DEFAULT_CHAINS,
    max_contracts: int = 900,
    trade_size_usd: float = 500.0,
    min_liquidity_usd: float = 15_000.0,
    min_cex_vol_usd: float = 10_000.0,
    dex_swap_fee_pct: float = 0.25,
    hide_suspended: bool = True,
    only_profitable: bool = True,
    min_net_pct: float = 10.0,
    max_spread_pct: float = 500.0,
    verify_top_books: int = 48,
    cached_snapshot: Optional[MarketSnapshot] = None,
) -> Tuple[List[DexCexOpportunity], List[CexCexOpportunity], dict]:
    t0 = time.time()
    snap = cached_snapshot if cached_snapshot is not None else fetch_market_snapshot(include_chain_registry=True)
    effective_min_net = max(0.0, float(min_net_pct)) if only_profitable else float(min_net_pct)
    traps_blocked = 0

    # 1. Select verified contracts (BtcTurk + balanced multi-chain incl. Solana) & batch-fetch DEX pools
    selected = select_verified_contracts(
        snap,
        chains=chains,
        max_contracts=max_contracts,
        min_cex_vol_usd=min_cex_vol_usd,
    )
    by_chain_selected: Dict[str, List[Tuple[str, str, str]]] = {}
    for sym, ch, contract, _vol in selected:
        by_chain_selected.setdefault(ch.lower(), []).append((sym, ch.lower(), contract))

    chunks: List[List[Tuple[str, str, str]]] = []
    for ch_items in by_chain_selected.values():
        for i in range(0, len(ch_items), DEXSCREENER_BATCH_SIZE):
            chunks.append(ch_items[i : i + DEXSCREENER_BATCH_SIZE])

    dex_pools: Dict[Tuple[str, str], dict] = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=12) as ex:
        futs = [ex.submit(_fetch_dex_chunk, ch, min_liquidity_usd) for ch in chunks]
        for fut in concurrent.futures.as_completed(futs):
            dex_pools.update(fut.result())

    # Build (symbol, chain, cex_exchange) opportunities across all 8 exchanges
    dex_opps: List[DexCexOpportunity] = []
    dex_quote_lookup: Dict[int, Tuple[CexQuote, str]] = {}
    tr_dex_pool_count = 0

    for sym, chain, contract, _vol in selected:
        pool = dex_pools.get((chain.lower(), contract.lower()))
        if not pool:
            continue
        dex_p = pool["price_usd"]
        liq = pool["liquidity_usd"]
        vol24_dex = pool["vol24h_usd"]

        dex_slip_pct = (trade_size_usd / max(liq * 0.5, 1.0)) * 100.0
        gas_pct = (CHAIN_GAS_USD.get(chain, 0.25) / max(trade_size_usd, 1.0)) * 100.0

        ex_quotes = snap.quotes.get(sym, {})
        if any(ex.startswith("btcturk") for ex in ex_quotes):
            tr_dex_pool_count += 1

        for ex_name, q in ex_quotes.items():
            is_tr = ex_name.startswith("btcturk")
            ex_min_vol = min(15_000.0, min_cex_vol_usd) if is_tr else min_cex_vol_usd
            if q.vol24h_usd < ex_min_vol or q.bid <= 0 or q.ask <= 0:
                continue

            cex_fee = CEX_TAKER_FEE_PCT.get(ex_name, 0.10)
            gross_d2c = (q.bid - dex_p) / dex_p * 100.0
            gross_c2d = (dex_p - q.ask) / q.ask * 100.0

            if gross_d2c >= gross_c2d:
                direction = "DEX -> CEX"
                gross = gross_d2c
                cex_ref = q.bid
                book_side = "bid"
            else:
                direction = "CEX -> DEX"
                gross = gross_c2d
                cex_ref = q.ask
                book_side = "ask"

            # Allow real >=10%..500% bug/dislocation spreads; block extreme decimal-mismatch garbage (>max_spread_pct)
            if gross > max_spread_pct:
                continue

            t_status, wd_fee_tokens, warn = _evaluate_transfer_status(snap, ex_name, sym, chain, direction)
            if t_status == "SUSPENDED_TRAP":
                traps_blocked += 1
                if hide_suspended:
                    continue

            wd_fee_pct = ((wd_fee_tokens * cex_ref) / max(trade_size_usd, 1.0)) * 100.0 if direction == "CEX -> DEX" else 0.0
            total_fee_pct = dex_swap_fee_pct + cex_fee + gas_pct + wd_fee_pct
            net_pct = gross - dex_slip_pct - total_fee_pct
            net_usd = trade_size_usd * (net_pct / 100.0)

            if only_profitable:
                if not _passes_min_net(net_pct, effective_min_net) or net_usd <= 0.0:
                    continue
            elif net_pct < (-0.65 if is_tr else -0.20) and t_status != "SUSPENDED_TRAP":
                continue

            score, grade = _score_and_grade(
                net_pct, t_status, False, True, 0.0, trade_size_usd, liq, chain
            )
            opp = DexCexOpportunity(
                symbol=sym,
                chain=chain,
                dex_id=pool["dex_id"],
                cex_exchange=ex_name,
                direction=direction,
                dex_price=dex_p,
                cex_price=cex_ref,
                gross_spread_pct=gross,
                dex_slippage_pct=dex_slip_pct,
                cex_slippage_pct=0.0,
                total_fee_pct=total_fee_pct,
                net_spread_pct=net_pct,
                net_profit_usd=net_usd,
                trade_size_usd=trade_size_usd,
                pool_liquidity_usd=liq,
                pool_vol24h_usd=vol24_dex,
                cex_vol24h_usd=q.vol24h_usd,
                book_verified=False,
                book_depth_usd=0.0,
                book_sufficient=True,
                contract=contract,
                transfer_status=t_status,
                score=score,
                grade=grade,
                dex_url=pool["url"],
                cex_url=q.url,
                warning=warn,
            )
            dex_quote_lookup[id(opp)] = (q, book_side)
            dex_opps.append(opp)

    # 2. Cross-CEX Arbitrage Scan across all 8 exchanges
    cex_opps: List[CexCexOpportunity] = []
    cex_quote_lookup: Dict[int, Tuple[CexQuote, CexQuote, float]] = {}

    for sym, ex_map in snap.quotes.items():
        if sym in SKIP_SYMBOLS or len(ex_map) < 2:
            continue
        valid_ex = [
            q
            for q in ex_map.values()
            if q.vol24h_usd >= (min(15_000.0, min_cex_vol_usd) if q.exchange.startswith("btcturk") else min_cex_vol_usd)
            and q.bid > 0
            and q.ask > 0
        ]
        if len(valid_ex) < 2:
            continue

        # Emit best global cross-CEX pair AND best BtcTurk cross-CEX pair if present
        pairs_to_check: List[Tuple[CexQuote, CexQuote, float]] = []
        best_global: Optional[Tuple[CexQuote, CexQuote, float]] = None
        best_tr: Optional[Tuple[CexQuote, CexQuote, float]] = None

        for q_buy in valid_ex:
            for q_sell in valid_ex:
                if q_buy.exchange == q_sell.exchange:
                    continue
                if q_buy.exchange.startswith("btcturk") and q_sell.exchange.startswith("btcturk"):
                    continue
                g_val = (q_sell.bid - q_buy.ask) / q_buy.ask * 100.0
                if g_val > max_spread_pct:
                    continue
                if best_global is None or g_val > best_global[2]:
                    best_global = (q_buy, q_sell, g_val)
                involves_tr = q_buy.exchange.startswith("btcturk") or q_sell.exchange.startswith("btcturk")
                if involves_tr and (best_tr is None or g_val > best_tr[2]):
                    best_tr = (q_buy, q_sell, g_val)

        min_gross_gate = max(0.25, effective_min_net)
        if best_global and best_global[2] >= min_gross_gate:
            pairs_to_check.append(best_global)
        if best_tr and best_tr[2] >= min_gross_gate:
            if not best_global or (best_tr[0].exchange, best_tr[1].exchange) != (best_global[0].exchange, best_global[1].exchange):
                pairs_to_check.append(best_tr)

        for best_buy, best_sell, gross in pairs_to_check:
            buy_fee = CEX_TAKER_FEE_PCT.get(best_buy.exchange, 0.10)
            sell_fee = CEX_TAKER_FEE_PCT.get(best_sell.exchange, 0.10)
            sym_chains = list(snap.contracts.get(sym, {}).keys())
            buy_reg = snap.exchange_chain_status.get(best_buy.exchange)
            sell_reg = snap.exchange_chain_status.get(best_sell.exchange)
            buy_st_map = buy_reg.get(sym, {}) if buy_reg is not None else {}
            sell_st_map = sell_reg.get(sym, {}) if sell_reg is not None else {}

            t_status = "VERIFY_ON_EXCHANGE"
            warn = ""
            wd_fee_pct = 0.05

            if buy_reg is not None or sell_reg is not None:
                common_keys = (
                    (set(buy_st_map.keys()) & set(sell_st_map.keys()))
                    if (buy_reg is not None and sell_reg is not None)
                    else (set(buy_st_map.keys()) | set(sell_st_map.keys()))
                )
                any_open = False
                for ch in common_keys:
                    b_ok = buy_st_map[ch][1] if buy_reg is not None else True
                    s_ok = sell_st_map[ch][0] if sell_reg is not None else True
                    if b_ok and s_ok:
                        any_open = True
                        if ch in buy_st_map and buy_st_map[ch][2] > 0:
                            wd_fee_pct = min(
                                wd_fee_pct,
                                (buy_st_map[ch][2] * best_buy.ask) / max(trade_size_usd, 1.0) * 100.0,
                            )
                if not any_open:
                    t_status = "SUSPENDED_TRAP"
                    warn = "Ortak acik yatirma/cekme agi yok (TUZAK!)"
                elif buy_reg is not None and sell_reg is not None:
                    t_status = "OPEN_VERIFIED"

            if t_status == "SUSPENDED_TRAP":
                traps_blocked += 1
                if hide_suspended:
                    continue

            total_fee_pct = buy_fee + sell_fee + wd_fee_pct
            net_pct = gross - total_fee_pct
            net_usd = trade_size_usd * (net_pct / 100.0)

            if only_profitable:
                if not _passes_min_net(net_pct, effective_min_net) or net_usd <= 0.0:
                    continue
            elif net_pct < 0.0 and t_status != "SUSPENDED_TRAP":
                continue

            if t_status != "OPEN_VERIFIED" and net_pct >= 10.0 and not warn:
                warn = "Yuksek makas: iki borsada ayni kontrat/token oldugunu ve yatirma-cekmenin acik oldugunu dogrula."

            score, grade = _score_and_grade(net_pct, t_status, False, True, 0.0, trade_size_usd)
            opp = CexCexOpportunity(
                symbol=sym,
                buy_exchange=best_buy.exchange,
                sell_exchange=best_sell.exchange,
                buy_ask=best_buy.ask,
                sell_bid=best_sell.bid,
                gross_spread_pct=gross,
                book_slippage_pct=0.0,
                net_spread_pct=net_pct,
                net_profit_usd=net_usd,
                trade_size_usd=trade_size_usd,
                min_vol24h_usd=min(best_buy.vol24h_usd, best_sell.vol24h_usd),
                book_verified=False,
                min_book_depth_usd=0.0,
                book_sufficient=True,
                common_chains=sym_chains[:5],
                transfer_status=t_status,
                score=score,
                grade=grade,
                buy_url=best_buy.url,
                sell_url=best_sell.url,
                warning=warn,
                total_fee_pct=total_fee_pct,
            )
            cex_quote_lookup[id(opp)] = (best_buy, best_sell, wd_fee_pct)
            cex_opps.append(opp)

    # 3. LIVE LEVEL-2 ORDERBOOK VWAP VERIFICATION on top candidates
    dex_opps.sort(key=lambda o: (o.transfer_status == "OPEN_VERIFIED", o.net_spread_pct), reverse=True)
    cex_opps.sort(key=lambda o: (o.transfer_status == "OPEN_VERIFIED", o.net_spread_pct), reverse=True)

    if verify_top_books > 0:
        ob_reqs: List[Tuple[str, CexQuote, str]] = []
        top_dex_verify = dex_opps[: max(12, verify_top_books // 2)]
        tr_dex_verify = [o for o in dex_opps if o.cex_exchange.startswith("btcturk")][:8]
        seen_ids: Set[int] = set()
        for o in top_dex_verify + tr_dex_verify:
            if id(o) in seen_ids or o.transfer_status == "SUSPENDED_TRAP":
                continue
            seen_ids.add(id(o))
            q, side = dex_quote_lookup[id(o)]
            ob_reqs.append((f"d:{q.exchange}:{q.raw_pair}:{side}", q, side))

        top_cex_verify = cex_opps[: max(12, verify_top_books // 2)]
        tr_cex_verify = [
            o for o in cex_opps if o.buy_exchange.startswith("btcturk") or o.sell_exchange.startswith("btcturk")
        ][:8]
        for o in top_cex_verify + tr_cex_verify:
            if id(o) in seen_ids or o.transfer_status == "SUSPENDED_TRAP":
                continue
            seen_ids.add(id(o))
            qb, qs, _wd = cex_quote_lookup[id(o)]
            ob_reqs.append((f"c:{qb.exchange}:{qb.raw_pair}:ask", qb, "ask"))
            ob_reqs.append((f"c:{qs.exchange}:{qs.raw_pair}:bid", qs, "bid"))

        depth_results: Dict[str, DepthCheck] = verify_orderbooks_batch(ob_reqs, trade_size_usd, snap)

        # Apply exact L2 VWAP to DEX<->CEX opps
        for o in dex_opps:
            q, side = dex_quote_lookup[id(o)]
            dc = depth_results.get(f"d:{q.exchange}:{q.raw_pair}:{side}")
            if not dc:
                continue
            o.book_verified = True
            o.book_depth_usd = dc.depth_usd_150bp
            o.book_sufficient = dc.sufficient
            o.cex_slippage_pct = dc.book_slippage_pct
            o.cex_price = dc.vwap_price
            if o.direction == "DEX -> CEX":
                o.gross_spread_pct = (o.cex_price - o.dex_price) / o.dex_price * 100.0
            else:
                o.gross_spread_pct = (o.dex_price - o.cex_price) / o.cex_price * 100.0
            o.net_spread_pct = o.gross_spread_pct - o.dex_slippage_pct - o.total_fee_pct
            fillable_usd = trade_size_usd if dc.sufficient else min(trade_size_usd, dc.depth_usd_150bp)
            o.net_profit_usd = fillable_usd * (o.net_spread_pct / 100.0)
            if not dc.sufficient:
                if o.net_spread_pct < 10.0 or dc.depth_usd_150bp < 50.0:
                    o.transfer_status = "THIN_BOOK"
                    o.warning = f"SIG DEFTER! Borsada ${trade_size_usd:.0f} karsilayacak derinlik yok (${dc.depth_usd_150bp:.0f})"
                    traps_blocked += 1
                else:
                    partial_note = f"Kismi L2 derinligi (~${dc.depth_usd_150bp:.0f} dolum)"
                    o.warning = f"{partial_note}. {o.warning}".strip() if o.warning else partial_note
            o.score, o.grade = _score_and_grade(
                o.net_spread_pct,
                o.transfer_status,
                o.book_verified,
                o.book_sufficient,
                o.book_depth_usd,
                trade_size_usd,
                o.pool_liquidity_usd,
                o.chain,
            )

        # Apply exact L2 VWAP to Cross-CEX opps
        for o in cex_opps:
            qb, qs, wd_fee_pct = cex_quote_lookup[id(o)]
            dc_buy = depth_results.get(f"c:{qb.exchange}:{qb.raw_pair}:ask")
            dc_sell = depth_results.get(f"c:{qs.exchange}:{qs.raw_pair}:bid")
            if not dc_buy and not dc_sell:
                continue
            o.book_verified = True
            depths = []
            slip_sum = 0.0
            suff = True
            if dc_buy:
                o.buy_ask = dc_buy.vwap_price
                depths.append(dc_buy.depth_usd_150bp)
                slip_sum += dc_buy.book_slippage_pct
                suff = suff and dc_buy.sufficient
            if dc_sell:
                o.sell_bid = dc_sell.vwap_price
                depths.append(dc_sell.depth_usd_150bp)
                slip_sum += dc_sell.book_slippage_pct
                suff = suff and dc_sell.sufficient
            o.min_book_depth_usd = min(depths) if depths else 0.0
            o.book_slippage_pct = slip_sum
            o.book_sufficient = suff
            o.gross_spread_pct = (o.sell_bid - o.buy_ask) / o.buy_ask * 100.0
            buy_fee = CEX_TAKER_FEE_PCT.get(o.buy_exchange, 0.10)
            sell_fee = CEX_TAKER_FEE_PCT.get(o.sell_exchange, 0.10)
            o.total_fee_pct = buy_fee + sell_fee + wd_fee_pct
            o.net_spread_pct = o.gross_spread_pct - o.total_fee_pct
            fillable_usd = trade_size_usd if suff else min(trade_size_usd, o.min_book_depth_usd)
            o.net_profit_usd = fillable_usd * (o.net_spread_pct / 100.0)
            if not suff:
                if o.net_spread_pct < 10.0 or o.min_book_depth_usd < 50.0:
                    o.transfer_status = "THIN_BOOK"
                    o.warning = f"SIG DEFTER! ${trade_size_usd:.0f} icin emir defteri yetersiz (${o.min_book_depth_usd:.0f})"
                    traps_blocked += 1
                else:
                    partial_note = f"Kismi L2 derinligi (~${o.min_book_depth_usd:.0f} dolum)"
                    o.warning = f"{partial_note}. {o.warning}".strip() if o.warning else partial_note
            o.score, o.grade = _score_and_grade(
                o.net_spread_pct,
                o.transfer_status,
                o.book_verified,
                o.book_sufficient,
                o.min_book_depth_usd,
                trade_size_usd,
            )

    if hide_suspended:
        dex_opps = [o for o in dex_opps if o.transfer_status not in ("SUSPENDED_TRAP", "THIN_BOOK") and o.grade != "TUZAK"]
        cex_opps = [o for o in cex_opps if o.transfer_status not in ("SUSPENDED_TRAP", "THIN_BOOK") and o.grade != "TUZAK"]

    if only_profitable:
        dex_opps = [o for o in dex_opps if _passes_min_net(o.net_spread_pct, effective_min_net) and o.net_profit_usd > 0.0]
        cex_opps = [o for o in cex_opps if _passes_min_net(o.net_spread_pct, effective_min_net) and o.net_profit_usd > 0.0]

    # Final rank: verified open anomalies first, then highest Net %
    dex_opps.sort(key=lambda o: (o.grade != "TUZAK", o.transfer_status == "OPEN_VERIFIED", o.net_spread_pct), reverse=True)
    cex_opps.sort(key=lambda o: (o.grade != "TUZAK", o.transfer_status == "OPEN_VERIFIED", o.net_spread_pct), reverse=True)

    verified_open = sum(1 for o in dex_opps if o.transfer_status == "OPEN_VERIFIED" and o.net_spread_pct > 0) + sum(
        1 for o in cex_opps if o.transfer_status == "OPEN_VERIFIED" and o.net_spread_pct > 0
    )

    pools_by_chain: Dict[str, int] = {}
    for ch, _addr in dex_pools.keys():
        pools_by_chain[ch] = pools_by_chain.get(ch, 0) + 1

    meta = {
        "elapsed_sec": time.time() - t0,
        "timestamp": time.strftime("%H:%M:%S"),
        "exchanges_active": 8,
        "cex_symbols_loaded": len(snap.quotes),
        "verified_contracts_total": sum(len(v) for v in snap.contracts.values()),
        "contracts_scanned": len(selected),
        "dex_pools_matched": len(dex_pools),
        "dex_pools_by_chain": pools_by_chain,
        "tr_dex_pools_matched": tr_dex_pool_count,
        "profitable_count": len(dex_opps) + len(cex_opps),
        "verified_open_count": verified_open,
        "traps_flagged": traps_blocked,
        "usdt_try_rates": {k: {"bid": v[0], "ask": v[1]} for k, v in snap.usdt_try_rates.items()},
        "errors": snap.errors,
    }
    return dex_opps, cex_opps, meta
