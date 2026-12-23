"""Live Web HUD for Multi-Chain DEX Pool <-> 5-CEX & Cross-CEX Arbitrage Scanner.

Zero external packages required (pure Python 3 standard library).
Run on your computer:
  python hud.py
Then open http://127.0.0.1:8765 in Chrome/Edge.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from src.alerts import TelegramNotifier
from src.dex_cex_engine import scan_all_arbitrage


STATE_LOCK = threading.Lock()
CONFIG = {
    "chains": ["bsc", "solana", "base", "arbitrum"],
    "trade_size_usd": 500.0,
    "min_liquidity_usd": 100000.0,
    "min_cex_vol_usd": 500000.0,
    "max_contracts": 90,
    "alert_pct": 0.60,
    "hide_suspended": True,
    "interval_sec": 25,
}

LATEST = {
    "scanning": True,
    "scan_count": 0,
    "alert_counter": 0,
    "dex_opps": [],
    "cex_opps": [],
    "meta": {},
    "config": CONFIG,
}

NOTIFIER = TelegramNotifier()


def scanner_loop(stop_event: threading.Event) -> None:
    while not stop_event.is_set():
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
            for o in dex_opps[:5]:
                if o.net_spread_pct >= cfg["alert_pct"] and o.transfer_status != "SUSPENDED_TRAP":
                    alert_hit = True
                    NOTIFIER.send_once(
                        f"dex:{o.symbol}:{o.chain}:{o.cex_exchange}",
                        f"[DEX<->CEX] {o.symbol} ({o.chain.upper()}) {o.direction} {o.cex_exchange.upper()}\n"
                        f"DEX: ${o.dex_price:.5f} | CEX: ${o.cex_price:.5f}\n"
                        f"Net: +{o.net_spread_pct:.2f}% (+${o.net_profit_usd:.2f})\n{o.dex_url}",
                    )
            for o in cex_opps[:5]:
                if o.net_spread_pct >= cfg["alert_pct"] and o.transfer_status != "SUSPENDED_TRAP":
                    alert_hit = True
                    NOTIFIER.send_once(
                        f"cex:{o.symbol}:{o.buy_exchange}:{o.sell_exchange}",
                        f"[CEX<->CEX] {o.symbol}: {o.buy_exchange.upper()} -> {o.sell_exchange.upper()}\n"
                        f"Net: +{o.net_spread_pct:.2f}% (+${o.net_profit_usd:.2f})",
                    )

            with STATE_LOCK:
                LATEST["scanning"] = False
                LATEST["scan_count"] += 1
                if alert_hit:
                    LATEST["alert_counter"] += 1
                LATEST["dex_opps"] = [dataclasses.asdict(o) for o in dex_opps[:35]]
                LATEST["cex_opps"] = [dataclasses.asdict(o) for o in cex_opps[:35]]
                LATEST["meta"] = meta
                LATEST["config"] = dict(CONFIG)
        except Exception as e:
            with STATE_LOCK:
                LATEST["scanning"] = False
                LATEST["meta"] = {"errors": [str(e)], "timestamp": time.strftime("%H:%M:%S")}

        stop_event.wait(float(cfg["interval_sec"]))


HTML_PAGE = """<!doctype html>
<html lang="tr">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>Crypto Arbitraj Tarayici (DEX Havuzu <-> 5 Borsa)</title>
<style>
  :root {
    --bg: #090d14; --card: #111826; --border: #202d42;
    --text: #e8eef7; --muted: #8a9bb5;
    --green: #16c784; --yellow: #f5b942; --red: #ea3943; --blue: #38bdf8;
  }
  * { box-sizing: border-box; font-family: Inter, Segoe UI, system-ui, sans-serif; }
  body { margin: 0; background: var(--bg); color: var(--text); padding: 16px; }
  .wrap { max-width: 1220px; margin: 0 auto; display: flex; flex-direction: column; gap: 14px; }
  .top { display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 10px; }
  .title { font-size: 19px; font-weight: 800; }
  .sub { font-size: 12px; color: var(--muted); }
  .card { background: var(--card); border: 1px solid var(--border); border-radius: 12px; padding: 14px; }
  .controls { display: flex; gap: 10px; flex-wrap: wrap; align-items: end; }
  label { display: flex; flex-direction: column; gap: 4px; font-size: 11px; color: var(--muted); }
  input, select, button {
    background: #0c121e; color: var(--text); border: 1px solid var(--border);
    border-radius: 8px; padding: 7px 10px; font-size: 13px;
  }
  button { cursor: pointer; font-weight: 600; }
  button.primary { background: #1d4ed8; border-color: #3b82f6; }
  .tabs { display: flex; gap: 8px; }
  .tab { padding: 8px 14px; border-radius: 8px; border: 1px solid var(--border); background: #0d1320; color: var(--muted); cursor: pointer; font-weight: 700; }
  .tab.active { background: #17253d; color: var(--text); border-color: var(--blue); }
  table { width: 100%; border-collapse: collapse; font-size: 13px; }
  th, td { padding: 8px 10px; border-bottom: 1px solid #1b2638; text-align: left; }
  th { color: var(--muted); font-size: 11px; text-transform: uppercase; letter-spacing: .4px; }
  tr:hover { background: rgba(56,189,248,.05); }
  .pos { color: var(--green); font-weight: 800; }
  .neg { color: var(--muted); }
  .badge { font-size: 11px; padding: 3px 8px; border-radius: 999px; font-weight: 700; display: inline-block; }
  .b-ok { background: rgba(22,199,132,.16); color: var(--green); border: 1px solid rgba(22,199,132,.4); }
  .b-warn { background: rgba(245,185,66,.16); color: var(--yellow); border: 1px solid rgba(245,185,66,.4); }
  .b-trap { background: rgba(234,57,67,.18); color: #fda4af; border: 1px solid rgba(234,57,67,.5); }
  .chain { font-size: 11px; padding: 2px 6px; border-radius: 5px; background: #182336; color: var(--blue); font-weight: 700; text-transform: uppercase; }
  a { color: var(--blue); text-decoration: none; font-weight: 600; }
  a:hover { text-decoration: underline; }
</style>
</head>
<body>
<div class="wrap">
  <div class="top">
    <div>
      <div class="title">Coklu Ag DEX Havuzu &lt;-&gt; 6 Borsa Canli Arbitraj Tarayici</div>
      <div id="metaLine" class="sub">Ilk tarama yapiliyor (Binance, Bybit, OKX, Gate, KuCoin, BtcTurk + BSC/Solana/Base/Arbitrum)...</div>
    </div>
    <div style="display:flex;gap:8px;align-items:center">
      <button id="soundBtn" onclick="toggleSound()">🔊 Sesli Alarm: ACIK</button>
      <span id="statusPill" class="badge b-warn">TARANIYOR...</span>
    </div>
  </div>

  <div class="card">
    <div class="controls">
      <label>Islem Tutari ($)
        <input id="inSize" type="number" value="500" step="50" style="width:100px" />
      </label>
      <label>Min Havuz Likiditesi ($)
        <input id="inLiq" type="number" value="100000" step="25000" style="width:130px" />
      </label>
      <label>Alarm Esigi (Net %)
        <input id="inAlert" type="number" value="0.60" step="0.10" style="width:105px" />
      </label>
      <label>Ag Filtresi
        <select id="selChain">
          <option value="all">Tumu (BSC/SOL/BASE/ARB)</option>
          <option value="bsc">Sadece BSC</option>
          <option value="solana">Sadece Solana</option>
          <option value="base">Sadece Base</option>
          <option value="arbitrum">Sadece Arbitrum</option>
        </select>
      </label>
      <label>Borsa Filtresi
        <select id="selEx">
          <option value="all">Tum Borsalar (6)</option>
          <option value="btcturk">Sadece BtcTurk (USDT/TRY)</option>
          <option value="binance">Sadece Binance</option>
        </select>
      </label>
      <label style="flex-direction:row;align-items:center;gap:6px;padding-bottom:8px">
        <input id="chkHide" type="checkbox" checked /> Kapali yatirma/cekme tuzaklarini gizle
      </label>
      <button class="primary" onclick="saveConfig()">Ayarlari Uygula</button>
    </div>
  </div>

  <div class="tabs">
    <div id="tabDex" class="tab active" onclick="setTab('dex')">1. DEX Havuzu &lt;-&gt; Borsa (<span id="cntDex">0</span>)</div>
    <div id="tabCex" class="tab" onclick="setTab('cex')">2. Borsa &lt;-&gt; Borsa (<span id="cntCex">0</span>)</div>
  </div>

  <div id="panelDex" class="card">
    <table>
      <thead>
        <tr>
          <th>Token</th><th>Ag / DEX</th><th>Yon</th><th>DEX ($)</th><th>Borsa ($)</th>
          <th>Brut</th><th>Slipaj</th><th>Net %</th><th>Net ($)</th><th>Likidite</th><th>Transfer</th><th>Linkler</th>
        </tr>
      </thead>
      <tbody id="bodyDex"></tbody>
    </table>
  </div>

  <div id="panelCex" class="card" style="display:none">
    <table>
      <thead>
        <tr>
          <th>Token</th><th>Al -&gt; Sat</th><th>Alis ($)</th><th>Satis ($)</th>
          <th>Brut</th><th>Net %</th><th>Net ($)</th><th>24s Hacim</th><th>Aglar</th><th>Transfer</th><th>Linkler</th>
        </tr>
      </thead>
      <tbody id="bodyCex"></tbody>
    </table>
  </div>
</div>

<script>
let currentTab = 'dex';
let soundOn = true;
let lastAlertCounter = 0;
let audioCtx = null;

function playBeep() {
  if (!soundOn) return;
  try {
    if (!audioCtx) audioCtx = new (window.AudioContext || window.webkitAudioContext)();
    if (audioCtx.state === 'suspended') audioCtx.resume();
    const now = audioCtx.currentTime;
    [880, 1175].forEach((f, i) => {
      const o = audioCtx.createOscillator();
      const g = audioCtx.createGain();
      o.frequency.setValueAtTime(f, now + i * 0.12);
      g.gain.setValueAtTime(0.16, now + i * 0.12);
      g.gain.exponentialRampToValueAtTime(0.001, now + i * 0.12 + 0.18);
      o.connect(g); g.connect(audioCtx.destination);
      o.start(now + i * 0.12); o.stop(now + i * 0.12 + 0.19);
    });
  } catch {}
}

function toggleSound() {
  soundOn = !soundOn;
  document.getElementById('soundBtn').textContent = soundOn ? '🔊 Sesli Alarm: ACIK' : '🔇 Sesli Alarm: KAPALI';
  if (soundOn) playBeep();
}

function setTab(t) {
  currentTab = t;
  document.getElementById('tabDex').className = t === 'dex' ? 'tab active' : 'tab';
  document.getElementById('tabCex').className = t === 'cex' ? 'tab active' : 'tab';
  document.getElementById('panelDex').style.display = t === 'dex' ? 'block' : 'none';
  document.getElementById('panelCex').style.display = t === 'cex' ? 'block' : 'none';
}

function badgeHtml(st) {
  if (st === 'OPEN_VERIFIED') return '<span class="badge b-ok">ACIK (DOGRULANDI)</span>';
  if (st === 'SUSPENDED_TRAP') return '<span class="badge b-trap">KAPALI (TUZAK!)</span>';
  return '<span class="badge b-warn">BORSADA KONTROL ET</span>';
}

function fmtPrice(p) {
  if (p >= 1) return p.toFixed(4);
  if (p >= 0.01) return p.toFixed(5);
  return p.toFixed(7);
}

function exLabel(name) {
  if (name === 'btcturk_try') return 'BTCTURK(TRY)';
  if (name === 'btcturk') return 'BTCTURK(USDT)';
  return name.toUpperCase();
}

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

async function refresh() {
  try {
    const r = await fetch('/api/state');
    const s = await r.json();

    if (s.alert_counter > lastAlertCounter && lastAlertCounter > 0) {
      playBeep();
    }
    lastAlertCounter = s.alert_counter;

    const pill = document.getElementById('statusPill');
    pill.textContent = s.scanning ? 'TARANIYOR...' : ('CANLI #' + s.scan_count + ' (' + (s.meta.timestamp || '') + ')');
    pill.className = s.scanning ? 'badge b-warn' : 'badge b-ok';

    if (s.meta && s.meta.cex_symbols_loaded) {
      document.getElementById('metaLine').textContent =
        '6 Borsa: ' + s.meta.cex_symbols_loaded + ' coin | Dogrulanmis kontrat: ' + s.meta.verified_contracts_total +
        ' (Taranan: ' + s.meta.contracts_scanned + ' | Havuz: ' + s.meta.dex_pools_matched + ') | Sure: ' +
        Number(s.meta.elapsed_sec || 0).toFixed(1) + 's';
    }

    const chainFilter = document.getElementById('selChain').value;
    const exFilter = document.getElementById('selEx').value;
    const matchEx = (ex) => exFilter === 'all' || (exFilter === 'btcturk' ? ex.startsWith('btcturk') : ex === exFilter);

    const dexRows = (s.dex_opps || []).filter(o => (chainFilter === 'all' || o.chain === chainFilter) && matchEx(o.cex_exchange));
    const cexRows = (s.cex_opps || []).filter(o => matchEx(o.buy_exchange) || matchEx(o.sell_exchange));

    document.getElementById('cntDex').textContent = dexRows.length;
    document.getElementById('cntCex').textContent = cexRows.length;

    document.getElementById('bodyDex').innerHTML = dexRows.map(o => {
      const cls = o.net_spread_pct > 0 ? 'pos' : 'neg';
      const dirText = o.direction === 'DEX -> CEX'
        ? 'DEX -> ' + exLabel(o.cex_exchange)
        : exLabel(o.cex_exchange) + ' -> DEX';
      return '<tr>' +
        '<td><strong>' + o.symbol + '</strong></td>' +
        '<td><span class="chain">' + o.chain + '</span> ' + o.dex_id + '</td>' +
        '<td>' + dirText + '</td>' +
        '<td>$' + fmtPrice(o.dex_price) + '</td>' +
        '<td>$' + fmtPrice(o.cex_price) + '</td>' +
        '<td>' + (o.gross_spread_pct >= 0 ? '+' : '') + o.gross_spread_pct.toFixed(2) + '%</td>' +
        '<td>' + o.slippage_pct.toFixed(2) + '%</td>' +
        '<td class="' + cls + '">' + (o.net_spread_pct >= 0 ? '+' : '') + o.net_spread_pct.toFixed(2) + '%</td>' +
        '<td class="' + cls + '">' + (o.net_profit_usd >= 0 ? '+' : '') + '$' + o.net_profit_usd.toFixed(2) + '</td>' +
        '<td>$' + Math.round(o.pool_liquidity_usd / 1000) + 'k</td>' +
        '<td>' + badgeHtml(o.transfer_status) + '</td>' +
        '<td><a href="' + o.dex_url + '" target="_blank">DEX</a> · <a href="' + o.cex_url + '" target="_blank">CEX</a></td>' +
      '</tr>';
    }).join('') || '<tr><td colspan="12" style="color:var(--muted)">Secili filtrede sonuc yok...</td></tr>';

    document.getElementById('bodyCex').innerHTML = cexRows.map(o => {
      const cls = o.net_spread_pct > 0 ? 'pos' : 'neg';
      return '<tr>' +
        '<td><strong>' + o.symbol + '</strong></td>' +
        '<td>' + exLabel(o.buy_exchange) + ' -> ' + exLabel(o.sell_exchange) + '</td>' +
        '<td>$' + fmtPrice(o.buy_ask) + '</td>' +
        '<td>$' + fmtPrice(o.sell_bid) + '</td>' +
        '<td>+' + o.gross_spread_pct.toFixed(2) + '%</td>' +
        '<td class="' + cls + '">' + (o.net_spread_pct >= 0 ? '+' : '') + o.net_spread_pct.toFixed(2) + '%</td>' +
        '<td class="' + cls + '">' + (o.net_profit_usd >= 0 ? '+' : '') + '$' + o.net_profit_usd.toFixed(2) + '</td>' +
        '<td>$' + (o.min_vol24h_usd / 1e6).toFixed(2) + 'M</td>' +
        '<td>' + (o.common_chains || []).join(', ').toUpperCase() + '</td>' +
        '<td>' + badgeHtml(o.transfer_status) + '</td>' +
        '<td><a href="' + o.buy_url + '" target="_blank">Al</a> · <a href="' + o.sell_url + '" target="_blank">Sat</a></td>' +
      '</tr>';
    }).join('') || '<tr><td colspan="11" style="color:var(--muted)">Secili filtrede sonuc yok...</td></tr>';
  } catch {}
}

refresh();
setInterval(refresh, 3000);
</script>
</body>
</html>"""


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
            except Exception:
                pass
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"ok":true}')
            return
        self.send_response(404)
        self.end_headers()


def main() -> None:
    parser = argparse.ArgumentParser(description="Live Web HUD for Multi-Chain DEX <-> 5-CEX Arbitrage Scanner")
    parser.add_argument("--port", type=int, default=8765, help="Local port (default: 8765)")
    parser.add_argument("--interval", type=int, default=25, help="Scan interval in seconds (default: 25)")
    args = parser.parse_args()
    CONFIG["interval_sec"] = max(10, args.interval)

    stop_event = threading.Event()
    t = threading.Thread(target=scanner_loop, args=(stop_event,), daemon=True)
    t.start()

    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    print("=========================================================================")
    print("  Crypto Arbitraj Tarayici Web HUD Baslatildi!")
    print(f"  Tarayicinizda acin: http://127.0.0.1:{args.port}")
    print(f"  Tarama sikligi    : {CONFIG['interval_sec']} sn | Telegram: {'ACIK' if NOTIFIER.enabled else 'KAPALI'}")
    print("  Durdurmak icin Ctrl+C basin.")
    print("=========================================================================")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop_event.set()
        server.server_close()


if __name__ == "__main__":
    main()
