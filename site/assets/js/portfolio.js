// Portfolio page: Alpaca paper account, equity history, positions, orders linked to live filings, and the model's live record.
import { DASH, ORDER_TONE, Poller, ago, anchorClock, badge, esc, etStamp, isNum, load, median, money, num, pct, t, utcStamp } from './util.js';
import { alpha, baseLayout, plot, tokens } from './charts.js';

const CLOSE_PREFIX = 'close|';
const tone = (x) =>(!isNum(x) || x === 0 ? '' : x > 0 ? 'pos' : 'neg');
// The model's live record, from performance.json: the filled book, the fills, the cutoff sweep and the splits.
const OUTCOME_LABEL = { placed: 'Order placed', unborrowable: 'Broker refused to borrow', 'not ordered': 'No order attempted' };
const dayFmt = new Intl.DateTimeFormat('en-US', { timeZone: 'UTC', month: 'short', day: 'numeric' });
const day = (d) => { const v = Date.parse(`${d}T00:00:00Z`); return Number.isFinite(v) ? dayFmt.format(v) : DASH; };
const score = (x) => (isNum(x) ? x.toFixed(3) : DASH);
const cutoffLabel = (x) => (isNum(x) ? x.toFixed(2) : DASH);
const points = (x) => (isNum(x) ? `${pct(x, 2).replace('%', '')} pp` : DASH);
const mean = (xs) => { const v = xs.filter(isNum); return v.length ? v.reduce((a, b) => a + b, 0) / v.length : NaN; };
const bandLabel = (b) => (b.high >= 1 ? `${cutoffLabel(b.low)} and up` : `${cutoffLabel(b.low)} to ${cutoffLabel(b.high)}`);
const rising = (xs) => xs.every((v, i) => i === 0 || !isNum(v) || !isNum(xs[i - 1]) || v >= xs[i - 1]);
const listed = (xs) => (xs.length < 2 ? xs.join('') : `${xs.slice(0, -1).join(', ')} and ${xs.at(-1)}`);
const rate = (x) => (isNum(x) ? `<span class="bar"><i><b style="width:${Math.max(0, Math.min(1, x)) * 100}%"></b></i>${esc(pct(x, 0, false))}</span>` : DASH);

export function createPortfolio(root) {
  const $ = (sel) => root.querySelector(sel);
  const delayed = badge($('#pf-delayed'));
  let data = null;
  let perf = null;
  let liveKeys = new Set();

  function renderAccount() {
    const a = data.account ?? {};
    const hist = (data.equity_history ?? []).filter((p) => p && isNum(p.equity) && Number.isFinite(t(p.t)));
    const first = hist[0]?.equity;
    const change = isNum(a.equity) && isNum(first) ? a.equity - first : NaN;
    $('#pf-equity').textContent = money(a.equity);
    $('#pf-change').innerHTML = isNum(change)
      ? `<span class="${tone(change)}">${esc(money(change, { sign: true }))} (${esc(pct(change / first, 2))})</span> since ${esc(etStamp(hist[0].t).split(',')[0])}`
      : DASH;
    $('#pf-cash').textContent = money(a.cash);
    $('#pf-bp').textContent = money(a.buying_power);
    $('#pf-paper').hidden = a.paper === false;
    $('#pf-status').textContent = a.status ?? DASH;
    $('#pf-status').className = `chip ${a.status === 'ACTIVE' ? 'good' : 'warn'}`;
    const positions = (data.positions ?? []).filter(Boolean);
    const upl = positions.reduce((s, p) => s + (isNum(p.unrealized_pl) ? p.unrealized_pl : 0), 0);
    $('#pf-npos').textContent = positions.length;
    $('#pf-upl').innerHTML = positions.length ? `<span class="${tone(upl)}">${esc(money(upl, { sign: true }))}</span> unrealized` : 'no open positions';

    const chart = $('#pf-chart');
    $('#pf-chart-empty').hidden = hist.length > 1;
    chart.hidden = hist.length <= 1;
    if (hist.length > 1) {
      const k = tokens();
      plot(chart, [{
        x: hist.map((p) => p.t), y: hist.map((p) => p.equity), type: 'scatter', mode: 'lines', name: 'Equity',
        line: { color: k.accent, width: 2 },
        fill: 'tozeroy', fillcolor: alpha(k.accent, 0.1),
        hovertemplate: '%{x|%b %d}<br><b>%{y:$,.2f}</b><extra></extra>',
      }], baseLayout({
        yaxis: { ...baseLayout().yaxis, tickprefix: '$', tickformat: ',.0f', range: paddedRange(hist.map((p) => p.equity)), zeroline: false },
        xaxis: { ...baseLayout().xaxis, type: 'date', tickformat: '%b %d' },
        hovermode: 'x unified', showlegend: false,
      }));
    }
  }

  function renderPositions() {
    const rows = (data.positions ?? []).filter(Boolean);
    $('#pf-positions').innerHTML = rows.map((p) => `<tr>
      <th scope="row"><span class="sym">${esc(p.symbol ?? DASH)}</span></th>
      <td><span class="chip ${p.qty < 0 ? 'accent' : 'muted'}">${p.qty < 0 ? 'Short' : 'Long'}</span></td>
      <td class="num">${esc(num(isNum(p.qty) ? Math.abs(p.qty) : NaN))}</td>
      <td class="num">${esc(money(p.avg_entry_price))}</td>
      <td class="num">${esc(money(p.current_price))}</td>
      <td class="num">${esc(money(p.market_value))}</td>
      <td class="num ${tone(p.unrealized_pl)}">${esc(money(p.unrealized_pl, { sign: true }))}</td>
      <td class="num ${tone(p.unrealized_plpc)}">${esc(pct(p.unrealized_plpc, 2))}</td></tr>`).join('')
      || '<tr><td colspan="8" class="empty">No open positions. Shorts appear here once Alpaca fills them, until they are bought back market-on-close 30 calendar days after the fill.</td></tr>';
  }

  function renderOrders() {
    const rows = (data.orders ?? []).filter(Boolean);
    $('#pf-orders').innerHTML = rows.map((o) => {
      // A closing order's id is close|<row key>: it buys back the short placed under that key
      const closing = String(o.client_order_id ?? '').startsWith(CLOSE_PREFIX);
      const key = closing ? o.client_order_id.slice(CLOSE_PREFIX.length) : o.client_order_id;
      const linked = key && liveKeys.has(key);
      const link = linked ? `<a class="filing-link" href="#/live/${encodeURIComponent(key)}">View filing &rarr;</a>`
        : `<span class="muted" title="${esc(o.client_order_id ?? '')}">${o.client_order_id ? 'outside live window' : DASH}</span>`;
      const side = closing ? (o.side === 'buy' ? 'Buy to close' : 'Sell to close') : o.side === 'sell' ? 'Sell short' : o.side ?? DASH;
      return `<tr>
        <td>${esc(etStamp(o.submitted_at))}</td>
        <th scope="row"><span class="sym">${esc(o.symbol ?? DASH)}</span></th>
        <td>${esc(side)}</td>
        <td class="num">${esc(num(o.qty))}</td>
        <td><span class="chip ${ORDER_TONE[o.status] ?? 'muted'}">${esc(String(o.status ?? DASH).replace(/_/g, ' '))}</span></td>
        <td class="num">${esc(money(o.filled_avg_price))}</td>
        <td>${esc(o.filled_at ? etStamp(o.filled_at) : DASH)}</td>
        <td>${link}</td></tr>`;
    }).join('') || '<tr><td colspan="8" class="empty">No orders yet.</td></tr>';
  }

  function renderBook() {
    const c = perf.coverage ?? {};
    const b = perf.book ?? {};
    const fills = (perf.fills ?? []).filter(Boolean);
    const benchMean = mean(fills.map((f) => f.benchmark_return));
    const signalMean = mean(fills.map((f) => f.signal_return));
    const fillMean = mean(fills.map((f) => f.short_return));
    const slip = isNum(signalMean) && isNum(fillMean) ? fillMean - signalMean : NaN;
    const benchmarks = [...new Set(fills.map((f) => f.benchmark).filter(Boolean))];

    $('#pfp-lede').textContent = `Every short the broker filled, marked at the close of ${day(c.marked_on)} against the same short in a matched index. Nothing here is realised: each position is one share and still open.`;
    const put = (sel, value) => Object.assign($(sel), { textContent: pct(value, 2), className: `split-v ${tone(value)}` });
    put('#pfp-raw', b.mean_return);
    $('#pfp-raw-med').textContent = pct(b.median_return, 2);
    Object.assign($('#pfp-bench'), { textContent: pct(benchMean, 2), className: 'split-v' });
    $('#pfp-bench-med').textContent = pct(median(fills.map((f) => f.benchmark_return)), 2);
    $('#pfp-bench-note').textContent = benchmarks.length
      ? `The same short in ${listed(benchmarks)}, over the same days.`
      : 'The same short in a matched index, over the same days.';
    put('#pfp-excess', b.mean_excess);
    $('#pfp-excess-med').textContent = pct(b.median_excess, 2);

    $('#pfp-n').textContent = num(b.n);
    $('#pfp-n-s').textContent = isNum(perf.probability_cutoff) ? `scored ${cutoffLabel(perf.probability_cutoff)} or higher` : 'every filled short';
    $('#pfp-winners').textContent = `${num(b.winners)} of ${num(b.n)}`;
    $('#pfp-beat').textContent = `${num(b.beat_benchmark)} of ${num(b.n)}`;
    Object.assign($('#pfp-slip'), { textContent: points(slip), className: `kpi-v ${tone(slip)}` });
    $('#pfp-slip-s').textContent = `signal ${pct(signalMean, 2)} · fills ${pct(fillMean, 2)}`;

    $('#pfp-fills-note').textContent = fills.length
      ? `The signal return prices the same short at the filing's next print, the entry the model was trained on, instead of at the broker's fill. Across the book the signal was worth ${pct(signalMean, 2)} and the fills returned ${pct(fillMean, 2)}, a difference of ${points(slip)}.`
      : '';
    $('#pfp-fills').innerHTML = fills.map((f) => {
      const d = isNum(f.short_return) && isNum(f.signal_return) ? f.short_return - f.signal_return : NaN;
      return `<tr>
        <th scope="row"><span class="sym">${esc(f.ticker ?? DASH)}</span></th>
        <td class="num mono">${esc(score(f.probability))}</td>
        <td>${esc(day(f.entry_day))}</td>
        <td class="muted">${esc(f.print_field ?? DASH)}</td>
        <td class="num">${esc(money(f.entry))}</td>
        <td class="num">${esc(money(f.mark))}</td>
        <td class="num ${tone(f.short_return)}">${esc(pct(f.short_return, 2))}</td>
        <td class="num muted">${esc(pct(f.signal_return, 2))}</td>
        <td class="num ${tone(d)}">${esc(points(d))}</td>
        <td><span class="sym">${esc(f.benchmark ?? DASH)}</span> <span class="muted">${esc(pct(f.benchmark_return, 2))}</span></td>
        <td class="num ${tone(f.excess)}"><b>${esc(pct(f.excess, 2))}</b></td></tr>`;
    }).join('') || '<tr><td colspan="11" class="empty">No fills in the window yet.</td></tr>';
  }

  function renderSweep() {
    const pts = (perf.sweep ?? []).filter((p) => p && isNum(p.cutoff) && isNum(p.mean_excess)).sort((a, b) => a.cutoff - b.cutoff);
    $('#pfp-sweep-card').hidden = !pts.length;
    if (!pts.length) return;
    const k = tokens();
    const L = baseLayout();
    const cut = perf.probability_cutoff;
    const band = pts.filter((p) => isNum(p.ci_low) && isNum(p.ci_high));
    // No order was attempted below the live cutoff, so the borrowable mean is a constant there and says nothing.
    const filled = pts.filter((p) => isNum(p.borrowable_mean_excess) && (!isNum(cut) || p.cutoff >= cut - 1e-9));
    const zero = pts.filter((p) => isNum(p.ci_low) && p.ci_low < 0);
    const peak = pts.reduce((a, p) => (!a || p.mean_excess > a.mean_excess ? p : a), null);

    plot($('#pfp-sweep'), [
      { x: band.map((p) => p.cutoff), y: band.map((p) => p.ci_high), type: 'scatter', mode: 'lines', line: { width: 0, color: k.accent }, hoverinfo: 'skip', showlegend: false },
      { x: band.map((p) => p.cutoff), y: band.map((p) => p.ci_low), type: 'scatter', mode: 'lines', name: '95% interval', line: { width: 0, color: k.accent }, fill: 'tonexty', fillcolor: alpha(k.accent, 0.14), hoverinfo: 'skip' },
      {
        x: pts.map((p) => p.cutoff), y: pts.map((p) => p.mean_excess), type: 'scatter', mode: 'lines+markers', name: 'Every signal at or above the cutoff',
        line: { color: k.accent, width: 2 }, marker: { size: 8, color: k.accent, line: { color: k.panel, width: 2 } },
        customdata: pts.map((p) => p.n), hovertemplate: 'Every signal <b>%{y:.1%}</b> on %{customdata} signals<extra></extra>',
      },
      {
        x: filled.map((p) => p.cutoff), y: filled.map((p) => p.borrowable_mean_excess), type: 'scatter', mode: 'lines+markers', name: 'Only the ones the broker filled',
        line: { color: k.accent2, width: 2 }, marker: { size: 8, symbol: 'diamond', color: k.accent2, line: { color: k.panel, width: 2 } },
        customdata: filled.map((p) => p.borrowable_n), hovertemplate: 'Filled only <b>%{y:.1%}</b> on %{customdata} signals<extra></extra>',
      },
    ], baseLayout({
      yaxis: { ...L.yaxis, tickformat: '.0%', title: { text: 'Mean excess return', font: { color: k.muted, size: 12 } } },
      xaxis: { ...L.xaxis, tickformat: '.2f', dtick: 0.02, title: { text: 'Short when the score is at least', font: { color: k.muted, size: 12 } } },
      shapes: [
        ...(zero.length ? [{ type: 'rect', xref: 'x', yref: 'paper', x0: zero[0].cutoff - 0.005, x1: zero.at(-1).cutoff + 0.005, y0: 0, y1: 1, fillcolor: alpha(k.bad, 0.1), line: { width: 0 }, layer: 'below' }] : []),
        ...(isNum(cut) ? [{ type: 'line', xref: 'x', yref: 'paper', x0: cut, x1: cut, y0: 0, y1: 1, line: { color: k.edge, width: 1, dash: 'dash' } }] : []),
      ],
      annotations: [
        ...(zero.length ? [{ x: (zero[0].cutoff + zero.at(-1).cutoff) / 2, y: 0.04, yref: 'paper', showarrow: false, text: 'interval includes zero', font: { color: k.bad, size: 12 } }] : []),
        ...(isNum(cut) ? [{ x: cut, y: 1.02, yref: 'paper', xanchor: 'left', xshift: 6, showarrow: false, text: `live cutoff ${cutoffLabel(cut)}`, font: { color: k.muted, size: 12 } }] : []),
      ],
      legend: { ...L.legend, traceorder: 'normal' },
      hovermode: 'x unified', margin: { ...L.margin, t: 40 },
    }));

    $('#pfp-sweep-note').textContent = [
      zero.length ? `The 95% interval includes zero at ${listed(zero.map((p) => cutoffLabel(p.cutoff)))}: the mean there is not separable from no edge.` : '',
      peak ? `The highest mean, ${pct(peak.mean_excess)} at ${cutoffLabel(peak.cutoff)}, rests on ${num(peak.n)} signals, of which the broker filled ${num(peak.borrowable_n)}. That is too few names to pick a cutoff from.` : '',
      isNum(cut) ? `The filled line starts at the live cutoff ${cutoffLabel(cut)}, because no order was attempted below it.` : '',
    ].filter(Boolean).join(' ');
  }

  function renderSplits() {
    const rows = (perf.borrow ?? []).filter(Boolean);
    const by = Object.fromEntries(rows.map((r) => [r.outcome, r]));
    const cut = perf.probability_cutoff;
    $('#pfp-borrow-card').hidden = !rows.length;
    $('#pfp-borrow-sub').textContent = isNum(cut) ? `every signal scored ${cutoffLabel(cut)} or higher` : 'every signal at the live cutoff';
    $('#pfp-borrow-line').textContent = by.placed && by.unborrowable && isNum(by.placed.mean_excess) && isNum(by.unborrowable.mean_excess)
      ? `The ${num(by.placed.n)} signals the broker filled returned ${pct(by.placed.mean_excess, 2)} mean excess. The ${num(by.unborrowable.n)} it refused to borrow returned ${pct(by.unborrowable.mean_excess, 2)}. The model's best calls are the ones that cannot be borrowed.`
      : '';
    $('#pfp-borrow').innerHTML = rows.map((r) => `<tr class="${r.outcome === 'unborrowable' ? 'hl' : ''}">
      <th scope="row">${esc(OUTCOME_LABEL[r.outcome] ?? r.outcome)}</th>
      <td class="num">${esc(num(r.n))}</td>
      <td class="num ${tone(r.mean_excess)}"><b>${esc(pct(r.mean_excess, 2))}</b></td>
      <td class="num ${tone(r.median_excess)}">${esc(pct(r.median_excess, 2))}</td></tr>`).join('')
      || '<tr><td colspan="4" class="empty">No signals at the live cutoff yet.</td></tr>';

    const bands = (perf.bands ?? []).filter(Boolean);
    $('#pfp-bands').innerHTML = bands.map((b) => `<tr>
      <th scope="row" class="mono">${esc(bandLabel(b))}</th>
      <td class="num">${esc(num(b.n))}</td>
      <td class="num ${tone(b.mean_excess)}"><b>${esc(pct(b.mean_excess, 2))}</b></td>
      <td class="num ${tone(b.median_excess)}">${esc(pct(b.median_excess, 2))}</td>
      <td>${rate(b.win_rate)}</td></tr>`).join('')
      || '<tr><td colspan="5" class="empty">No scored filings in the window.</td></tr>';
    $('#pfp-bands-note').textContent = bands.length
      ? `${rising(bands.map((b) => b.win_rate)) && rising(bands.map((b) => b.mean_excess))
        ? 'Mean excess return and the share that beat the benchmark both rise with every band.'
        : 'Mean excess return and the share that beat the benchmark do not rise with every band.'} These are all scored filings, the ones no order could borrow included.`
      : '';

    $('#pfp-caps').innerHTML = (perf.caps ?? []).filter(Boolean).map((c) => `<tr>
      <th scope="row">${esc(c.label ?? DASH)}</th>
      <td class="num">${esc(num(c.n))}</td>
      <td class="num ${tone(c.mean_excess)}">${esc(pct(c.mean_excess, 2))}</td>
      <td class="num ${tone(c.median_excess)}">${esc(pct(c.median_excess, 2))}</td>
      <td class="num">${esc(pct(c.win_rate, 0, false))}</td></tr>`).join('')
      || '<tr><td colspan="5" class="empty">No market caps in the window.</td></tr>';

    $('#pfp-calib').innerHTML = (perf.calibration ?? []).filter(Boolean).map((c) => `<tr>
      <th scope="row" class="mono">${esc(cutoffLabel(c.bin))} to ${esc(cutoffLabel(c.bin + 0.1))}</th>
      <td class="num">${esc(num(c.n))}</td>
      <td class="num mono">${esc(score(c.mean_probability))}</td>
      <td>${rate(c.win_rate)}</td></tr>`).join('')
      || '<tr><td colspan="4" class="empty">No scored filings in the window.</td></tr>';

    const c = perf.coverage ?? {};
    $('#pfp-caveats').innerHTML = [
      `<b>Nothing is realised.</b> Every position is still open, marked at the close of ${day(c.marked_on)}.`,
      '<b>One share each.</b> There is no position sizing, so every signal counts the same.',
      '<b>No costs.</b> Borrow fees and commissions are not taken out. The fills table shows what execution cost at entry.',
      `<b>Rolling window.</b> The report covers the last ${num(c.window_days)} days, from ${utcStamp(c.since)}. Filings enter it and leave it, so every number here moves.`,
      `<b>Coverage.</b> ${num(c.scored)} filings scored, ${num(c.priced)} of them priced, across ${num(c.tickers)} tickers. A filing the report cannot price is left out.`,
    ].map((line) => `<li>${line}</li>`).join('');
  }

  function renderPerformance() {
    $('#pf-perf').hidden = !perf;
    $('#pfp-missing').hidden = !!perf;
    if (!perf) return;
    renderBook();
    renderSweep();
    renderSplits();
  }

  async function poll() {
    const [pf, live, record] = await Promise.all([load('portfolio', delayed), load('live'), load('performance')]);
    if (live) liveKeys = new Set((live.runs ?? []).flatMap((r) => (r?.filings ?? []).map((f) => f?.key)).filter(Boolean));
    perf = record ?? perf;
    renderPerformance();
    if (!pf) { if (data) renderOrders(); return; }
    anchorClock(pf.generated_at);
    data = pf;
    delayed.staleSince(pf.generated_at);
    Object.assign($('#pf-updated'), { textContent: ago(pf.generated_at) }).dataset.ago = pf.generated_at ?? '';
    renderAccount();
    renderPositions();
    renderOrders();
  }

  const poller = new Poller(poll, 30000);
  return {
    show() { poller.start(); if (perf) renderSweep(); },
    hide() { poller.stop(); },
    rerender() { if (data) renderAccount(); if (perf) renderSweep(); },
  };
}

function paddedRange(values) {
  const lo = Math.min(...values);
  const hi = Math.max(...values);
  const pad = Math.max((hi - lo) * 0.15, hi * 0.0005);
  return [lo - pad, hi + pad];
}
