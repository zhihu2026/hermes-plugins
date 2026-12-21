"""Hermes plugin entry for net-monitor: registers read-only `net_monitor_inspect` tool."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

_PLUGIN_ROOT = str(Path(__file__).resolve().parent)
if _PLUGIN_ROOT not in sys.path:
    sys.path.insert(0, _PLUGIN_ROOT)

import collector  # noqa: E402


_SCHEMA = {
    "name": "net_monitor_inspect",
    "description": (
        "Read-only snapshot of this Mac's active SSH sessions/tunnels (with human-readable purpose and launchd status), "
        "real macOS CPU & memory pressure, and grouped top applications/processes classified into safe-to-close (safe), "
        "close-on-demand (caution), and protected system/Hermes core (protected). "
        "Use when the user asks what is using CPU/memory/SSH on this machine or what can be safely closed."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "section": {
                "type": "string",
                "enum": ["all", "ssh", "resources"],
                "description": "Which slice to return: 'all' (default), 'ssh', or 'resources'.",
            },
            "force_refresh": {
                "type": "boolean",
                "description": "Bypass 2.5s cache and sample live immediately (default false).",
            },
        },
        "required": [],
    },
}


def _handle_inspect(args: dict[str, Any], **_kwargs: Any) -> str:
    section = str((args or {}).get("section") or "all").lower()
    force = bool((args or {}).get("force_refresh", False))
    snap = collector.collect_snapshot(force=force)

    if section == "ssh":
        out = {
            "host": snap["host"],
            "totals": snap["totals"],
            "remote": snap["remote"],
        }
    elif section == "resources":
        out = {
            "host": snap["host"],
            "system": snap["system"],
            "processes": snap["processes"],
        }
    else:
        out = {
            "host": snap["host"],
            "system": snap["system"],
            "totals": snap["totals"],
            "remote": snap["remote"],
            "processes": snap["processes"][:15],
        }
    return json.dumps(out, ensure_ascii=False)


def register(ctx) -> None:
    ctx.register_tool(
        name="net_monitor_inspect",
        toolset="net_monitor",
        schema=_SCHEMA,
        handler=_handle_inspect,
        description="Inspect local macOS SSH tunnels/sessions, CPU/memory pressure, and safe-to-close recommendations.",
        emoji="📡",
    )
