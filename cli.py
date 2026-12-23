"""CLI runner for Multi-Chain DEX Pool <-> 5-CEX & Cross-CEX Arbitrage Scanner.

Usage:
  python3 cli.py --trade-size 500 --min-liq 100000 --chains bsc,solana,base,arbitrum
  python3 cli.py --watch 25 --alert-pct 0.50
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
        return "KAPALI (TUZAK!)"
    return "KONTROL ET"


def run_once(args: argparse.Namespace, notifier: TelegramNotifier) -> None:
    chains = [c.strip().lower() for c in args.chains.split(",") if c.strip()]
    dex_opps, cex_opps, meta = scan_all_arbitrage(
        chains=chains,
        max_contracts=args.contracts,
        trade_size_usd=args.trade_size,
        min_liquidity_usd=args.min_liq,
        min_cex_vol_usd=args.min_vol,
        hide_suspended=args.hide_suspended,
    )

    if args.only_btcturk:
        dex_opps = [o for o in dex_opps if o.cex_exchange.startswith("btcturk")]
        cex_opps = [o for o in cex_opps if o.buy_exchange.startswith("btcturk") or o.sell_exchange.startswith("btcturk")]

    print("=================================================================================================")
    print(f"  CRYPTO ARB SCANNER [{meta['timestamp']}] | Sure: {meta['elapsed_sec']:.1f}s | Islem: ${args.trade_size:.0f}")
    print(
        f"  6 Borsa (Binance/Bybit/OKX/Gate/KuCoin/BtcTurk): {meta['cex_symbols_loaded']} coin | "
        f"Dogrulanmis Kontrat: {meta['verified_contracts_total']} (Taranan: {meta['contracts_scanned']} | Havuz: {meta['dex_pools_matched']})"
    )
    if meta["errors"]:
        print(f"  API Uyarilari: {', '.join(meta['errors'])}")
    print("=================================================================================================")

    print("\n--- 1. COKLU AG DEX HAVUZU <-> CEX FIRSATLARI (Slipaj + Komisyon + Gas Dusulmus) ---")
    h1 = (
        f"  {'Token (Ag)':<16s} | {'Yon':<21s} | {'DEX ($)':>10s} | {'CEX ($)':>10s} | "
        f"{'Brut':>7s} | {'Slip':>5s} | {'Net %':>7s} | {'Net $':>7s} | {'Likidite':>9s} | {'Transfer':<15s}"
    )
    print(h1)
    print("  " + "-" * (len(h1) - 2))
    shown_dex = [o for o in dex_opps if o.net_spread_pct >= args.min_net][:15]
    if not shown_dex:
        print(f"  Net >= {args.min_net:.2f}% ustunde DEX<->CEX firsati yok. En yuksek 5 makas:")
        shown_dex = dex_opps[:5]

    for o in shown_dex:
        pair_label = f"{o.symbol} ({o.chain[:3].upper()})"
        ex_lbl = "btctrk(TRY)" if o.cex_exchange == "btcturk_try" else ("btctrk" if o.cex_exchange == "btcturk" else o.cex_exchange[:6])
        dir_label = f"{o.dex_id[:6]}->{ex_lbl}" if o.direction == "DEX -> CEX" else f"{ex_lbl}->{o.dex_id[:6]}"
        print(
            f"  {pair_label:<16s} | {dir_label:<21s} | {o.dex_price:>10.5f} | {o.cex_price:>10.5f} | "
            f"{o.gross_spread_pct:>+6.2f}% | {o.slippage_pct:>4.2f}% | {o.net_spread_pct:>+6.2f}% | "
            f"{o.net_profit_usd:>+6.2f}$ | ${o.pool_liquidity_usd/1000:>7.0f}k | {status_badge(o.transfer_status):<15s}"
        )
        if o.net_spread_pct >= args.alert_pct and o.transfer_status != "SUSPENDED_TRAP":
            print(f"     DEX: {o.dex_url} | CEX: {o.cex_url}")
            notifier.send_once(
                f"dex:{o.symbol}:{o.chain}:{o.cex_exchange}",
                f"[DEX<->CEX ARB] {o.symbol} ({o.chain.upper()}) {o.direction} {o.cex_exchange.upper()}\n"
                f"DEX: ${o.dex_price:.5f} | CEX: ${o.cex_price:.5f}\n"
                f"Net: +{o.net_spread_pct:.2f}% (+${o.net_profit_usd:.2f} / ${o.trade_size_usd:.0f})\n"
                f"Likidite: ${o.pool_liquidity_usd:,.0f} | Transfer: {status_badge(o.transfer_status)}\n"
                f"{o.dex_url}",
            )

    print("\n--- 2. BORSALAR ARASI (BINANCE / BYBIT / OKX / GATE / KUCOIN / BTCTURK) FIRSATLARI ---")
    h2 = (
        f"  {'Token':<10s} | {'Al -> Sat':<22s} | {'Alis ($)':>10s} | {'Satis ($)':>10s} | "
        f"{'Brut':>7s} | {'Net %':>7s} | {'Net $':>7s} | {'Min 24s Vol':>11s} | {'Transfer':<15s}"
    )
    print(h2)
    print("  " + "-" * (len(h2) - 2))
    shown_cex = [o for o in cex_opps if o.net_spread_pct >= args.min_net][:12]
    if not shown_cex:
        shown_cex = cex_opps[:5]
    for o in shown_cex:
        b_lbl = "btctrk(T)" if o.buy_exchange == "btcturk_try" else ("btctrk" if o.buy_exchange == "btcturk" else o.buy_exchange[:5])
        s_lbl = "btctrk(T)" if o.sell_exchange == "btcturk_try" else ("btctrk" if o.sell_exchange == "btcturk" else o.sell_exchange[:5])
        route = f"{b_lbl} -> {s_lbl}"
        print(
            f"  {o.symbol:<10s} | {route:<22s} | {o.buy_ask:>10.5f} | {o.sell_bid:>10.5f} | "
            f"{o.gross_spread_pct:>+6.2f}% | {o.net_spread_pct:>+6.2f}% | {o.net_profit_usd:>+6.2f}$ | "
            f"${o.min_vol24h_usd/1e6:>9.2f}M | {status_badge(o.transfer_status):<15s}"
        )
        if o.net_spread_pct >= args.alert_pct and o.transfer_status != "SUSPENDED_TRAP":
            notifier.send_once(
                f"cex:{o.symbol}:{o.buy_exchange}:{o.sell_exchange}",
                f"[CEX<->CEX ARB] {o.symbol}: {o.buy_exchange.upper()} (${o.buy_ask:.5f}) -> {o.sell_exchange.upper()} (${o.sell_bid:.5f})\n"
                f"Net: +{o.net_spread_pct:.2f}% (+${o.net_profit_usd:.2f} / ${o.trade_size_usd:.0f})\n"
                f"Transfer: {status_badge(o.transfer_status)} | Ag: {', '.join(o.common_chains) or '?'}",
            )
    print()


def main() -> None:
    parser = argparse.ArgumentParser(description="Multi-Chain DEX Pool <-> 6-CEX Arbitrage Scanner")
    parser.add_argument("--chains", default="bsc,solana,base,arbitrum", help="Comma-separated chains (default: bsc,solana,base,arbitrum)")
    parser.add_argument("--contracts", type=int, default=90, help="Max verified contracts to scan per cycle (default: 90)")
    parser.add_argument("--trade-size", type=float, default=500.0, help="Trade size in USD for slippage & fee math (default: 500)")
    parser.add_argument("--min-liq", type=float, default=100000.0, help="Min DEX pool liquidity in USD (default: 100000)")
    parser.add_argument("--min-vol", type=float, default=500000.0, help="Min 24h CEX volume in USD (default: 500000)")
    parser.add_argument("--min-net", type=float, default=0.10, help="Min net %% to highlight (default: 0.10)")
    parser.add_argument("--alert-pct", type=float, default=0.60, help="Min net %% to send Telegram alert / print URLs (default: 0.60)")
    parser.add_argument("--hide-suspended", action="store_true", help="Hide pairs where deposit/withdraw is known suspended")
    parser.add_argument("--only-btcturk", action="store_true", help="Show only opportunities involving BtcTurk (USDT or TRY)")
    parser.add_argument("--watch", type=int, default=0, help="Repeat scan every N seconds (0 = run once)")
    args = parser.parse_args()

    notifier = TelegramNotifier()
    if notifier.enabled:
        print("[Telegram] Canli bildirimler AKTIF.")

    while True:
        run_once(args, notifier)
        if args.watch <= 0:
            break
        time.sleep(args.watch)


if __name__ == "__main__":
    main()
