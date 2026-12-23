"""Polymarket Live Order-Book Arbitrage & Logical Contradiction Scanner.

Uses ONLY official public read-only APIs:
  - Gamma API: https://gamma-api.polymarket.com/events
  - CLOB API : https://clob.polymarket.com/books (batch live order books)

Detects 3 exact mathematical arbitrage structures using executable VWAP depth:
  1. Binary Complement Arb     : VWAP_ask(YES) + VWAP_ask(NO) < $1.00
  2. Multi-Outcome NegRisk Arb :
       - Long-All-YES          : sum(VWAP_ask(YES_i)) < $1.00
       - Split-and-Sell-All    : sum(VWAP_bid(YES_i)) > $1.00
  3. Logical Threshold Ladder  : If event B implies event A (e.g. BTC hits $120k => hits $100k),
       VWAP_ask(YES_A) + VWAP_ask(NO_B) < $1.00 guarantees >= $1.00 payout (and $2.00 in the middle!).
"""

from __future__ import annotations

import argparse
import json
import re
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Dict, List, Optional, Sequence, Tuple


GAMMA_EVENTS_URL = "https://gamma-api.polymarket.com/events"
CLOB_BOOKS_URL = "https://clob.polymarket.com/books"
USER_AGENT = "Mozilla/5.0 (compatible; ArbScanner/1.0)"


def http_json(url: str, payload: Optional[object] = None, timeout: int = 12) -> object:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"User-Agent": USER_AGENT}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def fetch_active_events(limit: int = 120) -> List[dict]:
    events: List[dict] = []
    batch = 50
    for offset in range(0, limit, batch):
        sz = min(batch, limit - offset)
        qs = urllib.parse.urlencode(
            {
                "active": "true",
                "closed": "false",
                "limit": str(sz),
                "offset": str(offset),
                "order": "volume24hr",
                "ascending": "false",
            }
        )
        chunk = http_json(f"{GAMMA_EVENTS_URL}?{qs}")
        if not isinstance(chunk, list) or not chunk:
            break
        events.extend(chunk)
        if len(chunk) < sz:
            break
    return events


def fetch_books_batch(token_ids: Sequence[str], chunk_size: int = 80) -> Dict[str, dict]:
    """Fetch live CLOB order books in batches, returning {token_id: book}."""
    books: Dict[str, dict] = {}
    unique_ids = list(dict.fromkeys(token_ids))
    for i in range(0, len(unique_ids), chunk_size):
        chunk = unique_ids[i : i + chunk_size]
        try:
            resp = http_json(CLOB_BOOKS_URL, payload=[{"token_id": tid} for tid in chunk])
            if isinstance(resp, list):
                for b in resp:
                    aid = b.get("asset_id")
                    if aid:
                        books[aid] = b
        except Exception:
            # Fallback: skip broken chunk cleanly
            continue
    return books


def vwap_for_shares(levels: Sequence[dict], shares_needed: float, side: str) -> Optional[float]:
    """Compute executable VWAP price per share for buying ('ask') or selling ('bid') `shares_needed`."""
    if not levels:
        return None
    parsed = [(float(lv["price"]), float(lv["size"])) for lv in levels if float(lv["size"]) > 0]
    if not parsed:
        return None
    parsed.sort(key=lambda x: x[0], reverse=(side == "bid"))

    filled = 0.0
    notional = 0.0
    for price, size in parsed:
        take = min(size, shares_needed - filled)
        notional += take * price
        filled += take
        if filled >= shares_needed - 1e-9:
            return notional / filled
    return None  # Insufficient depth


def days_until(iso_str: Optional[str]) -> Optional[float]:
    if not iso_str:
        return None
    try:
        dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
        delta = (dt - datetime.now(timezone.utc)).total_seconds() / 86400.0
        return max(0.25, delta)
    except Exception:
        return None


def annualized_apy(roi_frac: float, days: Optional[float]) -> Optional[float]:
    if days is None or days <= 0 or roi_frac <= 0:
        return None
    # Cap displayed APY cleanly for very short expiries
    simple_apy = roi_frac * (365.0 / days) * 100.0
    return min(simple_apy, 9999.0)


@dataclass
class ArbOpportunity:
    arb_type: str
    event_title: str
    slug: str
    detail: str
    cost: float
    guaranteed_payout: float
    edge_pct: float
    days_left: Optional[float]
    apy_pct: Optional[float]
    warning: str = ""


PRICE_RE = re.compile(
    r"(reach|hit|above|over|exceed|dip to|below|under|drop to)\s+\$?([\d,]+(?:\.\d+)?)\s*([kKmMbB])?",
    re.IGNORECASE,
)


def parse_price_threshold(question: str) -> Optional[Tuple[str, float]]:
    """Extract (direction_group, numeric_threshold) from price-ladder questions."""
    m = PRICE_RE.search(question)
    if not m:
        return None
    verb = m.group(1).lower()
    raw_num = float(m.group(2).replace(",", ""))
    suffix = (m.group(3) or "").lower()
    mult = {"k": 1e3, "m": 1e6, "b": 1e9}.get(suffix, 1.0)
    val = raw_num * mult
    direction = "UP" if verb in ("reach", "hit", "above", "over", "exceed") else "DOWN"
    return direction, val


def scan_polymarket(event_limit: int = 120, target_shares: float = 50.0, min_edge_pct: float = 0.20) -> Tuple[List[ArbOpportunity], dict]:
    t0 = time.time()
    events = fetch_active_events(limit=event_limit)

    # Collect open order-book-enabled binary markets
    event_open_mkts: List[Tuple[dict, List[dict]]] = []
    all_token_ids: List[str] = []

    for ev in events:
        open_mkts = []
        for m in ev.get("markets", []):
            if not (m.get("active") and not m.get("closed") and m.get("enableOrderBook")):
                continue
            try:
                tids = json.loads(m.get("clobTokenIds") or "[]")
                outcomes = json.loads(m.get("outcomes") or "[]")
            except Exception:
                continue
            if len(tids) == 2 and len(outcomes) == 2:
                m["_yes_id"] = tids[0]
                m["_no_id"] = tids[1]
                open_mkts.append(m)
                all_token_ids.extend(tids)
        if open_mkts:
            event_open_mkts.append((ev, open_mkts))

    books = fetch_books_batch(all_token_ids)
    opps: List[ArbOpportunity] = []

    binary_checked = 0
    negrisk_checked = 0
    ladder_pairs_checked = 0

    for ev, mkts in event_open_mkts:
        title = ev.get("title", "Untitled")
        slug = ev.get("slug", "")
        d_left = days_until(ev.get("endDate"))

        # 1. Binary Complement Arb: ask(YES) + ask(NO) < 1.00
        for m in mkts:
            binary_checked += 1
            b_yes = books.get(m["_yes_id"])
            b_no = books.get(m["_no_id"])
            if not b_yes or not b_no:
                continue
            ask_y = vwap_for_shares(b_yes.get("asks", []), target_shares, "ask")
            ask_n = vwap_for_shares(b_no.get("asks", []), target_shares, "ask")
            if ask_y is not None and ask_n is not None:
                cost = ask_y + ask_n
                edge = (1.0 - cost) / cost * 100.0 if cost > 0 else 0.0
                if edge >= min_edge_pct:
                    opps.append(
                        ArbOpportunity(
                            arb_type="BINARY_COMPLEMENT",
                            event_title=title,
                            slug=slug,
                            detail=f"{m.get('question','')} | YES ask={ask_y:.4f} + NO ask={ask_n:.4f}",
                            cost=cost,
                            guaranteed_payout=1.0,
                            edge_pct=edge,
                            days_left=d_left,
                            apy_pct=annualized_apy((1.0 - cost) / cost, d_left),
                        )
                    )

        # 2. Multi-Outcome NegRisk Complete-Set Arb
        if ev.get("negRisk") and len(mkts) >= 3:
            negrisk_checked += 1
            asks_y: List[float] = []
            bids_y: List[float] = []
            all_asks_ok = True
            all_bids_ok = True
            has_other = any("other" in (m.get("groupItemTitle") or m.get("question") or "").lower() for m in mkts)

            for m in mkts:
                b_yes = books.get(m["_yes_id"])
                if not b_yes:
                    all_asks_ok = False
                    all_bids_ok = False
                    break
                ay = vwap_for_shares(b_yes.get("asks", []), target_shares, "ask")
                by = vwap_for_shares(b_yes.get("bids", []), target_shares, "bid")
                if ay is None:
                    all_asks_ok = False
                else:
                    asks_y.append(ay)
                if by is None:
                    all_bids_ok = False
                else:
                    bids_y.append(by)

            # Long-all-YES (< $1.00)
            if all_asks_ok and len(asks_y) == len(mkts):
                total_ask = sum(asks_y)
                if total_ask < 1.0:
                    edge = (1.0 - total_ask) / total_ask * 100.0
                    if edge >= min_edge_pct:
                        warn = "" if has_other else "DIKKAT: 'Other' secenegi eksik olabilir — kurallari kontrol et!"
                        opps.append(
                            ArbOpportunity(
                                arb_type="NEGRISK_BUY_ALL_YES",
                                event_title=title,
                                slug=slug,
                                detail=f"{len(mkts)} secenek toplam YES ask = ${total_ask:.4f}",
                                cost=total_ask,
                                guaranteed_payout=1.0,
                                edge_pct=edge,
                                days_left=d_left,
                                apy_pct=annualized_apy((1.0 - total_ask) / total_ask, d_left),
                                warning=warn,
                            )
                        )

            # Split $1 -> Sell all YES into bids (> $1.00)
            if all_bids_ok and len(bids_y) == len(mkts):
                total_bid = sum(bids_y)
                if total_bid > 1.0:
                    edge = (total_bid - 1.0) * 100.0
                    if edge >= min_edge_pct:
                        opps.append(
                            ArbOpportunity(
                                arb_type="NEGRISK_SPLIT_SELL_ALL",
                                event_title=title,
                                slug=slug,
                                detail=f"$1 split -> {len(mkts)} secenek toplam YES bid = ${total_bid:.4f}",
                                cost=1.0,
                                guaranteed_payout=total_bid,
                                edge_pct=edge,
                                days_left=d_left,
                                apy_pct=annualized_apy(total_bid - 1.0, d_left),
                                warning="Split + tum YES bacaklarini aninda bid'e satma gerektirir (slipaj kontrolu).",
                            )
                        )

        # 3. Logical Price-Threshold Monotonicity Ladder (non-NegRisk events)
        if not ev.get("negRisk") and len(mkts) >= 2:
            parsed_groups: Dict[Tuple[str, str], List[Tuple[float, dict]]] = {}
            for m in mkts:
                res = parse_price_threshold(m.get("question", ""))
                if not res:
                    continue
                direction, val = res
                end_key = (m.get("endDate") or "")[:10]
                parsed_groups.setdefault((direction, end_key), []).append((val, m))

            for (direction, _end_key), items in parsed_groups.items():
                if len(items) < 2:
                    continue
                # Sort from EASIER to HARDER:
                # For UP ("reach $X"): lower X is easier (e.g. $90k easier than $100k)
                # For DOWN ("dip to $X"): higher X is easier (e.g. $80k easier than $60k)
                items.sort(key=lambda x: x[0], reverse=(direction == "DOWN"))

                for i in range(len(items)):
                    val_easy, m_easy = items[i]
                    b_easy_y = books.get(m_easy["_yes_id"])
                    if not b_easy_y:
                        continue
                    ask_easy_y = vwap_for_shares(b_easy_y.get("asks", []), target_shares, "ask")
                    if ask_easy_y is None:
                        continue

                    for j in range(i + 1, len(items)):
                        val_hard, m_hard = items[j]
                        if val_easy == val_hard:
                            continue
                        ladder_pairs_checked += 1
                        b_hard_n = books.get(m_hard["_no_id"])
                        if not b_hard_n:
                            continue
                        ask_hard_n = vwap_for_shares(b_hard_n.get("asks", []), target_shares, "ask")
                        if ask_hard_n is None:
                            continue

                        cost = ask_easy_y + ask_hard_n
                        if cost < 1.0:
                            edge = (1.0 - cost) / cost * 100.0
                            if edge >= min_edge_pct:
                                opps.append(
                                    ArbOpportunity(
                                        arb_type="LOGICAL_LADDER_ARB",
                                        event_title=title,
                                        slug=slug,
                                        detail=(
                                            f"YES({direction} {val_easy:g})@{ask_easy_y:.4f} + "
                                            f"NO({direction} {val_hard:g})@{ask_hard_n:.4f} | "
                                            f"Min odeme $1.00 (orta aralikta $2.00!)"
                                        ),
                                        cost=cost,
                                        guaranteed_payout=1.0,
                                        edge_pct=edge,
                                        days_left=d_left,
                                        apy_pct=annualized_apy((1.0 - cost) / cost, d_left),
                                    )
                                )

    opps.sort(key=lambda o: o.edge_pct, reverse=True)
    meta = {
        "elapsed_sec": time.time() - t0,
        "events_scanned": len(events),
        "books_loaded": len(books),
        "binary_checked": binary_checked,
        "negrisk_checked": negrisk_checked,
        "ladder_pairs_checked": ladder_pairs_checked,
        "target_shares": target_shares,
    }
    return opps, meta


def print_report(opps: Sequence[ArbOpportunity], meta: dict) -> None:
    print("==========================================================================")
    print("  POLYMARKET CANLI EMIR DEFTERI ARBITRAJ & MANTIK CELISKISI TARAYICISI")
    print("==========================================================================")
    print(
        f"  Taranan: {meta['events_scanned']} olay | {meta['binary_checked']} ikili pazar | "
        f"{meta['negrisk_checked']} NegRisk olay | {meta['ladder_pairs_checked']} mantik cifti"
    )
    print(
        f"  Canli CLOB defteri: {meta['books_loaded']} token | Hacim derinligi: {meta['target_shares']:.0f} hisse | "
        f"Sure: {meta['elapsed_sec']:.1f}s"
    )
    print("--------------------------------------------------------------------------")
    if not opps:
        print("  Su an secilen derinlik ve esik ustunde risksiz emir defteri arbitraji yok.")
        print("  (Ipucu: --min-edge 0.05 veya --shares 10 ile daha kucuk makaslari gorebilirsin.)")
    else:
        for idx, o in enumerate(opps[:15], 1):
            d_str = f"{o.days_left:.0f}g" if o.days_left is not None else "?"
            apy_str = f"%{o.apy_pct:.1f} APY" if o.apy_pct is not None else "-"
            print(f"  [{idx}] {o.arb_type} | Net Makas: +{o.edge_pct:.2f}% ({apy_str}, kalan ~{d_str})")
            print(f"      Olay  : {o.event_title}")
            print(f"      Detay : {o.detail} -> Maliyet ${o.cost:.4f} / Odeme ${o.guaranteed_payout:.4f}")
            print(f"      Link  : https://polymarket.com/event/{o.slug}")
            if o.warning:
                print(f"      UYARI : {o.warning}")
            print()
    print("==========================================================================")


def main() -> None:
    parser = argparse.ArgumentParser(description="Polymarket real order-book arbitrage scanner")
    parser.add_argument("--events", type=int, default=120, help="Number of active events to scan (default: 120)")
    parser.add_argument("--shares", type=float, default=50.0, help="Executable VWAP share depth (default: 50)")
    parser.add_argument("--min-edge", type=float, default=0.20, help="Minimum net edge %% to report (default: 0.20)")
    parser.add_argument("--watch", type=int, default=0, help="Loop every N seconds (0 = run once)")
    args = parser.parse_args()

    while True:
        opps, meta = scan_polymarket(
            event_limit=args.events,
            target_shares=args.shares,
            min_edge_pct=args.min_edge,
        )
        print_report(opps, meta)
        if args.watch <= 0:
            break
        time.sleep(args.watch)


if __name__ == "__main__":
    main()
