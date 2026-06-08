"""Configuration loading for mcp-budget."""

import json
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_CONFIG_PATH = Path.home() / ".mcp-budget" / "config.json"

VALID_WINDOWS = ("minute", "hour", "day", "week", "month", "session")

# Friendly aliases for the set command
WINDOW_ALIASES = {
    "min": "minute", "mins": "minute", "minute": "minute", "minutes": "minute",
    "hr": "hour", "hrs": "hour", "hour": "hour", "hours": "hour",
    "day": "day", "daily": "day", "days": "day",
    "wk": "week", "wks": "week", "week": "week", "weekly": "week", "weeks": "week",
    "mo": "month", "month": "month", "monthly": "month", "months": "month",
    "session": "session", "sess": "session",
}


@dataclass
class BudgetRule:
    limit: int
    window: str


@dataclass
class BudgetConfig:
    budgets: list[BudgetRule] = field(default_factory=list)
    loop_threshold: int = 10
    name_only_loop_threshold: int = 0
    warn_at_percent: int = 80
    log_file: str = ""
    enabled: bool = True

    def __post_init__(self):
        if self.name_only_loop_threshold <= 0:
            self.name_only_loop_threshold = self.loop_threshold * 2

    def get_rule(self, window: str) -> BudgetRule | None:
        for r in self.budgets:
            if r.window == window:
                return r
        return None

    def set_rule(self, window: str, limit: int):
        for r in self.budgets:
            if r.window == window:
                r.limit = limit
                return
        self.budgets.append(BudgetRule(limit=limit, window=window))

    def remove_rule(self, window: str) -> bool:
        before = len(self.budgets)
        self.budgets = [r for r in self.budgets if r.window != window]
        return len(self.budgets) < before


def default_config() -> BudgetConfig:
    return BudgetConfig(budgets=[
        BudgetRule(limit=60, window="minute"),
        BudgetRule(limit=200, window="session"),
        BudgetRule(limit=1000, window="day"),
        BudgetRule(limit=5000, window="week"),
        BudgetRule(limit=20000, window="month"),
    ])


def load_config(path: str | None = None) -> BudgetConfig:
    p = Path(path).expanduser() if path else DEFAULT_CONFIG_PATH
    if not p.exists():
        return default_config()
    try:
        with open(p) as f:
            data = json.load(f)
        budgets = [BudgetRule(**b) for b in data.get("budgets", [])]
        return BudgetConfig(
            budgets=budgets or default_config().budgets,
            loop_threshold=data.get("loop_threshold", 10),
            name_only_loop_threshold=data.get("name_only_loop_threshold", 0),
            warn_at_percent=data.get("warn_at_percent", 80),
            log_file=data.get("log_file", ""),
            enabled=data.get("enabled", True),
        )
    except (json.JSONDecodeError, OSError, TypeError):
        return default_config()


def save_config(config: BudgetConfig, path: str | None = None) -> Path:
    p = Path(path).expanduser() if path else DEFAULT_CONFIG_PATH
    p.parent.mkdir(parents=True, exist_ok=True)
    data = {
        "budgets": [{"limit": r.limit, "window": r.window} for r in config.budgets],
        "loop_threshold": config.loop_threshold,
        "name_only_loop_threshold": config.name_only_loop_threshold,
        "warn_at_percent": config.warn_at_percent,
        "log_file": config.log_file,
        "enabled": config.enabled,
    }
    p.write_text(json.dumps(data, indent=2) + "\n")
    return p


def resolve_window(text: str) -> str | None:
    return WINDOW_ALIASES.get(text.lower().strip())
