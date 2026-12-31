"""CLI runner for Pro Multi-Chain DEX Pool <-> 8-CEX & Cross-CEX Arbitrage Scanner (v3.0).

Lists ONLY genuinely profitable opportunities (net spread > 0, traps & thin books excluded).

Usage:
  python cli.py --trade-size 500 --min-liq 100000
  python cli.py --only-btcturk --watch 25
  python cli.py --min-net 0.25 --watch 25 --alert-pct 0.60
"""

from __future__ import annotations

import argparse
import time

from src.alerts import TelegramNotifier
from src.dex_cex_engine import scan_all_arbitrage


def status_badge(code: str) -> str:
    if code == "OPEN_VERIFIED":
        return "ACIK (OK)"
    if code == "SUSPENDED_TRAP":
        return "KAPALI (TUZAK)"
    if code == "THIN_BOOK":
        return "SIG DEFTER"
    return "KONTROL ET"


def short_ex(name: str) -> str:
    mapping = {
        "btcturk": "btctrk",
        "btcturk_try": "btctrk(T)",
        "binance": "binance",
        "bybit": "bybit",
        "okx": "okx",
        "gate": "gate",
        "kucoin": "kucoin",
        "bitget": "bitget",
        "mexc": "mexc",
    }
    return mapping.get(name, name[:7])


def run_once(args: argparse.Namespace, notifier: TelegramNotifier) -> None:
    chains = [c.strip().lower() for c in args.chains.split(",") if c.strip()]
    min_net = max(0.0, float(args.min_net))
    dex_opps, cex_opps, meta = scan_all_arbitrage(
        chains=chains,
        max_contracts=args.contracts,
        trade_size_usd=args.trade_size,
        min_liquidity_usd=args.min_liq,
        min_cex_vol_usd=args.min_vol,
        hide_suspended=True,
        only_profitable=True,
        min_net_pct=min_net,
        max_spread_pct=args.max_spread,
    )

    if args.only_btcturk:
        dex_opps = [o for o in dex_opps if o.cex_exchange.startswith("btcturk")]
        cex_opps = [o for o in cex_opps if o.buy_exchange.startswith("btcturk") or o.sell_exchange.startswith("btcturk")]

    rates = meta.get("usdt_try_rates", {})
    rate_str = " | ".join(f"{k.upper()}: {v['bid']:.3f}/{v['ask']:.3f}" for k, v in rates.items())

    print("==============================================================================================================")
    print(
        f"  ARB TERMINAL v3.0 [{meta['timestamp']}] | Sure: {meta['elapsed_sec']:.1f}s | "
        f"Islem: ${args.trade_size:.0f} | Karli Firsat: {len(dex_opps) + len(cex_opps)}"
    )
    print(
        f"  8 Borsa (Binance/Bybit/OKX/Gate/KuCoin/Bitget/MEXC/BtcTurk): {meta['cex_symbols_loaded']} coin | "
        f"Havuz: {meta['dex_pools_matched']} | Elenen Tuzak: {meta.get('traps_flagged', 0)}"
    )
    if rate_str:
        print(f"  Canli USDT/TRY -> {rate_str}")
    print("==============================================================================================================")

    print("\n--- 1. DEX HAVUZU <-> BORSA (SADECE NET KARLI FIRSATLAR) ---")
    h1 = (
        f"  {'Not':<4s} | {'Token (Ag)':<15s} | {'Yon':<20s} | {'DEX ($)':>9s} | {'CEX ($)':>9s} | "
        f"{'Brut':>7s} | {'Net %':>7s} | {'Net $':>7s} | {'L2 Defter':>10s} | {'Havuz':>8s} | {'Transfer':<11s}"
    )
    print(h1)
    print("  " + "-" * (len(h1) - 2))
    shown_dex = dex_opps[:15]
    if not shown_dex:
        print("  Su an filtre kriterlerine uyan net karli DEX <-> Borsa firsati yok.")
    else:
        for o in shown_dex:
            pair_lbl = f"{o.symbol} ({o.chain[:3].upper()})"
            ex_lbl = short_ex(o.cex_exchange)
            dir_lbl = f"{o.dex_id[:6]}->{ex_lbl}" if o.direction == "DEX -> CEX" else f"{ex_lbl}->{o.dex_id[:6]}"
            depth_lbl = f"OK ${o.book_depth_usd/1000:.1f}k" if (o.book_verified and o.book_sufficient) else "-"
            print(
                f"  {o.grade:<4s} | {pair_lbl:<15s} | {dir_lbl:<20s} | {o.dex_price:>9.5f} | {o.cex_price:>9.5f} | "
                f"{o.gross_spread_pct:>+6.2f}% | {o.net_spread_pct:>+6.2f}% | {o.net_profit_usd:>+6.2f}$ | "
                f"{depth_lbl:>10s} | ${o.pool_liquidity_usd/1000:>6.0f}k | {status_badge(o.transfer_status):<11s}"
            )
            if o.net_spread_pct >= args.alert_pct:
                notifier.send_once(
                    f"dex:{o.symbol}:{o.chain}:{o.cex_exchange}",
                    f"[{o.grade}] DEX<->CEX {o.symbol} ({o.chain.upper()}) {dir_lbl}\n"
                    f"Net: +{o.net_spread_pct:.2f}% (+${o.net_profit_usd:.2f}) | Havuz: ${o.pool_liquidity_usd:,.0f}\n"
                    f"Transfer: {status_badge(o.transfer_status)}\n{o.dex_url}",
                )

    print("\n--- 2. BORSALAR ARASI (8 BORSA — SADECE NET KARLI FIRSATLAR) ---")
    h2 = (
        f"  {'Not':<4s} | {'Token':<10s} | {'Al -> Sat':<22s} | {'Alis ($)':>9s} | {'Satis ($)':>9s} | "
        f"{'Brut':>7s} | {'Net %':>7s} | {'Net $':>7s} | {'L2 Defter':>10s} | {'Transfer':<11s}"
    )
    print(h2)
    print("  " + "-" * (len(h2) - 2))
    shown_cex = cex_opps[:15]
    if not shown_cex:
        print("  Su an filtre kriterlerine uyan net karli Borsa <-> Borsa firsati yok.")
    else:
        for o in shown_cex:
            route = f"{short_ex(o.buy_exchange)} -> {short_ex(o.sell_exchange)}"
            depth_lbl = f"OK ${o.min_book_depth_usd/1000:.1f}k" if (o.book_verified and o.book_sufficient) else "-"
            print(
                f"  {o.grade:<4s} | {o.symbol:<10s} | {route:<22s} | {o.buy_ask:>9.5f} | {o.sell_bid:>9.5f} | "
                f"{o.gross_spread_pct:>+6.2f}% | {o.net_spread_pct:>+6.2f}% | {o.net_profit_usd:>+6.2f}$ | "
                f"{depth_lbl:>10s} | {status_badge(o.transfer_status):<11s}"
            )
            if o.net_spread_pct >= args.alert_pct:
                notifier.send_once(
                    f"cex:{o.symbol}:{o.buy_exchange}:{o.sell_exchange}",
                    f"[{o.grade}] CEX<->CEX {o.symbol}: {route}\n"
                    f"Net: +{o.net_spread_pct:.2f}% (+${o.net_profit_usd:.2f})",
                )
    print()


def main() -> None:
    parser = argparse.ArgumentParser(description="Pro Multi-Chain DEX Pool <-> 8-CEX >=10% Anomaly Arbitrage Scanner v3.1")
    parser.add_argument("--chains", default="solana,bsc,base,arbitrum,polygon,avalanche,ethereum")
    parser.add_argument("--contracts", type=int, default=900)
    parser.add_argument("--trade-size", type=float, default=500.0)
    parser.add_argument("--min-liq", type=float, default=15000.0)
    parser.add_argument("--min-vol", type=float, default=10000.0)
    parser.add_argument("--min-net", type=float, default=10.0, help="Minimum net profit %% (default: 10.0)")
    parser.add_argument("--max-spread", type=float, default=500.0, help="Max gross spread %% cap (default: 500.0)")
    parser.add_argument("--alert-pct", type=float, default=10.0)
    parser.add_argument("--only-btcturk", action="store_true", help="Only BtcTurk opportunities")
    parser.add_argument("--watch", type=int, default=0)
    args = parser.parse_args()

    notifier = TelegramNotifier()
    while True:
        run_once(args, notifier)
        if args.watch <= 0:
            break
        time.sleep(args.watch)


if __name__ == "__main__":
    main()
