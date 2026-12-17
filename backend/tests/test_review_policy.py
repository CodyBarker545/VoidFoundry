"""Review policy defaults: tolerant loading, opt-out only when off, nested .github (T-BE-2)."""
from backend.app import projects, review as rv
from backend.app.projects import ReviewPolicy


def test_off_without_a_reason_loads_stays_on_with_defaults_and_warns():
    raw = ReviewPolicy(mode="off")  # an old catalog entry must not stop startup
    effective = raw.effective()
    assert effective.mode == "on"
    assert effective.cross_provider_lines == projects.DEFAULT_CROSS_PROVIDER_LINES
    assert rv.needs_cross_provider(effective, ["AGENTS.md"], 1)
    assert "opt_out_reason" in effective.warning
    assert effective.model_dump(mode="json")["warning"] == effective.warning  # visible in GET /tasks policy
    assert raw.warning is None


def test_the_warning_is_absent_when_nothing_is_wrong():
    assert "warning" not in ReviewPolicy().effective().model_dump(mode="json")
    assert ReviewPolicy(mode="off", opt_out_reason="Synthetic waiver").effective().warning is None


def test_on_with_a_reason_keeps_defaults_and_adds_operator_rules():
    effective = ReviewPolicy(mode="on", opt_out_reason="Synthetic note", require_cross_provider=("src/**",),
                             cross_provider_lines=100).effective()
    assert effective.mode == "on"
    assert rv.needs_cross_provider(effective, ["AGENTS.md"], 1)
    assert rv.needs_cross_provider(effective, ["src/a.py"], 1)
    assert rv.needs_cross_provider(effective, ["docs/a.md"], 101)
    assert not rv.needs_cross_provider(effective, ["docs/a.md"], 100)


def test_off_with_a_reason_turns_review_off():
    effective = ReviewPolicy(mode="off", opt_out_reason="Synthetic waiver").effective()
    assert effective.mode == "off"
    assert not rv.needs_cross_provider(effective, ["AGENTS.md"], 1000)


def test_top_level_and_nested_github_folders_are_protected():
    effective = ReviewPolicy().effective()
    for path in (".github/x.yml", "tools/.github/workflows/ci.yml"):
        assert rv.needs_cross_provider(effective, [path], 1)
