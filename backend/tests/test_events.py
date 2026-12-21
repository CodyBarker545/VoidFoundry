"""Event payload screening happens before truncation (backend/app/events.py)."""
from backend.app.events import MAX_TEXT, REDACTED, SCREEN_LIMIT, bounded

KEY = "sk-" + "a1B2c3D4" * 5


def test_a_credential_straddling_the_cut_is_redacted():
    assert bounded("x " * ((MAX_TEXT - 6) // 2) + KEY) == REDACTED
    assert bounded({"a": ["x " * MAX_TEXT + KEY]}) == {"a": [REDACTED]}


def test_long_clean_text_is_still_truncated():
    for size in (MAX_TEXT + 1, SCREEN_LIMIT + MAX_TEXT):
        assert bounded("x" * size) == "x" * MAX_TEXT + "[truncated]"
    assert bounded("x" * MAX_TEXT) == "x" * MAX_TEXT


def test_credential_shaped_keys_are_redacted_without_overwriting_others():
    other = "sk-" + "Z9y8X7w6" * 5
    long = "x" * 70 + " " + KEY  # screened before the 80-character cut
    out = bounded({"a": {"[redacted key]": "mine", KEY: 1, other: 2, long: 3, "plain": 4}})["a"]
    assert sorted(out.values(), key=str) == [1, 2, 3, 4, "mine"]
    assert out["[redacted key]"] == "mine" and out["plain"] == 4
    assert not any("sk-" in k or k.startswith("xxx") for k in out)
    assert bounded({"k" * 90: 1, 7: 2}) == {"k" * 80: 1, "7": 2}
