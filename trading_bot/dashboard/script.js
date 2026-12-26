'use strict';
const API  = '';
const POLL = 10_000;
const $ = id => document.getElementById(id);
let ws = null, sigCount = 0;
let candleSeconds = 60;
let portfolioRange = '1D';
let benchmarkEnabled = false;
let _portfolioPoints = [];
let _benchmarkPoints = [];
let _lastLiveTs = 0;
let _lastNearMissCount = 0;

async function fetchJsonWithTimeout(url, timeoutMs = 4000) {
  const ctrl = new AbortController();
  const t = setTimeout(() => ctrl.abort(), timeoutMs);
  try {
    const r = await fetch(url, { signal: ctrl.signal });
    if (!r.ok) return null;
    return await r.json();
  } catch(_) {
    return null;
  } finally {
    clearTimeout(t);
  }
}

// ── WebSocket ─────────────────────────────────────────────────
function connectWS() {
  const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
  ws = new WebSocket(`${proto}//${location.host}/ws`);
  ws.onopen = () => {
    $('ws-status').textContent = 'Connected';
    $('ws-status').className   = 'ws-badge connected';
    // Fetch all data immediately on connect
    fetchStats(); fetchTrades(); fetchSignals(); fetchPositions();
    fetchTicker(); fetchPairStatus(); fetchHealth();
    fetchNotifications(); fetchSafeguards();
  };
  ws.onmessage = e => {
    try {
      const d = JSON.parse(e.data);
      if (d.type === 'positions_update')   { renderPositions(d.positions || {}); return; }
      if (d.type === 'pair_status_update') { renderHeatmap(d.pairs || {}); return; }
      if (d.type === 'health_update')      { renderHealth(d); fetchStats(); return; }
      if (d.type === 'memory_report')      { renderMemoryReport(d); return; }
      // All other events (signal, trade_open, trade_close, alert) → live feed
      appendFeedItem(d);
      if (d.type === 'signal') {
        fetchSignals();
      }
      if (d.type === 'trade_open' || d.type === 'trade_close') {
        fetchStats(); fetchTrades(); fetchPositions(); fetchMemoryReport();
      }
    } catch(_) {}
  };
  ws.onclose = () => {
    $('ws-status').textContent = 'Reconnecting…';
    $('ws-status').className   = 'ws-badge';
    setTimeout(connectWS, 3000);
  };
  ws.onerror = () => ws.close();
}

// ── Countdown to next 15-min candle ──────────────────────────
function updateCountdown() {
  const now = new Date();
  const elapsed = (now.getMinutes() * 60) + now.getSeconds();
  const rem = candleSeconds - (elapsed % candleSeconds || candleSeconds);
  const mm = String(Math.floor(rem / 60)).padStart(2,'0');
  const s = String(rem % 60).padStart(2,'0');
  const el = $('candle-countdown');
  if (el) el.textContent = `${mm}:${s}`;
  if (rem <= 5 && el) el.style.color = 'var(--red)';
  else if (el) el.style.color = '';
}
setInterval(updateCountdown, 1000);
updateCountdown();

// ── Uptime counter ────────────────────────────────────────────
let uptimeBase = 0;
function tickUptime() {
  if (!uptimeBase) return;
  const s = Math.floor((Date.now() / 1000) - uptimeBase);
  const h = Math.floor(s / 3600), m = Math.floor(s % 3600 / 60), ss = s % 60;
  const el = $('bot-uptime');
  if (el) el.textContent = `${String(h).padStart(2,'0')}:${String(m).padStart(2,'0')}:${String(ss).padStart(2,'0')}`;
}
setInterval(tickUptime, 1000);

// ── Health render ─────────────────────────────────────────────
let _lastKnownOpenTrades = 0;
function renderHealth(d) {
  if (d.uptime_s)    uptimeBase = Date.now()/1000 - d.uptime_s;
  if ($('health-pairs'))   $('health-pairs').textContent   = d.pairs_active   ?? '—';
  if ($('health-signals')) $('health-signals').textContent = d.signals_proc   ?? '—';
  if ($('health-status'))  {
    $('health-status').textContent = (d.status || 'unknown').toUpperCase();
    $('health-status').className   = `health-val ${d.status === 'running' ? 'text-green' : 'text-red'}`;
  }
  if ($('ai-engine-status')) $('ai-engine-status').textContent = `AI: ${d.ai_status || '—'}`;
  const fmt = v => '$' + parseFloat(v||0).toLocaleString('en-US',{minimumFractionDigits:2,maximumFractionDigits:2});
  // Total assets = cash + holdings
  const equity = d.total_equity ?? d.balance ?? 0;
  if ($('total-equity'))  $('total-equity').textContent  = equity  ? fmt(equity)  : '—';
  if ($('balance'))       $('balance').textContent       = d.balance ? fmt(d.balance) : '—';
  if ($('in-positions'))  $('in-positions').textContent  = fmt(d.in_positions ?? 0);

  // If health reports more open trades than positions monitor shows → force refresh
  const n = d.open_trades ?? 0;
  if (n !== _lastKnownOpenTrades) {
    _lastKnownOpenTrades = n;
    if ($('active-count')) $('active-count').textContent = n;
    fetchPositions();   // immediate sync
  }

  // Near-miss tracker: count + latest reason in AI panel.
  const nearMissCount = parseInt(d.near_miss_count ?? 0, 10) || 0;
  if (nearMissCount > _lastNearMissCount && d.near_miss_last_reason) {
    const sym = (d.near_miss_last_symbol || 'MARKET').toUpperCase();
    appendAiLogItem({
      type: 'alert',
      message: `⏳ ${sym} WAIT: Near-miss — ${d.near_miss_last_reason}`,
      timestamp: ts(),
    }, true);
  }
  _lastNearMissCount = nearMissCount;
}
async function fetchHealth() {
  try {
    const r = await fetch(`${API}/api/health`);
    if (!r.ok) return;
    renderHealth(await r.json());
  } catch(_) {}
}

// ── Pair heatmap ──────────────────────────────────────────────
const REGIME_CLS = { TRENDING:'cell-trend', RANGING:'cell-range', HIGH_VOLATILITY:'cell-vol', UNKNOWN:'cell-unk' };
const SIG_CLS    = { BUY:'cell-buy', SELL:'cell-sell', HOLD:'' };

function renderHeatmap(pairs) {
  const tbody = $('pair-grid');
  if (!tbody) return;
  const entries = Object.values(pairs);

  if (!entries.length) {
    tbody.innerHTML = `<tr><td colspan="8" class="empty-row">Scanning market for opportunities…</td></tr>`;
    return;
  }

  // Sort entries by signal (BUY/SELL first) or timestamp
  entries.sort((a,b) => {
    if (a.signal !== 'HOLD' && b.signal === 'HOLD') return -1;
    if (a.signal === 'HOLD' && b.signal !== 'HOLD') return 1;
    return 0;
  });

  tbody.innerHTML = entries.map(p => {
    const sigCls = p.signal === 'BUY' ? 'text-green' : (p.signal === 'SELL' ? 'text-red' : 'muted');
    const regime = p.regime || 'WAITING';
    const regCls = regime === 'TRENDING' ? 'text-green' : (regime === 'RANGING' ? 'text-blue' : 'muted');
    
    const ema = p.ema || '---';
    const emaCls = ema === 'UP' ? 'text-green' : (ema === 'DOWN' ? 'text-red' : 'muted');
    
    const vol = p.vol || '---';
    const volCls = vol === 'HIGH' ? 'text-amber' : (vol === 'LOW' ? 'muted' : 'text-blue');
    
    const rsi = p.rsi != null ? p.rsi : '—';
    
    const signal = p.signal || 'HOLD';
    const isLong = signal === 'BUY';
    const isShort = signal === 'SELL';
    
    return `
      <tr>
        <td><strong>${p.symbol.replace('USDT','')}</strong></td>
        <td class="mono">$${fmtPrice(p.price)}</td>
        <td><span class="type-pill ${isLong ? 'pill-buy' : (isShort ? 'pill-sell' : 'pill-hold')}">${isLong ? 'LONG' : (isShort ? 'SHORT' : 'HOLD')}</span></td>
        <td><span class="small ${regCls}">${regime}</span></td>
        <td class="mono ${rsi > 70 ? 'text-red' : (rsi < 30 ? 'text-green' : '')}">${rsi}</td>
        <td><span class="small ${emaCls}">${ema}</span></td>
        <td><span class="small ${volCls}">${vol}</span></td>
        <td class="muted small">${p.ts || '--:--'}</td>
      </tr>
    `;
  }).join('');

  if ($('heatmap-count')) $('heatmap-count').textContent = `${entries.length} pairs`;
}
async function fetchPairStatus() {
  try {
    const r = await fetch(`${API}/api/pair-status`);
    if (!r.ok) return;
    renderHeatmap(await r.json());
  } catch(_) {}
}

// ── Stats ─────────────────────────────────────────────────────
async function fetchStats() {
  try {
    const r = await fetch(`${API}/api/stats`);
    if (!r.ok) return;
    const d = await r.json();
    const pnl = parseFloat(d.daily_pnl ?? 0);
    $('daily-pnl').textContent = `Daily PnL: ${pnl>=0?'+':''}$${pnl.toFixed(2)}`;
    $('daily-pnl').className   = `health-sub ${pnl>=0?'text-green':'text-red'}`;

    $('active-count').textContent = d.active_trades ?? '0';
    const conf = d.ai_confidence;
    const pct  = conf!=null ? Math.round(parseFloat(conf)*100) : 0;
    $('ai-conf').textContent = conf!=null ? `${pct}%` : '—';
    $('ai-bar').style.width  = `${pct}%`;
    const regime = (d.regime||'UNKNOWN').toUpperCase();
    $('market-regime').textContent = regime;
    $('market-regime').className   = `regime-pill ${regime}`;
    const wr = d.win_rate;
    $('stat-winrate').textContent = wr!=null ? `${wr}%` : '—';
    $('stat-winrate').className   = `stat-val ${(wr??0)>=50?'text-green':'text-red'}`;
    const tp = d.total_pnl;
    $('stat-pnl').textContent = tp!=null ? `${tp>=0?'+':''}$${parseFloat(tp).toFixed(2)}` : '—';
    $('stat-pnl').className   = `stat-val ${(tp??0)>=0?'text-green':'text-red'}`;
    $('stat-total').textContent = d.total_trades ?? '0';
  } catch(_) {}
}

// ── Signals ───────────────────────────────────────────────────
async function fetchSignals() {
  try {
    const r = await fetch(`${API}/api/signals`);
    if (!r.ok) return;
    const items = await r.json();
    const tbody = $('signals-list');
    if (!items?.length) { tbody.innerHTML = `<tr><td colspan="6" class="empty-row">Waiting for next candle close…</td></tr>`; return; }
    tbody.innerHTML = items.map(s => {
      const parts = (s.message||'').split('|').map(x=>x.trim());
      const head  = (parts[0]||'').split(' ');
      const sym   = esc(head[0]||'—'), sig = (head[1]||'HOLD').toUpperCase();
      const strat = esc(parts[1]||'—'), conf = parts[2]?parts[2].replace('conf=',''):'—';
      const regime = esc(parts[3]||'—');
      const pc = sig==='BUY'?'pill-buy':sig==='SELL'?'pill-sell':'pill-hold';
      return `<tr>
        <td><strong>${sym}</strong></td>
        <td class="muted small">${strat}</td>
        <td><span class="type-pill ${pc}">${sig}</span></td>
        <td class="muted small">${regime}</td>
        <td>${conf}</td>
        <td class="muted small">${s.timestamp||'—'}</td></tr>`;
    }).join('');
  } catch(_) {}
}

// ── Trades ────────────────────────────────────────────────────
async function fetchTrades() {
  try {
    const r = await fetch(`${API}/api/trades`);
    if (!r.ok) return;
    const trades = await r.json();
    const tbody  = $('trades-list');
    if (!trades?.length) { tbody.innerHTML=`<tr><td colspan="7" class="empty-row">No executed trades yet.</td></tr>`; return; }
    tbody.innerHTML = trades.map(t => {
      const side = (t.side||'').toUpperCase();
      const pc   = side==='BUY'?'pill-buy':side==='SELL'?'pill-sell':'pill-hold';
      const pnl  = t.pnl!=null ? parseFloat(t.pnl) : null;
      const pnlTxt = pnl!==null ? `<span class="${pnl>=0?'text-green':'text-red'}">${pnl>=0?'+':''}$${pnl.toFixed(2)}</span>` : '—';
      const price  = t.price ? `$${parseFloat(t.price).toLocaleString('en-US',{minimumFractionDigits:2})}` : '—';
      const aiConf = t.ai_confidence ? `${Math.round(parseFloat(t.ai_confidence)*100)}%` : '—';
      const time   = t.timestamp ? new Date(t.timestamp+'Z').toLocaleTimeString('en-US',{hour12:false}) : '—';
      return `<tr>
        <td><strong>${esc(t.symbol||'—')}</strong></td>
        <td class="muted small">${esc(t.strategy||'—')}</td>
        <td><span class="type-pill ${pc}">${side}</span></td>
        <td class="mono">$${fmtPrice(t.price)}</td>
        <td>${aiConf}</td>
        <td>${pnlTxt}</td>
        <td class="muted small">${time}</td></tr>`;
    }).join('');
  } catch(_) {}
}

// ── Positions ─────────────────────────────────────────────────
async function fetchPositions() {
  try {
    const r = await fetch(`${API}/api/positions`);
    if (!r.ok) return;
    renderPositions(await r.json());
  } catch(_) {}
}
function renderPositions(positions) {
  const tbody  = $('positions-list');
  const count  = $('pos-count');
  const entries = Object.values(positions||{});
  if (count) count.textContent = `${entries.length} open`;
  if (!entries.length) { tbody.innerHTML=`<tr><td colspan="8" class="empty-row">No open positions.</td></tr>`; return; }
  tbody.innerHTML = entries.map(p => {
    const pnl=parseFloat(p.unrealized_pnl??0), pct=parseFloat(p.unrealized_pct??0);
    const pc=pnl>=0?'text-green':'text-red';
    const cp=parseFloat(p.current_price), sl=parseFloat(p.sl), tp=parseFloat(p.tp);
    const slPct=cp>0?((sl-cp)/cp*100).toFixed(2):'—';
    const tpPct=cp>0?((tp-cp)/cp*100).toFixed(2):'—';
    const badge=p.trailing?`<span class="type-pill pill-buy">Trailing ▲</span>`:`<span class="type-pill pill-hold">Active</span>`;
    return `<tr>
      <td><strong>${esc(p.symbol)}</strong></td>
      <td class="mono muted">${p.qty}</td>
      <td class="mono">$${fmtPrice(p.entry)}</td>
      <td class="mono"><strong>$${fmtPrice(p.current_price)}</strong></td>
      <td class="mono ${pc}">${pnl>=0?'+':''}$${Math.abs(pnl).toFixed(4)} <span style="opacity:.7;font-size:.65rem">(${pct>=0?'+':''}${pct.toFixed(2)}%)</span></td>
      <td class="mono text-red">$${fmtPrice(sl)} <span style="opacity:.6;font-size:.65rem">${slPct}%</span></td>
      <td class="mono text-green">$${fmtPrice(tp)} <span style="opacity:.6;font-size:.65rem">${tpPct}%</span></td>
      <td>${badge}</td></tr>`;
  }).join('');
}

// ── Ticker ────────────────────────────────────────────────────
function renderTicker(data) {
  const strip = $('ticker-strip');
  if (!strip) return;
  const syms = Object.keys(data || {});
  if (!syms.length) {
    strip.innerHTML = `<div class="tick"><span class="tick-sym">No ticker data</span></div>`;
    return;
  }
  strip.innerHTML = syms.map(sym => {
    const d = data[sym] || {};
    const price = parseFloat(d.price || 0);
    const chg = parseFloat(d.change || 0);
    const cls = chg >= 0 ? 'up' : 'down';
    const short = sym.replace('USDT', '');
    return `<div class="tick">
      <span class="tick-sym">${esc(short)}</span>
      <span class="tick-price">$${price.toLocaleString('en-US',{minimumFractionDigits:2,maximumFractionDigits:price>10?2:4})}</span>
      <span class="tick-change ${cls}">${chg>=0?'+':''}${chg.toFixed(2)}%</span>
    </div>`;
  }).join('');
}

async function fetchTicker() {
  try {
    const r = await fetch(`${API}/api/ticker`);
    if (!r.ok) return;
    const data = await r.json();
    renderTicker(data);
  } catch(_) {}
}

// ── Meta ──────────────────────────────────────────────────────
async function fetchMeta() {
  try {
    const r = await fetch(`${API}/api/meta`);
    if (!r.ok) return;
    const d = await r.json();
    candleSeconds = Math.max(10, parseInt(d.candle_seconds || 60, 10));
    if ($('candle-timeframe-label')) $('candle-timeframe-label').textContent = `${d.timeframe || '—'} candle close`;
    
    // Update Mode Buttons
    if (d.mode) {
      const mode = String(d.mode).toUpperCase();
      const isLive = mode === 'LIVE';
      $('mode-live').className = `mode-btn ${isLive ? 'active-live' : ''}`;
      $('mode-test').className = `mode-btn ${!isLive ? 'active-test' : ''}`;
    }

    if ($('footer-meta')) {
      $('footer-meta').textContent = `Mode: ${String(d.mode || 'unknown').toUpperCase()} · Timeframe: ${d.timeframe || '—'} · Auto pair re-scan: ${d.rediscover_hours ?? '—'}h`;
    }
    if (d.bot_name) document.title = `${d.bot_name} — Live Monitor`;
    if ($('watch-only-badge')) {
      $('watch-only-badge').style.display = d.watch_only ? 'inline-block' : 'none';
    }
    updateCountdown();
  } catch(_) {}
}

async function setMode(mode) {
  if (!confirm(`Switch to ${mode} mode? This will update config and requires a bot restart.`)) return;
  try {
    const r = await fetch(`${API}/api/toggle-mode`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ mode })
    });
    const res = await r.json();
    if (res.status === 'ok') {
      alert(`Success! Mode changed to ${mode}. Please restart the bot in your terminal.`);
      fetchMeta();
    } else {
      alert(`Error: ${res.message}`);
    }
  } catch(e) {
    alert('Failed to switch mode.');
  }
}

// ── Notifications history ─────────────────────────────────────
async function fetchNotifications() {
  try {
    const r = await fetch(`${API}/api/notifications`);
    if (!r.ok) return;
    const items = await r.json();
    $('feed-list').innerHTML = '';
    if ($('ai-log-list')) $('ai-log-list').innerHTML = '';
    sigCount = 0;
    aiCount = 0;
    if ($('ai-log-count')) $('ai-log-count').textContent = '0';
    [...items].reverse().forEach(d => appendFeedItem(d, false));
    const list = $('feed-list');
    [...list.children].reverse().forEach(el => list.appendChild(el));
    $('feed-count').textContent = sigCount;
  } catch(_) {}
}

// ── Safeguards screen ─────────────────────────────────────────
async function fetchSafeguards() {
  try {
    const r = await fetch(`${API}/api/safeguards`);
    if (!r.ok) return;
    const d = await r.json();
    if ($('sg-risk-per-trade')) $('sg-risk-per-trade').textContent = `${d.risk_per_trade_pct ?? '—'}%`;
    if ($('sg-daily-loss')) $('sg-daily-loss').textContent = `${d.daily_loss_limit_pct ?? '—'}%`;
    if ($('sg-drawdown')) $('sg-drawdown').textContent = `${d.max_drawdown_pct ?? '—'}%`;
    if ($('sg-consec-loss')) $('sg-consec-loss').textContent = d.consecutive_loss_limit ?? '—';
    if ($('sg-rr')) $('sg-rr').textContent = d.min_rr_ratio != null ? `${d.min_rr_ratio.toFixed(2)}x` : '—';
    if ($('sg-rediscover')) $('sg-rediscover').textContent = d.rediscover_hours != null ? `${d.rediscover_hours}h` : '—';
  } catch(_) {}
}

// ── Portfolio chart ───────────────────────────────────────────
function _polyline(points, w, h, pad, min, span) {
  return points.map((v, i) => {
    const x = pad + (i * (w - pad * 2)) / Math.max(points.length - 1, 1);
    const y = h - pad - ((v - min) / span) * (h - pad * 2);
    return [x, y];
  });
}

function renderPortfolioChart(points, latestEquity, benchmarkPoints=[]) {
  const root = $('portfolio-chart');
  if (!root) return;
  if (!points?.length) {
    root.innerHTML = `<div class="feed-empty" style="text-align:center;padding:2rem;color:var(--muted)">No portfolio history available.</div>`;
    if ($('portfolio-latest')) $('portfolio-latest').textContent = '—';
    return;
  }

  const w = Math.max(320, root.clientWidth || 640);
  const h = Math.max(140, root.clientHeight || 180);
  const pad = 16;
  const vals = points.map(p => parseFloat(p.equity || 0));
  const benchVals = benchmarkPoints.map(p => parseFloat(p.equity || 0));
  const all = vals.concat(benchVals);
  const min = Math.min(...all);
  const max = Math.max(...all);
  const span = Math.max(max - min, 1e-6);

  const coords = _polyline(vals, w, h, pad, min, span);
  const line = coords.map(([x, y]) => `${x.toFixed(2)},${y.toFixed(2)}`).join(' ');
  const last = coords[coords.length - 1];
  const up = vals[vals.length - 1] >= vals[0];
  const color = up ? '#00e599' : '#ff4d6a';
  const benchCoords = benchVals.length ? _polyline(benchVals, w, h, pad, min, span) : [];
  const benchLine = benchCoords.map(([x, y]) => `${x.toFixed(2)},${y.toFixed(2)}`).join(' ');
  const markers = coords.filter((_, i) => i % Math.max(Math.floor(coords.length / 12), 1) === 0);
  const markerDots = markers.map(([x, y]) => `<circle cx="${x.toFixed(2)}" cy="${y.toFixed(2)}" r="1.5" fill="${color}" opacity="0.9" />`).join('');

  root.innerHTML = `
    <svg width="100%" height="100%" viewBox="0 0 ${w} ${h}" preserveAspectRatio="none">
      <defs>
        <linearGradient id="equityGrad" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stop-color="${color}" stop-opacity="0.35" />
          <stop offset="100%" stop-color="${color}" stop-opacity="0.03" />
        </linearGradient>
      </defs>
      <polyline fill="none" stroke="${color}" stroke-width="2" points="${line}" />
      ${benchLine ? `<polyline fill="none" stroke="#4e7eff" stroke-dasharray="4 3" stroke-width="1.8" points="${benchLine}" />` : ''}
      <polygon fill="url(#equityGrad)" points="${line} ${w-pad},${h-pad} ${pad},${h-pad}" />
      ${markerDots}
      <circle cx="${last[0].toFixed(2)}" cy="${last[1].toFixed(2)}" r="3" fill="${color}" />
    </svg>
  `;
  if ($('portfolio-latest')) {
    const v = parseFloat(latestEquity ?? vals[vals.length - 1] ?? 0);
    $('portfolio-latest').textContent = `$${v.toLocaleString('en-US',{minimumFractionDigits:2,maximumFractionDigits:2})}`;
  }

  const start = vals[0] ?? 0;
  const end = vals[vals.length - 1] ?? 0;
  const delta = end - start;
  const deltaPct = start !== 0 ? (delta / start) * 100 : 0;
  const high = Math.max(...vals);
  const low = Math.min(...vals);
  if ($('pf-change')) {
    $('pf-change').textContent = `${delta >= 0 ? '+' : ''}$${Math.abs(delta).toFixed(2)}`;
    $('pf-change').className = `stat-val ${delta >= 0 ? 'text-green' : 'text-red'}`;
  }
  if ($('pf-change-pct')) {
    $('pf-change-pct').textContent = `${deltaPct >= 0 ? '+' : ''}${deltaPct.toFixed(2)}%`;
    $('pf-change-pct').className = `stat-val ${deltaPct >= 0 ? 'text-green' : 'text-red'}`;
  }
  if ($('pf-high')) $('pf-high').textContent = `$${high.toFixed(2)}`;
  if ($('pf-low')) $('pf-low').textContent = `$${low.toFixed(2)}`;

  // Interactive tooltip + crosshair
  const svg = root.querySelector('svg');
  const tooltip = $('portfolio-tooltip');
  if (svg && tooltip) {
    svg.onmousemove = (e) => {
      const rect = svg.getBoundingClientRect();
      const relX = Math.max(0, Math.min(rect.width, e.clientX - rect.left));
      const idx = Math.round((relX / Math.max(rect.width, 1)) * (points.length - 1));
      const p = points[idx];
      if (!p) return;
      const eq = parseFloat(p.equity || 0);
      let text = `Equity: $${eq.toFixed(2)}`;
      if (benchmarkPoints[idx]) {
        const b = parseFloat(benchmarkPoints[idx].equity || 0);
        text += `<br>BTC-Adj: $${b.toFixed(2)}`;
      }
      text += `<br>Point: ${idx + 1}/${points.length}`;
      tooltip.innerHTML = `${text}<br><span style="color:#93a1c7">${(p.ts || '').replace('T',' ').slice(0,19)}</span>`;
      tooltip.style.display = 'block';
      tooltip.style.left = `${e.clientX + 12}px`;
      tooltip.style.top = `${e.clientY + 12}px`;
    };
    svg.onmouseleave = () => { tooltip.style.display = 'none'; };
  }
}

async function fetchPortfolioHistory() {
  try {
    const d = await fetchJsonWithTimeout(`${API}/api/portfolio-history?range=${encodeURIComponent(portfolioRange)}`, 4000);
    if (!d) {
      const root = $('portfolio-chart');
      if (root) {
        root.innerHTML = `<div class="feed-empty" style="text-align:center;padding:2rem;color:var(--muted)">Portfolio API timed out. Retrying…</div>`;
      }
      return;
    }
    _portfolioPoints = d.points || [];
    let benchSeries = [];
    if (benchmarkEnabled) {
      const bj = await fetchJsonWithTimeout(`${API}/api/benchmark-history?symbol=BTCUSDT&range=${encodeURIComponent(portfolioRange)}`, 4000);
      const norm = (bj && bj.points) ? bj.points : [];
      if (norm.length && _portfolioPoints.length) {
        const baseEq = parseFloat(_portfolioPoints[0].equity || 0);
        benchSeries = norm.slice(-_portfolioPoints.length).map(p => ({
          ts: p.ts,
          equity: baseEq * (parseFloat(p.norm || 100) / 100.0)
        }));
      }
    }
    _benchmarkPoints = benchSeries;
    renderPortfolioChart(_portfolioPoints, d.latest_equity, _benchmarkPoints);
    ['1D','1W','1M','ALL'].forEach(k => {
      const btn = $(`pf-range-${k}`);
      if (btn) btn.classList.toggle('active', k === (d.range || portfolioRange));
    });
    if ($('pf-benchmark-toggle')) {
      $('pf-benchmark-toggle').classList.toggle('active', benchmarkEnabled);
      $('pf-benchmark-toggle').textContent = benchmarkEnabled ? 'BTC Overlay On' : '+ BTC Overlay';
    }

    if ($('pf-bench-change')) {
      if (_benchmarkPoints.length > 1) {
        const bs = parseFloat(_benchmarkPoints[0].equity || 0);
        const be = parseFloat(_benchmarkPoints[_benchmarkPoints.length - 1].equity || 0);
        const bPct = bs ? ((be - bs) / bs) * 100 : 0;
        $('pf-bench-change').textContent = `${bPct >= 0 ? '+' : ''}${bPct.toFixed(2)}%`;
        $('pf-bench-change').className = `stat-val ${bPct >= 0 ? 'text-green' : 'text-red'}`;
      } else {
        $('pf-bench-change').textContent = '—';
        $('pf-bench-change').className = 'stat-val';
      }
    }
    if ($('pf-alpha')) {
      if (_benchmarkPoints.length > 1 && _portfolioPoints.length > 1) {
        const ps = parseFloat(_portfolioPoints[0].equity || 0);
        const pe = parseFloat(_portfolioPoints[_portfolioPoints.length - 1].equity || 0);
        const bs = parseFloat(_benchmarkPoints[0].equity || 0);
        const be = parseFloat(_benchmarkPoints[_benchmarkPoints.length - 1].equity || 0);
        const pPct = ps ? ((pe - ps) / ps) * 100 : 0;
        const bPct = bs ? ((be - bs) / bs) * 100 : 0;
        const alpha = pPct - bPct;
        $('pf-alpha').textContent = `${alpha >= 0 ? '+' : ''}${alpha.toFixed(2)}%`;
        $('pf-alpha').className = `stat-val ${alpha >= 0 ? 'text-green' : 'text-red'}`;
      } else {
        $('pf-alpha').textContent = '—';
        $('pf-alpha').className = 'stat-val';
      }
    }
  } catch(_) {}
}

async function fetchPortfolioLive() {
  try {
    const d = await fetchJsonWithTimeout(`${API}/api/portfolio-live`, 1200);
    if (!d || !_portfolioPoints.length) return;
    const eq = parseFloat(d.equity || 0);
    if (!isFinite(eq) || eq <= 0) return;
    const nowMs = Date.now();
    if (_lastLiveTs && nowMs - _lastLiveTs < 800) return;
    _lastLiveTs = nowMs;

    const ts = d.ts || new Date().toISOString();
    const last = _portfolioPoints[_portfolioPoints.length - 1];
    if (!last) return;
    const lastEq = parseFloat(last.equity || 0);

    if (Math.abs(eq - lastEq) < 1e-9) {
      // still update timestamp to show liveness without growing point count
      last.ts = ts;
    } else {
      _portfolioPoints.push({ ts, equity: eq });
      if (_portfolioPoints.length > 500) _portfolioPoints = _portfolioPoints.slice(-500);
    }
    renderPortfolioChart(_portfolioPoints, eq, _benchmarkPoints);
  } catch(_) {}
}

function setPortfolioRange(range) {
  portfolioRange = range;
  fetchPortfolioHistory();
}

function toggleBenchmark() {
  benchmarkEnabled = !benchmarkEnabled;
  fetchPortfolioHistory();
}

function downloadPortfolioCsv() {
  const url = `${API}/api/portfolio-history.csv?range=${encodeURIComponent(portfolioRange)}`;
  const a = document.createElement('a');
  a.href = url;
  a.download = '';
  document.body.appendChild(a);
  a.click();
  a.remove();
}

function downloadBenchmarkCsv() {
  const url = `${API}/api/benchmark-history.csv?symbol=BTCUSDT&range=${encodeURIComponent(portfolioRange)}`;
  const a = document.createElement('a');
  a.href = url;
  a.download = '';
  document.body.appendChild(a);
  a.click();
  a.remove();
}

// ── Live Feed ─────────────────────────────────────────────────
const TYPE_ICON = { signal:'◎', trade_open:'▲', trade_close:'▼', alert:'◆' };
const TYPE_CLS  = { signal:'ev-signal', trade_open:'ev-buy', trade_close:'ev-sell', alert:'ev-alert' };

// ── Memory & Self-Improvement ────────────────────────────────
async function fetchMemoryReport() {
  try {
    const r = await fetch(`${API}/api/memory-report`);
    if (!r.ok) return;
    renderMemoryReport(await r.json());
  } catch(_) {}
}

function renderMemoryReport(d) {
  if (d.performance) {
    if ($('mem-wins'))   $('mem-wins').textContent   = d.performance.wins   || '0';
    if ($('mem-losses')) $('mem-losses').textContent = d.performance.losses || '0';
    if ($('memory-status')) {
       const wr = d.performance.win_rate || 0;
       $('memory-status').textContent = `WR: ${wr}% (${d.performance.total || 0} eps)`;
       $('memory-status').className = `badge ${wr >= 50 ? 'text-green' : 'text-red'}`;
    }
  }

  const recRoot = $('ai-recommendations');
  if (!recRoot) return;

  const recs = d.recommendations || {};
  const items = [];

  if (recs.best_strategy) items.push(`<b>Top Strategy:</b> ${recs.best_strategy}`);
  if (recs.confidence_floor) items.push(`<b>Min Confidence:</b> ${Math.round(recs.confidence_floor*100)}%`);
  if (recs.rsi_buy_floor) items.push(`<b>RSI Buy Floor:</b> ${recs.rsi_buy_floor}`);
  
  if (d.advisories && d.advisories.length) {
    d.advisories.forEach(adv => {
      items.push(`<div style="color:var(--accent)">• ${esc(adv)}</div>`);
    });
  }

  if (items.length === 0) {
    recRoot.innerHTML = `<div class="feed-empty" style="text-align:center;padding:1rem;color:var(--muted);font-size:0.75rem">Accumulating trade episodes...</div>`;
  } else {
    recRoot.innerHTML = items.map(it => `<div style="font-size:0.72rem;line-height:1.4">${it}</div>`).join('');
  }
}

// ── AI Risk Analysis Log ──────────────────────────────────────
let aiCount = 0;
function appendAiLogItem(d, prepend=true) {
  const list = $('ai-log-list');
  if (!list) return;
  list.querySelector('.feed-empty')?.remove();
  
  const msg = d.message || '';
  // Check for decision markers
  const isApprove = msg.includes('APPROVED');
  const isReject  = msg.includes('REJECT') || msg.includes('🚫');
  const isWait    = msg.includes('WAIT')   || msg.includes('⏳');
  
  let decision = 'WAIT';
  if (isApprove) decision = 'APPROVE';
  if (isReject)  decision = 'REJECT';
  
  const cls = decision.toLowerCase();
  const el = document.createElement('div');
  el.className = `ai-log-item ${cls}`;
  
  // Try to extract symbol and clean reason
  const parts = msg.split(':');
  let reason = parts[1] ? parts[1].trim() : msg;
  let headerPart = parts[0] || '';
  let symbol = '---';
  
  const symMatch = headerPart.match(/[A-Z0-9]{2,}USDT/);
  if (symMatch) symbol = symMatch[0].replace('USDT','');

  el.innerHTML = `
    <div class="ai-header">
      <span class="ai-sym">${symbol}</span>
      <span class="ai-decision-badge badge-${cls}">${decision}</span>
    </div>
    <div class="ai-reason">${esc(reason)}</div>
    <div class="ai-meta">
      <span>${d.timestamp || ts()}</span>
      <span>AI: PHI-2</span>
    </div>
  `;
  
  prepend ? list.insertBefore(el, list.firstChild) : list.appendChild(el);
  while (list.children.length > 50) list.removeChild(list.lastChild);
  
  aiCount++; 
  if ($('ai-log-count')) $('ai-log-count').textContent = aiCount;
}

function appendFeedItem(d, prepend=true) {
  // If it's an AI risk filter reply, put it in the dedicated AI log instead
  const msg = d.message || '';
  if (d.type === 'alert' && (msg.includes('APPROVED') || msg.includes('REJECT') || msg.includes('WAIT') || msg.includes('🚫') || msg.includes('⏳'))) {
    appendAiLogItem(d, prepend);
    return;
  }

  const list = $('feed-list');
  if (!list) return;
  list.querySelector('.feed-empty')?.remove();
  
  const el = document.createElement('div');
  el.className = `feed-item ${TYPE_CLS[d.type]||''}`;
  el.innerHTML = `<span class="feed-icon">${TYPE_ICON[d.type]||'●'}</span>
    <div class="feed-body"><div class="feed-msg">${esc(d.message)}</div><div class="feed-ts">${d.timestamp||ts()}</div></div>`;
  prepend ? list.insertBefore(el, list.firstChild) : list.appendChild(el);
  while (list.children.length > 100) list.removeChild(list.lastChild);
  sigCount++; 
  if ($('feed-count')) $('feed-count').textContent = sigCount;
}

// ── Tabs ──────────────────────────────────────────────────────
function switchTab(name) {
  ['signals','trades'].forEach(t => {
    $(`tab-${t}`).classList.toggle('active', t===name);
    $(`tc-${t}`).classList.toggle('active', t===name);
  });
}

// ── Helpers ───────────────────────────────────────────────────
function esc(s) { return String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;'); }
function ts()   { return new Date().toLocaleTimeString('en-US',{hour12:false}); }
function fmtPrice(p) {
  const n = parseFloat(p);
  if (isNaN(n)) return '—';
  return n>=1 ? n.toLocaleString('en-US',{minimumFractionDigits:2,maximumFractionDigits:4}) : n.toFixed(6);
}

// ── Boot ──────────────────────────────────────────────────────
$('refresh-btn').addEventListener('click', () => { fetchStats(); fetchTrades(); fetchSignals(); fetchPositions(); fetchPairStatus(); fetchHealth(); fetchSafeguards(); fetchPortfolioHistory(); });

connectWS();
fetchMeta(); fetchStats(); fetchTrades(); fetchSignals(); fetchPositions(); fetchTicker(); fetchPairStatus(); fetchHealth(); fetchSafeguards(); fetchPortfolioHistory(); fetchMemoryReport();

setInterval(fetchStats,         POLL);
setInterval(fetchTrades,        POLL);
setInterval(fetchSignals,       POLL);
setInterval(fetchPositions,     5_000);   // 5s — reduce backend pressure
setInterval(fetchPairStatus,    15_000);
setInterval(fetchHealth,        10_000);
setInterval(fetchTicker,        15_000);
setInterval(fetchNotifications, 30_000);
setInterval(fetchSafeguards,    30_000);
setInterval(fetchMeta,          60_000);
setInterval(fetchPortfolioHistory, 30_000);
setInterval(fetchPortfolioLive, 3_000);
setInterval(fetchMemoryReport, 60_000);
window.addEventListener('resize', fetchPortfolioHistory);
