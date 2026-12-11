// Explore page: largest insider disposals and insider clusters of the last 7 days, as tiles, charts and tables.
import { baseLayout, plot, tokens } from './charts.js';
import { DASH, Poller, ago, badge, compactMoney, esc, etStamp, load, num } from './util.js';

export function createExplore(root) {
  const $ = (sel) => root.querySelector(sel);
  let data = null;
  const delayed = badge($('#ex-delayed'));

  // Each tile counts only what the file lists: the sales are the largest ones, not every sale of the window.
  function renderTiles(sales, clusters) {
    const top = sales[0];
    $('#ex-k-top').textContent = top ? compactMoney(top.value) : DASH;
    $('#ex-k-top-s').textContent = top ? `${top.ticker ?? DASH} \u00b7 ${top.insider ?? DASH}` : 'no disposals listed';
    $('#ex-k-tickers').textContent = num(new Set(sales.map((r) => r.ticker).filter(Boolean)).size);
    $('#ex-k-insiders').textContent = num(new Set(sales.map((r) => r.insider).filter(Boolean)).size);
    $('#ex-k-clusters').textContent = num(clusters.length);
    const most = clusters.reduce((a, r) => (r.insiders > (a?.insiders ?? 0) ? r : a), null);
    $('#ex-k-clusters-s').textContent = most ? `most: ${most.ticker} with ${num(most.insiders)} insiders` : 'none in the window';
  }

  function renderCharts(sales, clusters) {
    const k = tokens();
    const L = baseLayout();
    const bars = [...sales].filter((r) => Number.isFinite(r.value)).sort((a, b) => a.value - b.value);
    $('#ex-sales-card').hidden = !bars.length;
    if (bars.length) {
      plot($('#ex-sales-chart'), [{
        type: 'bar', orientation: 'h', x: bars.map((r) => r.value), y: bars.map((r) => r.ticker ?? DASH),
        marker: { color: k.accent, line: { color: k.panel, width: 2 } },
        text: bars.map((r) => compactMoney(r.value)), textposition: 'outside', textfont: { color: k.muted, size: 12 }, cliponaxis: false,
        customdata: bars.map((r) => [r.insider ?? DASH, r.role ?? DASH, num(r.shares)]),
        hovertemplate: '%{y} \u00b7 %{customdata[0]}<br>%{customdata[1]}<br>%{customdata[2]} shares<br><b>%{text}</b><extra></extra>',
      }], baseLayout({
        xaxis: { ...L.xaxis, showgrid: true, tickformat: '$.2s', title: { text: 'Disclosed value', font: { color: k.muted, size: 12 } } },
        yaxis: { ...L.yaxis, zeroline: false, tickfont: { color: k.ink, size: 13, family: '"SF Mono", ui-monospace, Menlo, monospace' } },
        bargap: 0.4, showlegend: false, margin: { ...L.margin, l: 72, r: 56 },
      }));
    }
    const cl = [...clusters].filter((r) => Number.isFinite(r.insiders)).sort((a, b) => a.insiders - b.insiders);
    $('#ex-cluster-card').hidden = !cl.length;
    if (cl.length) {
      plot($('#ex-cluster-chart'), [{
        type: 'bar', orientation: 'h', x: cl.map((r) => r.insiders), y: cl.map((r) => r.ticker ?? DASH),
        marker: { color: k.accent2, line: { color: k.panel, width: 2 } },
        text: cl.map((r) => num(r.insiders)), textposition: 'outside', textfont: { color: k.muted, size: 12 }, cliponaxis: false,
        customdata: cl.map((r) => [compactMoney(r.value), etStamp(r.first_accepted_at), etStamp(r.last_accepted_at)]),
        hovertemplate: '%{y}<br>%{x} insiders \u00b7 %{customdata[0]}<br>%{customdata[1]} to %{customdata[2]}<extra></extra>',
      }], baseLayout({
        xaxis: { ...L.xaxis, showgrid: true, dtick: 1, title: { text: 'Distinct insiders', font: { color: k.muted, size: 12 } } },
        yaxis: { ...L.yaxis, zeroline: false, tickfont: { color: k.ink, size: 13, family: '"SF Mono", ui-monospace, Menlo, monospace' } },
        bargap: 0.4, showlegend: false, margin: { ...L.margin, l: 72, r: 40 },
      }));
    }
  }

  async function poll() {
    const d = await load('explore', delayed);
    if (!d) return;
    Object.assign($('#ex-updated'), { textContent: ago(d.generated_at) }).dataset.ago = d.generated_at ?? '';
    data = { sales: (d.largest_sales_7d ?? []).filter(Boolean), clusters: (d.clusters_7d ?? []).filter(Boolean) };
    renderTiles(data.sales, data.clusters);
    renderCharts(data.sales, data.clusters);
    $('#ex-sales').innerHTML = (d.largest_sales_7d ?? []).filter(Boolean).map((r) => `<tr>
      <th scope="row"><span class="sym">${esc(r.ticker ?? DASH)}</span></th>
      <td>${esc(r.insider ?? DASH)}</td><td class="muted">${esc(r.role ?? DASH)}</td>
      <td class="num">${esc(num(r.shares))}</td><td class="num"><b>${esc(compactMoney(r.value))}</b></td>
      <td>${esc(etStamp(r.accepted_at))}</td></tr>`).join('')
      || '<tr><td colspan="6" class="empty">No sales in the last 7 days.</td></tr>';
    $('#ex-clusters').innerHTML = (d.clusters_7d ?? []).filter(Boolean).map((r) => `<tr>
      <th scope="row"><span class="sym">${esc(r.ticker ?? DASH)}</span></th>
      <td class="num"><b>${esc(num(r.insiders))}</b></td><td class="num">${esc(compactMoney(r.value))}</td>
      <td>${esc(etStamp(r.first_accepted_at))}</td><td>${esc(etStamp(r.last_accepted_at))}</td></tr>`).join('')
      || '<tr><td colspan="5" class="empty">No clusters in the last 7 days.</td></tr>';
  }

  const poller = new Poller(poll, 15 * 60 * 1000);
  return {
    show() { poller.start(); },
    hide() { poller.stop(); },
    rerender() { if (data) renderCharts(data.sales, data.clusters); },
  };
}
