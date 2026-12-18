"""T-BE-33: manual review of a kept workbench session branch (no task contract), with an optional
reviewer provider. Disposable Git worktrees and scripted mock adapters only; no model runs."""
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app import database as db
from backend.app import main, review as rv
from backend.app.adapters.mock import MockAdapter
from backend.app.gitsafe import git
from backend.tests.test_local import lo  # noqa: F401 - fixture
from backend.tests.test_orchestration import HEADERS
from backend.tests.test_review import finding, reply

WAIT = 60  # seconds, a bound on a real signal (thread join), never a pause


@pytest.fixture
def wb(lo, monkeypatch):
    seen = []

    class Implementer(MockAdapter):
        script = ()

        def __init__(self):
            super().__init__(self.script)

    class Reviewer(MockAdapter):
        script = ()
        label = "codex"

        def __init__(self):
            super().__init__([list(self.script)])

        def turn(self, ctx, text):
            seen.append(dict(label=self.label, mode=ctx.mode, prompt=text))
            yield from super().turn(ctx, text)

    class Claude(Reviewer):
        label = "claude"

    def build(providers=("mock", "codex", "claude"), adapters=None, implementer="mock"):
        spec = lo.make(mode_ceiling="auto")
        spec = spec.model_copy(update=dict(permissions=spec.permissions.model_copy(update=dict(providers=tuple(providers)))))
        monkeypatch.setenv("VF_MODEL_CALL_BUDGET", "0")
        monkeypatch.setenv("VF_SCHEDULER", "0")
        monkeypatch.setattr(main, "catalog", lambda: [spec])
        made = []

        def codex():  # a codex implementer session first, then codex reviewers
            made.append(1)
            return Implementer() if implementer == "codex" and len(made) == 1 else Reviewer()

        app = main.create(lo.engine, {}, adapters=adapters or {"mock": Implementer, "codex": codex, "claude": Claude},
                          local_worker=lo.local)
        client = TestClient(app, base_url="http://localhost", headers=HEADERS)
        client.__enter__()
        return client

    clients = []

    def start(edit="src/feature.py", content="value = 1\n", keep=True, implementer="mock", **kw):
        client = build(implementer=implementer, **kw)
        clients.append(client)
        Implementer.script = [[{"edit": edit, "content": content}]]
        base = f"/api/projects/{lo.pid}/sessions"
        row = client.post(base, json={"provider": implementer, "mode": "auto"}).json()
        url = f"{base}/{row['id']}"
        assert client.post(url + "/messages", json={"text": "write one file"}).json()["outcome"] == "completed"
        if keep:
            assert client.post(url + "/end", json={"outcome": "keep"}).json()["outcome"] in ("proposed", "blocked")
        tip = git(["rev-parse", row["branch"]], cwd=lo.repo).strip()
        return SimpleNS(client=client, url=url, sid=row["id"], tip=tip, seen=seen, Reviewer=Reviewer, Claude=Claude)

    yield start
    for client in clients:
        client.__exit__(None, None, None)


class SimpleNS:
    def __init__(self, **kw):
        self.__dict__.update(kw)

    def post(self, provider=None, revision=None):
        body = dict(revision=revision or self.tip)
        if provider is not None:
            body["provider"] = provider
        return self.client.post(self.url + "/review", json=body)

    def finish(self, review_id):
        manager = self.client.app.state.sessions
        worker = manager.manual_workers.get(review_id)
        if worker is not None:
            worker.join(WAIT)
            assert not worker.is_alive()
        return self.client.get(f"{self.url}/reviews/{review_id}").json()


def detail(response, status=409):
    assert response.status_code == status, response.text
    return response.json()["detail"]


def test_default_review_uses_the_other_provider_and_is_read_only(wb):
    w = wb()
    w.Reviewer.script = [reply(finding(path="src/feature.py"))]
    started = w.post()
    assert started.status_code == 202, started.text
    done = w.finish(started.json()["review_id"])
    assert (done["state"], done["provider"], done["revision"]) == ("findings", "codex", w.tip)
    assert [f["path"] for f in done["findings"]] == ["src/feature.py"]
    [seen] = w.seen
    assert (seen["label"], seen["mode"]) == ("codex", "plan")  # read-only Plan mode (review.run)
    assert "not available (workbench session)" in seen["prompt"] and "+value = 1" in seen["prompt"]
    with Session(w.client.app.state.sessions.engine) as s:
        record = s.scalar(select(db.ManualReview))
        assert (record.same_provider, record.validation_attempt) == (False, None)
        reviewer = s.get(db.AgentSession, record.review_session_id)
        assert (reviewer.driver, reviewer.mode) == ("review", "plan")


def test_provider_argument_picks_the_reviewer(wb):
    w = wb()
    w.Claude.script = [reply()]
    done = w.finish(w.post("claude").json()["review_id"])
    assert (done["state"], done["provider"]) == ("passed", "claude")
    assert [s["label"] for s in w.seen] == ["claude"]


def test_choosing_the_implementers_own_provider_is_recorded_as_same_provider(wb):
    w = wb(implementer="codex")
    started = w.post("codex")
    assert started.status_code == 202, started.text
    with Session(w.client.app.state.sessions.engine) as s:
        record = s.scalar(select(db.ManualReview))
        assert (record.provider, record.same_provider) == ("codex", True)
    w.finish(started.json()["review_id"])


def test_a_chosen_same_provider_does_not_bypass_the_protected_path_rule(wb):
    w = wb(edit="pyproject.toml", content="[project]\nname='changed'\n", implementer="codex")
    refused = w.post("codex")
    assert detail(refused)["code"] == "no_other_provider"
    assert "another provider" in detail(refused)["detail"]
    with Session(w.client.app.state.sessions.engine) as s:
        assert s.scalar(select(db.ManualReview)) is None
    w.Claude.script = [reply()]
    assert w.finish(w.post("claude").json()["review_id"])["state"] == "passed"


def test_run_time_recheck_fails_closed_when_select_turns_into_same_provider(wb, monkeypatch):
    w = wb(edit="pyproject.toml", content="[project]\nname='changed'\n")
    real, calls = rv.select, []

    def select(*args, **kw):
        calls.append(1)  # the request-time check sees the real choice; the worker's recheck sees same_provider
        choice = real(*args, **kw)
        return choice if len(calls) == 1 else rv.Choice(provider="mock", model=None, same_provider=True)

    monkeypatch.setattr(rv, "select", select)
    started = w.post()
    assert started.status_code == 202, started.text
    done = w.finish(started.json()["review_id"])
    assert len(calls) == 2 and done["state"] == "failed"
    assert "needs a reviewer from another provider" in done["reason"]
    assert not w.seen  # no reviewer session ever started


def test_provider_must_be_permitted_available_and_known(wb):
    w = wb(providers=("mock", "codex"))
    refused = w.post("claude")
    assert detail(refused)["code"] == "provider" and "claude is not a permitted" in detail(refused)["detail"]
    for bad in ("gemini", "mock"):
        assert w.client.post(w.url + "/review", json=dict(revision=w.tip, provider=bad)).status_code == 422
    unavailable = wb(providers=("mock", "codex", "claude"), adapters={"mock": w.client.app.state.sessions.adapters["mock"]})
    assert detail(unavailable.post("codex"))["code"] == "provider"


def test_refusals_keep_their_messages(wb):
    w = wb(keep=False)
    assert detail(w.post())["detail"] == "no branch is waiting for review in this session"
    kept = wb()
    assert detail(kept.post(revision="0" * 40))["detail"] == "the branch changed since it was shown; reload it"
    kept.Reviewer.script = [reply()]
    done = kept.finish(kept.post().json()["review_id"])
    assert done["state"] == "passed"
    assert detail(kept.post())["detail"] == "this revision already has a completed review"
    assert w.client.post(w.url.replace(w.sid, "missing") + "/review", json=dict(revision=w.tip)).status_code == 404


def test_audit_row_carries_the_provider_and_the_workbench_flag(wb):
    w = wb()
    w.Claude.script = [reply()]
    started = w.post("claude")
    w.finish(started.json()["review_id"])
    rows = [r for r in w.client.get("/api/audit", params=dict(limit=500)).json() if r["action"] == "review.request"]
    [row] = rows
    assert row["data"] == dict(review_id=started.json()["review_id"], revision=w.tip,
                               reviewer_provider="claude", same_provider=False, workbench=True)
