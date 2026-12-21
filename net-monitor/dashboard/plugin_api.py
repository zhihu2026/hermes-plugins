"""Hermes backend FastAPI routes for net-monitor."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

from fastapi import APIRouter
from fastapi.responses import JSONResponse

_PLUGIN_ROOT = str(Path(__file__).resolve().parent.parent)
if _PLUGIN_ROOT not in sys.path:
    sys.path.insert(0, _PLUGIN_ROOT)

import collector  # noqa: E402

router = APIRouter()


@router.get("/summary")
async def summary() -> dict[str, Any]:
    return collector.collect_snapshot(force=False)


@router.post("/refresh")
async def refresh() -> dict[str, Any]:
    return collector.collect_snapshot(force=True)


@router.post("/ssh/stop")
async def api_stop_ssh(body: dict[str, Any]):
    pid = body.get("pid")
    launchd_label = body.get("launchd_label")
    force = bool(body.get("force", False))
    res = collector.stop_ssh(
        pid=int(pid) if pid is not None else None,
        launchd_label=str(launchd_label) if launchd_label else None,
        force=force,
    )
    if not res.get("ok"):
        return JSONResponse(res, status_code=403 if "安全拦截" in str(res.get("error", "")) else 400)
    return res


@router.post("/ssh/resume")
async def api_resume_ssh(body: dict[str, Any]):
    label = str(body.get("launchd_label") or "").strip()
    if not label:
        return JSONResponse({"ok": False, "error": "缺少 launchd_label"}, status_code=400)
    res = collector.resume_ssh_tunnel(label)
    if not res.get("ok"):
        return JSONResponse(res, status_code=400)
    return res


@router.post("/process/stop")
async def api_stop_process(body: dict[str, Any]):
    pid = body.get("pid")
    app_name = body.get("app_name")
    force = bool(body.get("force", False))
    res = collector.stop_process(
        pid=int(pid) if pid is not None else None,
        app_name=str(app_name) if app_name else None,
        force=force,
    )
    if not res.get("ok"):
        return JSONResponse(res, status_code=403 if "安全拦截" in str(res.get("error", "")) else 400)
    return res
