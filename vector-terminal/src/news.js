'use strict';

(() => {
  const el = id => document.getElementById('news-' + id);
  const search = el('search'), publisher = el('publisher'), topic = el('topic');
  const refresh = el('refresh'), more = el('more');
  const time = new Intl.DateTimeFormat('en-US', {
    timeZone: 'America/New_York', month: 'short', day: 'numeric', year: 'numeric',
    hour: '2-digit', minute: '2-digit', hourCycle: 'h23'
  });
  const stamp = seconds => time.format(seconds * 1000) + ' ET';
  const pageSize = 20;
  let snapshot, failure = '', pending = false, limit = pageSize, lastRender;

  function node(tag, css, text) {
    const result = document.createElement(tag);
    if (css) result.className = css;
    if (text != null) result.textContent = text;
    return result;
  }

  function link(url, label, css) {
    const a = node('a', css, label);
    if (url.startsWith('https://')) {
      a.href = url;
      a.target = '_blank';
      a.rel = 'noopener noreferrer';
    }
    return a;
  }

  function sourceName(source) {
    if (source.id === 'hkma-en') return source.name + ' · EN';
    if (source.id === 'hkma-tc') return source.name + ' · 繁中';
    return source.name;
  }

  function sourceOption(source, scheduled) {
    const name = sourceName(source);
    return scheduled.some(other => other.id !== source.id && sourceName(other) === name)
      ? name + ' · ' + source.topic : name;
  }

  // Every source is an official announcement until a company-disclosure or media source is admitted.
  const KINDS = {official: 'Official announcement', disclosure: 'Company disclosure', media: 'Media report'};
  const STAGES = {
    context: 'preparing the request', resolve: 'looking up the address', connect: 'connecting', tls: 'securing the connection',
    http: 'waiting for the server', read: 'reading the response', parse: 'parsing the feed', validate: 'checking the entries',
    request: 'requesting', store: 'saving'
  };
  const DETAILS = {
    timeout: ' (timed out)', dns: ' (address lookup failed)', refused: ' (connection refused)', reset: ' (connection reset)',
    no_route: ' (no network route)', certificate: ' (certificate check failed)', budget: ' (time budget reached)',
    stuck: ' (process ended)'
  };

  function health(source) {
    if (source.policy_disabled) return 'Disabled';
    if (source.suspended) return 'Paused';
    if (!source.scheduled) return 'Trial';
    if (source.status === 'not loaded') return 'Not synced';
    if (source.status === 'failed') return source.next_retry > Date.now() / 1000 ? 'Backoff' : 'Failed';
    if (!source.last_valid_observation) return 'Not synced';
    const age = Date.now() / 1000 - source.last_valid_observation;
    if (failure || age > 2 * 3600 || age < -60) return 'Stale';
    if (source.status === 'empty') return 'Empty';
    return source.status === 'ok' ? 'Current' : 'Stale';
  }

  // Why a source is in its state, from the collector's own classification; never the raw response.
  function reason(source, state) {
    const notes = [];
    if (source.possible_gap) notes.push('a gap before this check is possible');
    if (state === 'Disabled') return 'Disabled by the local source policy.';
    if (state === 'Trial') return source.last_valid_observation
      ? 'Trial source. Checked ' + stamp(source.last_valid_observation) + ' · excluded from scheduled refresh.'
      : 'Trial source. Not collected in this database.';
    if (state === 'Paused') {
      const why = source.error || 'a refused request';
      return 'Paused after ' + why + (why.endsWith('.') ? '' : '.') + ' No retry until it is resumed.'
        + (notes.length ? ' · ' + notes.join(' · ') : '');
    }
    if (state === 'Backoff') {
      const detail = source.detail === 'status' ? ' (HTTP ' + source.http_status + ')' : DETAILS[source.detail] || '';
      return 'Retry after ' + stamp(source.next_retry) + ' · failed while '
        + (STAGES[source.stage] || 'checking') + detail + (notes.length ? ' · ' + notes.join(' · ') : '');
    }
    if (state === 'Failed') return (source.error || 'Failed.') + (notes.length ? ' · ' + notes.join(' · ') : '');
    if (state === 'Not synced') return 'No successful check yet.';
    const parts = [(state === 'Stale' ? 'Last successful check ' : 'Checked ') + stamp(source.last_valid_observation)];
    if (state === 'Empty') parts.push(source.rejected ? source.rejected + ' entries were not accepted' : 'The feed lists no releases');
    else if (source.unchanged) parts.push('no change');
    if (source.latest_publication) parts.push((source.id === 'bls-social' ? 'latest post time '
      : source.id.startsWith('bls-') ? 'latest feed time ' : 'latest release ')
      + stamp(source.latest_publication));
    return parts.concat(notes).join(' · ');
  }

  function published(article) {
    if (article.publication_date) {
      return article.publication_date + (article.publication_zone ? ' · ' + article.publication_zone : '') + ' (date only)';
    }
    const timeLabel = article.source_id === 'bls-social' ? ' · post time'
      : article.source_id.startsWith('bls-') ? ' · feed time' : '';
    return article.published == null ? 'Time unavailable' : stamp(article.published) + timeLabel;
  }

  function story(editions, preview = false) {
    const [article, ...others] = editions;
    const source = snapshot.sources.find(s => s.id === article.source_id);
    const row = node('article', 'news-story');
    const meta = node('div', 'news-meta');
    meta.append(node('span', 'news-byline', sourceName(source)), node('span', 'news-kind', KINDS[source.kind] || KINDS.official),
                node('span', '', published(article)));
    if (health(source) !== 'Current') meta.append(node('span', 'news-cached', 'Cached'));
    if (article.revision > 1) meta.append(node('span', '', 'Revised'));
    const headline = link(article.url, article.title, 'news-headline');
    headline.title = article.title;
    headline.lang = article.language || source.language;
    row.append(meta, headline);
    if (preview) return row;

    for (const edition of others) {
      const alternate = link(edition.url, edition.title, 'news-alternate');
      alternate.lang = edition.language;
      row.append(alternate);
      if (health(snapshot.sources.find(s => s.id === edition.source_id)) !== 'Current') {
        row.append(node('span', 'news-cached', 'Cached edition'));
      }
    }
    if (article.attribution || source.terms || article.original_release_url) {
      const credit = node('details', 'news-credit');
      credit.append(node('summary', '', 'Source credit'));
      if (article.attribution) credit.append(node('span', '', article.attribution + ' '));
      if (article.original_release_url) {
        const label = article.original_release_url.endsWith('.nr0.htm') ? 'BLS current release page' : 'BLS archived release';
        credit.append(link(article.original_release_url, label), node('span', '', ' · '));
      }
      if (source.terms) credit.append(link(source.terms, 'Publisher terms'));
      row.append(credit);
    }
    return row;
  }

  // Keep language-specific URLs. A translation can match a filter on its own.
  function grouped(articles) {
    const events = new Map();
    for (const article of articles) {
      if (!events.has(article.event_id)) events.set(article.event_id, []);
      events.get(article.event_id).push(article);
    }
    return [...events.values()];
  }

  function renderList() {
    const term = search.value.trim().toLocaleLowerCase();
    const sources = new Set(snapshot.sources.filter(s =>
      (!publisher.value || s.id === publisher.value) && (!topic.value || s.topic === topic.value)
    ).map(s => s.id));
    const events = grouped(snapshot.articles.filter(item =>
      sources.has(item.source_id) && item.title.toLocaleLowerCase().includes(term)));
    el('count').textContent = String(events.length);
    el('list').replaceChildren(...events.slice(0, limit).map(group => story(group)));
    if (!events.length) {
      const empty = snapshot.articles.length ? 'No matching releases. Try another search or filter.'
        : 'No releases yet. Refresh feeds to check for official news.';
      el('list').append(node('p', 'empty', empty));
    }
    more.hidden = events.length <= limit;
  }

  function options(select, values) {
    const previous = select.value;
    select.replaceChildren(select.options[0], ...values.map(([value, label]) => new Option(label, value)));
    if (values.some(([value]) => value === previous)) select.value = previous;
  }

  function sourceRow(source) {
    const row = node('div', 'news-source');
    row.dataset.sourceId = source.id;
    const state = health(source);
    const status = node('span', 'news-state', state);
    status.dataset.state = state;
    status.title = reason(source, state);
    row.append(node('strong', '', sourceName(source)), status);
    if (source.coverage) {
      row.append(node('span', 'caption news-coverage', (KINDS[source.kind] || KINDS.official) + ' · ' + source.coverage));
    }
    row.append(node('span', 'caption', reason(source, state)));
    const deferred = source.last_deferred, valid = source.last_valid_observation || 0, now = Date.now() / 1000;
    if (deferred && deferred > valid && now - deferred < 2 * 3600) {
      row.append(node('span', 'caption', 'Put off by the round budget at ' + stamp(deferred) + '; tried first next round'));
    }
    if (source.gaps && source.gaps.count) {
      // Counted from the stored attempt history; it does not go away when later checks succeed.
      row.append(node('span', 'caption', source.gaps.count + ' gap' + (source.gaps.count > 1 ? 's' : '')
        + ' over 3 h in the last 7 days · longest ' + Math.round(source.gaps.longest / 360) / 10 + ' h · latest ended '
        + stamp(source.gaps.ended)));
    }
    return row;
  }

  function render(message) {
    const {sources, articles} = snapshot;
    // Include enrolled sources even before their first successful check, and keep trials separate.
    const collected = sources.filter(s => s.scheduled);
    const trials = sources.length - collected.length;
    const current = collected.filter(s => health(s) === 'Current').length;
    const count = current + '/' + collected.length;
    const last = Math.max(0, ...sources.map(s => s.last_valid_observation || 0));
    const summary = !sources.length ? 'No feeds synced' : (collected.length ? count + ' feeds current' : 'No scheduled feeds')
      + (trials ? ' · ' + trials + ' trial source' + (trials > 1 ? 's' : '') + ' not scheduled' : '')
      + (last ? ' · Last successful check ' + stamp(last) : '');
    el('summary').textContent = failure ? 'Cached · Feed unavailable' : summary;
    el('status').textContent = failure ? 'Cached headlines · ' + failure : message || summary;
    // A routine poll should leave open credits, keyboard focus and selection intact.
    const key = JSON.stringify([sources, sources.map(health), articles]);
    if (key === lastRender) return;
    lastRender = key;
    el('health-count').textContent = collected.length ? count + ' current' : 'Not synced';
    el('sources').replaceChildren(...sources.map(sourceRow));
    const highlights = grouped(articles).slice(0, 3);
    el('highlights').replaceChildren(...highlights.map(group => story(group, true)));
    options(publisher, collected.map(s => [s.id, sourceOption(s, collected)]));
    options(topic, [...new Set(collected.map(s => s.topic))].map(value => [value, value]));
    renderList();
  }

  function syncMessage(sync) {
    if (!sync) return '';
    if (sync.status === 'busy') return 'Another refresh is in progress. The list updates automatically.';
    if (sync.status === 'skipped') {
      const next = snapshot.sources.filter(s => s.scheduled && !s.policy_disabled && !s.suspended)
        .map(s => s.next_retry || s.next_refresh).filter(t => t > Date.now() / 1000);
      return next.length ? 'No feeds due. Next check available at ' + stamp(Math.min(...next)) + '.'
        : 'No feeds due. See source status for paused or disabled feeds.';
    }
    if (sync.status === 'failed') return 'Refresh failed. Cached headlines are marked below.';
    const added = sync.added ? sync.added + ' new or revised releases.' : 'No new releases.';
    const putOff = sync.deferred && sync.deferred.length
      ? ' ' + sync.deferred.length + ' feed' + (sync.deferred.length > 1 ? 's' : '')
        + ' put off by the round budget; tried first next round.' : '';
    return (sync.status === 'partial' ? added + ' Some feeds failed. See source status.' : added) + putOff;
  }

  async function load(manual = false) {
    if (pending) return;
    pending = true;
    refresh.disabled = true;
    const sync = Boolean(manual && snapshot?.token);
    if (manual) el('status').textContent = sync ? 'Checking eligible feeds…' : 'Reconnecting…';
    let errorMessage = 'News feed unavailable. Check the dashboard server and retry.';
    try {
      const response = await fetch(sync ? '/api/news/refresh' : '/api/news', {
        method: sync ? 'POST' : 'GET', cache: 'no-store', redirect: 'error',
        headers: sync ? {'X-News-Token': snapshot.token} : {},
        signal: AbortSignal.timeout(sync ? 120000 : 10000)
      });
      const data = await response.json();
      if (!response.ok || !Array.isArray(data.sources) || !Array.isArray(data.articles) || !data.token) {
        if (response.status === 403 && snapshot) snapshot.token = null;
        if (typeof data.error === 'string') errorMessage = data.error;
        throw new Error(errorMessage);
      }
      failure = '';
      snapshot = data;
      render(syncMessage(data.sync));
    } catch {
      failure = errorMessage;
      if (snapshot) render();
      else el('summary').textContent = el('status').textContent = failure;
    } finally {
      pending = false;
      refresh.disabled = false;
      refresh.textContent = snapshot?.token ? 'Refresh feeds' : 'Retry';
    }
  }

  if (new URLSearchParams(location.search).get('mode') === 'replay') {
    el('label').textContent = 'Current official releases · Separate from replay';
  }
  if (location.protocol === 'file:') {
    el('summary').textContent = el('status').textContent = 'Use the local dashboard launcher to load news.';
    return;
  }
  for (const input of [search, publisher, topic]) {
    input.addEventListener('input', () => { limit = pageSize; if (snapshot) renderList(); });
  }
  more.addEventListener('click', () => { limit += pageSize; renderList(); });
  refresh.addEventListener('click', () => load(true));
  load();
  setInterval(() => { if (!document.hidden) load(); }, 60000);
  document.addEventListener('visibilitychange', () => { if (!document.hidden) load(); });
})();
