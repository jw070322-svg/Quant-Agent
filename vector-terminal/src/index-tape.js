'use strict';

function indexQuoteStatus(quote, now) {
  if (!quote || quote.error || !Number.isFinite(quote.timestamp) || !Number.isFinite(quote.price)) return 'Unavailable';
  const age = now - quote.timestamp;
  if (age < -5) return 'Check clock';
  if (Number.isFinite(quote.closing) && now >= quote.closing) return 'Last session';
  if (Number.isFinite(quote.opening) && now < quote.opening) return 'Last session';
  if (age > 120) return 'Stale';
  return 'Recent';
}

function startIndexTape() {
  const names = {'^GSPC': 'S&P 500', '^IXIC': 'Nasdaq Composite', '^DJI': 'Dow Jones'};
  const track = document.getElementById('index-track');
  const button = document.getElementById('index-motion');
  if (location.protocol === 'file:') {
    document.getElementById('index-message').textContent = 'Open the dashboard launcher to connect market data.';
    return;
  }
  const time = new Intl.DateTimeFormat('en-US', {timeZone:'America/New_York',
    month:'short', day:'numeric', hour:'2-digit', minute:'2-digit', second:'2-digit', hourCycle:'h23'});
  const price = new Intl.NumberFormat('en-US', {minimumFractionDigits:2, maximumFractionDigits:2});
  const percent = new Intl.NumberFormat('en-US', {signDisplay:'exceptZero', minimumFractionDigits:2, maximumFractionDigits:2});
  let quotes = new Map();
  const rows = [];
  track.replaceChildren();
  for (let copy = 0; copy < 2; copy++) {
    const group = document.createElement('div');
    group.className = 'index-group';
    if (copy) group.setAttribute('aria-hidden','true');
    for (const [symbol, name] of Object.entries(names)) {
      const cell = document.createElement('div');
      cell.className = 'index-cell';
      cell.innerHTML = '<div><b></b><small></small></div><span></span><em></em>';
      cell.querySelector('b').textContent = name;
      rows.push({symbol, stamp:cell.querySelector('small'), value:cell.querySelector('span'), change:cell.querySelector('em')});
      group.append(cell);
    }
    track.append(group);
  }
  function paint(loading = false) {
    const now = Date.now() / 1000;
    for (const row of rows) {
      const q = quotes.get(row.symbol);
      const state = loading ? 'Connecting…' : indexQuoteStatus(q, now);
      row.stamp.textContent = q?.timestamp ? state + ' · ' + time.format(q.timestamp * 1000) + ' ET' : state;
      row.value.textContent = Number.isFinite(q?.price) ? price.format(q.price) : '—';
      row.change.textContent = Number.isFinite(q?.changePct) ? percent.format(q.changePct) + '%' : '';
      row.change.className = q?.changePct > 0 ? 'up' : q?.changePct < 0 ? 'down' : '';
    }
  }
  button.hidden = false;
  button.onclick = () => {
    const paused = track.closest('.index-band').classList.toggle('index-paused');
    button.textContent = paused ? '▶' : 'Ⅱ';
    button.setAttribute('aria-label', paused ? 'Resume scrolling' : 'Pause scrolling');
  };
  track.classList.add('index-moving');
  paint(true);
  async function refresh() {
    try {
      const response = await fetch('/api/indices', {cache:'no-store', signal:AbortSignal.timeout(12000)});
      if (!response.ok) throw new Error('Feed unavailable');
      quotes = new Map((await response.json()).map(q => [q.symbol, q]));
    } catch {
      quotes.clear();
    }
    paint();
    setTimeout(refresh, 10000);
  }
  refresh();
}

if (typeof document !== 'undefined') startIndexTape();
if (typeof module !== 'undefined') module.exports = {indexQuoteStatus};
