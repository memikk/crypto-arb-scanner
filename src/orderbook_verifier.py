"""Real-Time Level-2 Order Book VWAP & Depth Verifier across 8 CEXs.

Instead of trusting thin $10 top-of-book quotes, fetches real Level-2 depth
for top candidate arbitrage opportunities in parallel and computes:
  - Exact executable VWAP price for `trade_size_usd` (e.g. $500)
  - Total USD liquidity available within 1.5% of best bid/ask
  - Real CEX order-book slippage %
  - Flags thin-book traps ("THIN_BOOK") when available depth < trade_size_usd!
"""

from __future__ import annotations

import concurrent.futures
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

from src.cex_feeds import CexQuote, MarketSnapshot, http_json


@dataclass
class DepthCheck:
    verified: bool
    vwap_price: float        # Effective USD VWAP for target trade_size_usd
    top_price: float         # Top-of-book USD price
    book_slippage_pct: float # Slippage vs top-of-book (%)
    depth_usd_150bp: float   # Available USD depth within 1.5% of best price
    sufficient: bool         # True if orderbook can fill full trade_size_usd


def _compute_vwap(
    levels: Sequence[Tuple[float, float]],
    trade_size_usd: float,
    side: str,
) -> Optional[DepthCheck]:
    """Compute VWAP from sorted (price_usd, qty_base) levels."""
    clean = [(p, q) for p, q in levels if p > 0 and q > 0]
    if not clean:
        return None
    clean.sort(key=lambda x: x[0], reverse=(side == "bid"))
    top_p = clean[0][0]
    band_limit = top_p * (0.985 if side == "bid" else 1.015)

    depth_150bp = 0.0
    for p, q in clean:
        if (side == "bid" and p >= band_limit) or (side == "ask" and p <= band_limit):
            depth_150bp += p * q

    rem_usd = trade_size_usd
    total_qty = 0.0
    total_usd = 0.0
    for p, q in clean:
        lvl_usd = p * q
        take_usd = min(lvl_usd, rem_usd)
        total_qty += take_usd / p
        total_usd += take_usd
        rem_usd -= take_usd
        if rem_usd <= 1e-6:
            break

    sufficient = rem_usd <= trade_size_usd * 0.01 and total_qty > 0
    if total_qty <= 0:
        return None
    vwap = total_usd / total_qty
    slip = abs(vwap - top_p) / top_p * 100.0
    return DepthCheck(
        verified=True,
        vwap_price=vwap,
        top_price=top_p,
        book_slippage_pct=slip,
        depth_usd_150bp=depth_150bp,
        sufficient=sufficient,
    )


def fetch_single_orderbook_vwap(
    quote: CexQuote,
    side: str,  # "bid" (when selling on CEX) or "ask" (when buying on CEX)
    trade_size_usd: float,
    snap: MarketSnapshot,
) -> Optional[DepthCheck]:
    ex = quote.exchange
    pair = quote.raw_pair
    if not pair:
        return None

    levels: List[Tuple[float, float]] = []
    try:
        if ex == "binance":
            d = http_json(f"https://api.binance.com/api/v3/depth?symbol={pair}&limit=20", timeout=6)
            raw = d.get("bids" if side == "bid" else "asks") or []
            levels = [(float(p), float(q)) for p, q in raw]
        elif ex == "bybit":
            d = http_json(f"https://api.bybit.com/v5/market/orderbook?category=spot&symbol={pair}&limit=20", timeout=6)
            res = (d or {}).get("result") or {}
            raw = res.get("b" if side == "bid" else "a") or []
            levels = [(float(p), float(q)) for p, q in raw]
        elif ex == "okx":
            d = http_json(f"https://www.okx.com/api/v5/market/books?instId={pair}&sz=20", timeout=6)
            arr = (d or {}).get("data") or []
            if arr:
                raw = arr[0].get("bids" if side == "bid" else "asks") or []
                levels = [(float(row[0]), float(row[1])) for row in raw]
        elif ex == "gate":
            d = http_json(f"https://api.gateio.ws/api/v4/spot/order_book?currency_pair={pair}&limit=20", timeout=6)
            raw = d.get("bids" if side == "bid" else "asks") or []
            levels = [(float(p), float(q)) for p, q in raw]
        elif ex == "kucoin":
            d = http_json(f"https://api.kucoin.com/api/v1/market/orderbook/level2_20?symbol={pair}", timeout=6)
            res = (d or {}).get("data") or {}
            raw = res.get("bids" if side == "bid" else "asks") or []
            levels = [(float(p), float(q)) for p, q in raw]
        elif ex == "bitget":
            d = http_json(f"https://api.bitget.com/api/v2/spot/market/orderbook?symbol={pair}&limit=20", timeout=6)
            res = (d or {}).get("data") or {}
            raw = res.get("bids" if side == "bid" else "asks") or []
            levels = [(float(p), float(q)) for p, q in raw]
        elif ex == "mexc":
            d = http_json(f"https://api.mexc.com/api/v3/depth?symbol={pair}&limit=20", timeout=6)
            raw = d.get("bids" if side == "bid" else "asks") or []
            levels = [(float(p), float(q)) for p, q in raw]
        elif ex in ("btcturk", "btcturk_try"):
            d = http_json(f"https://api.btcturk.com/api/v2/orderbook?pairSymbol={pair}", timeout=6)
            res = (d or {}).get("data") or {}
            raw = res.get("bids" if side == "bid" else "asks") or []
            if ex == "btcturk_try":
                u_bid, u_ask = snap.usdt_try_rates.get("btcturk", (0.0, 0.0))
                div = u_ask if side == "bid" else u_bid
                if div > 0:
                    levels = [(float(p) / div, float(q)) for p, q in raw]
            else:
                levels = [(float(p), float(q)) for p, q in raw]
        else:
            # Paribu doesn't expose public L2 orderbook without auth; skip gracefully
            return None
    except Exception:
        return None

    return _compute_vwap(levels, trade_size_usd, side)


def verify_orderbooks_batch(
    requests: Sequence[Tuple[str, CexQuote, str]],  # (key, quote, side)
    trade_size_usd: float,
    snap: MarketSnapshot,
) -> Dict[str, DepthCheck]:
    """Fetch Level-2 orderbooks concurrently for top candidate legs."""
    out: Dict[str, DepthCheck] = {}
    unique: Dict[str, Tuple[CexQuote, str]] = {}
    for key, q, side in requests:
        if key not in unique:
            unique[key] = (q, side)

    if not unique:
        return out

    with concurrent.futures.ThreadPoolExecutor(max_workers=10) as ex:
        futs = {
            ex.submit(fetch_single_orderbook_vwap, q, side, trade_size_usd, snap): key
            for key, (q, side) in unique.items()
        }
        for fut in concurrent.futures.as_completed(futs):
            key = futs[fut]
            res = fut.result()
            if res is not None:
                out[key] = res
    return out
