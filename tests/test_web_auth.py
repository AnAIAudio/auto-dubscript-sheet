import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from ct.core import workspace
from ct.core.util import dump
from ct.review import codex_review
from ct.shows import agent, show
from ct.ui import auth, job_queue
from ct.ui.routers import shows, system
from ct.web import app
from tests.test_agent import fake_draft


@pytest.fixture
def accounts(tmp_path, monkeypatch):
    monkeypatch.setattr(auth, "DB", tmp_path / "auth.db")
    auth.init_db()
    users = {name: str(uuid4()) for name in ("first", "second")}

    def service(url, *, headers, params=None, **kwargs):
        assert headers["Origin"] == auth.ORIGIN
        endpoint = url.rsplit("/", 1)[1]
        if endpoint == "microsoft":
            return SimpleNamespace(
                status_code=200,
                text="https://login.microsoftonline.com/authorize?state="
                + params["state"],
            )
        if endpoint == "microsoft_redirect":
            return SimpleNamespace(status_code=200, json=lambda: params["code"])
        assert endpoint == "auth-check"
        name = headers["Authorization"]
        return SimpleNamespace(
            status_code=200,
            json=lambda: {
                "result": True,
                "data": {"id": users[name], "user_name": name},
            },
        )

    monkeypatch.setattr(auth.requests, "get", service)
    monkeypatch.setattr(agent, "SHOWS", show.SHOWS)
    monkeypatch.setattr(shows, "_draft_in_background", lambda slug: None)
    monkeypatch.setattr(system, "_status_cache", {"t": time.time(), "services": {}})
    monkeypatch.setattr(codex_review, "OUT_ROOT", tmp_path / "exports")
    yield users
    job_queue.QUEUE.clear()
    job_queue.RUNNING.clear()


def client():
    return TestClient(app, base_url=auth.ORIGIN, follow_redirects=False)


def begin(browser):
    response = browser.get("/auth/microsoft")
    assert response.status_code == 303
    return parse_qs(urlsplit(response.headers["location"]).query)["state"][0]


def sign_in(browser, name):
    result = browser.get("/microsoft", params={"state": begin(browser), "code": name})
    assert result.headers["location"] == "/"
    assert "HttpOnly" in result.headers["set-cookie"]


def test_login_gate_callback_and_revocation(accounts):
    browser = client()
    for path in ("/", "/static/index.html", "/docs"):
        assert browser.get(path).headers["location"] == "/login"
    assert browser.get("/healthz").status_code == 200
    assert "/auth/microsoft" in browser.get("/login").text
    assert (
        browser.get("/api/status", headers={"X-User-ID": accounts["first"]}).status_code
        == 401
    )
    state = begin(browser)
    callback = {"state": state, "code": "first"}
    assert (
        client()
        .get("/microsoft", params=callback)
        .headers["location"]
        .endswith("expired")
    )
    assert browser.get("/microsoft", params=callback).headers["location"] == "/"
    assert (
        browser.get("/microsoft", params=callback)
        .headers["location"]
        .endswith("expired")
    )
    assert browser.get("/api/status").json()["user"]["id"] == accounts["first"]
    assert (
        browser.post(
            "/auth/logout", headers={"Origin": "https://elsewhere.example"}
        ).status_code
        == 403
    )
    old_session = browser.cookies[auth.SESSION]
    assert browser.post("/auth/logout").headers["location"] == "/login"
    browser.cookies.set(auth.SESSION, old_session)
    assert browser.get("/api/status").status_code == 401
    sign_in(browser, "second")
    with closing(sqlite3.connect(auth.DB)) as db, db:
        db.execute("UPDATE sessions SET expires=0")
    assert browser.get("/api/jobs/shared/1/files/out.xlsx").status_code == 401


def test_same_show_and_episode_are_private_across_accounts(accounts, monkeypatch):
    browsers = {name: client() for name in accounts}
    for name, browser in browsers.items():
        sign_in(browser, name)
        assert browser.get("/api/status").json()["shows"] == []
        assert browser.get("/api/jobs/shared/1").status_code == 404
        assert browser.get("/api/jobs/shared/1/files/result.xlsx").status_code == 404
        assert browser.get("/api/jobs/shared/1/codex/archive").status_code == 404
        card = {"slug": "shared", "title": name}
        assert browser.post("/api/shows", data=card).status_code == 200
        assert browser.post("/api/shows", data=card).status_code == 409
        files = {"files": ("ep1.mp4", name.encode())}
        assert browser.post("/api/shows/shared/episode", files=files).json()["waiting"]
        assert browser.post("/api/shows/shared/episode", files=files).status_code == 409
        assert (
            browser.post(
                "/api/shows/shared/approve", json=fake_draft(title_ko=name)
            ).json()["started"]["ep"]
            == 1
        )
        data = {"slug": "shared", "ep": "1"}
        assert (
            browser.post(
                "/api/jobs", data=data, files={"files": ("ep1.mp4", b"duplicate")}
            ).status_code
            == 409
        )
        assert (
            browser.post("/api/jobs", data={**data, "ep": "2"}, files=files).status_code
            == 200
        )
        job = show.JOBS / accounts[name] / "shared" / "EP01"
        assert (job / "inputs" / "ep1.mp4").read_text() == name
        (job / "out").mkdir()
        (job / "out" / "result.xlsx").write_text(name)
        with workspace.for_owner(accounts[name]):
            codex_review.export_folder("shared", 1).mkdir(parents=True)
    job_queue.QUEUE.clear()
    job_queue._resume_jobs()
    assert len(job_queue.QUEUE) == 4
    job_queue.RUNNING["job"] = (accounts["second"], "shared", 1)
    for name, browser in browsers.items():
        status = browser.get("/api/status").json()
        assert status["shows"][0]["title"] == name
        assert status["running"] == (["shared", 1] if name == "second" else None)
        assert status["queue"] == [["shared", 1], ["shared", 2]]
        assert (
            browser.get("/api/jobs/shared/1/files/result.xlsx").content == name.encode()
        )
        assert browser.get("/api/jobs/shared/1/codex/archive").status_code == 200

    def pipeline(args, *, env, **kwargs):
        assert env[workspace.OWNER_ENV] == accounts["first"]
        assert str(show.JOBS / accounts["first"]) in args[args.index("--video") + 1]
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(job_queue.subprocess, "run", pipeline)
    with workspace.for_owner(accounts["first"]):
        job_queue._run("shared", 1)


def test_restart_resumes_drafts_as_their_owners(accounts, monkeypatch):
    seen = []
    monkeypatch.setattr(
        shows,
        "_draft_in_background",
        lambda slug: seen.append((workspace.owner(), slug)),
    )
    for user_id in accounts.values():
        dump(show.SHOWS / user_id / "shared/agent/status.json", {"status": "drafting"})
    shows.resume_drafts()
    assert set(seen) == {(user_id, "shared") for user_id in accounts.values()}


def test_concurrent_uploads_publish_one_complete_episode(accounts):
    browser = client()
    sign_in(browser, "first")
    browser.post(
        "/api/shows", data={"slug": "race", "title": "Race"}
    ).raise_for_status()
    browser.post("/api/shows/race/approve", json=fake_draft()).raise_for_status()
    data = {"slug": "race", "ep": "1"}
    bad = browser.post("/api/jobs", data=data, files={"files": ("notes.txt", b"text")})
    assert bad.status_code == 400

    def upload(payload):
        with closing(client()) as tab:
            tab.cookies.update(browser.cookies)
            return tab.post(
                "/api/jobs", data=data, files={"files": ("v.mp4", payload)}
            ).status_code

    inputs = [b"first upload", b"second upload"]
    with ThreadPoolExecutor(2) as pool:
        codes = list(pool.map(upload, inputs))
    assert sorted(codes) == [200, 409]
    target = show.JOBS / accounts["first"] / "race" / "EP01"
    assert (target / "inputs/v.mp4").read_bytes() == inputs[codes.index(200)]
    assert job_queue.QUEUE == [(accounts["first"], "race", 1)]
