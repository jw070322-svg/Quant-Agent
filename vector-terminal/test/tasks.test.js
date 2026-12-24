'use strict';

const assert = require('node:assert/strict');
const test = require('node:test');
const { TASKS, STALE_MS, parseReports, routeFrom, statusFor, taskUrl } = require('../tasks/model.ts');

const now = Date.parse('2026-12-12T12:00:00Z');
const IDs = ['publisher-filter', 'publisher-link-reload', 'failed-refresh-retention', 'stale-marking'];
const run = (overrides = {}) => ({
  schema_version: 1, task_id: 'news-desk-verification', run_id: 'fixture1',
  finished_at: '2026-12-12T11:00:00.123456Z', outcome: 'passed', summary: 'Synthetic offline verification.',
  checks: IDs.map(id => ({ id, outcome: 'passed', detail: 'Observed synthetic evidence.' })),
  ...overrides
});
const ready = (...runs) => ({ schema_version: 1, state: 'ready', runs });

test('a ready report with four verified checks provides a pass and timestamp', () => {
  const result = parseReports(ready(run()), now);
  const status = statusFor(TASKS[0], result, now);
  assert.equal(status.label, 'Passed');
  assert.equal(status.stale, false);
  assert.equal(status.latest.finished_at, '2026-12-12T11:00:00.123456Z');
});

test('failed and blocked checks cannot be reported as passed', () => {
  const checks = run().checks;
  checks[2].outcome = 'blocked';
  assert.equal(parseReports(ready(run({ checks })), now).state, 'invalid');
  assert.equal(statusFor(TASKS[0], parseReports(ready(run({ checks, outcome: 'blocked' })), now), now).label, 'Blocked');
  checks[1].outcome = 'failed';
  assert.equal(parseReports(ready(run({ checks, outcome: 'blocked' })), now).state, 'invalid');
});

test('a stale failure retains its last recorded outcome', () => {
  const checks = run().checks;
  checks[0].outcome = 'failed';
  const result = parseReports(ready(run({
    checks, outcome: 'failed', finished_at: new Date(now - STALE_MS - 1000).toISOString()
  })), now);
  const status = statusFor(TASKS[0], result, now);
  assert.equal(status.label, 'Failed');
  assert.equal(status.stale, true);
});

test('missing, invalid, and unavailable are each distinguishable and never a pass', () => {
  const missing = parseReports({ schema_version: 1, state: 'missing', runs: [] }, now);
  const invalid = parseReports({ schema_version: 1, state: 'missing', runs: [run()] }, now);
  assert.equal(statusFor(TASKS[0], missing, now).label, 'Not run yet');
  assert.equal(statusFor(TASKS[0], invalid, now).label, 'Invalid report');
  assert.equal(statusFor(TASKS[0], { state: 'unavailable', runs: [] }, now).label, 'Reports unavailable');
});

test('validation fails closed on foreign, duplicate, incomplete or malformed evidence', () => {
  const inputs = [
    ready(), ready(run({ task_id: 'quote-freshness' })), ready(run(), run()),
    ready(run({ checks: run().checks.slice(1) })),
    ready(run({ checks: [run().checks[0], ...run().checks] })),
    ready(run({ finished_at: '2026-11-31T01:00:00Z' })),
    ready(run({ finished_at: '2026-12-12T12:06:00Z' })),
    ready(run({ finished_at: '2026-12-12T12:00:00Z\n' })),
    ready(run({ summary: 'bad\nrecord' })), ready(run({ run_id: 'fixture\n' })),
    { ...ready(run()), extra: 'unexpected' }
  ];
  for (const value of inputs) assert.deepEqual(parseReports(value, now), { state: 'invalid', runs: [] });
});

test('an unexpected fifth check cannot be displayed as a fresh pass', () => {
  const checks = run().checks;
  checks.push({ id: 'extra', outcome: 'passed', detail: 'Unexpected synthetic evidence.' });
  assert.deepEqual(parseReports(ready(run({ checks })), now), { state: 'invalid', runs: [] });
});

test('newest result wins, including within a millisecond', () => {
  const first = run({ run_id: 'z-older', finished_at: '2026-12-12T11:00:00.123456Z' });
  const last = run({ run_id: 'a-newer', finished_at: '2026-12-12T11:00:00.123457Z' });
  assert.deepEqual(parseReports(ready(first, last), now).runs.map(row => row.run_id), ['a-newer', 'z-older']);
});

test('planned task placeholders do not display a News Desk result', () => {
  const result = parseReports(ready(run()), now);
  assert.equal(statusFor(TASKS[1], result, now).label, 'No verified measurement');
  assert.equal(statusFor(TASKS[2], result, now).label, 'Not configured');
});

test('links preserve replay and the known category, without taking a return URL', () => {
  const route = routeFrom('?category=news&task=news-desk-verification&mode=replay&return=https://example.test');
  assert.equal(taskUrl(route), 'tasks.html?mode=replay&category=news&task=news-desk-verification');
  assert.deepEqual(routeFrom('?category=unknown&mode=live'), { category: 'all', task: null, replay: false });
});
