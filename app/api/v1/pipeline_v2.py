"""HTTP surface for pipeline v2.

``POST /run`` is the synchronous compatibility endpoint.  ``POST /jobs`` is the
non-blocking surface: it returns ``202`` immediately and runs the pipeline in an
asyncio task that a caller polls through ``GET /jobs/{job_id}``.  Jobs are held
in process memory and are lost on restart, which is documented behaviour for
this single-process deployment.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.pipeline_v2.contracts import (
    HouseholdProfile,
    PersonalContext,
    RequestedMode,
)
from app.pipeline_v2.errors import PipelineError, error_from_exception
from app.pipeline_v2.orchestrator import PipelineOrchestrator

router = APIRouter(prefix="/pipeline-v2", tags=["Pipeline v2"])

_HTTP_BY_EXIT = {
    1: 500,
    2: 400,
    3: 502,
    4: 500,
    5: 422,
    6: 409,
}

_MAX_RETAINED_JOBS = 200
_JOBS: Dict[str, Dict[str, Any]] = {}
_JOB_TASKS: Dict[str, asyncio.Task] = {}
_JOB_SEMAPHORES: Dict[Any, asyncio.Semaphore] = {}


class PipelineRunRequest(BaseModel):
    query: str = Field(..., min_length=1)
    mode: RequestedMode = "auto"
    personal_context: Optional[PersonalContext] = None
    household_profile: Optional[HouseholdProfile] = None
    allow_dual: bool = False
    dry_run: bool = False
    use_live: bool = False
    enable_orchestrator: bool = True
    model: Optional[str] = None


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _job_semaphore() -> asyncio.Semaphore:
    """One pipeline at a time per event loop, created lazily on that loop."""
    loop = asyncio.get_running_loop()
    semaphore = _JOB_SEMAPHORES.get(loop)
    if semaphore is None:
        semaphore = asyncio.Semaphore(1)
        _JOB_SEMAPHORES[loop] = semaphore
    return semaphore


def _prune_jobs() -> None:
    if len(_JOBS) <= _MAX_RETAINED_JOBS:
        return
    terminal = [
        (job_id, job)
        for job_id, job in _JOBS.items()
        if job["status"] in {"completed", "failed", "cancelled"}
    ]
    terminal.sort(key=lambda item: item[1]["created_at"])
    for job_id, _ in terminal[: len(_JOBS) - _MAX_RETAINED_JOBS]:
        _JOBS.pop(job_id, None)
        _JOB_TASKS.pop(job_id, None)


def _job_snapshot(job: Dict[str, Any], *, include_payload: bool = True) -> Dict[str, Any]:
    snapshot = {
        "job_id": job["job_id"],
        "status": job["status"],
        "created_at": job["created_at"],
        "started_at": job.get("started_at"),
        "finished_at": job.get("finished_at"),
        "query": job.get("query", ""),
        "mode": job.get("mode", "auto"),
        "exit_code": job.get("exit_code"),
    }
    if include_payload:
        snapshot["output"] = job.get("output")
        snapshot["error"] = job.get("error")
    return snapshot


async def _run_job(job_id: str, request: PipelineRunRequest) -> None:
    job = _JOBS.get(job_id)
    if job is None:
        return
    try:
        async with _job_semaphore():
            job["status"] = "running"
            job["started_at"] = _utc_now()
            orchestrator = PipelineOrchestrator(
                model=request.model, include_orchestration_in_output=False
            )
            result = await orchestrator.run(
                query=request.query,
                requested_mode=request.mode,
                personal_context=request.personal_context,
                household_profile=request.household_profile,
                allow_dual=request.allow_dual,
                dry_run=request.dry_run,
                use_live=request.use_live,
                enable_orchestrator=request.enable_orchestrator,
            )
        job["exit_code"] = result.exit_code
        job["output"] = result.output.model_dump(mode="json")
        job["status"] = "completed" if result.exit_code == 0 else "failed"
    except asyncio.CancelledError:
        job["status"] = "cancelled"
        job["finished_at"] = _utc_now()
        raise
    except Exception as exc:
        contract, exit_code = error_from_exception(exc)
        job["error"] = contract.model_dump(mode="json")
        job["exit_code"] = exit_code
        job["status"] = "failed"
    finally:
        job["finished_at"] = job.get("finished_at") or _utc_now()
        _JOB_TASKS.pop(job_id, None)


@router.post("/run")
async def run_pipeline(request: PipelineRunRequest):
    orchestrator = PipelineOrchestrator(
        model=request.model, include_orchestration_in_output=False
    )
    try:
        result = await orchestrator.run(
            query=request.query,
            requested_mode=request.mode,
            personal_context=request.personal_context,
            household_profile=request.household_profile,
            allow_dual=request.allow_dual,
            dry_run=request.dry_run,
            use_live=request.use_live,
            enable_orchestrator=request.enable_orchestrator,
        )
    except PipelineError as exc:
        contract, exit_code = error_from_exception(exc)
        raise HTTPException(
            status_code=_HTTP_BY_EXIT.get(exit_code, 500),
            detail=contract.model_dump(mode="json"),
        ) from exc
    except Exception as exc:
        contract, exit_code = error_from_exception(exc)
        raise HTTPException(
            status_code=_HTTP_BY_EXIT.get(exit_code, 500),
            detail=contract.model_dump(mode="json"),
        ) from exc

    return JSONResponse(
        content=result.output.model_dump(mode="json"),
        status_code=_HTTP_BY_EXIT.get(result.exit_code, 200)
        if result.exit_code
        else 200,
    )


@router.post("/jobs", status_code=202)
async def create_pipeline_job(request: PipelineRunRequest):
    """Queue a pipeline run and return without waiting for it."""
    _prune_jobs()
    job_id = f"job_{uuid.uuid4().hex[:16]}"
    job: Dict[str, Any] = {
        "job_id": job_id,
        "status": "queued",
        "created_at": _utc_now(),
        "started_at": None,
        "finished_at": None,
        "query": request.query,
        "mode": request.mode,
        "exit_code": None,
        "output": None,
        "error": None,
    }
    _JOBS[job_id] = job
    task = asyncio.create_task(_run_job(job_id, request))
    _JOB_TASKS[job_id] = task
    return {
        "job_id": job_id,
        "status": "queued",
        "created_at": job["created_at"],
        "poll_url": f"/api/v1/pipeline-v2/jobs/{job_id}",
    }


@router.get("/jobs")
async def list_pipeline_jobs(limit: int = Query(20, ge=1, le=100)):
    jobs: List[Dict[str, Any]] = sorted(
        _JOBS.values(), key=lambda item: item["created_at"], reverse=True
    )
    return {"jobs": [_job_snapshot(job, include_payload=False) for job in jobs[:limit]]}


@router.get("/jobs/{job_id}")
async def get_pipeline_job(job_id: str):
    job = _JOBS.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="pipeline job not found")
    return _job_snapshot(job)


@router.delete("/jobs/{job_id}")
async def cancel_pipeline_job(job_id: str):
    job = _JOBS.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="pipeline job not found")
    if job["status"] in {"completed", "failed", "cancelled"}:
        return _job_snapshot(job)
    task = _JOB_TASKS.get(job_id)
    if task is not None and not task.done():
        task.cancel()
    job["status"] = "cancelled"
    job["finished_at"] = job.get("finished_at") or _utc_now()
    return _job_snapshot(job)


__all__ = ["PipelineRunRequest", "router"]
