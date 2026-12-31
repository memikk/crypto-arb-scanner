let currentTab = 'all';
let soundOn = true;
let lastAlertCounter = 0;
let lastState = null;
let audioCtx = null;
let renderedRows = [];
let configHydrated = false;

const EXCHANGE_NAMES = {
  binance: 'Binance',
  bybit: 'Bybit',
  okx: 'OKX',
  gate: 'Gate.io',
  kucoin: 'KuCoin',
  bitget: 'Bitget',
  mexc: 'MEXC',
  btcturk: 'BtcTurk (USDT)',
  btcturk_try: 'BtcTurk (TRY)',
};

const CHAIN_NAMES = {
  solana: 'Solana',
  bsc: 'BSC',
  base: 'Base',
  arbitrum: 'Arbitrum',
  polygon: 'Polygon',
  avalanche: 'Avalanche',
  ethereum: 'Ethereum',
};

function escHtml(v) {
  return String(v ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

function fmtPrice(p) {
  const n = Number(p || 0);
  if (n <= 0) return '0';
  if (n >= 1000) return n.toFixed(2);
  if (n >= 10) return n.toFixed(3);
  if (n >= 1) return n.toFixed(4);
  if (n >= 0.01) return n.toFixed(5);
  return n.toFixed(7);
}

function fmtCompactUsd(v) {
  const n = Number(v || 0);
  if (n >= 1e6) return '$' + (n / 1e6).toFixed(2) + 'M';
  if (n >= 1e3) return '$' + (n / 1e3).toFixed(1) + 'k';
  return '$' + Math.round(n);
}

function fmtDuration(sec) {
  const s = Math.max(0, Math.round(Number(sec || 0)));
  if (s < 60) return s + ' sn';
  const m = Math.floor(s / 60);
  const rem = s % 60;
  return m + ' dk ' + rem + ' sn';
}

function venueLabel(code) {
  return EXCHANGE_NAMES[code] || String(code || '').toUpperCase();
}

function venueHtml(code) {
  if (code === 'btcturk') {
    return '<span class="venue-tr">BtcTurk<span class="tr-tag">USDT</span></span>';
  }
  if (code === 'btcturk_try') {
    return '<span class="venue-tr">BtcTurk<span class="tr-tag">TRY</span></span>';
  }
  return '<span class="venue-name">' + escHtml(venueLabel(code)) + '</span>';
}

function dexVenueHtml(dexId) {
  const raw = String(dexId || 'DEX');
  const label = raw.charAt(0).toUpperCase() + raw.slice(1);
  return '<span class="venue-name">' + escHtml(label) + '</span>';
}

function gradeHtml(grade, score) {
  const cls =
    grade === 'A+' ? 'grade-ap' :
    grade === 'A' ? 'grade-a' :
    grade === 'B' ? 'grade-b' : 'grade-c';
  return '<span class="grade-tag ' + cls + '" title="Kalite Skoru: ' + escHtml(score) + '/100">' + escHtml(grade) + '</span>';
}

function getTryRate() {
  const rates = lastState && lastState.meta && lastState.meta.usdt_try_rates;
  if (!rates) return 0;
  if (rates.btcturk) return (rates.btcturk.bid + rates.btcturk.ask) / 2;
  if (rates.binance) return (rates.binance.bid + rates.binance.ask) / 2;
  return 0;
}

function isProfitable(o) {
  return (
    o &&
    Number(o.net_spread_pct) > 0 &&
    Number(o.net_profit_usd) > 0 &&
    o.grade !== 'TUZAK' &&
    o.transfer_status !== 'SUSPENDED_TRAP' &&
    o.transfer_status !== 'THIN_BOOK'
  );
}

function normalizeRows(state) {
  const rows = [];
  for (const o of state.dex_opps || []) {
    if (!isProfitable(o)) continue;
    const isDexBuy = o.direction === 'DEX -> CEX';
    rows.push({
      kind: 'dex',
      raw: o,
      symbol: o.symbol,
      grade: o.grade,
      score: o.score,
      chain: o.chain,
      isBtcTurk: String(o.cex_exchange || '').startsWith('btcturk'),
      exchanges: [o.cex_exchange],
      buyVenueHtml: isDexBuy ? dexVenueHtml(o.dex_id) : venueHtml(o.cex_exchange),
      sellVenueHtml: isDexBuy ? venueHtml(o.cex_exchange) : dexVenueHtml(o.dex_id),
      buyPrice: isDexBuy ? o.dex_price : o.cex_price,
      sellPrice: isDexBuy ? o.cex_price : o.dex_price,
      netPct: o.net_spread_pct,
      netUsd: o.net_profit_usd,
      liqPrimary: o.book_verified ? ('L2 ' + fmtCompactUsd(o.book_depth_usd)) : ('Havuz ' + fmtCompactUsd(o.pool_liquidity_usd)),
      liqSecondary: o.book_verified ? ('Havuz ' + fmtCompactUsd(o.pool_liquidity_usd)) : 'Top-of-book',
      transferStatus: o.transfer_status,
      buyUrl: isDexBuy ? o.dex_url : o.cex_url,
      sellUrl: isDexBuy ? o.cex_url : o.dex_url,
    });
  }

  for (const o of state.cex_opps || []) {
    if (!isProfitable(o)) continue;
    rows.push({
      kind: 'cex',
      raw: o,
      symbol: o.symbol,
      grade: o.grade,
      score: o.score,
      chain: null,
      isBtcTurk:
        String(o.buy_exchange || '').startsWith('btcturk') ||
        String(o.sell_exchange || '').startsWith('btcturk'),
      exchanges: [o.buy_exchange, o.sell_exchange],
      buyVenueHtml: venueHtml(o.buy_exchange),
      sellVenueHtml: venueHtml(o.sell_exchange),
      buyPrice: o.buy_ask,
      sellPrice: o.sell_bid,
      netPct: o.net_spread_pct,
      netUsd: o.net_profit_usd,
      liqPrimary: o.book_verified ? ('L2 ' + fmtCompactUsd(o.min_book_depth_usd)) : ('24s ' + fmtCompactUsd(o.min_vol24h_usd)),
      liqSecondary: '24s ' + fmtCompactUsd(o.min_vol24h_usd),
      transferStatus: o.transfer_status,
      buyUrl: o.buy_url,
      sellUrl: o.sell_url,
    });
  }

  rows.sort(
    (a, b) =>
      Number(b.transferStatus === 'OPEN_VERIFIED') - Number(a.transferStatus === 'OPEN_VERIFIED') ||
      (b.netPct - a.netPct) ||
      (b.score - a.score)
  );
  return rows;
}

function playChime() {
  if (!soundOn) return;
  try {
    if (!audioCtx) audioCtx = new (window.AudioContext || window.webkitAudioContext)();
    if (audioCtx.state === 'suspended') audioCtx.resume();
    const now = audioCtx.currentTime;
    [784, 1046.5].forEach((freq, idx) => {
      const osc = audioCtx.createOscillator();
      const gain = audioCtx.createGain();
      osc.type = 'sine';
      osc.frequency.setValueAtTime(freq, now + idx * 0.11);
      gain.gain.setValueAtTime(0.09, now + idx * 0.11);
      gain.gain.exponentialRampToValueAtTime(0.001, now + idx * 0.11 + 0.18);
      osc.connect(gain);
      gain.connect(audioCtx.destination);
      osc.start(now + idx * 0.11);
      osc.stop(now + idx * 0.11 + 0.19);
    });
  } catch {}
}

function toggleSound() {
  soundOn = !soundOn;
  document.getElementById('iconSoundOn').hidden = !soundOn;
  document.getElementById('iconSoundOff').hidden = soundOn;
  document.getElementById('btnSound').classList.toggle('btn-muted-active', !soundOn);
  if (soundOn) playChime();
}

function setTab(tab) {
  currentTab = tab;
  const tabs = ['all', 'dex', 'cex', 'btcturk', 'history'];
  tabs.forEach((id) => {
    const el = document.getElementById('tab' + id.charAt(0).toUpperCase() + id.slice(1));
    if (el) {
      el.classList.toggle('active', id === tab);
      el.setAttribute('aria-selected', id === tab ? 'true' : 'false');
    }
  });

  const isHistory = tab === 'history';
  document.getElementById('panelLive').hidden = isHistory;
  document.getElementById('panelHistory').hidden = !isHistory;
  document.getElementById('liveFilters').hidden = isHistory;
  document.getElementById('selChain').hidden = tab === 'cex';
  document.getElementById('selExchange').hidden = tab === 'btcturk';
  render();
}

function render() {
  if (!lastState) return;
  const s = lastState;
  const meta = s.meta || {};
  const tryRate = getTryRate();

  // Topbar status & USDT/TRY pill
  const dot = document.getElementById('statusDot');
  const statusText = document.getElementById('statusText');
  if (s.scanning) {
    dot.className = 'dot dot-scanning';
    statusText.textContent = s.scan_count > 0 ? ('Güncelleniyor · #' + s.scan_count) : 'İlk tarama yapılıyor...';
  } else {
    dot.className = 'dot dot-live';
    statusText.textContent = 'Canlı · ' + (meta.timestamp || '') + ' (' + Number(meta.elapsed_sec || 0).toFixed(1) + ' sn)';
  }

  const fxPill = document.getElementById('fxRatePill');
  const rates = meta.usdt_try_rates || {};
  const fxItems = [];
  if (rates.btcturk) fxItems.push('<span>BtcTurk USDT/TRY <strong>' + rates.btcturk.bid.toFixed(2) + '</strong></span>');
  if (rates.binance) fxItems.push('<span>Binance <strong>' + rates.binance.bid.toFixed(2) + '</strong></span>');
  if (fxItems.length) {
    fxPill.innerHTML = fxItems.join('<span style="opacity:.3">|</span>');
    fxPill.hidden = false;
  } else {
    fxPill.hidden = true;
  }

  // Normalize all strictly profitable opportunities
  const allRows = normalizeRows(s);
  const dexAll = allRows.filter((r) => r.kind === 'dex');
  const cexAll = allRows.filter((r) => r.kind === 'cex');
  const btcturkAll = allRows.filter((r) => r.isBtcTurk);
  const historyRows = (s.tape || []).filter((t) => Number(t.peak_net_pct) > 0);

  // KPI strip
  document.getElementById('kpiCount').textContent = allRows.length;
  document.getElementById('kpiCountSub').textContent =
    dexAll.length + ' DEX ↔ Borsa · ' + cexAll.length + ' Borsa ↔ Borsa';

  const bestOverall = [...allRows].sort((a, b) => b.netPct - a.netPct)[0];
  if (bestOverall) {
    document.getElementById('kpiBest').textContent = '+' + bestOverall.netPct.toFixed(2) + '%';
    const tryTxt = tryRate ? (' · ₺' + Math.round(bestOverall.netUsd * tryRate)) : '';
    document.getElementById('kpiBestSub').textContent =
      bestOverall.symbol + ' · +$' + bestOverall.netUsd.toFixed(2) + tryTxt;
  } else {
    document.getElementById('kpiBest').textContent = '—';
    document.getElementById('kpiBestSub').textContent = s.scanning ? 'Fırsatlar taranıyor...' : 'Şu an net kârlı fırsat yok';
  }

  const bestBtc = [...btcturkAll].sort((a, b) => b.netPct - a.netPct)[0];
  if (bestBtc) {
    document.getElementById('kpiBtcTurk').textContent = '+' + bestBtc.netPct.toFixed(2) + '%';
    const tryTxt = tryRate ? (' · ₺' + Math.round(bestBtc.netUsd * tryRate)) : '';
    document.getElementById('kpiBtcTurkSub').textContent =
      bestBtc.symbol + ' · +$' + bestBtc.netUsd.toFixed(2) + tryTxt;
  } else {
    document.getElementById('kpiBtcTurk').textContent = '—';
    document.getElementById('kpiBtcTurkSub').textContent = 'Şu an kârlı BtcTurk fırsatı yok';
  }

  // Tab counts
  document.getElementById('cntAll').textContent = allRows.length;
  document.getElementById('cntDex').textContent = dexAll.length;
  document.getElementById('cntCex').textContent = cexAll.length;
  document.getElementById('cntBtcturk').textContent = btcturkAll.length;
  document.getElementById('cntHistory').textContent = historyRows.length;

  // Apply tab + user filters
  let filtered = allRows;
  if (currentTab === 'dex') filtered = dexAll;
  else if (currentTab === 'cex') filtered = cexAll;
  else if (currentTab === 'btcturk') filtered = btcturkAll;

  const q = (document.getElementById('inSearch').value || '').trim().toUpperCase();
  const exFilter = currentTab === 'btcturk' ? 'btcturk' : document.getElementById('selExchange').value;
  const chainFilter = currentTab === 'cex' ? 'all' : document.getElementById('selChain').value;

  filtered = filtered.filter((r) => {
    if (q && !r.symbol.toUpperCase().includes(q)) return false;
    if (exFilter !== 'all') {
      const ok = r.exchanges.some((e) => (exFilter === 'btcturk' ? e.startsWith('btcturk') : e === exFilter));
      if (!ok) return false;
    }
    if (chainFilter !== 'all' && r.chain !== chainFilter) return false;
    return true;
  });

  renderedRows = filtered;

  // Render live table
  const tbody = document.getElementById('bodyLive');
  if (!filtered.length) {
    const title = s.scanning && s.scan_count === 0
      ? 'Canlı piyasa verileri taranıyor...'
      : 'Şu an net kârlı arbitraj fırsatı bulunmuyor';
    const desc = s.scanning && s.scan_count === 0
      ? '8 borsa ve 7 ağda fiyatlar, kontratlar ve L2 emir defterleri doğrulanıyor.'
      : 'Komisyon, gas ve L2 emir defteri slipajı düşüldüğünde net kârı pozitif olan bir fırsat çıktığında burada otomatik olarak listelenecektir.';
    tbody.innerHTML =
      '<tr><td colspan="8"><div class="empty-state">' +
      '<div class="empty-title">' + escHtml(title) + '</div>' +
      '<div class="empty-desc">' + escHtml(desc) + '</div>' +
      '</div></td></tr>';
  } else {
    tbody.innerHTML = filtered.slice(0, 60).map((r, idx) => {
      const subTag = r.kind === 'dex' ? (CHAIN_NAMES[r.chain] || r.chain) : 'Spot';
      const tryStr = tryRate ? ('₺' + Math.round(r.netUsd * tryRate).toLocaleString('tr-TR')) : '';
      const isOpen = r.transferStatus === 'OPEN_VERIFIED';
      const transferHtml = isOpen
        ? '<span class="transfer-pill open"><span class="dot dot-live"></span>Açık</span>'
        : '<span class="transfer-pill warn"><span class="dot dot-warn"></span>Kontrol et</span>';

      return (
        '<tr class="clickable" onclick="openDetail(' + idx + ')">' +
          '<td><div class="token-cell">' +
            gradeHtml(r.grade, r.score) +
            '<div><span class="token-name">' + escHtml(r.symbol) + '</span>' +
            '<span class="token-meta">' + escHtml(subTag) + '</span></div>' +
          '</div></td>' +
          '<td><div class="route-cell">' +
            r.buyVenueHtml + '<span class="route-arrow">→</span>' + r.sellVenueHtml +
          '</div></td>' +
          '<td class="num"><div class="price-pair">' +
            '<span class="price-buy">$' + fmtPrice(r.buyPrice) + '</span>' +
            '<span class="price-sell">$' + fmtPrice(r.sellPrice) + '</span>' +
          '</div></td>' +
          '<td class="num"><span class="profit-pct">+' + r.netPct.toFixed(2) + '%</span></td>' +
          '<td class="num">' +
            '<span class="profit-usd">+$' + r.netUsd.toFixed(2) + '</span>' +
            (tryStr ? '<span class="profit-try">' + escHtml(tryStr) + '</span>' : '') +
          '</td>' +
          '<td class="num">' +
            '<span class="liq-main">' + escHtml(r.liqPrimary) + '</span>' +
            '<span class="liq-sub">' + escHtml(r.liqSecondary) + '</span>' +
          '</td>' +
          '<td>' + transferHtml + '</td>' +
          '<td class="num" onclick="event.stopPropagation()">' +
            '<div class="action-links">' +
              '<a class="action-link" href="' + escHtml(r.buyUrl) + '" target="_blank" rel="noopener">Al ↗</a>' +
              '<a class="action-link" href="' + escHtml(r.sellUrl) + '" target="_blank" rel="noopener">Sat ↗</a>' +
            '</div>' +
          '</td>' +
        '</tr>'
      );
    }).join('');
  }

  // Render history table
  const bodyHistory = document.getElementById('bodyHistory');
  if (!historyRows.length) {
    bodyHistory.innerHTML =
      '<tr><td colspan="7"><div class="empty-state">' +
      '<div class="empty-title">Henüz kaydedilmiş kârlı fırsat yok</div>' +
      '<div class="empty-desc">Oturum boyunca yakalanan net kârlı fırsatlar açık kalma süreleriyle birlikte burada kaydedilir.</div>' +
      '</div></td></tr>';
  } else {
    bodyHistory.innerHTML = historyRows.map((t) => {
      const liveBadge = t.status === 'CANLI'
        ? '<span class="transfer-pill open"><span class="dot dot-live"></span>Canlı</span>'
        : '<span class="transfer-pill"><span class="dot" style="background:var(--text-muted)"></span>Kapandı</span>';
      return (
        '<tr>' +
          '<td>' + liveBadge + '</td>' +
          '<td><div class="token-cell">' + gradeHtml(t.grade, 75) + '<span class="token-name">' + escHtml(t.symbol) + '</span></div></td>' +
          '<td style="color:var(--text-secondary)">' + escHtml(t.route) + '</td>' +
          '<td class="num mono" style="color:var(--text-secondary)">' + escHtml(t.first_seen) + ' – ' + escHtml(t.last_seen) + '</td>' +
          '<td class="num mono" style="color:var(--text-secondary)">' + escHtml(fmtDuration(t.duration_sec)) + '</td>' +
          '<td class="num"><span class="profit-pct">+' + Number(t.current_net_pct).toFixed(2) + '%</span></td>' +
          '<td class="num"><span class="profit-usd">+' + Number(t.peak_net_pct).toFixed(2) + '%</span>' +
            '<span class="profit-try">+$' + Number(t.peak_profit_usd).toFixed(2) + '</span></td>' +
        '</tr>'
      );
    }).join('');
  }

  // Footer
  const byChain = meta.dex_pools_by_chain || {};
  const solPools = byChain.solana || 0;
  const dexPoolTxt = (meta.dex_pools_matched || 0) + ' DEX havuzu' + (solPools ? ' (Solana: ' + solPools + ')' : '');
  const footerParts = [
    '8 Borsa',
    '7 Ağ',
    (meta.contracts_scanned || 0) + ' kontrat',
    dexPoolTxt,
    'Elenen tuzak: ' + (meta.traps_flagged || 0),
    'Telegram: ' + (s.telegram_enabled ? 'Açık' : 'Kapalı'),
  ];
  document.getElementById('footerStats').textContent = footerParts.join(' · ');
}

function openDetail(idx) {
  const r = renderedRows[idx];
  if (!r) return;
  const o = r.raw;
  const tryRate = getTryRate();
  const tryStr = tryRate ? (' (≈ ₺' + Math.round(r.netUsd * tryRate).toLocaleString('tr-TR') + ')') : '';

  document.getElementById('detailTitle').textContent = r.symbol + ' — +' + r.netPct.toFixed(2) + '% Net Kâr';
  document.getElementById('detailSubtitle').textContent =
    (r.kind === 'dex' ? ('DEX ↔ Borsa · ' + (CHAIN_NAMES[r.chain] || r.chain).toUpperCase()) : 'Borsa ↔ Borsa Spot') +
    ' · Kalite Notu: ' + r.grade + ' (' + r.score + '/100)';

  let bodyHtml = '';
  if (r.kind === 'dex') {
    const isDexBuy = o.direction === 'DEX -> CEX';
    const buyText = isDexBuy
      ? '<strong>' + escHtml(CHAIN_NAMES[o.chain] || o.chain) + ' (' + escHtml(o.dex_id) + ')</strong> havuzundan <strong>$' + Number(o.trade_size_usd).toFixed(0) + '</strong> ile <strong>' + escHtml(o.symbol) + '</strong> al @ <span class="mono">$' + fmtPrice(o.dex_price) + '</span>'
      : '<strong>' + escHtml(venueLabel(o.cex_exchange)) + '</strong> üzerinden <strong>$' + Number(o.trade_size_usd).toFixed(0) + '</strong> ile <strong>' + escHtml(o.symbol) + '</strong> al @ <span class="mono">$' + fmtPrice(o.cex_price) + '</span>';
    const sellText = isDexBuy
      ? '<strong>' + escHtml(venueLabel(o.cex_exchange)) + '</strong> borsasında sat @ <span class="mono">$' + fmtPrice(o.cex_price) + '</span>'
      : '<strong>' + escHtml(CHAIN_NAMES[o.chain] || o.chain) + ' (' + escHtml(o.dex_id) + ')</strong> havuzunda sat @ <span class="mono">$' + fmtPrice(o.dex_price) + '</span>';
    const slipTotal = Number(o.dex_slippage_pct || 0) + Number(o.cex_slippage_pct || 0);

    bodyHtml =
      '<div class="step-card"><div class="step-num">1. Adım — Alış</div><div class="step-text">' + buyText + '</div></div>' +
      '<div class="step-card"><div class="step-num">2. Adım — Ağ Transferi (' + escHtml((CHAIN_NAMES[o.chain] || o.chain).toUpperCase()) + ')</div>' +
        '<div class="step-text">Transfer durumu: <strong>' + (o.transfer_status === 'OPEN_VERIFIED' ? 'Doğrulanmış Açık' : 'Borsada Kontrol Et') + '</strong></div>' +
        '<div class="contract-row"><span class="contract-addr">' + escHtml(o.contract) + '</span>' +
        '<button class="btn" style="height:26px;font-size:11.5px;padding:0 9px" type="button" onclick="copyContract(this, \'' + escHtml(o.contract) + '\')">Kopyala</button></div>' +
      '</div>' +
      '<div class="step-card"><div class="step-num">3. Adım — Satış</div><div class="step-text">' + sellText + '</div></div>' +
      '<div class="breakdown-grid">' +
        '<div class="breakdown-item"><div class="breakdown-label">Brüt Makas</div><div class="breakdown-val">+' + Number(o.gross_spread_pct).toFixed(2) + '%</div></div>' +
        '<div class="breakdown-item"><div class="breakdown-label">Komisyon + Gas</div><div class="breakdown-val">-' + Number(o.total_fee_pct).toFixed(2) + '%</div></div>' +
        '<div class="breakdown-item"><div class="breakdown-label">Slipaj</div><div class="breakdown-val">-' + slipTotal.toFixed(2) + '%</div></div>' +
        '<div class="breakdown-item"><div class="breakdown-label">Net Kâr</div><div class="breakdown-val pos">+$' + Number(o.net_profit_usd).toFixed(2) + '</div></div>' +
      '</div>' +
      (tryStr ? '<div style="font-size:12px;color:var(--text-secondary);text-align:right">TL Karşılığı: <strong class="mono pos">' + escHtml(tryStr.replace(/[()≈]/g, '').trim()) + '</strong></div>' : '') +
      (o.warning ? '<div class="modal-warn">' + escHtml(o.warning) + '</div>' : '') +
      '<div class="modal-actions">' +
        '<a class="btn" href="' + escHtml(r.buyUrl) + '" target="_blank" rel="noopener">Alış Sayfasını Aç ↗</a>' +
        '<a class="btn btn-primary" href="' + escHtml(r.sellUrl) + '" target="_blank" rel="noopener">Satış Sayfasını Aç ↗</a>' +
      '</div>';
  } else {
    const chains = (o.common_chains || []).map((c) => (CHAIN_NAMES[c] || c).toUpperCase()).join(', ') || 'Borsada kontrol et';
    const feeTotal = Number(o.total_fee_pct || 0);
    bodyHtml =
      '<div class="step-card"><div class="step-num">1. Adım — Alış</div><div class="step-text"><strong>' + escHtml(venueLabel(o.buy_exchange)) + '</strong> üzerinden <strong>$' + Number(o.trade_size_usd).toFixed(0) + '</strong> ile al @ <span class="mono">$' + fmtPrice(o.buy_ask) + '</span></div></div>' +
      '<div class="step-card"><div class="step-num">2. Adım — Transfer</div><div class="step-text">Ortak ağlar: <strong>' + escHtml(chains) + '</strong> · Durum: <strong>' + (o.transfer_status === 'OPEN_VERIFIED' ? 'Doğrulanmış Açık' : 'Borsada Kontrol Et') + '</strong></div></div>' +
      '<div class="step-card"><div class="step-num">3. Adım — Satış</div><div class="step-text"><strong>' + escHtml(venueLabel(o.sell_exchange)) + '</strong> borsasında sat @ <span class="mono">$' + fmtPrice(o.sell_bid) + '</span></div></div>' +
      '<div class="breakdown-grid">' +
        '<div class="breakdown-item"><div class="breakdown-label">Brüt Makas</div><div class="breakdown-val">+' + Number(o.gross_spread_pct).toFixed(2) + '%</div></div>' +
        '<div class="breakdown-item"><div class="breakdown-label">Komisyon</div><div class="breakdown-val">-' + feeTotal.toFixed(2) + '%</div></div>' +
        '<div class="breakdown-item"><div class="breakdown-label">L2 Slipaj</div><div class="breakdown-val">-' + Number(o.book_slippage_pct || 0).toFixed(2) + '%</div></div>' +
        '<div class="breakdown-item"><div class="breakdown-label">Net Kâr</div><div class="breakdown-val pos">+$' + Number(o.net_profit_usd).toFixed(2) + '</div></div>' +
      '</div>' +
      (tryStr ? '<div style="font-size:12px;color:var(--text-secondary);text-align:right">TL Karşılığı: <strong class="mono pos">' + escHtml(tryStr.replace(/[()≈]/g, '').trim()) + '</strong></div>' : '') +
      (o.warning ? '<div class="modal-warn">' + escHtml(o.warning) + '</div>' : '') +
      '<div class="modal-actions">' +
        '<a class="btn" href="' + escHtml(r.buyUrl) + '" target="_blank" rel="noopener">Alış Borsasını Aç ↗</a>' +
        '<a class="btn btn-primary" href="' + escHtml(r.sellUrl) + '" target="_blank" rel="noopener">Satış Borsasını Aç ↗</a>' +
      '</div>';
  }

  document.getElementById('detailBody').innerHTML = bodyHtml;
  document.getElementById('detailModal').hidden = false;
}

function closeDetail() {
  document.getElementById('detailModal').hidden = true;
}

function copyContract(btn, addr) {
  if (!navigator.clipboard) return;
  navigator.clipboard.writeText(addr).then(() => {
    const prev = btn.textContent;
    btn.textContent = 'Kopyalandı';
    setTimeout(() => { btn.textContent = prev; }, 1400);
  }).catch(() => {});
}

function openSettings() {
  if (lastState && lastState.config) {
    const c = lastState.config;
    document.getElementById('cfgSize').value = c.trade_size_usd ?? 500;
    document.getElementById('cfgMinNet').value = c.min_net_pct ?? 10;
    document.getElementById('cfgMinLiq').value = c.min_liquidity_usd ?? 15000;
    document.getElementById('cfgContracts').value = c.max_contracts ?? 900;
    document.getElementById('cfgAlert').value = c.alert_pct ?? 10;
    document.getElementById('cfgInterval').value = c.interval_sec ?? 25;
  }
  document.getElementById('settingsModal').hidden = false;
}

function closeSettings() {
  document.getElementById('settingsModal').hidden = true;
}

async function postConfig(payload) {
  await fetch('/api/config', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  poll();
}

async function saveSettings(e) {
  e.preventDefault();
  const size = Math.max(50, Number(document.getElementById('cfgSize').value) || 500);
  const minNet = Math.max(0, Number(document.getElementById('cfgMinNet').value) || 0);
  const minLiq = Math.max(5000, Number(document.getElementById('cfgMinLiq').value) || 15000);
  const maxContracts = Math.max(100, Math.min(1500, Number(document.getElementById('cfgContracts').value) || 900));
  const alertPct = Math.max(0.5, Number(document.getElementById('cfgAlert').value) || 10);
  const interval = Math.max(10, Math.min(300, Number(document.getElementById('cfgInterval').value) || 25));

  document.getElementById('quickSize').value = size;
  document.getElementById('quickMinNet').value = minNet;
  closeSettings();
  await postConfig({
    trade_size_usd: size,
    min_net_pct: minNet,
    min_liquidity_usd: minLiq,
    max_contracts: maxContracts,
    alert_pct: alertPct,
    interval_sec: interval,
  });
}

async function scanNow() {
  await fetch('/api/scan', { method: 'POST' });
  poll();
}

// Inline quick controls
const quickSizeEl = document.getElementById('quickSize');
quickSizeEl.addEventListener('change', () => {
  const val = Math.max(50, Number(quickSizeEl.value) || 500);
  quickSizeEl.value = val;
  postConfig({ trade_size_usd: val });
});

const quickMinNetEl = document.getElementById('quickMinNet');
quickMinNetEl.addEventListener('change', () => {
  const val = Math.max(0, Number(quickMinNetEl.value) || 0);
  quickMinNetEl.value = val;
  postConfig({ min_net_pct: val });
});

// Close modals on Escape
document.addEventListener('keydown', (e) => {
  if (e.key === 'Escape') {
    closeDetail();
    closeSettings();
  }
});

async function poll() {
  try {
    const res = await fetch('/api/state');
    const state = await res.json();
    if (!configHydrated && state.config) {
      configHydrated = true;
      quickSizeEl.value = state.config.trade_size_usd ?? 500;
      quickMinNetEl.value = state.config.min_net_pct ?? 10;
    }
    if (state.alert_counter > lastAlertCounter && lastAlertCounter > 0) {
      playChime();
    }
    lastAlertCounter = state.alert_counter;
    lastState = state;
    render();
  } catch {}
}

poll();
setInterval(poll, 3000);
