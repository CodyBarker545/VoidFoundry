from backend.app import candidates, database as db


def test_comparison_requires_matching_project_contract_and_distinct_provider():
    left = db.TaskExecution(project_id="p", contract_sha="same", contract={"base_revision": "base"}, provider="mock")
    right = db.TaskExecution(project_id="p", contract_sha="same", contract={"base_revision": "base"}, provider="codex")
    assert candidates.compatible(left, right)
    for name, value in (("provider", "mock"), ("contract_sha", "other"), ("project_id", "other"),
                        ("contract", {"base_revision": "other"})):
        original = getattr(right, name)
        setattr(right, name, value)
        assert not candidates.compatible(left, right)
        setattr(right, name, original)
