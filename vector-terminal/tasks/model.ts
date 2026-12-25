export const TASKS = [
  { id: 'news-desk-verification', category: 'news', title: 'News Desk verification',
    description: 'Offline checks for publisher filters, original links and cached headlines after a failed refresh.' },
  { id: 'quote-freshness', category: 'market-data', title: 'Quote freshness',
    description: 'Review verified market-data observations when evidence is available.',
    status: 'No verified measurement', message: 'No verified quote measurement is available in this workspace.' },
  { id: 'strategy-replay', category: 'strategy', title: 'Strategy replay',
    description: 'Review evidence from an offline strategy replay.',
    status: 'Not configured', message: 'No strategy replay has been configured for this workspace.' }
] as const;

export const CATEGORIES = [['all', 'All tasks'], ['news', 'News'], ['market-data', 'Market Data'], ['strategy', 'Strategy']] as const;
export const OUTCOME = { passed: 'Passed', failed: 'Failed', blocked: 'Blocked' };
const RANK: Outcome[] = ['passed', 'blocked', 'failed'];
const REQUIRED_CHECKS = ['publisher-filter', 'publisher-link-reload', 'failed-refresh-retention', 'stale-marking'];
const SLUG = /^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$/;
const UTC = /^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d{1,6}))?Z$/;
export const STALE_MS = 24 * 60 * 60 * 1000;

export type Task = typeof TASKS[number];
export type Route = {
  category: typeof CATEGORIES[number][0];
  task: string | null;
  replay: boolean;
};

type Outcome = keyof typeof OUTCOME;
type Check = { id: string; outcome: Outcome; detail: string };

export type Run = {
  schema_version: 1;
  task_id: typeof TASKS[0]['id'];
  run_id: string;
  finished_at: string;
  finished: { ms: number; key: string };
  outcome: Outcome;
  summary: string;
  checks: Check[];
};

export type Report =
  | { state: 'ready'; runs: Run[] }
  | { state: 'missing' | 'invalid' | 'unavailable' | 'loading'; runs: [] };

export type TaskStatus = {
  label: string;
  state: Outcome | Exclude<Report['state'], 'ready'>;
  message: string;
  latest?: Run;
  stale?: boolean;
};

const invalid = (): Report => ({ state: 'invalid', runs: [] });

function keys<K extends string>(value: unknown, expected: K[]): value is Record<K, unknown> {
  return value != null && typeof value === 'object' && !Array.isArray(value)
    && Object.keys(value).length === expected.length
    && expected.every(key => Object.hasOwn(value, key));
}

function slug(value: unknown): value is string {
  return typeof value === 'string' && SLUG.test(value) && !/[\r\n\u2028\u2029]/.test(value);
}

function displayText(value: unknown, limit: number): value is string {
  return typeof value === 'string' && value.trim() !== '' && Array.from(value).length <= limit
    && !/[\x00-\x1f\uD800-\uDFFF]/u.test(value);
}

function timestamp(value: unknown) {
  const part = typeof value === 'string' && UTC.exec(value);
  if (!part || part[0] !== value || part[1].startsWith('0000-')) return null;
  const fraction = (part[2] || '').padEnd(6, '0');
  const ms = Date.parse(part[1] + '.' + fraction.slice(0, 3) + 'Z');
  if (!Number.isFinite(ms) || new Date(ms).toISOString().slice(0, 19) !== part[1]) return null;
  return { ms, key: part[1] + '.' + fraction };
}

function outcome(value: unknown): value is Outcome {
  return typeof value === 'string' && Object.hasOwn(OUTCOME, value);
}

function parseRun(value: unknown, now: number): Run | null {
  if (!keys(value, ['schema_version', 'task_id', 'run_id', 'finished_at', 'outcome', 'summary', 'checks'])
      || value.schema_version !== 1 || value.task_id !== TASKS[0].id || !slug(value.run_id)
      || typeof value.finished_at !== 'string' || !displayText(value.summary, 400)
      || !Array.isArray(value.checks) || value.checks.length !== REQUIRED_CHECKS.length) return null;
  const finished = timestamp(value.finished_at);
  if (!finished || finished.ms > now + 5 * 60 * 1000) return null;

  const checks: Check[] = [];
  const checkIds = new Set<string>();
  let result = 0;
  for (const check of value.checks) {
    if (!keys(check, ['id', 'outcome', 'detail']) || !slug(check.id)
        || checkIds.has(check.id) || !displayText(check.detail, 500) || !outcome(check.outcome)) return null;
    result = Math.max(result, RANK.indexOf(check.outcome));
    checkIds.add(check.id);
    checks.push({ id: check.id, outcome: check.outcome, detail: check.detail });
  }
  if (!outcome(value.outcome) || value.outcome !== RANK[result]
      || !REQUIRED_CHECKS.every(id => checkIds.has(id))) return null;
  return {
    schema_version: value.schema_version, task_id: value.task_id, run_id: value.run_id,
    finished_at: value.finished_at, finished, outcome: value.outcome, summary: value.summary, checks,
  };
}

export function parseReports(value: unknown, now = Date.now()): Report {
  if (!keys(value, ['schema_version', 'state', 'runs']) || value.schema_version !== 1
      || !Array.isArray(value.runs) || value.runs.length > 25) return invalid();
  if ((value.state === 'missing' || value.state === 'invalid') && value.runs.length === 0) {
    return { state: value.state, runs: [] };
  }
  if (value.state !== 'ready' || value.runs.length === 0) return invalid();

  const runIds = new Set<string>();
  const runs: Run[] = [];
  for (const item of value.runs) {
    const run = parseRun(item, now);
    if (!run || runIds.has(run.run_id)) return invalid();
    runIds.add(run.run_id);
    runs.push(run);
  }
  runs.sort((a, b) => a.finished.key === b.finished.key
    ? (a.run_id < b.run_id ? 1 : -1)
    : (a.finished.key < b.finished.key ? 1 : -1));
  return { state: 'ready', runs };
}

export function statusFor(task: Task, report: Report, now = Date.now()): TaskStatus {
  if ('status' in task) return { label: task.status, state: 'missing', message: task.message };
  if (report.state === 'ready') {
    const latest = report.runs[0];
    const stale = now - latest.finished.ms > STALE_MS;
    const message = stale ? 'The latest evidence is over 24 hours old. Use a newer report before relying on this result.'
      : latest.outcome === 'failed' ? 'Review the failed checks and evidence below.'
      : latest.outcome === 'blocked' ? 'Review the missing prerequisites below.'
      : 'The recorded offline checks passed. This does not verify current live feeds.';
    return { label: OUTCOME[latest.outcome], state: latest.outcome, latest, stale, message };
  }
  const labels = {
    missing: ['Not run yet', 'No News Desk verification report is available.'],
    invalid: ['Invalid report', 'The evidence could not be validated. No result is shown.'],
    unavailable: ['Reports unavailable', 'The task report service could not be reached. Open the dashboard through its local launcher and try again.'],
    loading: ['Checking reports…', 'Loading the latest recorded run.']
  };
  const [label, message] = labels[report.state];
  return { label, state: report.state, message };
}

export function routeFrom(search: string): Route {
  const params = new URLSearchParams(search);
  const category = CATEGORIES.find(([id]) => id === params.get('category'))?.[0] ?? 'all';
  return { category, task: params.get('task'), replay: params.get('mode') === 'replay' };
}

export function taskUrl({ category = 'all', task = null, replay = false }: Partial<Route>) {
  const params = new URLSearchParams();
  if (replay) params.set('mode', 'replay');
  if (category !== 'all') params.set('category', category);
  if (task) params.set('task', task);
  return 'tasks.html' + (params.size ? '?' + params : '');
}
