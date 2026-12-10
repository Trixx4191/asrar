"""Routes: /routines — saved prompts Asrār runs on a schedule or by web trigger."""

from fastapi import APIRouter, Body, Depends, HTTPException, Request

from api.routes.connections import desktop_client
from core import routines

router = APIRouter()
app_only = [Depends(desktop_client)]


def _fail(exc: routines.RoutineError):
    raise HTTPException(400, str(exc))


@router.get("", dependencies=app_only)
async def list_routines():
    return {"routines": [routines.public(item) for item in routines.all_routines()]}


@router.post("", dependencies=app_only)
async def create_routine(data: dict = Body(...)):
    try:
        return routines.public(routines.create(data))
    except routines.RoutineError as exc:
        _fail(exc)


@router.get("/activity", dependencies=app_only)
async def activity(since: int = 0):
    """Runs in progress, and runs that finished after run id ``since`` (for alerts)."""
    return {"active": routines.active_runs(), "recent": routines.recent_runs(since)}


@router.patch("/{routine_id}", dependencies=app_only)
async def update_routine(routine_id: str, data: dict = Body(...)):
    try:
        return routines.public(routines.update(routine_id, data))
    except routines.RoutineError as exc:
        _fail(exc)


@router.delete("/{routine_id}", dependencies=app_only)
async def delete_routine(routine_id: str):
    if not await routines.delete(routine_id):
        raise HTTPException(404, "No such routine")
    return {"success": True}


@router.post("/{routine_id}/run", dependencies=app_only)
async def run_routine(routine_id: str):
    try:
        return await routines.start(routine_id, "manual")
    except routines.RoutineError as exc:
        _fail(exc)


@router.post("/{routine_id}/stop", dependencies=app_only)
async def stop_routine(routine_id: str):
    return {"stopped": await routines.stop(routine_id)}


@router.post("/{routine_id}/rotate-token", dependencies=app_only)
async def rotate(routine_id: str):
    try:
        return routines.public(routines.rotate_token(routine_id))
    except routines.RoutineError as exc:
        _fail(exc)


@router.get("/{routine_id}/runs", dependencies=app_only)
async def routine_runs(routine_id: str, limit: int = 20):
    return {"runs": routines.runs(routine_id, limit)}


@router.post("/hook/{token}")
async def web_trigger(token: str, request: Request):
    """Start a routine from another program (n8n, a script, a cron job).

    The secret path is the credential; Asrār only answers on this computer.
    An optional JSON body {"input": "..."} is passed to the run."""
    routine = routines.by_token(token)
    if not routine:
        raise HTTPException(404, "Not found")
    if not routine["enabled"]:
        raise HTTPException(409, "This routine is turned off")
    trigger_input = None
    body = await request.body()
    if body:
        if len(body) > 100_000:
            raise HTTPException(413, "The input is too large")
        try:
            data = await request.json()
            trigger_input = str(data.get("input")) if isinstance(data, dict) and data.get("input") is not None else None
        except ValueError:
            trigger_input = body.decode(errors="replace")
    try:
        return await routines.start(routine["id"], "webhook", trigger_input)
    except routines.RoutineError as exc:
        raise HTTPException(409, str(exc))
