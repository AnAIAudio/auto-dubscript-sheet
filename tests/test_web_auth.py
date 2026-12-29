import shutil
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import pytest
import requests
from fastapi.testclient import TestClient

from ct.core import workspace
from ct.core.util import dump
from ct.review import codex_review
from ct.services import assets, catalog, claude_usage, database, migrate_storage
from ct.shows import agent, show
from ct.ui import auth, job_queue
from ct.ui.routers import codex, shows, system
from ct.web import app
from tests.test_agent import fake_draft


@pytest.fixture
def accounts(storage, tmp_path, monkeypatch):
    users = {name: str(uuid4()) for name in ("first", "second")}
    outsider_id = str(uuid4())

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
        email = f"{name}@an-ai.ai" if name in users else f"{name}@example.com"
        return SimpleNamespace(
            status_code=200,
            json=lambda: {
                "result": True,
                "data": {
                    "id": users.get(name, outsider_id),
                    "user_name": name,
                    "user_email": email,
                },
            },
        )

    monkeypatch.setattr(auth.requests, "get", service)
    monkeypatch.setattr(agent, "SHOWS", show.SHOWS)
    monkeypatch.setattr(shows, "_draft_in_background", lambda slug: None)
    monkeypatch.setattr(system, "_status_cache", {"t": time.time(), "services": {}})
    monkeypatch.setattr(codex_review, "OUT_ROOT", tmp_path / "exports")
    return users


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
    with database.connect() as db:
        db.execute("UPDATE dubnote.sessions SET expires=0")
    assert browser.get("/api/jobs/shared/1/files/out.xlsx").status_code == 401


def test_login_rejects_accounts_outside_the_company(accounts):
    browser = client()
    state = begin(browser)
    result = browser.get("/microsoft", params={"state": state, "code": "outsider"})
    assert result.headers["location"] == "/login?error=forbidden"
    assert auth.SESSION not in browser.cookies
    assert browser.get("/api/status").status_code == 401
    with database.connect() as db:
        assert not db.execute(
            "SELECT 1 FROM dubnote.sessions WHERE name=%s", ("outsider",)
        ).fetchone()


@pytest.mark.parametrize(
    ("email", "allowed"),
    [
        ("person@an-ai.ai", True),
        ("Person@AN-AI.AI", True),
        ("person@example.com", False),
        ("person@an-ai.ai.example.com", False),
        ("person@sub.an-ai.ai", False),
        ("an-ai.ai", False),
        ("@an-ai.ai", False),
        ("", False),
        (None, False),
    ],
)
def test_company_account_domain_check(email, allowed):
    assert auth.is_company_account(email) is allowed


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
        with (
            workspace.for_owner(accounts[name]),
            catalog.edit_episode("shared", 1, "apply"),
        ):
            (job / "out").mkdir()
            (job / "out" / "result.xlsx").write_text(name)
            export = codex_review.export_folder("shared", 1)
            export.mkdir(parents=True)
            (export / "file.txt").write_text(name)
            codex.pack_archive(export, job, 1)
        response = browser.post(
            "/api/jobs/shared/1/corrections", json={"n": 1, "speaker": name}
        )
        assert response.json()["speaker"] == name
        with database.connect() as db:
            history = db.execute(
                "SELECT detail FROM dubnote.review_history WHERE owner=%s AND action='correction'",
                (accounts[name],),
            ).fetchone()
            assert history[0]["speaker"] == name
        # 작업 볼륨을 비운 뒤에도 목록 조회, 다운로드, 회차 재실행이 가능한지 확인한다.
        shutil.rmtree(show.SHOWS / accounts[name])
        shutil.rmtree(show.JOBS / accounts[name])
    with workspace.for_owner(accounts["second"]):
        catalog.update_state("shared", 1, {"status": "running"})
    for name, browser in browsers.items():
        status = browser.get("/api/status").json()
        assert status["shows"][0]["title"] == name
        assert status["running"] == (["shared", 1] if name == "second" else None)
        assert status["queue"] == (
            [["shared", 2]] if name == "second" else [["shared", 1], ["shared", 2]]
        )
        result = browser.get("/api/jobs/shared/1/files/result.xlsx")
        assert result.status_code == 303
        signed = result.headers["location"]
        assert "X-Amz-Expires=300" in signed
        assert requests.Session().get(signed).content == name.encode()
        assert browser.get("/api/jobs/shared/1/codex/archive").status_code == 303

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
        with workspace.for_owner(user_id), catalog.edit_show("shared", create=True):
            dump(
                show.SHOWS / user_id / "shared/agent/status.json",
                {"status": "drafting"},
            )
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
    assert browser.get("/api/status").json()["queue"] == [["race", 1]]


def test_failed_upload_can_be_retried(accounts, monkeypatch):
    browser = client()
    sign_in(browser, "first")
    card = {"slug": "retry", "title": "retry"}
    store = assets.client()

    def unavailable(*args, **kwargs):
        raise RuntimeError("simulated upload failure")

    with monkeypatch.context() as patch:
        patch.setattr(store, "upload_file", unavailable)
        with pytest.raises(RuntimeError, match="simulated"):
            browser.post("/api/shows", data=card)
    browser.post("/api/shows", data=card).raise_for_status()
    browser.post("/api/shows/retry/approve", json=fake_draft()).raise_for_status()
    files = {"files": ("ep1.mp4", b"video")}
    with monkeypatch.context() as patch:
        patch.setattr(store, "upload_file", unavailable)
        with pytest.raises(RuntimeError, match="simulated"):
            browser.post("/api/jobs", data={"slug": "retry", "ep": "1"}, files=files)
    assert not browser.get("/api/status").json()["jobs"]
    browser.post(
        "/api/jobs", data={"slug": "retry", "ep": "1"}, files=files
    ).raise_for_status()


def test_legacy_import_is_repeatable_and_scoped(accounts):
    owner = accounts["first"]
    shutil.copytree(show.SHOWS / "test-show", show.SHOWS / owner / "legacy")
    job = show.JOBS / owner / "legacy/EP03"
    (job / "inputs").mkdir(parents=True)
    (job / "inputs/v.mp4").write_bytes(b"original")
    (job / "out").mkdir()
    (job / "out/final.xlsx").write_bytes(b"final")
    dump(job / "web_state.json", {"status": "done"})
    dump(job / "corrections.json", {"1": {"speaker": "old"}})
    migrate_storage.import_volume()
    migrate_storage.import_volume()
    shutil.rmtree(show.SHOWS / owner)
    shutil.rmtree(show.JOBS / owner)
    with workspace.for_owner(owner):
        recovered = catalog.restore_episode("legacy", 3)
        assert (recovered / "inputs/v.mp4").read_bytes() == b"original"
        assert (recovered / "out/final.xlsx").read_bytes() == b"final"
    with database.connect() as db:
        assert (
            db.execute("SELECT count(*) FROM dubnote.review_history").fetchone()[0] == 1
        )
        assert db.execute("SELECT count(*) FROM dubnote.shows").fetchone()[0] == 1


def test_failed_edit_does_not_publish_new_review_data(accounts, monkeypatch):
    browser = client()
    sign_in(browser, "first")
    browser.post(
        "/api/shows", data={"slug": "retry", "title": "Retry"}
    ).raise_for_status()
    browser.post("/api/shows/retry/approve", json=fake_draft()).raise_for_status()
    browser.post(
        "/api/jobs",
        data={"slug": "retry", "ep": "1"},
        files={"files": ("ep1.mp4", b"input")},
    ).raise_for_status()

    def unavailable(*args):
        raise RuntimeError("simulated outage")

    with monkeypatch.context() as patch:
        patch.setattr(assets.client(), "upload_file", unavailable)
        with pytest.raises(RuntimeError, match="simulated outage"):
            browser.post(
                "/api/jobs/retry/1/corrections", json={"n": 1, "speaker": "one"}
            )
    with workspace.for_owner(accounts["first"]):
        assert not (catalog.restore_episode("retry", 1) / "corrections.json").exists()
    with database.connect() as db:
        assert (
            db.execute("SELECT count(*) FROM dubnote.review_history").fetchone()[0] == 0
        )


def test_worker_resumes_persisted_job(accounts, monkeypatch):
    import threading

    browser = client()
    sign_in(browser, "first")
    browser.post(
        "/api/shows", data={"slug": "recover", "title": "Recover"}
    ).raise_for_status()
    browser.post("/api/shows/recover/approve", json=fake_draft()).raise_for_status()
    browser.post(
        "/api/jobs",
        data={"slug": "recover", "ep": "1"},
        files={"files": ("ep1.mp4", b"input")},
    ).raise_for_status()
    with workspace.for_owner(accounts["first"]):
        catalog.update_state("recover", 1, {"status": "running"})
    seen = []

    def pipeline(args, *, env, **kwargs):
        seen.append(env[workspace.OWNER_ENV])
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(job_queue.subprocess, "run", pipeline)
    stop = threading.Event()
    thread = threading.Thread(target=job_queue._worker, args=(stop,))
    thread.start()
    try:
        with workspace.for_owner(accounts["first"]):
            deadline = time.monotonic() + 10
            while catalog.get_episode("recover", 1)["state"]["status"] != "done":
                assert time.monotonic() < deadline
                time.sleep(0.05)
    finally:
        stop.set()
        thread.join(10)
    assert seen == [accounts["first"]] and not thread.is_alive()


def test_usage_summary_only_shows_the_signed_in_account(accounts):
    browsers = {name: client() for name in accounts}
    for name, browser in browsers.items():
        sign_in(browser, name)
    for name, user in accounts.items():
        with workspace.for_owner(user), claude_usage.stage("translate", "shared"):
            claude_usage.record(
                model="claude-sonnet-5-5",
                parsed={"usage": {"output_tokens": 10 if name == "first" else 20}},
                succeeded=True,
            )
    assert browsers["first"].get("/api/usage").json()["total"]["output_tokens"] == 10
    assert browsers["second"].get("/api/usage").json()["total"]["output_tokens"] == 20
    assert (
        browsers["first"].get("/api/usage", params={"show": "none"}).json()["items"]
        == []
    )
    assert client().get("/api/usage").status_code == 401
