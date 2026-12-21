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
