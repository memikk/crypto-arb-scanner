"""ARB TERMINAL v3.0 — Profitable-Only Multi-Exchange Arbitrage Web Server.

Zero external dependencies (Pure Python 3 Stdlib).
Serves the clean frontend from ./web/ and runs the live 8-exchange + 7-chain
scanner with Level-2 orderbook VWAP verification in the background.

Run:
  python hud.py
Then open http://127.0.0.1:8765 in your browser.
"""

from __future__ import annotations

import argparse
import csv
import dataclasses
import io
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Dict, List

from src.alerts import TelegramNotifier
from src.dex_cex_engine import scan_all_arbitrage


WEB_DIR = Path(__file__).resolve().parent / "web"
STATIC_FILES = {
    "/": (WEB_DIR / "index.html", "text/html; charset=utf-8"),
    "/static/styles.css": (WEB_DIR / "styles.css", "text/css; charset=utf-8"),
    "/static/app.js": (WEB_DIR / "app.js", "application/javascript; charset=utf-8"),
}

STATE_LOCK = threading.Lock()
TRIGGER_EVENT = threading.Event()

CONFIG: Dict[str, object] = {
    "chains": ["solana", "bsc", "base", "arbitrum", "polygon", "avalanche", "ethereum"],
    "trade_size_usd": 500.0,
    "min_liquidity_usd": 15000.0,
    "min_cex_vol_usd": 10000.0,
    "max_contracts": 900,
    "min_net_pct": 10.0,
    "max_spread_pct": 500.0,
    "alert_pct": 10.0,
    "interval_sec": 25,
}

ACTIVE_TAPE: Dict[str, dict] = {}
TAPE_HISTORY: List[dict] = []

NOTIFIER = TelegramNotifier()

LATEST: dict = {
    "scanning": True,
    "scan_count": 0,
    "alert_counter": 0,
    "dex_opps": [],
    "cex_opps": [],
    "tape": [],
    "meta": {},
    "config": dict(CONFIG),
    "telegram_enabled": NOTIFIER.enabled,
}


def _update_tape(dex_opps: list, cex_opps: list) -> None:
    now = time.time()
    ts_str = time.strftime("%H:%M:%S")
    seen_keys = set()

    for o in dex_opps:
        if o.net_spread_pct <= 0 or o.net_profit_usd <= 0 or o.grade == "TUZAK":
            continue
        k = f"DEX:{o.symbol}:{o.chain}:{o.cex_exchange}:{o.direction}"
        seen_keys.add(k)
        rec = ACTIVE_TAPE.get(k)
        if rec is None:
            rec = {
                "key": k,
                "kind": "DEX ↔ Borsa",
                "symbol": o.symbol,
                "route": f"{o.chain.upper()} ({o.dex_id}) {o.direction} {o.cex_exchange.upper()}",
                "first_seen": ts_str,
                "last_seen": ts_str,
                "first_ts": now,
                "duration_sec": 0,
                "scans_seen": 1,
                "current_net_pct": round(o.net_spread_pct, 2),
                "peak_net_pct": round(o.net_spread_pct, 2),
                "peak_profit_usd": round(o.net_profit_usd, 2),
                "grade": o.grade,
                "status": "CANLI",
                "url": o.dex_url,
            }
            ACTIVE_TAPE[k] = rec
            TAPE_HISTORY.insert(0, rec)
        else:
            rec["last_seen"] = ts_str
            rec["duration_sec"] = int(now - rec["first_ts"])
            rec["scans_seen"] += 1
            rec["current_net_pct"] = round(o.net_spread_pct, 2)
            rec["grade"] = o.grade
            rec["status"] = "CANLI"
            if o.net_spread_pct > rec["peak_net_pct"]:
                rec["peak_net_pct"] = round(o.net_spread_pct, 2)
                rec["peak_profit_usd"] = round(o.net_profit_usd, 2)

    for o in cex_opps:
        if o.net_spread_pct <= 0 or o.net_profit_usd <= 0 or o.grade == "TUZAK":
            continue
        k = f"CEX:{o.symbol}:{o.buy_exchange}->{o.sell_exchange}"
        seen_keys.add(k)
        rec = ACTIVE_TAPE.get(k)
        if rec is None:
            rec = {
                "key": k,
                "kind": "Borsa ↔ Borsa",
                "symbol": o.symbol,
                "route": f"{o.buy_exchange.upper()} → {o.sell_exchange.upper()}",
                "first_seen": ts_str,
                "last_seen": ts_str,
                "first_ts": now,
                "duration_sec": 0,
                "scans_seen": 1,
                "current_net_pct": round(o.net_spread_pct, 2),
                "peak_net_pct": round(o.net_spread_pct, 2),
                "peak_profit_usd": round(o.net_profit_usd, 2),
                "grade": o.grade,
                "status": "CANLI",
                "url": o.buy_url,
            }
            ACTIVE_TAPE[k] = rec
            TAPE_HISTORY.insert(0, rec)
        else:
            rec["last_seen"] = ts_str
            rec["duration_sec"] = int(now - rec["first_ts"])
            rec["scans_seen"] += 1
            rec["current_net_pct"] = round(o.net_spread_pct, 2)
            rec["grade"] = o.grade
            rec["status"] = "CANLI"
            if o.net_spread_pct > rec["peak_net_pct"]:
                rec["peak_net_pct"] = round(o.net_spread_pct, 2)
                rec["peak_profit_usd"] = round(o.net_profit_usd, 2)

    for k in list(ACTIVE_TAPE.keys()):
        if k not in seen_keys:
            ACTIVE_TAPE[k]["status"] = "KAPANDI"
            del ACTIVE_TAPE[k]

    if len(TAPE_HISTORY) > 120:
        del TAPE_HISTORY[120:]


def scanner_loop(stop_event: threading.Event, trigger_event: threading.Event) -> None:
    while not stop_event.is_set():
        trigger_event.clear()
        with STATE_LOCK:
            cfg = dict(CONFIG)
            LATEST["scanning"] = True

        try:
            dex_opps, cex_opps, meta = scan_all_arbitrage(
                chains=cfg["chains"],  # type: ignore[arg-type]
                max_contracts=int(cfg["max_contracts"]),  # type: ignore[arg-type]
                trade_size_usd=float(cfg["trade_size_usd"]),  # type: ignore[arg-type]
                min_liquidity_usd=float(cfg["min_liquidity_usd"]),  # type: ignore[arg-type]
                min_cex_vol_usd=float(cfg["min_cex_vol_usd"]),  # type: ignore[arg-type]
                hide_suspended=True,
                only_profitable=True,
                min_net_pct=max(0.0, float(cfg["min_net_pct"])),  # type: ignore[arg-type]
                max_spread_pct=float(cfg.get("max_spread_pct", 500.0)),  # type: ignore[arg-type]
            )
            alert_pct = float(cfg["alert_pct"])  # type: ignore[arg-type]
            alert_hit = False

            for o in dex_opps[:8]:
                if o.net_spread_pct >= alert_pct:
                    alert_hit = True
                    NOTIFIER.send_once(
                        f"dex:{o.symbol}:{o.chain}:{o.cex_exchange}",
                        f"[{o.grade}] DEX<->CEX {o.symbol} ({o.chain.upper()}) {o.direction} {o.cex_exchange.upper()}\n"
                        f"DEX: ${o.dex_price:.5f} | CEX: ${o.cex_price:.5f}\n"
                        f"Net: +{o.net_spread_pct:.2f}% (+${o.net_profit_usd:.2f})\n{o.dex_url}",
                    )
            for o in cex_opps[:8]:
                if o.net_spread_pct >= alert_pct:
                    alert_hit = True
                    NOTIFIER.send_once(
                        f"cex:{o.symbol}:{o.buy_exchange}:{o.sell_exchange}",
                        f"[{o.grade}] CEX<->CEX {o.symbol}: {o.buy_exchange.upper()} -> {o.sell_exchange.upper()}\n"
                        f"Net: +{o.net_spread_pct:.2f}% (+${o.net_profit_usd:.2f})",
                    )

            with STATE_LOCK:
                _update_tape(dex_opps, cex_opps)
                LATEST["scanning"] = False
                LATEST["scan_count"] += 1
                if alert_hit:
                    LATEST["alert_counter"] += 1
                LATEST["dex_opps"] = [dataclasses.asdict(o) for o in dex_opps[:100]]
                LATEST["cex_opps"] = [dataclasses.asdict(o) for o in cex_opps[:80]]
                LATEST["tape"] = list(TAPE_HISTORY[:80])
                LATEST["meta"] = meta
                LATEST["config"] = dict(CONFIG)
        except Exception as e:
            with STATE_LOCK:
                LATEST["scanning"] = False
                LATEST["meta"] = {"errors": [str(e)], "timestamp": time.strftime("%H:%M:%S")}

        trigger_event.wait(timeout=float(cfg["interval_sec"]))  # type: ignore[arg-type]


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        return

    def _send_bytes(self, status: int, content_type: str, body: bytes, extra_headers: Dict[str, str] | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", "no-cache")
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        if path in STATIC_FILES:
            file_path, mime = STATIC_FILES[path]
            try:
                self._send_bytes(200, mime, file_path.read_bytes())
            except FileNotFoundError:
                self._send_bytes(404, "text/plain; charset=utf-8", b"Asset not found")
            return

        if path == "/favicon.ico":
            self.send_response(204)
            self.end_headers()
            return

        if path == "/api/state":
            with STATE_LOCK:
                body = json.dumps(LATEST).encode("utf-8")
            self._send_bytes(200, "application/json", body)
            return

        if path == "/api/export.csv":
            buf = io.StringIO()
            writer = csv.writer(buf)
            writer.writerow(
                ["status", "grade", "kind", "symbol", "route", "first_seen", "last_seen", "duration_sec", "peak_net_pct", "peak_profit_usd", "url"]
            )
            with STATE_LOCK:
                for t in TAPE_HISTORY:
                    writer.writerow([
                        t["status"], t["grade"], t["kind"], t["symbol"], t["route"],
                        t["first_seen"], t["last_seen"], t["duration_sec"],
                        t["peak_net_pct"], t["peak_profit_usd"], t["url"],
                    ])
            self._send_bytes(
                200,
                "text/csv; charset=utf-8",
                buf.getvalue().encode("utf-8"),
                {"Content-Disposition": "attachment; filename=arb_opportunities.csv"},
            )
            return

        self._send_bytes(404, "text/plain; charset=utf-8", b"Not found")

    def do_POST(self) -> None:
        path = self.path.split("?", 1)[0]
        if path == "/api/config":
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length > 0 else b"{}"
            try:
                data = json.loads(raw.decode("utf-8"))
                with STATE_LOCK:
                    if "trade_size_usd" in data:
                        CONFIG["trade_size_usd"] = max(50.0, float(data["trade_size_usd"]))
                    if "min_liquidity_usd" in data:
                        CONFIG["min_liquidity_usd"] = max(5000.0, float(data["min_liquidity_usd"]))
                    if "max_contracts" in data:
                        CONFIG["max_contracts"] = max(100, min(1500, int(data["max_contracts"])))
                    if "min_net_pct" in data:
                        CONFIG["min_net_pct"] = max(0.0, float(data["min_net_pct"]))
                    if "alert_pct" in data:
                        CONFIG["alert_pct"] = max(0.05, float(data["alert_pct"]))
                    if "interval_sec" in data:
                        CONFIG["interval_sec"] = max(10, min(300, int(data["interval_sec"])))
                    LATEST["config"] = dict(CONFIG)
                TRIGGER_EVENT.set()
            except Exception:
                self._send_bytes(400, "application/json", b'{"ok":false}')
                return
            self._send_bytes(200, "application/json", b'{"ok":true}')
            return

        if path == "/api/scan":
            TRIGGER_EVENT.set()
            self._send_bytes(200, "application/json", b'{"ok":true}')
            return

        self._send_bytes(404, "application/json", b'{"ok":false}')


def main() -> None:
    parser = argparse.ArgumentParser(description="ARB TERMINAL v3.1 — >=10% Anomaly & Arbitrage Scanner")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--interval", type=int, default=25)
    parser.add_argument("--trade-size", type=float, default=500.0)
    parser.add_argument("--contracts", type=int, default=900)
    parser.add_argument("--min-net", type=float, default=10.0)
    args = parser.parse_args()

    CONFIG["interval_sec"] = max(10, args.interval)
    CONFIG["trade_size_usd"] = max(50.0, args.trade_size)
    CONFIG["max_contracts"] = max(100, min(1500, args.contracts))
    CONFIG["min_net_pct"] = max(0.0, args.min_net)
    LATEST["config"] = dict(CONFIG)

    stop_event = threading.Event()
    worker = threading.Thread(target=scanner_loop, args=(stop_event, TRIGGER_EVENT), daemon=True)
    worker.start()

    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print("=========================================================================")
    print("  ARB TERMINAL v3.0 BASLATILDI (SADECE NET KARLI FIRSATLAR)")
    print(f"  Adres    : http://{args.host}:{args.port}")
    print(f"  Kapsam   : 8 Borsa (7 Global + BtcTurk) + 7 Ag + L2 Emir Defteri VWAP")
    print(f"  Telegram : {'ACIK' if NOTIFIER.enabled else 'KAPALI'}")
    print("  Kapatmak icin Ctrl+C basin.")
    print("=========================================================================")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop_event.set()
        TRIGGER_EVENT.set()
        server.server_close()


if __name__ == "__main__":
    main()
