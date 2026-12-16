from backend.app.execution import policy_hash
from backend.tests.test_execution_core import Fake, rig  # noqa: F401
from backend.tests.test_validation_loop import TESTS


def test_validation_requirement_decisions_survive_restart(rig):
    (rig.root / "package.json").write_text('{"name":"synthetic"}')
    with rig.client(Fake()) as client:
        pid, = client.app.state.active
        url = f"/api/projects/{pid}/validation-requirements"
        original = policy_hash(client.app.state.active[pid])
        proposals = client.post(url + "/discover").json()["proposals"]
        assert proposals == client.post(url + "/discover").json()["proposals"]
        node, python = proposals
        assert (node["key"], python["key"]) == ("node-tests", "python-tests")
        decision = url + f"/{node['id']}/decision"
        assert client.post(decision, json={"decision": "reject"}).json()["state"] == "rejected"
        assert client.post(decision, json={"decision": "reject"}).status_code == 409
        assert policy_hash(client.app.state.active[pid]) == original
        body = {"decision": "approve", "check": TESTS.model_dump(mode="json")}
        decision = url + f"/{python['id']}/decision"
        assert client.post(decision, json=body, headers={"Origin": "https://example.test"}).status_code == 403
        response = client.post(decision, json=body)
        assert response.status_code == 200 and response.json()["decided_by"] == "local-operator"
        spec = client.app.state.active[pid]
        assert spec.validation.profile.checks == (TESTS,)
        assert policy_hash(spec) != original
    with rig.client(Fake()) as restarted:
        assert restarted.app.state.active[pid].validation.profile.checks == (TESTS,)
        assert [row["state"] for row in restarted.get(url).json()["proposals"]] == ["rejected", "approved"]
