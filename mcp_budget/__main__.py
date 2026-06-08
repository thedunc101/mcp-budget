"""CLI entry point: python -m mcp_budget"""

import argparse
import logging
import sys

import anyio

from .config import (
    BudgetConfig, BudgetRule, VALID_WINDOWS, WINDOW_ALIASES,
    default_config, load_config, save_config, resolve_window, DEFAULT_CONFIG_PATH,
)
from .budget import BudgetTracker, _STORAGE_DIR
from .proxy import run_proxy


def cmd_init(args):
    """Create a config with sensible defaults."""
    config = default_config()
    path = save_config(config, args.config)
    print(f"Created config at {path}")
    print()
    _print_budgets(config)
    print()
    print("Change a limit:    mcp-budget set 500 per hour")
    print("Add a new window:  mcp-budget set 50 per 15min")
    print("Check usage:       mcp-budget status")


def cmd_set(args):
    """Set a budget: mcp-budget set 500 per hour."""
    # Parse: "500 per hour", "500 hour", "500 daily", etc.
    parts = args.rest
    if not parts or len(parts) < 2:
        print("Usage: mcp-budget set <limit> [per] <window>", file=sys.stderr)
        print(f"Windows: {', '.join(VALID_WINDOWS)}", file=sys.stderr)
        sys.exit(1)

    try:
        limit = int(parts[0])
    except ValueError:
        print(f"Limit must be a number, got '{parts[0]}'", file=sys.stderr)
        sys.exit(1)

    # Skip "per" if present
    window_parts = parts[1:]
    if window_parts and window_parts[0].lower() == "per":
        window_parts = window_parts[1:]

    if not window_parts:
        print("Missing window. Usage: mcp-budget set 500 per hour", file=sys.stderr)
        sys.exit(1)

    raw_window = window_parts[0]
    window = resolve_window(raw_window)
    if not window:
        print(f"Unknown window '{raw_window}'. Options: {', '.join(sorted(set(WINDOW_ALIASES.values())))}", file=sys.stderr)
        sys.exit(1)

    config = load_config(args.config)
    config.set_rule(window, limit)
    path = save_config(config, args.config)
    print(f"Set {window} limit to {limit:,} calls")
    print(f"Saved to {path}")


def cmd_remove(args):
    """Remove a budget window."""
    window = resolve_window(args.window)
    if not window:
        print(f"Unknown window '{args.window}'.", file=sys.stderr)
        sys.exit(1)
    config = load_config(args.config)
    if config.remove_rule(window):
        save_config(config, args.config)
        print(f"Removed {window} limit.")
    else:
        print(f"No {window} limit was set.")


def cmd_status(args):
    """Show budget usage with progress bars and warnings."""
    config = load_config(args.config)
    tracker = BudgetTracker(config)

    print("Budget usage:")
    print()
    for label, used, limit, is_warn in tracker.status_display():
        pct = min(100, int(100 * used / limit)) if limit > 0 else 0
        bar_len = 25
        filled = int(bar_len * pct / 100)
        bar = "#" * filled + "-" * (bar_len - filled)
        warn_tag = " << NEAR LIMIT" if is_warn else ""
        print(f"  {label:8s}  [{bar}] {used:>6,} / {limit:,}{warn_tag}")

    warns = tracker.warnings()
    if warns:
        print()
        for rule, usage in warns:
            pct = int(100 * usage / rule.limit)
            remaining = rule.limit - usage
            print(f"  Warning: {rule.window} budget is at {pct}% — {remaining:,} calls remaining")

    print()
    print(f"  Loop breaker: {config.loop_threshold} identical / {config.name_only_loop_threshold} same-tool")
    print(f"  Warn at: {config.warn_at_percent}%")
    print()

    cfg_path = args.config or DEFAULT_CONFIG_PATH
    print(f"Config:  {cfg_path}")
    print(f"Storage: {_STORAGE_DIR}")


def cmd_reset(args):
    """Reset a counter."""
    window = resolve_window(args.window)
    if not window:
        print(f"Unknown window '{args.window}'.", file=sys.stderr)
        sys.exit(1)
    config = load_config(args.config)
    tracker = BudgetTracker(config)
    tracker.reset_counter(window)
    print(f"Reset {window} counter to 0.")


def cmd_warn(args):
    """Set the warning threshold percentage."""
    config = load_config(args.config)
    config.warn_at_percent = args.percent
    path = save_config(config, args.config)
    print(f"Warning threshold set to {args.percent}%")
    print(f"Saved to {path}")


def cmd_proxy(config_path, verbose, backend_cmd):
    """Run the proxy."""
    config = load_config(config_path)
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s [mcp-budget] %(levelname)s %(message)s",
        stream=sys.stderr,
    )
    anyio.run(run_proxy, config, backend_cmd[0], backend_cmd[1:])


def _print_budgets(config: BudgetConfig):
    print("Budget limits:")
    for rule in config.budgets:
        print(f"  {rule.limit:>8,}  per {rule.window}")


def main():
    # Flat proxy syntax: mcp-budget [--config X] -- command args...
    if "--" in sys.argv:
        split_idx = sys.argv.index("--")
        before = sys.argv[1:split_idx]
        after = sys.argv[split_idx + 1:]

        known_cmds = ("init", "set", "remove", "status", "reset", "warn")
        if not before or before[0] not in known_cmds:
            flat = argparse.ArgumentParser(prog="mcp-budget")
            flat.add_argument("--config", "-c", default=None)
            flat.add_argument("--verbose", "-v", action="store_true")
            fargs = flat.parse_args(before)
            if not after:
                flat.error("No backend command after --")
            return cmd_proxy(fargs.config, fargs.verbose, after)

    parser = argparse.ArgumentParser(
        prog="mcp-budget",
        description="Spending guard for AI agents.",
    )
    sub = parser.add_subparsers(dest="command")

    p_init = sub.add_parser("init", help="Create config with default limits")
    p_init.add_argument("--config", "-c", default=None)

    p_set = sub.add_parser("set", help="Set a limit: mcp-budget set 500 per hour")
    p_set.add_argument("--config", "-c", default=None)
    p_set.add_argument("rest", nargs=argparse.REMAINDER)

    p_remove = sub.add_parser("remove", help="Remove a limit: mcp-budget remove hour")
    p_remove.add_argument("window")
    p_remove.add_argument("--config", "-c", default=None)

    p_status = sub.add_parser("status", help="Show current budget usage")
    p_status.add_argument("--config", "-c", default=None)

    p_reset = sub.add_parser("reset", help="Reset a counter: mcp-budget reset daily")
    p_reset.add_argument("window")
    p_reset.add_argument("--config", "-c", default=None)

    p_warn = sub.add_parser("warn", help="Set warning threshold: mcp-budget warn 80")
    p_warn.add_argument("percent", type=int)
    p_warn.add_argument("--config", "-c", default=None)

    args = parser.parse_args()

    commands = {
        "init": cmd_init,
        "set": cmd_set,
        "remove": cmd_remove,
        "status": cmd_status,
        "reset": cmd_reset,
        "warn": cmd_warn,
    }

    if args.command in commands:
        commands[args.command](args)
    else:
        parser.print_help()
        print()
        print("Quick start:")
        print("  mcp-budget init                Create config with defaults")
        print("  mcp-budget set 500 per hour    Set hourly limit to 500")
        print("  mcp-budget set 2000 per day    Set daily limit to 2000")
        print("  mcp-budget set 100 per session Set per-session limit to 100")
        print("  mcp-budget remove hour         Remove the hourly limit")
        print("  mcp-budget status              See usage with warnings")
        print("  mcp-budget warn 90             Warn at 90% usage")
        print("  mcp-budget reset daily         Reset today's counter")
        sys.exit(1)


if __name__ == "__main__":
    main()
