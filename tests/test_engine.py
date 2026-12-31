"""Unit tests for ARB TERMINAL v3.0 (no Paribu, strict profitable-only filtering)."""

from __future__ import annotations

import unittest
from unittest.mock import patch

from src.cex_feeds import CEX_TAKER_FEE_PCT, CexQuote, ChainStatus, MarketSnapshot
from src.dex_cex_engine import scan_all_arbitrage
from src.orderbook_verifier import DepthCheck


def _build_snapshot() -> MarketSnapshot:
    snap = MarketSnapshot()
    snap.usdt_try_rates = {"btcturk": (38.40, 38.45), "binance": (38.41, 38.44)}

    # Token A: Profitable DEX -> Binance AND profitable OKX -> Binance
    snap.quotes["SOL"] = {
        "binance": CexQuote(
            exchange="binance",
            symbol="SOL",
            bid=102.00,
            ask=102.10,
            bid_usd=50000,
            ask_usd=50000,
            vol24h_usd=50_000_000,
            url="https://binance.com/sol",
            raw_pair="SOLUSDT",
        ),
        "okx": CexQuote(
            exchange="okx",
            symbol="SOL",
            bid=100.00,
            ask=100.10,
            bid_usd=50000,
            ask_usd=50000,
            vol24h_usd=40_000_000,
            url="https://okx.com/sol",
            raw_pair="SOL-USDT",
        ),
        "btcturk": CexQuote(
            exchange="btcturk",
            symbol="SOL",
            bid=99.50,  # Unprofitable vs DEX @ 100.00
            ask=100.40,
            bid_usd=0,
            ask_usd=0,
            vol24h_usd=500_000,
            url="https://btcturk.com/sol",
            raw_pair="SOLUSDT",
        ),
    }

    # Token B: Looks profitable on top-of-book, but thin orderbook turns it into THIN_BOOK trap
    snap.quotes["THIN"] = {
        "gate": CexQuote(
            exchange="gate",
            symbol="THIN",
            bid=10.50,
            ask=10.55,
            bid_usd=0,
            ask_usd=0,
            vol24h_usd=1_000_000,
            url="https://gate.io/thin",
            raw_pair="THIN_USDT",
        ),
        "kucoin": CexQuote(
            exchange="kucoin",
            symbol="THIN",
            bid=9.95,
            ask=10.00,
            bid_usd=0,
            ask_usd=0,
            vol24h_usd=1_000_000,
            url="https://kucoin.com/thin",
            raw_pair="THIN-USDT",
        ),
    }

    # Token C: Deposit suspended trap on Gate
    snap.quotes["TRAP"] = {
        "gate": CexQuote(
            exchange="gate",
            symbol="TRAP",
            bid=2.20,
            ask=2.22,
            bid_usd=0,
            ask_usd=0,
            vol24h_usd=1_000_000,
            url="https://gate.io/trap",
            raw_pair="TRAP_USDT",
        ),
    }

    snap.contracts = {
        "SOL": {"solana": ChainStatus(chain="solana", contract="So11111111111111111111111111111111111111112")},
        "THIN": {"bsc": ChainStatus(chain="bsc", contract="0x1111111111111111111111111111111111111111")},
        "TRAP": {"bsc": ChainStatus(chain="bsc", contract="0x2222222222222222222222222222222222222222")},
    }
    snap.exchange_chain_status = {
        "gate": {
            "THIN": {"bsc": (True, True, 0.1)},
            "TRAP": {"bsc": (False, True, 0.1)},  # deposit suspended
        },
        "kucoin": {
            "THIN": {"bsc": (True, True, 0.1)},
        },
    }
    return snap


class ArbEngineTests(unittest.TestCase):
    def test_paribu_completely_removed(self) -> None:
        self.assertNotIn("paribu", CEX_TAKER_FEE_PCT)
        self.assertNotIn("paribu_try", CEX_TAKER_FEE_PCT)
        self.assertIn("btcturk", CEX_TAKER_FEE_PCT)
        self.assertIn("btcturk_try", CEX_TAKER_FEE_PCT)

    @patch("src.dex_cex_engine.verify_orderbooks_batch")
    @patch("src.dex_cex_engine._fetch_dex_chunk")
    def test_only_profitable_and_no_traps_returned(self, mock_dex, mock_ob) -> None:
        snap = _build_snapshot()

        def fake_dex(chunk, min_liq):
            out = {}
            for sym, chain, addr in chunk:
                key = (chain.lower(), addr.lower())
                if sym == "SOL":
                    out[key] = {"dex_id": "raydium", "price_usd": 100.00, "liquidity_usd": 2_000_000.0, "vol24h_usd": 5_000_000.0, "url": "https://dexscreener.com/sol"}
                elif sym == "THIN":
                    out[key] = {"dex_id": "pancakeswap", "price_usd": 10.00, "liquidity_usd": 500_000.0, "vol24h_usd": 800_000.0, "url": "https://dexscreener.com/thin"}
                elif sym == "TRAP":
                    out[key] = {"dex_id": "pancakeswap", "price_usd": 2.00, "liquidity_usd": 500_000.0, "vol24h_usd": 800_000.0, "url": "https://dexscreener.com/trap"}
            return out

        def fake_ob(reqs, trade_size, _snap):
            res = {}
            for key, q, _side in reqs:
                if q.symbol == "SOL":
                    price = q.bid if key.endswith(":bid") else q.ask
                    res[key] = DepthCheck(True, price, price, 0.02, 25_000.0, True)
                elif q.symbol == "THIN":
                    # Insufficient book depth -> must be filtered out as THIN_BOOK trap
                    res[key] = DepthCheck(True, 10.01, 10.50, 4.6, 80.0, False)
            return res

        mock_dex.side_effect = fake_dex
        mock_ob.side_effect = fake_ob

        dex_opps, cex_opps, meta = scan_all_arbitrage(
            trade_size_usd=500.0,
            only_profitable=True,
            hide_suspended=True,
            cached_snapshot=snap,
        )

        self.assertEqual(meta["exchanges_active"], 8)
        self.assertGreaterEqual(meta["traps_flagged"], 2)  # TRAP (suspended) + THIN (thin book)

        # Every returned DEX opportunity must be strictly profitable and non-trap
        self.assertTrue(len(dex_opps) >= 1)
        for o in dex_opps:
            self.assertGreater(o.net_spread_pct, 0.0)
            self.assertGreater(o.net_profit_usd, 0.0)
            self.assertNotEqual(o.grade, "TUZAK")
            self.assertNotIn(o.symbol, ("THIN", "TRAP"))
            self.assertFalse(o.cex_exchange.startswith("paribu"))

        # Unprofitable BtcTurk SOL row must NOT appear
        self.assertFalse(any(o.symbol == "SOL" and o.cex_exchange == "btcturk" for o in dex_opps))

        # Every returned CEX opportunity must be strictly profitable and non-trap
        self.assertTrue(len(cex_opps) >= 1)
        for o in cex_opps:
            self.assertGreater(o.net_spread_pct, 0.0)
            self.assertGreater(o.net_profit_usd, 0.0)
            self.assertNotEqual(o.grade, "TUZAK")
            self.assertNotEqual(o.symbol, "THIN")

    def test_balanced_multichain_selection_prevents_starvation(self) -> None:
        from src.cex_feeds import CHAIN_NORMALIZE, NATIVE_WRAPPED_CONTRACTS
        from src.dex_cex_engine import select_verified_contracts

        self.assertEqual(CHAIN_NORMALIZE["avax_c"], "avalanche")
        self.assertEqual(CHAIN_NORMALIZE["avaxc-chain"], "avalanche")
        self.assertIn("SOL", NATIVE_WRAPPED_CONTRACTS)
        self.assertIn("solana", NATIVE_WRAPPED_CONTRACTS["SOL"])

        # Create 20 huge-volume Ethereum tokens and 10 smaller-volume Solana tokens
        snap = MarketSnapshot()
        for i in range(20):
            sym = f"ETHTOK{i}"
            snap.quotes[sym] = {
                "binance": CexQuote("binance", sym, 1.0, 1.01, 0, 0, 10_000_000.0, "https://b", f"{sym}USDT")
            }
            snap.contracts[sym] = {"ethereum": ChainStatus("ethereum", f"0x{i:040x}")}
        for i in range(10):
            sym = f"SOLTOK{i}"
            snap.quotes[sym] = {
                "binance": CexQuote("binance", sym, 1.0, 1.01, 0, 0, 200_000.0, "https://b", f"{sym}USDT")
            }
            snap.contracts[sym] = {"solana": ChainStatus("solana", f"So111111111111111111111111111111111111111{i:02d}")}

        # With max_contracts=12 across ("solana", "ethereum"), Solana MUST get 6 slots (not starved!)
        chosen = select_verified_contracts(snap, chains=("solana", "ethereum"), max_contracts=12, min_cex_vol_usd=50_000.0)
        sol_count = sum(1 for c in chosen if c[1] == "solana")
        eth_count = sum(1 for c in chosen if c[1] == "ethereum")
        self.assertEqual(sol_count, 6)
        self.assertEqual(eth_count, 6)


if __name__ == "__main__":
    unittest.main()
