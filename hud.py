"""Pro Quant Arbitrage Terminal HUD (v2.0) — Zero Dependencies (Pure Python 3 Stdlib).

Features:
  - 9 Live Exchanges: Binance, Bybit, OKX, Gate.io, KuCoin, Bitget, MEXC, BtcTurk (USDT+TRY), Paribu (USDT+TL)
  - 7 Live Chains: BSC, Solana, Base, Arbitrum, Polygon, Avalanche, Ethereum
  - Real Level-2 Order-Book VWAP & Depth Verification + AMM Price-Impact Slippage
  - Dedicated Türkiye Tab (DEX <-> BtcTurk/Paribu + BtcTurk/Paribu <-> Global + Live USDT/TRY)
  - Opportunity Persistence Tape + Live CSV Export (/api/export.csv)
  - Integrated On-Demand Polymarket CLOB Orderbook Arbitrage Tab
  - Interactive Step-by-Step Trade Execution Calculator Modal (USD & TL) + 1-Click Contract Copy
  - Web Audio Alert Chimes + Optional Telegram Notifications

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
from typing import Dict, List

from src.alerts import TelegramNotifier
from src.dex_cex_engine import scan_all_arbitrage
from src.polymarket_scanner import scan_polymarket


STATE_LOCK = threading.Lock()
CONFIG = {
    "chains": ["bsc", "solana", "base", "arbitrum", "polygon", "avalanche", "ethereum"],
    "trade_size_usd": 500.0,
    "min_liquidity_usd": 100000.0,
    "min_cex_vol_usd": 300000.0,
    "max_contracts": 150,
    "alert_pct": 0.55,
    "hide_suspended": True,
    "interval_sec": 25,
}

# Persistent session opportunity tape: {key: record}
ACTIVE_TAPE: Dict[str, dict] = {}
TAPE_HISTORY: List[dict] = []

LATEST: dict = {
    "scanning": True,
    "scan_count": 0,
    "alert_counter": 0,
    "dex_opps": [],
    "cex_opps": [],
    "tape": [],
    "polymarket": {"scanning": False, "opps": [], "meta": {}},
    "meta": {},
    "config": dict(CONFIG),
    "telegram_enabled": False,
}

NOTIFIER = TelegramNotifier()
LATEST["telegram_enabled"] = NOTIFIER.enabled


def _update_tape(dex_opps: list, cex_opps: list) -> None:
    now = time.time()
    ts_str = time.strftime("%H:%M:%S")
    seen_keys = set()

    for o in dex_opps:
        if o.net_spread_pct < 0.20 or o.grade == "TUZAK":
            continue
        k = f"DEX:{o.symbol}:{o.chain}:{o.cex_exchange}:{o.direction}"
        seen_keys.add(k)
        rec = ACTIVE_TAPE.get(k)
        if rec is None:
            rec = {
                "key": k,
                "kind": "DEX<->CEX",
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
        if o.net_spread_pct < 0.25 or o.grade == "TUZAK":
            continue
        k = f"CEX:{o.symbol}:{o.buy_exchange}->{o.sell_exchange}"
        seen_keys.add(k)
        rec = ACTIVE_TAPE.get(k)
        if rec is None:
            rec = {
                "key": k,
                "kind": "CEX<->CEX",
                "symbol": o.symbol,
                "route": f"{o.buy_exchange.upper()} -> {o.sell_exchange.upper()}",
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
                chains=cfg["chains"],
                max_contracts=int(cfg["max_contracts"]),
                trade_size_usd=float(cfg["trade_size_usd"]),
                min_liquidity_usd=float(cfg["min_liquidity_usd"]),
                min_cex_vol_usd=float(cfg["min_cex_vol_usd"]),
                hide_suspended=bool(cfg["hide_suspended"]),
            )
            alert_hit = False
            for o in dex_opps[:8]:
                if o.net_spread_pct >= cfg["alert_pct"] and o.grade != "TUZAK":
                    alert_hit = True
                    NOTIFIER.send_once(
                        f"dex:{o.symbol}:{o.chain}:{o.cex_exchange}",
                        f"[{o.grade}] DEX<->CEX {o.symbol} ({o.chain.upper()}) {o.direction} {o.cex_exchange.upper()}\n"
                        f"DEX: ${o.dex_price:.5f} | CEX: ${o.cex_price:.5f}\n"
                        f"Net: +{o.net_spread_pct:.2f}% (+${o.net_profit_usd:.2f})\n{o.dex_url}",
                    )
            for o in cex_opps[:8]:
                if o.net_spread_pct >= cfg["alert_pct"] and o.grade != "TUZAK":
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
                LATEST["dex_opps"] = [dataclasses.asdict(o) for o in dex_opps[:120]]
                LATEST["cex_opps"] = [dataclasses.asdict(o) for o in cex_opps[:80]]
                LATEST["tape"] = list(TAPE_HISTORY[:80])
                LATEST["meta"] = meta
                LATEST["config"] = dict(CONFIG)
        except Exception as e:
            with STATE_LOCK:
                LATEST["scanning"] = False
                LATEST["meta"] = {"errors": [str(e)], "timestamp": time.strftime("%H:%M:%S")}

        # Wait for interval OR manual "Scan Now" trigger
        trigger_event.wait(timeout=float(cfg["interval_sec"]))


def run_polymarket_async() -> None:
    with STATE_LOCK:
        if LATEST["polymarket"]["scanning"]:
            return
        LATEST["polymarket"]["scanning"] = True
    try:
        opps, meta = scan_polymarket(event_limit=100, target_shares=50.0, min_edge_pct=0.10)
        with STATE_LOCK:
            LATEST["polymarket"] = {
                "scanning": False,
                "opps": [dataclasses.asdict(o) for o in opps[:30]],
                "meta": meta,
            }
    except Exception as e:
        with STATE_LOCK:
            LATEST["polymarket"] = {"scanning": False, "opps": [], "meta": {"error": str(e)}}


HTML_PAGE = """<!doctype html>
<html lang="tr">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>Pro Quant Arbitraj Terminali v2 — DEX &amp; 9 Borsa &amp; BtcTurk/Paribu</title>
<style>
  :root {
    --bg: #060910; --panel: #0d131f; --panel2: #121b2b; --border: #1e2c44;
    --text: #e8eef7; --muted: #7f92b0;
    --green: #16c784; --green-bg: rgba(22,199,132,.14);
    --yellow: #f5b942; --yellow-bg: rgba(245,185,66,.14);
    --red: #ef4444; --red-bg: rgba(239,68,68,.16);
    --blue: #38bdf8; --purple: #a78bfa;
  }
  * { box-sizing: border-box; font-family: Inter, 'Segoe UI', system-ui, -apple-system, sans-serif; }
  body { margin: 0; background: var(--bg); color: var(--text); font-size: 13px; }
  .tickerbar {
    background: #0a101b; border-bottom: 1px solid var(--border); padding: 8px 18px;
    display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 12px;
    font-size: 12px;
  }
  .fx-pills { display: flex; gap: 10px; flex-wrap: wrap; align-items: center; }
  .fx-pill {
    background: var(--panel2); border: 1px solid var(--border); border-radius: 6px;
    padding: 3px 9px; font-variant-numeric: tabular-nums;
  }
  .fx-pill strong { color: var(--blue); }
  .wrap { max-width: 1440px; margin: 0 auto; padding: 14px 18px 40px; display: flex; flex-direction: column; gap: 14px; }
  .header { display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 12px; }
  .brand { font-size: 20px; font-weight: 900; letter-spacing: -.2px; display: flex; align-items: center; gap: 10px; }
  .ver { font-size: 11px; background: linear-gradient(135deg,#2563eb,#0ea5e9); padding: 2px 8px; border-radius: 999px; font-weight: 800; }
  .kpis { display: grid; grid-template-columns: repeat(5, 1fr); gap: 10px; }
  @media (max-width: 1000px) { .kpis { grid-template-columns: repeat(2, 1fr); } }
  .kpi {
    background: var(--panel); border: 1px solid var(--border); border-radius: 12px; padding: 12px 14px;
    display: flex; flex-direction: column; gap: 4px;
  }
  .kpi-label { font-size: 11px; color: var(--muted); text-transform: uppercase; letter-spacing: .5px; font-weight: 700; }
  .kpi-val { font-size: 21px; font-weight: 900; font-variant-numeric: tabular-nums; }
  .kpi-sub { font-size: 11px; color: var(--muted); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .card { background: var(--panel); border: 1px solid var(--border); border-radius: 12px; padding: 14px; }
  .controls { display: flex; gap: 10px; flex-wrap: wrap; align-items: end; }
  label { display: flex; flex-direction: column; gap: 4px; font-size: 11px; color: var(--muted); font-weight: 600; }
  input, select, button {
    background: #090e18; color: var(--text); border: 1px solid var(--border);
    border-radius: 8px; padding: 7px 10px; font-size: 12.5px;
  }
  button { cursor: pointer; font-weight: 700; transition: .12s; }
  button:hover { border-color: var(--blue); }
  button.primary { background: linear-gradient(135deg,#1d4ed8,#0284c7); border-color: #38bdf8; }
  button.accent { background: #143627; border-color: var(--green); color: #86efac; }
  .tabs { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; }
  .tab {
    padding: 9px 15px; border-radius: 9px; border: 1px solid var(--border);
    background: var(--panel); color: var(--muted); cursor: pointer; font-weight: 700; font-size: 12.5px;
  }
  .tab.active { background: #16243d; color: var(--text); border-color: var(--blue); box-shadow: 0 0 12px rgba(56,189,248,.15); }
  .tab.tr-tab.active { border-color: #ef4444; background: #2a131a; color: #fecaca; }
  .table-wrap { overflow-x: auto; }
  table { width: 100%; border-collapse: collapse; font-size: 12.5px; font-variant-numeric: tabular-nums; }
  th, td { padding: 8px 9px; border-bottom: 1px solid #172133; text-align: left; white-space: nowrap; }
  th { color: var(--muted); font-size: 10.5px; text-transform: uppercase; letter-spacing: .5px; position: sticky; top: 0; background: var(--panel); }
  tbody tr { cursor: pointer; transition: background .1s; }
  tbody tr:hover { background: rgba(56,189,248,.07); }
  .pos { color: var(--green); font-weight: 800; }
  .neg { color: var(--muted); }
  .grade {
    display: inline-block; min-width: 34px; text-align: center; padding: 2px 6px;
    border-radius: 6px; font-weight: 900; font-size: 11px;
  }
  .g-Ap { background: #0f3d2b; color: #4ade80; border: 1px solid #22c55e; }
  .g-A  { background: rgba(22,199,132,.18); color: #34d399; border: 1px solid rgba(22,199,132,.45); }
  .g-B  { background: rgba(56,189,248,.16); color: #7dd3fc; border: 1px solid rgba(56,189,248,.4); }
  .g-C  { background: #1a2436; color: var(--muted); border: 1px solid var(--border); }
  .g-T  { background: var(--red-bg); color: #fca5a5; border: 1px solid rgba(239,68,68,.55); }
  .badge { font-size: 10.5px; padding: 2px 7px; border-radius: 999px; font-weight: 700; display: inline-block; }
  .b-ok { background: var(--green-bg); color: var(--green); border: 1px solid rgba(22,199,132,.4); }
  .b-warn { background: var(--yellow-bg); color: var(--yellow); border: 1px solid rgba(245,185,66,.4); }
  .b-trap { background: var(--red-bg); color: #fda4af; border: 1px solid rgba(239,68,68,.5); }
  .chain { font-size: 10px; padding: 2px 6px; border-radius: 4px; background: #18253a; color: var(--blue); font-weight: 800; text-transform: uppercase; }
  .ex-tr { color: #fca5a5; font-weight: 800; }
  a { color: var(--blue); text-decoration: none; font-weight: 700; }
  a:hover { text-decoration: underline; }
  .split-grid { display: grid; grid-template-columns: 1fr; gap: 14px; }
  .sec-title { font-size: 13px; font-weight: 800; margin-bottom: 10px; display: flex; justify-content: space-between; align-items: center; }
  /* Execution Modal */
  .modal-bg {
    position: fixed; inset: 0; background: rgba(0,0,0,.72); display: none;
    justify-content: center; align-items: center; z-index: 99; padding: 16px;
  }
  .modal {
    background: var(--panel); border: 1px solid #2b3f63; border-radius: 14px;
    max-width: 620px; width: 100%; padding: 18px 20px; box-shadow: 0 24px 60px rgba(0,0,0,.6);
  }
  .step-box {
    background: var(--panel2); border: 1px solid var(--border); border-radius: 10px;
    padding: 11px 13px; margin-top: 9px; line-height: 1.5;
  }
  .mono { font-family: ui-monospace, SFMono-Regular, Consolas, monospace; font-size: 11.5px; word-break: break-all; }
</style>
</head>
<body>

<div class="tickerbar">
  <div class="fx-pills" id="fxBar">
    <span style="color:var(--muted);font-weight:700">CANLI USDT/TRY:</span>
    <span class="fx-pill">Yükleniyor...</span>
  </div>
  <div style="display:flex;gap:10px;align-items:center">
    <span id="metaCompact" style="color:var(--muted)">9 Borsa + 7 Ağ hazırlanıyor...</span>
    <span id="statusPill" class="badge b-warn">TARANIYOR...</span>
  </div>
</div>

<div class="wrap">
  <div class="header">
    <div class="brand">
      ⚡ PRO QUANT ARBITRAJ TERMINALI <span class="ver">v2.0 • 9 BORSA • L2 VWAP</span>
    </div>
    <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">
      <button class="accent" onclick="scanNow()">↻ Şimdi Tara</button>
      <button id="soundBtn" onclick="toggleSound()">🔊 Alarm: AÇIK</button>
      <a href="/api/export.csv" style="padding:7px 10px;border:1px solid var(--border);border-radius:8px;background:#090e18">⬇ CSV İndir</a>
    </div>
  </div>

  <div class="kpis">
    <div class="kpi">
      <div class="kpi-label">En İyi DEX ↔ Borsa</div>
      <div id="kpiDex" class="kpi-val pos">-</div>
      <div id="kpiDexSub" class="kpi-sub">Taranıyor...</div>
    </div>
    <div class="kpi">
      <div class="kpi-label">En İyi Borsa ↔ Borsa</div>
      <div id="kpiCex" class="kpi-val pos">-</div>
      <div id="kpiCexSub" class="kpi-sub">Taranıyor...</div>
    </div>
    <div class="kpi">
      <div class="kpi-label">🇹🇷 En İyi BtcTurk / Paribu</div>
      <div id="kpiTr" class="kpi-val" style="color:#fda4af">-</div>
      <div id="kpiTrSub" class="kpi-sub">DEX &amp; CEX taranıyor...</div>
    </div>
    <div class="kpi">
      <div class="kpi-label">Doğrulanmış Açık (A/B)</div>
      <div id="kpiOpen" class="kpi-val" style="color:var(--blue)">0</div>
      <div id="kpiOpenSub" class="kpi-sub">L2 Defter + Açık Ağ</div>
    </div>
    <div class="kpi">
      <div class="kpi-label">Yakalanan Tuzak</div>
      <div id="kpiTrap" class="kpi-val" style="color:var(--yellow)">0</div>
      <div id="kpiTrapSub" class="kpi-sub">Kapalı Ağ / Sığ Defter</div>
    </div>
  </div>

  <div class="card">
    <div class="controls">
      <label>İşlem Tutarı ($)
        <input id="inSize" type="number" value="500" step="50" style="width:95px" />
      </label>
      <label>Min Havuz ($)
        <input id="inLiq" type="number" value="100000" step="25000" style="width:115px" />
      </label>
      <label>Alarm (Net %)
        <input id="inAlert" type="number" value="0.55" step="0.05" style="width:90px" />
      </label>
      <label>Ağ Filtresi
        <select id="selChain" onchange="renderCurrent()">
          <option value="all">Tüm Ağlar (7)</option>
          <option value="bsc">BSC</option>
          <option value="solana">Solana</option>
          <option value="base">Base</option>
          <option value="arbitrum">Arbitrum</option>
          <option value="polygon">Polygon</option>
          <option value="avalanche">Avalanche</option>
          <option value="ethereum">Ethereum</option>
        </select>
      </label>
      <label>Borsa Filtresi
        <select id="selEx" onchange="renderCurrent()">
          <option value="all">Tüm Borsalar (9)</option>
          <option value="tr">🇹🇷 BtcTurk + Paribu</option>
          <option value="btcturk">🇹🇷 Sadece BtcTurk</option>
          <option value="paribu">🇹🇷 Sadece Paribu</option>
          <option value="binance">Binance</option>
          <option value="okx">OKX</option>
          <option value="bybit">Bybit</option>
          <option value="gate">Gate.io</option>
          <option value="kucoin">KuCoin</option>
          <option value="bitget">Bitget</option>
          <option value="mexc">MEXC</option>
        </select>
      </label>
      <label>Coin Ara
        <input id="inSearch" type="text" placeholder="SOL, PEPE, ARB..." oninput="renderCurrent()" style="width:130px" />
      </label>
      <label style="flex-direction:row;align-items:center;gap:6px;padding-bottom:7px">
        <input id="chkHide" type="checkbox" checked /> Tuzakları Gizle
      </label>
      <button class="primary" onclick="saveConfig()">Uygula &amp; Tara</button>
    </div>
  </div>

  <div class="tabs">
    <div id="tabDex" class="tab active" onclick="setTab('dex')">1. DEX Havuzu ↔ Borsa (<span id="cntDex">0</span>)</div>
    <div id="tabCex" class="tab" onclick="setTab('cex')">2. Borsa ↔ Borsa (<span id="cntCex">0</span>)</div>
    <div id="tabTr" class="tab tr-tab" onclick="setTab('tr')">🇹🇷 3. BtcTurk &amp; Paribu Özel (<span id="cntTr">0</span>)</div>
    <div id="tabTape" class="tab" onclick="setTab('tape')">4. Fırsat Geçmişi (<span id="cntTape">0</span>)</div>
    <div id="tabPoly" class="tab" onclick="setTab('poly')">5. Polymarket CLOB</div>
  </div>

  <!-- TAB 1: DEX <-> CEX -->
  <div id="panelDex" class="card table-wrap">
    <div class="sec-title">
      <span>Çoklu Ağ DEX Havuzu ↔ 9 Borsa (Satıra tıklayarak adım adım kâr &amp; kontrat hesabını aç)</span>
      <span style="font-size:11px;color:var(--muted)">L2 VWAP = Gerçek emir defteri derinliği doğrulanmış</span>
    </div>
    <table>
      <thead>
        <tr>
          <th>Not</th><th>Token</th><th>Ağ / DEX</th><th>Yön</th><th>DEX ($)</th><th>Borsa VWAP ($)</th>
          <th>Brüt</th><th>Slipaj</th><th>Net %</th><th>Net ($)</th><th>L2 Defter</th><th>Havuz</th><th>Transfer</th><th>Link</th>
        </tr>
      </thead>
      <tbody id="bodyDex"></tbody>
    </table>
  </div>

  <!-- TAB 2: CEX <-> CEX -->
  <div id="panelCex" class="card table-wrap" style="display:none">
    <div class="sec-title">
      <span>9 Borsa Arası Spot Arbitraj Matrisi (Satıra tıklayarak transfer &amp; kâr detayını aç)</span>
    </div>
    <table>
      <thead>
        <tr>
          <th>Not</th><th>Token</th><th>Al → Sat</th><th>Alış VWAP</th><th>Satış VWAP</th>
          <th>Brüt</th><th>Net %</th><th>Net ($)</th><th>L2 Defter</th><th>24s Hacim</th><th>Ağlar</th><th>Transfer</th><th>Link</th>
        </tr>
      </thead>
      <tbody id="bodyCex"></tbody>
    </table>
  </div>

  <!-- TAB 3: TURKIYE OZEL (BTCTURK & PARIBU) -->
  <div id="panelTr" class="split-grid" style="display:none">
    <div class="card table-wrap">
      <div class="sec-title">
        <span>🇹🇷 DEX Havuzları ↔ BtcTurk &amp; Paribu (USDT ve Canlı TRY Dönüşümlü)</span>
        <span id="trDexInfo" style="font-size:11px;color:var(--muted)"></span>
      </div>
      <table>
        <thead>
          <tr>
            <th>Not</th><th>Token</th><th>Ağ / DEX</th><th>Yön</th><th>DEX ($)</th><th>TR Borsa ($)</th>
            <th>Brüt</th><th>Net %</th><th>Net ($ / ₺)</th><th>L2 Defter</th><th>Havuz</th><th>Link</th>
          </tr>
        </thead>
        <tbody id="bodyTrDex"></tbody>
      </table>
    </div>
    <div class="card table-wrap">
      <div class="sec-title">
        <span>🇹🇷 BtcTurk &amp; Paribu ↔ Global Borsalar (Binance / OKX / Bybit / Gate / KuCoin / Bitget / MEXC)</span>
      </div>
      <table>
        <thead>
          <tr>
            <th>Not</th><th>Token</th><th>Al → Sat</th><th>Alış ($)</th><th>Satış ($)</th>
            <th>Brüt</th><th>Net %</th><th>Net ($ / ₺)</th><th>L2 Defter</th><th>24s Hacim</th><th>Link</th>
          </tr>
        </thead>
        <tbody id="bodyTrCex"></tbody>
      </table>
    </div>
  </div>

  <!-- TAB 4: OPPORTUNITY TAPE -->
  <div id="panelTape" class="card table-wrap" style="display:none">
    <div class="sec-title">
      <span>Oturum Boyunca Yakalanan Doğrulanmış Fırsat Geçmişi (Süreklilik Analizi)</span>
      <a href="/api/export.csv">⬇ Tümünü CSV İndir</a>
    </div>
    <table>
      <thead>
        <tr>
          <th>Durum</th><th>Not</th><th>Tip</th><th>Token</th><th>Rota</th><th>İlk Görülme</th><th>Son</th><th>Açık Kalma</th><th>Güncel Net</th><th>Tepe Net</th><th>Tepe ($)</th>
        </tr>
      </thead>
      <tbody id="bodyTape"></tbody>
    </table>
  </div>

  <!-- TAB 5: POLYMARKET -->
  <div id="panelPoly" class="card" style="display:none">
    <div class="sec-title">
      <span>Polymarket Canlı CLOB Emir Defteri &amp; Mantık Çelişkisi Tarayıcısı (50 Hisse VWAP)</span>
      <button class="primary" onclick="scanPolymarket()">🔍 Polymarket'i Şimdi Tara (~8sn)</button>
    </div>
    <div id="polyMeta" style="font-size:12px;color:var(--muted);margin-bottom:10px">
      Taramak için yukarıdaki "Polymarket'i Şimdi Tara" butonuna basın.
    </div>
    <div class="table-wrap">
      <table>
        <thead>
          <tr><th>Tip</th><th>Olay</th><th>Detay</th><th>Maliyet</th><th>Net Makas</th><th>APY / Süre</th><th>Uyarı</th><th>Link</th></tr>
        </thead>
        <tbody id="bodyPoly"></tbody>
      </table>
    </div>
  </div>
</div>

<!-- EXECUTION CALCULATOR MODAL -->
<div id="modalBg" class="modal-bg" onclick="if(event.target===this)closeModal()">
  <div class="modal">
    <div style="display:flex;justify-content:space-between;align-items:center">
      <div id="mTitle" style="font-size:17px;font-weight:900">İşlem Detayı</div>
      <button onclick="closeModal()">✕ Kapat</button>
    </div>
    <div id="mBody"></div>
  </div>
</div>

<script>
let currentTab = 'dex';
let soundOn = true;
let lastAlertCounter = 0;
let lastState = null;
let audioCtx = null;

function playBeep() {
  if (!soundOn) return;
  try {
    if (!audioCtx) audioCtx = new (window.AudioContext || window.webkitAudioContext)();
    if (audioCtx.state === 'suspended') audioCtx.resume();
    const now = audioCtx.currentTime;
    [880, 1175, 1480].forEach((f, i) => {
      const o = audioCtx.createOscillator();
      const g = audioCtx.createGain();
      o.frequency.setValueAtTime(f, now + i * 0.1);
      g.gain.setValueAtTime(0.14, now + i * 0.1);
      g.gain.exponentialRampToValueAtTime(0.001, now + i * 0.1 + 0.16);
      o.connect(g); g.connect(audioCtx.destination);
      o.start(now + i * 0.1); o.stop(now + i * 0.1 + 0.17);
    });
  } catch {}
}

function toggleSound() {
  soundOn = !soundOn;
  document.getElementById('soundBtn').textContent = soundOn ? '🔊 Alarm: AÇIK' : '🔇 Alarm: KAPALI';
  if (soundOn) playBeep();
}

function setTab(t) {
  currentTab = t;
  ['dex','cex','tr','tape','poly'].forEach(id => {
    const tabEl = document.getElementById('tab' + id.charAt(0).toUpperCase() + id.slice(1));
    const panEl = document.getElementById('panel' + id.charAt(0).toUpperCase() + id.slice(1));
    if (tabEl) tabEl.classList.toggle('active', id === t);
    if (panEl) panEl.style.display = id === t ? (id === 'tr' ? 'grid' : 'block') : 'none';
  });
}

function fmtPrice(p) {
  if (!p) return '0';
  if (p >= 100) return p.toFixed(2);
  if (p >= 1) return p.toFixed(4);
  if (p >= 0.01) return p.toFixed(5);
  return p.toFixed(7);
}

function exLabel(name) {
  if (name === 'btcturk_try') return '<span class="ex-tr">BTCTURK(TRY)</span>';
  if (name === 'btcturk') return '<span class="ex-tr">BTCTURK(USDT)</span>';
  if (name === 'paribu_try') return '<span class="ex-tr">PARIBU(TL)</span>';
  if (name === 'paribu') return '<span class="ex-tr">PARIBU(USDT)</span>';
  return name.toUpperCase();
}

function gradeBadge(g, sc) {
  const cls = g === 'A+' ? 'g-Ap' : g === 'A' ? 'g-A' : g === 'B' ? 'g-B' : g === 'TUZAK' ? 'g-T' : 'g-C';
  return '<span class="grade ' + cls + '" title="Kalite Skoru: ' + sc + '/100">' + g + '</span>';
}

function transferBadge(st) {
  if (st === 'OPEN_VERIFIED') return '<span class="badge b-ok">AÇIK ✓</span>';
  if (st === 'SUSPENDED_TRAP') return '<span class="badge b-trap">KAPALI TUZAK</span>';
  if (st === 'THIN_BOOK') return '<span class="badge b-trap">SIĞ DEFTER</span>';
  return '<span class="badge b-warn">KONTROL ET</span>';
}

function depthCell(verified, suff, depthUsd) {
  if (!verified) return '<span style="color:var(--muted)">-</span>';
  if (!suff) return '<span class="badge b-trap">SIĞ $' + Math.round(depthUsd) + '</span>';
  return '<span class="badge b-ok">✓ $' + (depthUsd >= 1000 ? (depthUsd/1000).toFixed(1)+'k' : Math.round(depthUsd)) + '</span>';
}

function getTryRate() {
  const r = lastState && lastState.meta && lastState.meta.usdt_try_rates;
  if (!r) return 0;
  if (r.btcturk) return (r.btcturk.bid + r.btcturk.ask) / 2;
  if (r.paribu) return (r.paribu.bid + r.paribu.ask) / 2;
  if (r.binance) return (r.binance.bid + r.binance.ask) / 2;
  return 0;
}

function openDexModal(idx) {
  const o = window._lastDexRows && window._lastDexRows[idx];
  if (!o) return;
  const tryRate = getTryRate();
  const tryProfit = tryRate ? (' (≈ ' + (o.net_profit_usd >= 0 ? '+' : '') + '₺' + (o.net_profit_usd * tryRate).toFixed(0) + ')') : '';
  const step1 = o.direction === 'DEX -> CEX'
    ? '1) <strong>' + o.chain.toUpperCase() + ' (' + o.dex_id + ')</strong> havuzundan $' + o.trade_size_usd.toFixed(0) + ' ile <strong>' + o.symbol + '</strong> al @ $' + fmtPrice(o.dex_price) + ' (AMM slipaj: %' + o.dex_slippage_pct.toFixed(2) + ')'
    : '1) <strong>' + o.cex_exchange.toUpperCase() + '</strong> borsasından $' + o.trade_size_usd.toFixed(0) + ' ile <strong>' + o.symbol + '</strong> al @ $' + fmtPrice(o.cex_price) + ' (L2 slipaj: %' + o.cex_slippage_pct.toFixed(2) + ')';
  const step3 = o.direction === 'DEX -> CEX'
    ? '3) <strong>' + o.cex_exchange.toUpperCase() + '</strong> borsasında sat @ $' + fmtPrice(o.cex_price) + ' (L2 Defter Derinliği: ' + (o.book_verified ? '$'+Math.round(o.book_depth_usd) : 'Kontrol et') + ')'
    : '3) <strong>' + o.chain.toUpperCase() + ' (' + o.dex_id + ')</strong> havuzunda sat @ $' + fmtPrice(o.dex_price) + ' (Havuz Likiditesi: $' + Math.round(o.pool_liquidity_usd).toLocaleString() + ')';

  document.getElementById('mTitle').textContent = o.symbol + ' (' + o.chain.toUpperCase() + ') — ' + o.grade + ' (' + o.score + '/100)';
  document.getElementById('mBody').innerHTML =
    '<div class="step-box">' + step1 + '</div>' +
    '<div class="step-box">2) <strong>Ağ Transferi (' + o.chain.toUpperCase() + ')</strong> • Durum: ' + transferBadge(o.transfer_status) +
      '<br/>Doğrulanmış Kontrat: <span class="mono">' + o.contract + '</span> <button style="padding:2px 7px;margin-left:6px" onclick="navigator.clipboard.writeText(\\'' + o.contract + '\\')">Kopyala</button></div>' +
    '<div class="step-box">' + step3 + '</div>' +
    '<div class="step-box" style="border-color:' + (o.net_profit_usd > 0 ? 'var(--green)' : 'var(--red)') + '">' +
      'Brüt Makas: <strong>' + (o.gross_spread_pct>=0?'+':'') + o.gross_spread_pct.toFixed(2) + '%</strong> | Toplam Komisyon+Gas: <strong>%' + o.total_fee_pct.toFixed(2) + '</strong> | Slipaj: <strong>%' + (o.dex_slippage_pct+o.cex_slippage_pct).toFixed(2) + '</strong><br/>' +
      'Tahmini Net Kâr: <strong class="' + (o.net_profit_usd>0?'pos':'neg') + '" style="font-size:16px">' + (o.net_profit_usd>=0?'+':'') + '$' + o.net_profit_usd.toFixed(2) + ' (' + (o.net_spread_pct>=0?'+':'') + o.net_spread_pct.toFixed(2) + '%)' + tryProfit + '</strong>' +
      (o.warning ? '<div style="color:var(--yellow);margin-top:6px">⚠ ' + o.warning + '</div>' : '') +
    '</div>' +
    '<div style="display:flex;gap:10px;margin-top:12px">' +
      '<a href="' + o.dex_url + '" target="_blank" style="flex:1;text-align:center;padding:9px;background:#17253d;border-radius:8px">DEX Havuzunu Aç ↗</a>' +
      '<a href="' + o.cex_url + '" target="_blank" style="flex:1;text-align:center;padding:9px;background:#17253d;border-radius:8px">Borsa Çiftini Aç ↗</a>' +
    '</div>';
  document.getElementById('modalBg').style.display = 'flex';
}

function openCexModal(idx) {
  const o = window._lastCexRows && window._lastCexRows[idx];
  if (!o) return;
  const tryRate = getTryRate();
  const tryProfit = tryRate ? (' (≈ ' + (o.net_profit_usd >= 0 ? '+' : '') + '₺' + (o.net_profit_usd * tryRate).toFixed(0) + ')') : '';
  document.getElementById('mTitle').textContent = o.symbol + ' Borsa ↔ Borsa — ' + o.grade + ' (' + o.score + '/100)';
  document.getElementById('mBody').innerHTML =
    '<div class="step-box">1) <strong>' + o.buy_exchange.toUpperCase() + '</strong> borsasından al @ $' + fmtPrice(o.buy_ask) + '</div>' +
    '<div class="step-box">2) Ortak Ağlar: <strong>' + ((o.common_chains||[]).join(', ').toUpperCase() || 'Borsada kontrol et') + '</strong> • Durum: ' + transferBadge(o.transfer_status) + '</div>' +
    '<div class="step-box">3) <strong>' + o.sell_exchange.toUpperCase() + '</strong> borsasında sat @ $' + fmtPrice(o.sell_bid) + ' (Min L2 Derinlik: ' + (o.book_verified ? '$'+Math.round(o.min_book_depth_usd) : 'Kontrol et') + ')</div>' +
    '<div class="step-box" style="border-color:var(--green)">Net Kâr: <strong class="pos" style="font-size:16px">+$' + o.net_profit_usd.toFixed(2) + ' (+' + o.net_spread_pct.toFixed(2) + '%)' + tryProfit + '</strong>' +
      (o.warning ? '<div style="color:var(--yellow);margin-top:6px">⚠ ' + o.warning + '</div>' : '') + '</div>' +
    '<div style="display:flex;gap:10px;margin-top:12px">' +
      '<a href="' + o.buy_url + '" target="_blank" style="flex:1;text-align:center;padding:9px;background:#17253d;border-radius:8px">Alış Borsasını Aç ↗</a>' +
      '<a href="' + o.sell_url + '" target="_blank" style="flex:1;text-align:center;padding:9px;background:#17253d;border-radius:8px">Satış Borsasını Aç ↗</a>' +
    '</div>';
  document.getElementById('modalBg').style.display = 'flex';
}

function closeModal() { document.getElementById('modalBg').style.display = 'none'; }

async function saveConfig() {
  await fetch('/api/config', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      trade_size_usd: Number(document.getElementById('inSize').value),
      min_liquidity_usd: Number(document.getElementById('inLiq').value),
      alert_pct: Number(document.getElementById('inAlert').value),
      hide_suspended: document.getElementById('chkHide').checked,
    }),
  });
}

async function scanNow() { await fetch('/api/scan', { method: 'POST' }); }
async function scanPolymarket() {
  document.getElementById('polyMeta').textContent = 'Polymarket canlı 100 olay ve 6.000+ CLOB emir defteri taranıyor (~8sn)...';
  await fetch('/api/polymarket', { method: 'POST' });
}

function renderCurrent() {
  if (!lastState) return;
  const s = lastState;
  const tryRate = getTryRate();

  // FX Ticker bar
  const rates = (s.meta && s.meta.usdt_try_rates) || {};
  const fxParts = ['<span style="color:var(--muted);font-weight:700">CANLI USDT/TRY:</span>'];
  ['btcturk','paribu','binance'].forEach(k => {
    if (rates[k]) {
      fxParts.push('<span class="fx-pill"><strong>' + k.toUpperCase() + '</strong> ' + rates[k].bid.toFixed(3) + ' / ' + rates[k].ask.toFixed(3) + '</span>');
    }
  });
  document.getElementById('fxBar').innerHTML = fxParts.join('');

  // Status & KPIs
  const pill = document.getElementById('statusPill');
  pill.textContent = s.scanning ? 'TARANIYOR...' : ('CANLI #' + s.scan_count + ' • ' + (s.meta.timestamp || ''));
  pill.className = s.scanning ? 'badge b-warn' : 'badge b-ok';

  if (s.meta && s.meta.cex_symbols_loaded) {
    document.getElementById('metaCompact').textContent =
      '9 Borsa (' + s.meta.cex_symbols_loaded + ' coin) • ' + s.meta.dex_pools_matched + ' DEX Havuzu (TR: ' + (s.meta.tr_dex_pools_matched||0) + ') • ' + Number(s.meta.elapsed_sec||0).toFixed(1) + 's';
  }

  const allDex = s.dex_opps || [];
  const allCex = s.cex_opps || [];

  const bestDex = allDex.find(o => o.grade !== 'TUZAK');
  const bestCex = allCex.find(o => o.grade !== 'TUZAK');
  const trDex = allDex.filter(o => o.cex_exchange.startsWith('btcturk') || o.cex_exchange.startsWith('paribu'));
  const trCex = allCex.filter(o => o.buy_exchange.startsWith('btcturk') || o.buy_exchange.startsWith('paribu') || o.sell_exchange.startsWith('btcturk') || o.sell_exchange.startsWith('paribu'));
  const bestTr = [...trDex, ...trCex].filter(o => o.grade !== 'TUZAK').sort((a,b) => b.net_spread_pct - a.net_spread_pct)[0];

  document.getElementById('kpiDex').textContent = bestDex ? ((bestDex.net_spread_pct>=0?'+':'') + bestDex.net_spread_pct.toFixed(2) + '%') : '-';
  document.getElementById('kpiDexSub').textContent = bestDex ? (bestDex.symbol + ' (' + bestDex.chain.toUpperCase() + ' ↔ ' + bestDex.cex_exchange.toUpperCase() + ') • +$' + bestDex.net_profit_usd.toFixed(2)) : 'Bekleniyor';
  document.getElementById('kpiCex').textContent = bestCex ? ('+' + bestCex.net_spread_pct.toFixed(2) + '%') : '-';
  document.getElementById('kpiCexSub').textContent = bestCex ? (bestCex.symbol + ' (' + bestCex.buy_exchange.toUpperCase() + '→' + bestCex.sell_exchange.toUpperCase() + ') • +$' + bestCex.net_profit_usd.toFixed(2)) : 'Bekleniyor';
  document.getElementById('kpiTr').textContent = bestTr ? ((bestTr.net_spread_pct>=0?'+':'') + bestTr.net_spread_pct.toFixed(2) + '%') : '-';
  document.getElementById('kpiTrSub').textContent = bestTr ? (bestTr.symbol + ' • ' + (bestTr.cex_exchange || (bestTr.buy_exchange+'→'+bestTr.sell_exchange)).toUpperCase()) : 'BtcTurk/Paribu taranıyor';
  document.getElementById('kpiOpen').textContent = s.meta.verified_open_count || 0;
  document.getElementById('kpiTrap').textContent = s.meta.traps_flagged || 0;

  // Filters
  const chainF = document.getElementById('selChain').value;
  const exF = document.getElementById('selEx').value;
  const qSearch = (document.getElementById('inSearch').value || '').trim().toUpperCase();
  const matchEx = (ex) => {
    if (exF === 'all') return true;
    if (exF === 'tr') return ex.startsWith('btcturk') || ex.startsWith('paribu');
    if (exF === 'btcturk') return ex.startsWith('btcturk');
    if (exF === 'paribu') return ex.startsWith('paribu');
    return ex === exF;
  };

  const dexRows = allDex.filter(o => (chainF === 'all' || o.chain === chainF) && matchEx(o.cex_exchange) && (!qSearch || o.symbol.includes(qSearch)));
  const cexRows = allCex.filter(o => (matchEx(o.buy_exchange) || matchEx(o.sell_exchange)) && (!qSearch || o.symbol.includes(qSearch)));
  window._lastDexRows = dexRows;
  window._lastCexRows = cexRows;

  document.getElementById('cntDex').textContent = dexRows.length;
  document.getElementById('cntCex').textContent = cexRows.length;
  document.getElementById('cntTr').textContent = trDex.length + trCex.length;
  document.getElementById('cntTape').textContent = (s.tape || []).length;

  document.getElementById('bodyDex').innerHTML = dexRows.slice(0, 60).map((o, i) => {
    const cls = o.net_spread_pct > 0 ? 'pos' : 'neg';
    const dir = o.direction === 'DEX -> CEX' ? ('DEX → ' + exLabel(o.cex_exchange)) : (exLabel(o.cex_exchange) + ' → DEX');
    return '<tr onclick="openDexModal(' + i + ')">' +
      '<td>' + gradeBadge(o.grade, o.score) + '</td>' +
      '<td><strong>' + o.symbol + '</strong></td>' +
      '<td><span class="chain">' + o.chain + '</span> ' + o.dex_id + '</td>' +
      '<td>' + dir + '</td>' +
      '<td>$' + fmtPrice(o.dex_price) + '</td>' +
      '<td>$' + fmtPrice(o.cex_price) + '</td>' +
      '<td>' + (o.gross_spread_pct>=0?'+':'') + o.gross_spread_pct.toFixed(2) + '%</td>' +
      '<td>' + (o.dex_slippage_pct + o.cex_slippage_pct).toFixed(2) + '%</td>' +
      '<td class="' + cls + '">' + (o.net_spread_pct>=0?'+':'') + o.net_spread_pct.toFixed(2) + '%</td>' +
      '<td class="' + cls + '">' + (o.net_profit_usd>=0?'+':'') + '$' + o.net_profit_usd.toFixed(2) + '</td>' +
      '<td>' + depthCell(o.book_verified, o.book_sufficient, o.book_depth_usd) + '</td>' +
      '<td>$' + Math.round(o.pool_liquidity_usd/1000) + 'k</td>' +
      '<td>' + transferBadge(o.transfer_status) + '</td>' +
      '<td onclick="event.stopPropagation()"><a href="' + o.dex_url + '" target="_blank">DEX</a> · <a href="' + o.cex_url + '" target="_blank">CEX</a></td>' +
    '</tr>';
  }).join('') || '<tr><td colspan="14" style="color:var(--muted)">Seçili filtrede sonuç yok...</td></tr>';

  document.getElementById('bodyCex').innerHTML = cexRows.slice(0, 50).map((o, i) => {
    const cls = o.net_spread_pct > 0 ? 'pos' : 'neg';
    return '<tr onclick="openCexModal(' + i + ')">' +
      '<td>' + gradeBadge(o.grade, o.score) + '</td>' +
      '<td><strong>' + o.symbol + '</strong></td>' +
      '<td>' + exLabel(o.buy_exchange) + ' → ' + exLabel(o.sell_exchange) + '</td>' +
      '<td>$' + fmtPrice(o.buy_ask) + '</td>' +
      '<td>$' + fmtPrice(o.sell_bid) + '</td>' +
      '<td>+' + o.gross_spread_pct.toFixed(2) + '%</td>' +
      '<td class="' + cls + '">' + (o.net_spread_pct>=0?'+':'') + o.net_spread_pct.toFixed(2) + '%</td>' +
      '<td class="' + cls + '">' + (o.net_profit_usd>=0?'+':'') + '$' + o.net_profit_usd.toFixed(2) + '</td>' +
      '<td>' + depthCell(o.book_verified, o.book_sufficient, o.min_book_depth_usd) + '</td>' +
      '<td>$' + (o.min_vol24h_usd/1e6).toFixed(2) + 'M</td>' +
      '<td>' + (o.common_chains||[]).slice(0,3).join(', ').toUpperCase() + '</td>' +
      '<td>' + transferBadge(o.transfer_status) + '</td>' +
      '<td onclick="event.stopPropagation()"><a href="' + o.buy_url + '" target="_blank">Al</a> · <a href="' + o.sell_url + '" target="_blank">Sat</a></td>' +
    '</tr>';
  }).join('') || '<tr><td colspan="13" style="color:var(--muted)">Seçili filtrede sonuç yok...</td></tr>';

  // Tab 3: Türkiye Özel (BtcTurk & Paribu)
  document.getElementById('trDexInfo').textContent = trDex.length + ' canlı DEX ↔ BtcTurk/Paribu çifti eşleşti';
  document.getElementById('bodyTrDex').innerHTML = trDex.slice(0, 35).map(o => {
    const cls = o.net_spread_pct > 0 ? 'pos' : 'neg';
    const tl = tryRate ? (' / ' + (o.net_profit_usd>=0?'+':'') + '₺' + Math.round(o.net_profit_usd * tryRate)) : '';
    const dir = o.direction === 'DEX -> CEX' ? ('DEX → ' + exLabel(o.cex_exchange)) : (exLabel(o.cex_exchange) + ' → DEX');
    return '<tr>' +
      '<td>' + gradeBadge(o.grade, o.score) + '</td>' +
      '<td><strong>' + o.symbol + '</strong></td>' +
      '<td><span class="chain">' + o.chain + '</span> ' + o.dex_id + '</td>' +
      '<td>' + dir + '</td>' +
      '<td>$' + fmtPrice(o.dex_price) + '</td>' +
      '<td>$' + fmtPrice(o.cex_price) + '</td>' +
      '<td>' + (o.gross_spread_pct>=0?'+':'') + o.gross_spread_pct.toFixed(2) + '%</td>' +
      '<td class="' + cls + '">' + (o.net_spread_pct>=0?'+':'') + o.net_spread_pct.toFixed(2) + '%</td>' +
      '<td class="' + cls + '">' + (o.net_profit_usd>=0?'+':'') + '$' + o.net_profit_usd.toFixed(2) + tl + '</td>' +
      '<td>' + depthCell(o.book_verified, o.book_sufficient, o.book_depth_usd) + '</td>' +
      '<td>$' + Math.round(o.pool_liquidity_usd/1000) + 'k</td>' +
      '<td><a href="' + o.dex_url + '" target="_blank">DEX</a> · <a href="' + o.cex_url + '" target="_blank">TR</a></td>' +
    '</tr>';
  }).join('') || '<tr><td colspan="12" style="color:var(--muted)">DEX ↔ BtcTurk/Paribu taranıyor...</td></tr>';

  document.getElementById('bodyTrCex').innerHTML = trCex.slice(0, 35).map(o => {
    const cls = o.net_spread_pct > 0 ? 'pos' : 'neg';
    const tl = tryRate ? (' / ' + (o.net_profit_usd>=0?'+':'') + '₺' + Math.round(o.net_profit_usd * tryRate)) : '';
    return '<tr>' +
      '<td>' + gradeBadge(o.grade, o.score) + '</td>' +
      '<td><strong>' + o.symbol + '</strong></td>' +
      '<td>' + exLabel(o.buy_exchange) + ' → ' + exLabel(o.sell_exchange) + '</td>' +
      '<td>$' + fmtPrice(o.buy_ask) + '</td>' +
      '<td>$' + fmtPrice(o.sell_bid) + '</td>' +
      '<td>+' + o.gross_spread_pct.toFixed(2) + '%</td>' +
      '<td class="' + cls + '">' + (o.net_spread_pct>=0?'+':'') + o.net_spread_pct.toFixed(2) + '%</td>' +
      '<td class="' + cls + '">' + (o.net_profit_usd>=0?'+':'') + '$' + o.net_profit_usd.toFixed(2) + tl + '</td>' +
      '<td>' + depthCell(o.book_verified, o.book_sufficient, o.min_book_depth_usd) + '</td>' +
      '<td>$' + (o.min_vol24h_usd/1e6).toFixed(2) + 'M</td>' +
      '<td><a href="' + o.buy_url + '" target="_blank">Al</a> · <a href="' + o.sell_url + '" target="_blank">Sat</a></td>' +
    '</tr>';
  }).join('') || '<tr><td colspan="11" style="color:var(--muted)">BtcTurk/Paribu ↔ Global fırsat yok...</td></tr>';

  // Tab 4: Tape
  document.getElementById('bodyTape').innerHTML = (s.tape || []).map(t =>
    '<tr>' +
      '<td>' + (t.status === 'CANLI' ? '<span class="badge b-ok">● CANLI</span>' : '<span class="badge b-warn">KAPANDI</span>') + '</td>' +
      '<td>' + gradeBadge(t.grade, 75) + '</td>' +
      '<td>' + t.kind + '</td>' +
      '<td><strong>' + t.symbol + '</strong></td>' +
      '<td>' + t.route + '</td>' +
      '<td>' + t.first_seen + '</td>' +
      '<td>' + t.last_seen + '</td>' +
      '<td>' + t.duration_sec + 's (' + t.scans_seen + 'x)</td>' +
      '<td class="pos">+' + t.current_net_pct.toFixed(2) + '%</td>' +
      '<td class="pos">+' + t.peak_net_pct.toFixed(2) + '%</td>' +
      '<td class="pos">+$' + t.peak_profit_usd.toFixed(2) + '</td>' +
    '</tr>'
  ).join('') || '<tr><td colspan="11" style="color:var(--muted)">Henüz kaydedilmiş net pozitif fırsat yok...</td></tr>';

  // Tab 5: Polymarket
  const pm = s.polymarket || {};
  if (pm.scanning) {
    document.getElementById('polyMeta').textContent = 'Polymarket canlı emir defterleri taranıyor (~8sn)...';
  } else if (pm.meta && pm.meta.events_scanned) {
    document.getElementById('polyMeta').textContent =
      'Taranan: ' + pm.meta.events_scanned + ' olay | ' + pm.meta.books_loaded + ' CLOB emir defteri | ' + pm.meta.ladder_pairs_checked + ' mantık çifti (' + Number(pm.meta.elapsed_sec||0).toFixed(1) + 's)';
  }
  document.getElementById('bodyPoly').innerHTML = (pm.opps || []).map(p =>
    '<tr>' +
      '<td><span class="chain">' + p.arb_type + '</span></td>' +
      '<td><strong>' + p.event_title + '</strong></td>' +
      '<td style="white-space:normal;max-width:300px">' + p.detail + '</td>' +
      '<td>$' + Number(p.cost).toFixed(4) + '</td>' +
      '<td class="pos">+' + Number(p.edge_pct).toFixed(2) + '%</td>' +
      '<td>' + (p.apy_pct ? '%' + Number(p.apy_pct).toFixed(1) + ' APY' : '-') + (p.days_left ? ' (' + Math.round(p.days_left) + 'g)' : '') + '</td>' +
      '<td style="color:var(--yellow);white-space:normal;max-width:220px">' + (p.warning || '-') + '</td>' +
      '<td><a href="https://polymarket.com/event/' + p.slug + '" target="_blank">Aç ↗</a></td>' +
    '</tr>'
  ).join('') || '<tr><td colspan="8" style="color:var(--muted)">Sonuç görmek için "Polymarket\\'i Şimdi Tara" butonuna basın.</td></tr>';
}

async function poll() {
  try {
    const r = await fetch('/api/state');
    const s = await r.json();
    if (s.alert_counter > lastAlertCounter && lastAlertCounter > 0) playBeep();
    lastAlertCounter = s.alert_counter;
    lastState = s;
    renderCurrent();
  } catch {}
}

poll();
setInterval(poll, 3000);
</script>
</body>
</html>"""


TRIGGER_EVENT = threading.Event()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        return

    def do_GET(self) -> None:
        if self.path == "/":
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(HTML_PAGE.encode("utf-8"))
            return
        if self.path == "/api/state":
            with STATE_LOCK:
                body = json.dumps(LATEST).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path == "/api/export.csv":
            buf = io.StringIO()
            w = csv.writer(buf)
            w.writerow(["status", "grade", "kind", "symbol", "route", "first_seen", "last_seen", "duration_sec", "peak_net_pct", "peak_profit_usd", "url"])
            with STATE_LOCK:
                for t in TAPE_HISTORY:
                    w.writerow([t["status"], t["grade"], t["kind"], t["symbol"], t["route"], t["first_seen"], t["last_seen"], t["duration_sec"], t["peak_net_pct"], t["peak_profit_usd"], t["url"]])
            self.send_response(200)
            self.send_header("Content-Type", "text/csv; charset=utf-8")
            self.send_header("Content-Disposition", "attachment; filename=arb_opportunities.csv")
            self.end_headers()
            self.wfile.write(buf.getvalue().encode("utf-8"))
            return
        self.send_response(404)
        self.end_headers()

    def do_POST(self) -> None:
        if self.path == "/api/config":
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length > 0 else b"{}"
            try:
                data = json.loads(raw.decode("utf-8"))
                with STATE_LOCK:
                    for key in ("trade_size_usd", "min_liquidity_usd", "alert_pct", "hide_suspended"):
                        if key in data:
                            CONFIG[key] = data[key]
                    LATEST["config"] = dict(CONFIG)
                TRIGGER_EVENT.set()
            except Exception:
                pass
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"ok":true}')
            return
        if self.path == "/api/scan":
            TRIGGER_EVENT.set()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"ok":true}')
            return
        if self.path == "/api/polymarket":
            threading.Thread(target=run_polymarket_async, daemon=True).start()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"ok":true}')
            return
        self.send_response(404)
        self.end_headers()


def main() -> None:
    parser = argparse.ArgumentParser(description="Pro Quant Arbitrage Terminal HUD v2.0")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--interval", type=int, default=25)
    args = parser.parse_args()
    CONFIG["interval_sec"] = max(10, args.interval)

    stop_event = threading.Event()
    t = threading.Thread(target=scanner_loop, args=(stop_event, TRIGGER_EVENT), daemon=True)
    t.start()

    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    print("=========================================================================")
    print("  PRO QUANT ARBITRAJ TERMINALI v2.0 BASLATILDI!")
    print(f"  Tarayicinizda acin: http://127.0.0.1:{args.port}")
    print(f"  9 Borsa + 7 Ag + L2 Emir Defteri VWAP | Telegram: {'ACIK' if NOTIFIER.enabled else 'KAPALI'}")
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
