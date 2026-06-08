"""Unit tests for the budget tracker."""

import json
import pytest
from mcp_budget.config import (
    BudgetConfig, BudgetRule, VALID_WINDOWS, WINDOW_ALIASES,
    default_config, load_config, save_config, resolve_window,
)
from mcp_budget.budget import BudgetTracker, _sign, _ensure_secret


# -- Config tests --

def test_config_defaults():
    c = default_config()
    windows = {r.window for r in c.budgets}
    assert "minute" in windows
    assert "session" in windows
    assert "day" in windows
    assert "week" in windows
    assert "month" in windows
    assert c.loop_threshold == 10
    assert c.name_only_loop_threshold == 20


def test_config_custom_name_loop():
    c = BudgetConfig(loop_threshold=5, name_only_loop_threshold=8)
    assert c.name_only_loop_threshold == 8


def test_config_name_loop_auto_double():
    c = BudgetConfig(loop_threshold=7)
    assert c.name_only_loop_threshold == 14


def test_config_from_file(tmp_path):
    f = tmp_path / "budget.json"
    f.write_text(json.dumps({
        "budgets": [
            {"limit": 5, "window": "session"},
            {"limit": 100, "window": "day"},
        ],
        "loop_threshold": 3,
    }))
    c = load_config(str(f))
    assert c.get_rule("session").limit == 5
    assert c.get_rule("day").limit == 100
    assert c.loop_threshold == 3


def test_config_missing_file():
    c = load_config("/nonexistent/path.json")
    assert c.get_rule("session").limit == 200


def test_config_save_and_load(tmp_path):
    f = str(tmp_path / "saved.json")
    c = BudgetConfig(budgets=[
        BudgetRule(limit=42, window="day"),
        BudgetRule(limit=300, window="week"),
    ])
    save_config(c, f)
    loaded = load_config(f)
    assert loaded.get_rule("day").limit == 42
    assert loaded.get_rule("week").limit == 300


def test_set_rule_updates_existing():
    c = default_config()
    old_count = len(c.budgets)
    c.set_rule("day", 999)
    assert c.get_rule("day").limit == 999
    assert len(c.budgets) == old_count


def test_set_rule_adds_new():
    c = BudgetConfig(budgets=[BudgetRule(limit=10, window="session")])
    c.set_rule("hour", 500)
    assert c.get_rule("hour").limit == 500
    assert len(c.budgets) == 2


def test_remove_rule():
    c = default_config()
    assert c.get_rule("week") is not None
    assert c.remove_rule("week")
    assert c.get_rule("week") is None


def test_remove_rule_nonexistent():
    c = BudgetConfig(budgets=[BudgetRule(limit=10, window="session")])
    assert not c.remove_rule("month")


def test_window_aliases():
    assert resolve_window("daily") == "day"
    assert resolve_window("weekly") == "week"
    assert resolve_window("monthly") == "month"
    assert resolve_window("mins") == "minute"
    assert resolve_window("hr") == "hour"
    assert resolve_window("sess") == "session"
    assert resolve_window("bogus") is None


def test_valid_windows():
    assert "minute" in VALID_WINDOWS
    assert "hour" in VALID_WINDOWS
    assert "day" in VALID_WINDOWS
    assert "week" in VALID_WINDOWS
    assert "month" in VALID_WINDOWS
    assert "session" in VALID_WINDOWS


# -- Budget tracker tests --

def _make_tracker(**overrides):
    rules = overrides.pop("budgets", [
        BudgetRule(limit=200, window="session"),
        BudgetRule(limit=1000, window="day"),
        BudgetRule(limit=5000, window="week"),
        BudgetRule(limit=20000, window="month"),
    ])
    config = BudgetConfig(budgets=rules, **overrides)
    return BudgetTracker(config)


def test_budget_not_over_limit():
    b = _make_tracker(budgets=[
        BudgetRule(limit=10, window="session"),
        BudgetRule(limit=100, window="day"),
    ])
    assert not b.is_over_limit()
    b.record_call("echo", {"text": "hi"})
    assert not b.is_over_limit()


def test_budget_session_limit():
    b = _make_tracker(budgets=[
        BudgetRule(limit=3, window="session"),
        BudgetRule(limit=99999, window="day"),
    ])
    for i in range(3):
        b.record_call("echo", {"text": str(i)})
    assert b.is_over_limit()


def test_loop_detection_exact():
    b = _make_tracker(
        budgets=[BudgetRule(limit=1000, window="session")],
        loop_threshold=3, name_only_loop_threshold=999,
    )
    for _ in range(3):
        b.record_call("echo", {"text": "same"})
    assert b.is_looping("echo", {"text": "same"})


def test_loop_detection_name_only():
    b = _make_tracker(
        budgets=[BudgetRule(limit=1000, window="session")],
        loop_threshold=999, name_only_loop_threshold=3,
    )
    b.record_call("echo", {"text": "a"})
    b.record_call("echo", {"text": "b"})
    b.record_call("echo", {"text": "c"})
    assert b.is_looping("echo", {"text": "d"})


def test_loop_broken_by_different_tool():
    b = _make_tracker(
        budgets=[BudgetRule(limit=1000, window="session")],
        loop_threshold=3, name_only_loop_threshold=999,
    )
    b.record_call("echo", {"text": "same"})
    b.record_call("echo", {"text": "same"})
    b.record_call("other_tool", {"x": 1})
    b.record_call("echo", {"text": "same"})
    assert not b.is_looping("echo", {"text": "same"})


def test_status_internal():
    b = _make_tracker(budgets=[
        BudgetRule(limit=10, window="session"),
        BudgetRule(limit=50, window="day"),
    ])
    b.record_call("echo", {"text": "hi"})
    s = b.status_internal()
    assert "session: 1/10" in s
    assert "day:" in s


def test_status_display():
    b = _make_tracker(budgets=[
        BudgetRule(limit=10, window="session"),
        BudgetRule(limit=50, window="day"),
        BudgetRule(limit=200, window="week"),
    ])
    b.record_call("echo", {"text": "hi"})
    rows = b.status_display()
    labels = [r[0] for r in rows]
    assert "Session" in labels
    assert "Day" in labels
    assert "Week" in labels


def test_warnings():
    b = _make_tracker(
        budgets=[BudgetRule(limit=10, window="session")],
        warn_at_percent=80,
    )
    for i in range(8):
        b.record_call("echo", {"text": str(i)})
    warns = b.warnings()
    assert len(warns) == 1
    assert warns[0][0].window == "session"
    assert warns[0][1] == 8


def test_warnings_not_triggered_below_threshold():
    b = _make_tracker(
        budgets=[BudgetRule(limit=10, window="session")],
        warn_at_percent=80,
    )
    for i in range(5):
        b.record_call("echo", {"text": str(i)})
    assert len(b.warnings()) == 0


def test_warnings_not_triggered_at_limit():
    b = _make_tracker(
        budgets=[BudgetRule(limit=10, window="session")],
        warn_at_percent=80,
    )
    for i in range(10):
        b.record_call("echo", {"text": str(i)})
    assert len(b.warnings()) == 0


def test_breached_rules():
    b = _make_tracker(budgets=[
        BudgetRule(limit=3, window="session"),
        BudgetRule(limit=99999, window="day"),
    ])
    for i in range(3):
        b.record_call("echo", {"text": str(i)})
    breached = b.breached_rules()
    assert len(breached) == 1
    assert breached[0].window == "session"


def test_disabled_budget():
    config = BudgetConfig(
        budgets=[BudgetRule(limit=1, window="session")],
        loop_threshold=1, enabled=False,
    )
    b = BudgetTracker(config)
    b.record_call("echo", {"text": "hi"})
    b.record_call("echo", {"text": "hi"})
    assert not b.is_over_limit()
    assert not b.is_looping("echo", {"text": "hi"})


def test_reset_session_counter():
    b = _make_tracker(budgets=[BudgetRule(limit=100, window="session")])
    for i in range(5):
        b.record_call("echo", {"text": str(i)})
    assert b._usage_for("session") == 5
    b.reset_counter("session")
    assert b._usage_for("session") == 0


# -- HMAC tests --

def test_hmac_tamper_detection():
    b = _make_tracker(budgets=[
        BudgetRule(limit=999, window="session"),
        BudgetRule(limit=100, window="day"),
    ])
    b.record_call("echo", {"text": "hi"})

    path = b._counter_file("day")
    path.write_text(json.dumps({"calls": 0, "mac": "forged_signature"}))
    reloaded = b._load_file_counter("day")
    assert reloaded == 100  # fails closed to limit


def test_hmac_legacy_file_accepted():
    b = _make_tracker(budgets=[BudgetRule(limit=100, window="day")])
    path = b._counter_file("day")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"calls": 7}))
    assert b._load_file_counter("day") == 7


def test_hmac_valid_signature():
    key = _ensure_secret()
    b = _make_tracker(budgets=[BudgetRule(limit=100, window="day")])
    count = 42
    mac = _sign(key, count)
    path = b._counter_file("day")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"calls": count, "mac": mac}))
    assert b._load_file_counter("day") == 42


def test_sha256_args_hash():
    h = BudgetTracker._hash_args({"key": "value"})
    assert len(h) == 16
