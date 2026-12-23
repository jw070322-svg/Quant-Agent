'use strict';

const $ = id => document.getElementById(id);
const cache = {block: 'global', sources: [], blocks: {}, consent: false, article: null, corpus: null};
let feedVersion = 0;
let readerVersion = 0;
const selected = new Set();
const filters = {region: 'region', language: 'language', 'source-filter': 'source', topic: 'topic'};
const languageNames = new Intl.DisplayNames(['en'], {type: 'language'});
const languageLabel = code => code === 'und' ? 'Language not supplied' : languageNames.of(code);
const timestampFormat = new Intl.DateTimeFormat('en-US', {timeZone: 'UTC', year: 'numeric',
  month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit', second: '2-digit',
  hourCycle: 'h23', timeZoneName: 'short'});
const date = value => value == null ? 'Time unavailable' : timestampFormat.format(value * 1000);
const priority = value => value.toFixed(2);

function element(tag, text, css) {
  const node = document.createElement(tag);
  if (text != null) node.textContent = text;
  if (css) node.className = css;
  return node;
}

function button(text, action) {
  const node = element('button', text);
  node.type = 'button';
  node.addEventListener('click', action);
  return node;
}

function showStatus(message) {
  $('status').textContent = message;
}

function cachedLabel(source) {
  if (source.route_health && source.last_valid_observation != null) {
    const health = source.route_health;
    if (health.observation !== 'recent' || !['ok', 'empty'].includes(health.availability))
      return ' | Cached / not current';
  }
  return source.status === 'failed' && source.last_valid_observation != null ? ' · Cached' : '';
}

async function request(path, body) {
  const options = {signal: AbortSignal.timeout(path === 'refresh' ? 120000 : 12000)};
  const url = new URL('/api/v1/' + path, location.origin);
  if (body !== undefined) {
    options.method = 'POST';
    options.headers = {'Content-Type': 'application/json', 'X-News-Token': cache.token};
    options.body = JSON.stringify({...body, corpus: cache.corpus});
  } else if (cache.corpus) url.searchParams.set('corpus', cache.corpus);
  const response = await fetch(url, options);
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || 'Request failed');
  return data;
}

async function state() {
  Object.assign(cache, await request('state'));
  const marker = $('reader').querySelector('[data-feed]');
  if (marker) marker.textContent = cachedLabel(cache.sources.find(source => source.id === marker.dataset.feed));
  $('corpus').value = cache.corpus;
  $('consent').checked = cache.consent;
  $('consent').disabled = false;
  $('delete').disabled = false;
  $('sources').replaceChildren(...cache.sources.map(source => {
    const label = element('label', null, 'option');
    const toggle = element('input');
    toggle.type = 'checkbox';
    if (source.policy_disabled) selected.delete(source.id);
    toggle.disabled = Boolean(source.policy_disabled);
    toggle.checked = selected.has(source.id);
    toggle.addEventListener('change', () => {
      if (toggle.checked) selected.add(source.id);
      else selected.delete(source.id);
      $('refresh').disabled = selected.size === 0;
    });
    const description = element('span', source.name);
    const status = source.status === 'ok' ? 'Available' : source.status === 'empty'
      ? 'No eligible releases' : source.status === 'failed' ? 'Unavailable' : 'Not yet synced';
    description.append(element('small', source.region + ' · ' + (source.languages || [source.language])
      .map(languageLabel).join(' / ') + ' · ' + status + cachedLabel(source)));
    if (source.coverage) description.append(element('small', source.coverage));
    if (source.route_health) {
      const health = source.route_health;
      const roles = health.groups.map(group => group.family.replaceAll('_', ' ') + ' (' + group.role + ')');
      description.append(element('small', 'Route: ' + roles.join(', ') + ' | Observation: ' + health.observation));
    }
    if (source.terms) description.append(sourceLink('Publisher reuse terms', source.terms));
    if (source.last_attempt) description.append(element('small', 'Last attempt ' + date(source.last_attempt)));
    if (source.last_valid_observation) {
      description.append(element('small', 'Last valid feed ' + date(source.last_valid_observation)));
      if (source.latest_publication != null) {
        description.append(element('small', 'Latest published ' + date(source.latest_publication)));
      }
    }
    if (source.error) description.append(element('small', source.error));
    if (source.policy_disabled) description.append(element('small', 'Collection disabled by local source policy'));
    if (source.possible_gap) description.append(element('small', 'Feed history may have rolled over during the gap'));
    if (source.suspended) description.append(element('small', 'Refresh paused after access denial'));
    else if (source.next_retry > Date.now() / 1000) {
      description.append(element('small', 'Retry eligible ' + date(source.next_retry)));
    } else if (source.next_refresh > Date.now() / 1000) {
      description.append(element('small', 'Scheduled refresh eligible ' + date(source.next_refresh)));
    }
    label.append(toggle, description);
    return label;
  }));
  const isOfficial = cache.corpus === 'official';
  const covered = isOfficial ? cache.sources : cache.sources.filter(source => source.status === 'ok');
  const groups = isOfficial && cache.route_matrix
    ? Object.values(cache.route_matrix.publishers).flatMap(publisher => Object.values(publisher.coverage))
    : [];
  const reachable = groups.filter(group => group.reachable_routes.length).length;
  const regions = [...new Set(covered.map(source => source.region).filter(region => region !== 'Unspecified'))];
  const languages = [...new Set(covered.flatMap(source => (source.languages || [source.language]).map(languageLabel)))];
  $('coverage').textContent = isOfficial
    ? 'Official release headlines · ' + regions.join(', ') + ' · ' + languages.join(', ') +
      (groups.length ? ' | Route coverage ' + reachable + '/' + groups.length + ' families (release arrival unverified)' : '') +
      (cache.last_sync ? ' · Latest ' + cache.last_sync.mode + ' sync ' + date(cache.last_sync.started) : '')
    : covered.length
    ? covered.length + ' fixture sources · ' + (regions.join(', ') || 'Region unspecified') + ' · ' + languages.join(', ')
    : 'Select fixture sources to populate the desk.';
  for (const [id, field] of Object.entries({region: 'region', language: 'language', 'source-filter': 'id', topic: 'topic'})) {
    const control = $(id);
    const previous = control.value;
    const values = cache.sources.flatMap(source => field === 'language' ? (source.languages || [source.language])
      : [source[field]]).filter(Boolean);
    const options = [new Option('All', ''), ...[...new Set(values)].map(value =>
      new Option(field === 'id' ? cache.sources.find(source => source.id === value).name +
        (value.startsWith('hkma-') ? ' · ' + languageLabel(cache.sources.find(source => source.id === value).language) : '')
        : field === 'language' ? languageLabel(value) : value, value))];
    control.replaceChildren(...options);
    control.value = values.includes(previous) ? previous : '';
  }
  $('topic').parentElement.hidden = !isOfficial;
  $('refresh').disabled = selected.size === 0;
}

function navigation() {
  $('blocks').replaceChildren(...Object.entries(cache.blocks).map(([id, label]) => {
    const link = button(label, () => {
      cache.block = id;
      navigation();
      loadArticles().catch(error => showStatus(error.message));
    });
    link.setAttribute('aria-current', String(cache.block === id));
    return link;
  }));
  $('block-title').textContent = cache.blocks[cache.block];
}

async function loadArticles() {
  const current = ++feedVersion;
  const query = new URLSearchParams({block: cache.block, q: $('search').value});
  if (cache.corpus === 'official') query.set('group', 'events');
  for (const [id, param] of Object.entries(filters)) {
    if ($(id).value) query.set(param, $(id).value);
  }
  const visible = await request('articles?' + query);
  if (current !== feedVersion) return;
  $('count').textContent = String(visible.length);
  $('articles').replaceChildren(...visible.map(row => {
    const source = cache.sources.find(entry => entry.id === row.source_id);
    const item = button('', () => openArticle(row.id).catch(error => showStatus(error.message)));
    item.className = 'story';
    item.setAttribute('aria-pressed', String(cache.article === row.id));
    const meta = element('div', null, 'article-meta');
    meta.append(element('small', source.name + (row.language ? ' · ' + languageLabel(row.language) : '')),
      element('span', priority(row.score), 'score'));
    item.append(meta, element('strong', row.title),
      element('small', (row.publication_date ? row.publication_date +
        (row.publication_zone ? ' · ' + row.publication_zone + ' (date only)' : '') : date(row.published)) +
        (row.revision > 1 ? ' · revised' : '') + cachedLabel(source)));
    return item;
  }));
  if (!visible.length) $('articles').append(element('p', 'No articles match this view.', 'placeholder'));
}

function section(name) {
  const panel = element('div', null, 'panel');
  panel.append(element('h3', name));
  return panel;
}

function showCitation(target, item) {
  const row = element('div', null, 'citation');
  row.append(element('strong', item.title),
    element('small', item.article_id + ' · revision ' + item.revision + ' · observed ' + date(item.first_observed)),
    element('small', 'Revision hash ' + item.revision_hash + ' · batch ' + item.batch),
    element('p', item.excerpt));
  if (item.language) row.append(element('small', languageLabel(item.language) + (item.time_precision === 'date'
    ? ' · ' + item.raw_time + ' · ' + item.publication_zone + ' (date only)' : ' · ' + date(item.published))));
  if (item.publisher) row.append(publisherCredit(item));
  else row.append(element('small', item.url || 'Fixture source URL unavailable'));
  target.append(row);
}

function sourceLink(label, url) {
  const link = element('a', label);
  link.href = url;
  link.target = '_blank';
  link.rel = 'noopener noreferrer';
  return link;
}

function publisherCredit(item) {
  const source = cache.sources.find(entry => entry.id === item.source_id);
  const label = item.publisher || source.name;
  const credit = element('div', null, 'text');
  const link = element('p');
  link.append(sourceLink(label + ' · ' + item.url, item.url));
  credit.append(link);
  if (item.attribution) {
    const notice = element('p');
    notice.append(element('small', item.attribution));
    credit.append(notice);
  }
  if (source?.terms) {
    const terms = element('p');
    const caption = element('small');
    caption.append(sourceLink('Publisher reuse terms', source.terms));
    terms.append(caption);
    credit.append(terms);
  }
  return credit;
}

function showAnalysis(panel, result) {
  panel.replaceChildren(element('h3', 'Analysis'),
    element('small', result.version + ' · evidence available before ' + date(result.cutoff)),
    element('p', 'Research priority ' + priority(result.assessment.priority) + ' · ' + result.assessment.section),
    element('p', result.limits),
    element('h3', result.source.basis === 'headline' ? 'Publisher headline' : 'Source excerpt'));
  showCitation(panel, result.source);
  if (result.variants?.length) {
    const editions = section('Same release · other language editions (not independent evidence)');
    for (const variant of result.variants) showCitation(editions, variant);
    panel.append(editions);
  }
  const related = section('Related evidence');
  if (!result.related.length) related.append(element('p', 'No related evidence at this cutoff.'));
  for (const match of result.related) showCitation(related, match);
  panel.append(related);
}

const delay = ms => new Promise(resolve => setTimeout(resolve, ms));

async function waitFor(path, ready, current) {
  for (let attempt = 0; attempt < 50 && current === readerVersion; attempt++) {
    const data = await request(path);
    if (ready(data)) return data;
    await delay(500);
  }
  if (current === readerVersion) throw new Error('Still pending. Reopen the story to try again.');
  return null;
}

async function analyzeRead(panel, id, current) {
  const event = crypto.randomUUID();
  panel.replaceChildren(element('h3', 'Analysis'), element('p', 'Analysis queued…'));
  try {
    await request('read', {event_id: event, revision_id: id});
    const job = await waitFor('jobs/' + event, data => ['complete', 'failed', 'canceled'].includes(data.status), current);
    if (!job || current !== readerVersion) return;
    if (job.status !== 'complete') {
      panel.append(element('p', job.status === 'failed' ? 'Analysis failed.' : 'Analysis canceled.'));
      if (cache.consent) panel.append(button('Retry analysis', () => analyzeRead(panel, id, current)));
      return;
    }
    showAnalysis(panel, job.result);
    const receipt = element('p', 'Sending analysis to the local news orchestrator…');
    panel.append(receipt);
    const delivered = await waitFor('receipts/analysis:' + event, data => data.received, current);
    if (!delivered || current !== readerVersion) return;
    receipt.textContent = 'Analysis received by the local news orchestrator.';
    if (!cache.consent) return;
    const actions = element('div', null, 'actions');
    for (const rating of ['useful', 'incorrect']) {
      actions.append(button(rating === 'useful' ? 'Useful' : 'Incorrect', async () => {
        for (const control of actions.children) control.disabled = true;
        const key = crypto.randomUUID();
        try {
          await request('feedback', {event_id: key, job_id: event, rating});
          const feedback = await waitFor('receipts/' + key, data => data.received, current);
          if (feedback && current === readerVersion) receipt.textContent =
            'Feedback received by the local news orchestrator. Receipt ' + feedback.id;
        } catch (error) {
          receipt.textContent = error.message;
          for (const control of actions.children) control.disabled = false;
        }
      }));
    }
    panel.append(actions);
  } catch (error) {
    if (current === readerVersion) panel.append(element('p', error.message));
  }
}

async function openArticle(id, logRead = true) {
  const current = ++readerVersion;
  cache.article = id;
  const item = await request('articles/' + id);
  if (current !== readerVersion) return;
  const source = cache.sources.find(entry => entry.id === item.source_id);
  const headlineOnly = item.content_basis === 'headline_only';
  const meta = element('small', source.name + ' · ' + source.region + ' · ' + languageLabel(item.language || source.language));
  const marker = element('span', cachedLabel(source));
  marker.dataset.feed = source.id;
  meta.append(marker);
  const history = element('p', 'Published ' + (item.time_precision === 'date' ? item.raw_time +
    (item.publication_zone ? ' · ' + item.publication_zone + ' (date only)' : '')
    : item.published == null && item.raw_time
    ? item.raw_time + ' (source time unavailable)' : date(item.published)) + ' · first observed ' +
    date(item.first_observed) + ' · revision ' + item.revision);
  const explanation = section('Why this priority');
  const factors = element('dl');
  const breakdown = [['Impact', 'impact', 'i'], ['Completeness', 'completeness', 'q'],
    ['Freshness', 'freshness', 'f']];
  for (const [label, factor, evidence] of breakdown) {
    factors.append(element('dt', label),
      element('dd', item.factors[factor] + ' · ' + item.factors.evidence[evidence]));
  }
  factors.append(element('dt', 'Weights'), element('dd', item.factors.evidence.weights));
  explanation.append(element('p', priority(item.score) + ' · rules ' + item.rules_version +
    ' · ' + (headlineOnly ? 'headline-only scoring time ' : 'fixture scoring time ') +
    date(item.score_as_of)), factors);
  const operations = element('div', null, 'actions');
  const save = button(item.saved ? 'Remove from saved' : 'Save article', async () => {
    save.disabled = true;
    try {
      item.saved = (await request('saved', {revision_id: id, saved: !item.saved})).saved;
      save.textContent = item.saved ? 'Remove from saved' : 'Save article';
      await loadArticles();
    } catch (error) { showStatus(error.message); }
    finally { save.disabled = false; }
  });
  operations.append(save);
  const panel = section('Analysis');
  if (cache.consent && !logRead) {
    panel.append(button('Evaluate this read', () => analyzeRead(panel, id, current)));
  } else if (!cache.consent) {
    panel.append(button('Analyze without history', async () => {
      panel.replaceChildren(element('h3', 'Analysis'), element('p', 'Analyzing…'));
      try {
        const result = await request('analyze', {revision_id: id});
        if (current === readerVersion) showAnalysis(panel, result);
      } catch (error) { panel.append(element('p', error.message)); }
    }));
  }
  const content = headlineOnly ? publisherCredit(item) : element('p', item.content, 'text');
  const editions = section('Same release · other language editions (not independent evidence)');
  for (const variant of item.variants || []) {
    showCitation(editions, variant);
    editions.append(button('Open ' + languageLabel(variant.language) + ' edition',
      () => openArticle(variant.id).catch(error => showStatus(error.message))));
  }
  $('reader').replaceChildren(meta, element('h2', item.title), history, content,
    ...(item.variants?.length ? [editions] : []), operations, explanation, panel);
  if (matchMedia('(max-width: 1000px)').matches) $('reader').scrollIntoView({block: 'nearest'});
  loadArticles().catch(error => showStatus(error.message));
  if (cache.consent && logRead) analyzeRead(panel, id, current);
}

$('refresh').addEventListener('click', async () => {
  $('refresh').disabled = true;
  $('corpus').disabled = true;
  for (const control of $('sources').querySelectorAll('input')) control.disabled = true;
  showStatus(cache.corpus === 'official' ? 'Synchronizing selected feeds…' : 'Replaying selected sources…');
  try {
    const result = await request('refresh', {sources: [...selected]});
    await state();
    await loadArticles();
    const counts = Object.values(result.sources);
    const failed = counts.filter(source => source.status === 'failed').length;
    const empty = counts.filter(source => source.status === 'empty').length;
    const skipped = Object.keys(result.skipped || {}).length;
    showStatus(result.added + ' new revisions' + (failed ? ' · ' + failed + ' source failures' : '')
      + (empty ? ' · ' + empty + ' feeds with no eligible releases' : '')
      + (skipped ? ' · ' + skipped + ' feeds paused or waiting to retry' : ''));
  } catch (error) {
    showStatus(error.message);
  } finally {
    $('corpus').disabled = false;
    $('refresh').disabled = selected.size === 0;
    for (const control of $('sources').querySelectorAll('input')) control.disabled = false;
  }
});

$('corpus').addEventListener('change', async () => {
  const previous = cache.corpus;
  cache.corpus = $('corpus').value;
  $('corpus').disabled = true;
  $('refresh').disabled = true;
  selected.clear();
  cache.article = null;
  readerVersion++;
  feedVersion++;
  $('sources').replaceChildren();
  $('articles').replaceChildren();
  $('count').textContent = '';
  $('reader').replaceChildren(element('p', 'Select a headline to read it and inspect its score.', 'placeholder'));
  showStatus('');
  try {
    await state();
    await loadArticles();
  } catch (error) {
    cache.corpus = previous;
    $('corpus').value = previous;
    showStatus(error.message);
  } finally { $('corpus').disabled = false; }
});

$('consent').addEventListener('change', async () => {
  const control = $('consent');
  control.disabled = true;
  try {
    cache.consent = (await request('consent', {allowed: control.checked})).consent;
    if (cache.article !== null) await openArticle(cache.article, false);
  } catch (error) {
    control.checked = cache.consent;
    showStatus(error.message);
  } finally { control.disabled = false; }
});

$('delete').addEventListener('click', async () => {
  if (!confirm('Delete saved items, reading history, analysis and feedback from this desk?')) return;
  try {
    await request('delete-personal', {});
    await state();
    if (cache.article !== null) await openArticle(cache.article, false);
    await loadArticles();
    showStatus('Personal data deleted. Reading history is off.');
  } catch (error) { showStatus(error.message); }
});

$('search-form').addEventListener('submit', event => {
  event.preventDefault();
  loadArticles().catch(error => showStatus(error.message));
});
for (const id of Object.keys(filters)) {
  $(id).addEventListener('change', () => loadArticles().catch(error => showStatus(error.message)));
}
state().then(navigation).then(loadArticles).then(() => { $('corpus').disabled = false; })
  .catch(error => showStatus(error.message));
