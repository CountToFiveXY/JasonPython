"""Endpoints that send Asphalt tasks and expose refill status."""

import asyncio
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response, status
from google.api_core.exceptions import AlreadyExists, GoogleAPICallError
from google.cloud.firestore_v1 import Client

from src.dependencies import get_asphalt_task_service
from src.infrastructure.clients import get_firestore
from src.repositories.asphalt_tasks import AsphaltTasks, JobPresetLimitReached
from src.schemas.asphalt_tasks import (
    AsphaltJobPreset,
    AsphaltJobPresetCreate,
    AsphaltJobPresetDelete,
    AsphaltRunTiming,
    AsphaltSequenceRequest,
    AsphaltSequenceResponse,
    AsphaltTaskRequest,
    AsphaltTaskHistoryEntry,
    AsphaltTaskResponse,
    AsphaltTaskSnapshot,
)
from src.services.asphalt_tasks import AsphaltTaskPublishError, AsphaltTaskService


router = APIRouter(prefix="/v1/asphalt-tasks", tags=["Asphalt Tasks"])


@router.post(
    "",
    response_model=AsphaltTaskResponse,
    status_code=status.HTTP_202_ACCEPTED,
    response_model_exclude_none=True,
)
async def publish_task(
    request: AsphaltTaskRequest,
    service: AsphaltTaskService = Depends(get_asphalt_task_service),
) -> AsphaltTaskResponse:
    try:
        published = await service.publish(request.type, request.repeat)
    except AsphaltTaskPublishError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

    return AsphaltTaskResponse(
        type=published.type,
        repeat=published.repeat,
        topic=published.topic,
        message_id=published.message_id,
        task_id=published.task_id,
    )


@router.post("/sequences", status_code=status.HTTP_202_ACCEPTED)
async def publish_sequence(
    request: AsphaltSequenceRequest,
    service: AsphaltTaskService = Depends(get_asphalt_task_service),
) -> AsphaltSequenceResponse:
    try:
        await service.publish_sequence(request)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except AsphaltTaskPublishError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return AsphaltSequenceResponse(task_id=request.job_id)


@router.get("", response_model_exclude_none=True)
async def recent_tasks(client: Client = Depends(get_firestore)) -> list[AsphaltTaskHistoryEntry]:
    try:
        return await asyncio.to_thread(AsphaltTasks(client).recent)
    except GoogleAPICallError as exc:
        raise HTTPException(status_code=503, detail="Task history is unavailable.") from exc


@router.get("/presets")
async def job_presets(client: Client = Depends(get_firestore)) -> list[AsphaltJobPreset]:
    try:
        return await asyncio.to_thread(AsphaltTasks(client).presets)
    except GoogleAPICallError as exc:
        raise HTTPException(status_code=503, detail="Saved jobs are unavailable.") from exc


@router.post("/presets", status_code=status.HTTP_201_CREATED)
async def save_job_preset(
    preset: AsphaltJobPresetCreate, client: Client = Depends(get_firestore)
) -> AsphaltJobPreset:
    try:
        await asyncio.to_thread(AsphaltTasks(client).create_preset, preset)
    except AlreadyExists as exc:
        raise HTTPException(status_code=409, detail="A saved job already uses that name.") from exc
    except JobPresetLimitReached as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except GoogleAPICallError as exc:
        raise HTTPException(status_code=503, detail="Could not save the job.") from exc
    return preset


@router.delete("/presets", status_code=status.HTTP_204_NO_CONTENT)
async def delete_job_preset(
    request: AsphaltJobPresetDelete, client: Client = Depends(get_firestore)
) -> Response:
    try:
        await asyncio.to_thread(AsphaltTasks(client).delete_preset, request.name)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except GoogleAPICallError as exc:
        raise HTTPException(status_code=503, detail="Could not delete the saved job.") from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/{task_id}", response_model_exclude_none=True)
async def refill_status(
    task_id: UUID, client: Client = Depends(get_firestore)
) -> AsphaltTaskSnapshot:
    try:
        result = await asyncio.to_thread(AsphaltTasks(client).get, task_id)
    except GoogleAPICallError as exc:
        raise HTTPException(status_code=503, detail="Refill status is unavailable.") from exc
    if result is None:
        raise HTTPException(status_code=404, detail="Refill task not found.")
    return result


@router.get("/{task_id}/runs", response_model_exclude_none=True)
async def run_timings(task_id: UUID, client: Client = Depends(get_firestore)) -> list[AsphaltRunTiming]:
    try:
        result = await asyncio.to_thread(AsphaltTasks(client).run_timings, task_id)
    except GoogleAPICallError as exc:
        raise HTTPException(status_code=503, detail="Run times are unavailable.") from exc
    if result is None:
        raise HTTPException(status_code=404, detail="Asphalt task not found.")
    return result
