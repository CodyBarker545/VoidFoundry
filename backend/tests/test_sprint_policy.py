from sqlalchemy.orm import Session

from backend.app import database as db, projects, validation
from backend.tests.test_execution_core import Fake, rig  # noqa: F401
from backend.tests.test_validation_loop import TESTS


def test_task_policy_and_session_counters(rig):
    spec = rig.state["spec"]
    profile = validation.ValidationProfile(name="synthetic", checks=(TESTS,))
    rig.state["spec"] = spec.model_copy(update=dict(validation=projects.ValidationSetup(profile=profile)))
    with rig.client(Fake()) as client:
        pid, = client.app.state.active
        url = f"/api/projects/{pid}"
        policy = client.get(url + "/tasks").json()["policy"]
        assert policy["validation_profile"] == "synthetic"
        assert policy["correction_rounds"] == 2
        assert policy["review_policy"]["cross_provider_lines"] == 500
        assert "**/AGENTS.md" in policy["review_policy"]["require_cross_provider"]
        with Session(rig.engine) as session, session.begin():
            session.add(db.AgentSession(project_id=pid, driver="human", provider="mock", mode="plan", state="ended",
                                        base_revision="a" * 40, policy_hash="p", tool_calls=7, denials=2))
        row, = client.get(url + "/sessions").json()["sessions"]
        assert row["tool_calls"] == 7 and row["denials"] == 2
