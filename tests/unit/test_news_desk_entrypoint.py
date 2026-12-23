import json
import os
from pathlib import Path
from queue import Queue
import subprocess
import sys
from threading import Thread
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from uuid import uuid4

import pytest

ROOT = Path(__file__).resolve().parents[2]


def command(db, *args):
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src"), "PYTHONUTF8": "1"}
    return [sys.executable, "-B", "-m", "quant_agent.research.news_desk",
            "--db", str(db), *args], env


def call(url, path, body=None, token=None, status=200, **headers):
    payload = None
    if body is not None:
        payload = json.dumps(body).encode()
        headers.update({"Content-Type": "application/json", "X-News-Token": token or ""})
    request = Request(url + path, data=payload, headers=headers)
    if status >= 400:
        with pytest.raises(HTTPError) as exc:
            urlopen(request, timeout=5)
        assert exc.value.code == status
        exc.value.close()
        return
    with urlopen(request, timeout=5) as response:
        assert response.status == status
        if response.headers.get_content_type() == "application/json":
            return json.load(response)
        return response.read().decode(), response.headers


def wait_for(getter, check):
    deadline = time.monotonic() + 6
    while time.monotonic() < deadline:
        result = getter()
        if check(result):
            return result
        time.sleep(0.08)
    pytest.fail("Timed out waiting for local News Desk worker")


def test_cli_refresh_requires_explicit_source(tmp_path):
    db = tmp_path / "fixture.sqlite3"
    args, env = command(db, "refresh")
    result = subprocess.run(args, env=env, capture_output=True, check=True, timeout=8)
    assert json.loads(result.stdout) == {"added": 0, "sources": {}}
    assert not db.exists()
    args, env = command(db, "refresh", "--sources", "demo-fin")
    result = subprocess.run(args, env=env, capture_output=True, check=True, timeout=8)
    assert json.loads(result.stdout)["added"] == 2
    assert db.exists()


def test_real_http_entrypoint_full_offline_workflow(tmp_path):
    args, env = command(tmp_path / "desk.sqlite3", "serve", "--port", "0")
    with subprocess.Popen(args, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as process:
        try:
            output = Queue()
            Thread(target=lambda: output.put(process.stdout.readline()), daemon=True).start()
            url = output.get(timeout=8).strip()
            assert url.startswith("http://127.0.0.1:")
            _exercise_http(url)
        finally:
            process.terminate()
            process.wait(timeout=6)


def _exercise_http(url):
    page, headers = call(url, "")
    assert "News Desk" in page
    assert "connect-src 'self'" in headers["Content-Security-Policy"]
    assert 'src="/desk.js"' in page
    assert all(name not in page for name in ("sim.js", "index-tape.js", "http://", "https://"))
    script, _ = call(url, "desk.js")
    assert ".textContent" in script
    assert ".innerHTML" not in script
    call(url, "api/equities", status=404)
    call(url, "api/v1/state", status=403, Host="untrusted.example")
    state = call(url, "api/v1/state")
    token = state["token"]
    assert not state["consent"]
    assert len(state["blocks"]) == 8
    assert call(url, "api/v1/articles") == []
    call(url, "api/v1/refresh", {"sources": ["demo-fin"]}, status=403)
    call(url, "api/v1/refresh", {"sources": ["demo-fin"]}, token, 403, Origin="https://other.example")
    assert call(url, "api/v1/refresh", {"sources": []}, token)["added"] == 0
    assert call(url, "api/v1/refresh", {"sources": ["demo-fin"]}, token)["added"] == 2
    assert call(url, "api/v1/refresh", {"sources": ["demo-fin"]}, token)["added"] == 0
    rows = call(url, "api/v1/articles?block=companies&q=rail")
    assert len(rows) == 2
    article = rows[0]["id"]
    assert call(url, f"api/v1/articles/{article}")["revision"] == 1
    assert call(url, "api/v1/articles?block=saved") == []
    read = {"event_id": str(uuid4()), "revision_id": article}
    call(url, "api/v1/read", read, token, 403)
    assert call(url, "api/v1/analyze", {"revision_id": article}, token)["related"]
    assert call(url, "api/v1/articles?block=saved") == []
    call(url, "api/v1/consent", {"allowed": True}, token)
    job = call(url, "api/v1/read", read, token, 202)["id"]
    assert call(url, "api/v1/read", read, token, 202)["id"] == job
    result = wait_for(lambda: call(url, "api/v1/jobs/" + job), lambda j: j["status"] == "complete")
    assert result["result"]["source"]["id"] == article
    feedback = {"event_id": str(uuid4()), "job_id": job, "rating": "incorrect"}
    receipt = call(url, "api/v1/feedback", feedback, token, 202)["id"]
    assert call(url, "api/v1/feedback", feedback, token, 202)["id"] == receipt
    wait_for(lambda: call(url, "api/v1/receipts/" + receipt), lambda r: r["received"])
    call(url, "api/v1/delete-personal", {}, token)
    call(url, "api/v1/receipts/" + receipt, status=404)
    assert call(url, "api/v1/articles?block=saved") == []
    assert call(url, f"api/v1/articles/{article}")["id"] == article
