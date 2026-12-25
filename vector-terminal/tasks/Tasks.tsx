import { useEffect, useState } from 'react';
import { createRoot } from 'react-dom/client';
import {
  CATEGORIES, OUTCOME, TASKS, parseReports, routeFrom, statusFor, taskUrl,
  type Report, type Run, type Task, type TaskStatus,
} from './model';

// Native links preserve deep links, replay mode and browser history.
const route = routeFrom(location.search);
const selected = TASKS.find(task => task.id === route.task);
const dashboard = route.replay ? 'index.html?mode=replay' : 'index.html';
const title = route.task === null ? 'Tasks' : selected?.title ?? 'Task not found';
const shouldRead = selected?.id === 'news-desk-verification'
  || (route.task === null && (route.category === 'all' || route.category === 'news'));

async function readReports(): Promise<Report> {
  let response: Response;
  try {
    response = await fetch('/api/tasks/runs', {
      cache: 'no-store', redirect: 'error', signal: AbortSignal.timeout(5000),
    });
  } catch {
    return { state: 'unavailable', runs: [] };
  }
  if (!response.ok) return { state: 'unavailable', runs: [] };
  try {
    const payload: unknown = await response.json();
    return parseReports(payload);
  } catch {
    return { state: 'invalid', runs: [] };
  }
}

function RunTime({ run }: { run: Run }) {
  return <time dateTime={run.finished_at}>{run.finished_at.slice(0, 19).replace('T', ' ')} UTC</time>;
}

function Status({ status }: { status: TaskStatus }) {
  return (
    <div className="task-state-group">
      <span className="task-status" data-state={status.state}>{status.label}</span>
      {status.stale && <span className="task-stale">Stale</span>}
    </div>
  );
}

function Latest({ status }: { status: TaskStatus }) {
  return (
    <p className="task-meta">
      {status.latest ? <>Latest: <RunTime run={status.latest} /></> : 'No run recorded'}
    </p>
  );
}

function NewsLink({ task }: { task: Task }) {
  return task.id === 'news-desk-verification'
    ? <a href={dashboard + '#news'}>Open News Desk</a> : null;
}

function Filters() {
  return (
    <nav className="task-filters" id="task-filters" aria-label="Task categories">
      {CATEGORIES.map(([category, label]) => (
        <a key={category} href={taskUrl({ ...route, category, task: null })}
           aria-current={category === route.category ? 'page' : undefined}>{label}</a>
      ))}
    </nav>
  );
}

function TaskList({ report }: { report: Report }) {
  const visible = TASKS.filter(task => route.category === 'all' || task.category === route.category);
  return (
    <ul className="task-list">
      {visible.map(task => {
        const status = statusFor(task, report);
        return (
          <li className="task-row" data-task={task.id} key={task.id}>
            <div>
              <h2><a href={taskUrl({ ...route, task: task.id })}>{task.title}</a></h2>
              <p className="task-description">{task.description}</p>
              <Latest status={status} />
              <NewsLink task={task} />
            </div>
            <Status status={status} />
          </li>
        );
      })}
    </ul>
  );
}

function RunEvidence({ run, newest }: { run: Run; newest: boolean }) {
  return (
    <details className="task-run" open={newest}>
      <summary className="task-run-time"><RunTime run={run} /> · {OUTCOME[run.outcome]}</summary>
      <p>{run.summary}</p>
      <h3 className="task-evidence">Verification evidence</h3>
      <ul className="task-checks">
        {run.checks.map(check => (
          <li key={check.id}>
            <strong className="task-check-label">
              {check.id.replace(/[-_]/g, ' ') + ' · ' + OUTCOME[check.outcome]}
            </strong>
            <span>{check.detail}</span>
          </li>
        ))}
      </ul>
    </details>
  );
}

function TaskDetail({ task, report }: { task: Task; report: Report }) {
  const status = statusFor(task, report);
  return (
    <>
      <h2>Status</h2>
      <div className="task-card">
        <p className="task-description">{task.description}</p>
        <Status status={status} />
        <Latest status={status} />
        <p>{status.message}</p>
        <NewsLink task={task} />
      </div>
      <h2>Recent runs</h2>
      {status.latest
        ? report.runs.map((run, index) => <RunEvidence key={run.run_id} run={run} newest={index === 0} />)
        : <p className="task-meta">No verified run history to show.</p>}
    </>
  );
}

function Tasks() {
  const [report, setReport] = useState<Report>({ state: shouldRead ? 'loading' : 'missing', runs: [] });
  useEffect(() => {
    if (shouldRead) void readReports().then(setReport);
  }, []);

  return (
    <>
      <header className="tasks-header">
        <div className="brand">Vector<span>Terminal</span></div>
        <a id="back-dashboard" href={dashboard + '#strategies'}>Back to dashboard</a>
      </header>
      <main className="tasks-main" id="tasks-main">
        <div className="tasks-pagehead">
          <div>
            <p className="tasks-eyebrow">Market Data &amp; Strategy</p>
            <h1 id="tasks-title">{title}</h1>
          </div>
          <span className="tasks-readonly">Read-only</span>
        </div>
        <p className="tasks-intro">Review checks and their evidence. Opening this workspace does not start a task.</p>
        {route.task === null && <Filters />}
        <div id="task-content" aria-live="polite" aria-busy={report.state === 'loading'}>
          {route.task === null ? <TaskList report={report} /> : (
            <section className="task-detail">
              <a href={taskUrl({ ...route, task: null })}>Back to task list</a>
              {selected
                ? <TaskDetail task={selected} report={report} />
                : <h2>This task link does not match the catalog.</h2>}
            </section>
          )}
        </div>
      </main>
    </>
  );
}

document.title = title + ' | Vector Terminal';
createRoot(document.getElementById('tasks-root')!).render(<Tasks />);
