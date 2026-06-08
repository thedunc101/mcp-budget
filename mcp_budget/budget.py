"""Budget tracker and loop detector for mcp-budget."""

import hashlib
import hmac
import json
import logging
import os
import secrets
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .config import BudgetConfig, BudgetRule

logger = logging.getLogger("mcp-budget")

_STORAGE_DIR = Path.home() / ".mcp-budget"

# Rolling window sizes in seconds (for in-memory checks)
_WINDOW_SECONDS = {
    "minute": 60,
    "hour": 3600,
}

# Max calls to keep in memory (enough for 1 hour at 60/min)
_DEQUE_SIZE = 4000


@dataclass
class CallRecord:
    tool_name: str
    args_hash: str
    timestamp: float


class _FileLock:
    """Cross-platform file lock using exclusive-create as a mutex."""

    def __init__(self, path: Path):
        self.path = str(path) + ".lock"
        self._fh = None

    def __enter__(self):
        for _ in range(50):
            try:
                self._fh = open(self.path, "x")
                return self
            except FileExistsError:
                time.sleep(0.1)
        try:
            os.unlink(self.path)
        except OSError:
            pass
        self._fh = open(self.path, "x")
        return self

    def __exit__(self, *a):
        if self._fh:
            self._fh.close()
        try:
            os.unlink(self.path)
        except OSError:
            pass


def _ensure_secret() -> bytes:
    _STORAGE_DIR.mkdir(exist_ok=True)
    secret_path = _STORAGE_DIR / ".secret"
    if secret_path.exists():
        return secret_path.read_bytes()
    key = secrets.token_bytes(32)
    secret_path.write_bytes(key)
    try:
        secret_path.chmod(0o600)
    except OSError:
        pass
    return key


def _sign(key: bytes, count: int) -> str:
    return hmac.new(key, f"calls:{count}".encode(), hashlib.sha256).hexdigest()


def _period_key(window: str) -> str:
    now = datetime.now()
    if window == "day":
        return now.strftime("%Y-%m-%d")
    elif window == "week":
        return f"{now.year}-W{now.isocalendar()[1]:02d}"
    elif window == "month":
        return now.strftime("%Y-%m")
    return window


class BudgetTracker:
    def __init__(self, config: BudgetConfig):
        self.config = config
        self.session_calls: int = 0
        self.recent_calls: deque[CallRecord] = deque(maxlen=_DEQUE_SIZE)
        self._hmac_key = _ensure_secret()
        self._file_counters: dict[str, int] = {}
        self._load_file_counters()

    # -- File-based counters (day, week, month) --

    def _counter_file(self, window: str) -> Path:
        _STORAGE_DIR.mkdir(exist_ok=True)
        key = _period_key(window)
        return _STORAGE_DIR / f"{window}_{key}.json"

    def _load_file_counter(self, window: str) -> int:
        path = self._counter_file(window)
        if not path.exists():
            return 0
        try:
            with _FileLock(path):
                data = json.loads(path.read_text())
                count = data.get("calls", 0)
                stored_mac = data.get("mac")
                if stored_mac is None:
                    return count
                expected_mac = _sign(self._hmac_key, count)
                if not hmac.compare_digest(stored_mac, expected_mac):
                    logger.warning("TAMPER DETECTED: %s counter — failing closed", window)
                    rule = self.config.get_rule(window)
                    return rule.limit if rule else 999999
                return count
        except (json.JSONDecodeError, OSError, KeyError):
            return 0

    def _save_file_counter(self, window: str, count: int):
        path = self._counter_file(window)
        try:
            with _FileLock(path):
                if path.exists():
                    try:
                        data = json.loads(path.read_text())
                        stored_mac = data.get("mac")
                        file_count = data.get("calls", 0)
                        if stored_mac is None or hmac.compare_digest(stored_mac, _sign(self._hmac_key, file_count)):
                            count = max(count, file_count)
                    except (json.JSONDecodeError, KeyError):
                        pass
                mac = _sign(self._hmac_key, count)
                path.write_text(json.dumps({"calls": count, "mac": mac}))
        except OSError:
            pass
        self._file_counters[window] = count

    def _load_file_counters(self):
        for rule in self.config.budgets:
            if rule.window in ("day", "week", "month"):
                self._file_counters[rule.window] = self._load_file_counter(rule.window)

    # -- Usage counting --

    def _usage_for(self, window: str) -> int:
        if window == "session":
            return self.session_calls
        if window in _WINDOW_SECONDS:
            cutoff = time.time() - _WINDOW_SECONDS[window]
            return sum(1 for r in self.recent_calls if r.timestamp > cutoff)
        return self._file_counters.get(window, 0)

    # -- Core API --

    @staticmethod
    def _hash_args(arguments: dict | None) -> str:
        raw = json.dumps(arguments or {}, sort_keys=True)
        return hashlib.sha256(raw.encode()).hexdigest()[:16]

    def record_call(self, tool_name: str, arguments: dict | None):
        self.session_calls += 1
        self.recent_calls.append(CallRecord(
            tool_name=tool_name,
            args_hash=self._hash_args(arguments),
            timestamp=time.time(),
        ))
        for rule in self.config.budgets:
            if rule.window in ("day", "week", "month"):
                self._file_counters[rule.window] = self._file_counters.get(rule.window, 0) + 1
                self._save_file_counter(rule.window, self._file_counters[rule.window])
        self._log_call(tool_name)

    def is_over_limit(self) -> bool:
        if not self.config.enabled:
            return False
        for rule in self.config.budgets:
            if self._usage_for(rule.window) >= rule.limit:
                return True
        return False

    def breached_rules(self) -> list[BudgetRule]:
        """Return which rules are currently breached."""
        return [r for r in self.config.budgets if self._usage_for(r.window) >= r.limit]

    def warnings(self) -> list[tuple[BudgetRule, int]]:
        """Return rules above the warning threshold: [(rule, usage), ...]."""
        if self.config.warn_at_percent >= 100:
            return []
        result = []
        for rule in self.config.budgets:
            usage = self._usage_for(rule.window)
            threshold = int(rule.limit * self.config.warn_at_percent / 100)
            if usage >= threshold and usage < rule.limit:
                result.append((rule, usage))
        return result

    def is_looping(self, tool_name: str, arguments: dict | None) -> bool:
        if not self.config.enabled:
            return False
        args_hash = self._hash_args(arguments)

        exact_consecutive = 0
        for rec in reversed(self.recent_calls):
            if rec.tool_name == tool_name and rec.args_hash == args_hash:
                exact_consecutive += 1
            else:
                break
        if exact_consecutive >= self.config.loop_threshold:
            return True

        name_consecutive = 0
        for rec in reversed(self.recent_calls):
            if rec.tool_name == tool_name:
                name_consecutive += 1
            else:
                break
        if name_consecutive >= self.config.name_only_loop_threshold:
            return True

        return False

    def status_internal(self) -> str:
        parts = []
        for rule in self.config.budgets:
            usage = self._usage_for(rule.window)
            parts.append(f"{rule.window}: {usage}/{rule.limit}")
        return " | ".join(parts)

    def status_display(self) -> list[tuple[str, int, int, bool]]:
        """Return [(window_label, used, limit, is_warning), ...] for display."""
        rows = []
        for rule in self.config.budgets:
            usage = self._usage_for(rule.window)
            threshold = int(rule.limit * self.config.warn_at_percent / 100)
            is_warn = usage >= threshold
            rows.append((rule.window.capitalize(), usage, rule.limit, is_warn))
        return rows

    def _log_call(self, tool_name: str):
        if not self.config.log_file:
            return
        try:
            log_path = Path(self.config.log_file).expanduser()
            log_path.parent.mkdir(parents=True, exist_ok=True)
            with open(log_path, "a") as f:
                ts = time.strftime("%Y-%m-%d %H:%M:%S")
                f.write(f"{ts} | {tool_name} | {self.status_internal()}\n")
        except OSError:
            pass

    def reset_counter(self, window: str):
        """Reset a file-based counter (day/week/month)."""
        if window in ("day", "week", "month"):
            self._file_counters[window] = 0
            self._save_file_counter(window, 0)
        elif window == "session":
            self.session_calls = 0
