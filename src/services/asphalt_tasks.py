"""Publish remote Asphalt tasks to Google Cloud Pub/Sub."""

import asyncio
import json
import logging
from dataclasses import dataclass
from uuid import UUID, uuid4

from google.api_core.exceptions import GoogleAPICallError
from google.cloud import pubsub_v1

from src.schemas.asphalt_tasks import AsphaltTaskType, RefillResult, RefillStatus
from src.repositories.asphalt_tasks import AsphaltTasks


ASPHALT_TASKS_TOPIC = "asphalt_task_requests"
WINDOWS_OPERATIONS_TOPIC = "windows_operations"
PUBLISH_TIMEOUT_SECONDS = 10
logger = logging.getLogger(__name__)


class AsphaltTaskPublishError(RuntimeError):
    """The task could not be accepted by Pub/Sub."""


@dataclass(frozen=True)
class PublishedAsphaltTask:
    type: AsphaltTaskType
    repeat: int | None
    topic: str
    message_id: str
    task_id: UUID | None


class AsphaltTaskService:
    def __init__(
        self,
        publisher: pubsub_v1.PublisherClient,
        project_id: str,
        tasks: AsphaltTasks,
    ) -> None:
        self._publisher = publisher
        self._topic = publisher.topic_path(project_id, ASPHALT_TASKS_TOPIC)
        self._windows_operations_topic = publisher.topic_path(project_id, WINDOWS_OPERATIONS_TOPIC)
        self._tasks = tasks

    async def publish(
        self,
        task_type: AsphaltTaskType,
        repeat: int | None = None,
        *,
        track_completion: bool = False,
    ) -> PublishedAsphaltTask:
        command_type = AsphaltTaskType.GAME_MODE if task_type is AsphaltTaskType.MUTE else task_type
        payload: dict[str, str | int] = {"type": command_type.value}
        task_id = uuid4()
        if task_type.supports_repeat:
            repeat = 8 if repeat is None else repeat
            if not 1 <= repeat <= 99:
                raise ValueError("repeat must be between 1 and 99")
            payload["repeat"] = repeat
        elif repeat is not None:
            raise ValueError("repeat is only supported for REFILL_ADS and EVENT")

        data = json.dumps(
            payload,
            separators=(",", ":"),
        ).encode("utf-8")

        try:
            await asyncio.to_thread(self._tasks.create, task_id, command_type, repeat)
        except GoogleAPICallError as exc:
            raise AsphaltTaskPublishError("Could not record the task. The task was not sent.") from exc

        tracked = track_completion or task_type in (
            AsphaltTaskType.REFILL_ADS, AsphaltTaskType.PACKS, AsphaltTaskType.START_GAME, AsphaltTaskType.WINDOW
        )
        attributes = {"task_id": str(task_id)} if tracked else {}
        topic = self._windows_operations_topic if command_type is AsphaltTaskType.GAME_MODE else self._topic
        try:
            future = self._publisher.publish(topic, data, **attributes)
            message_id = await asyncio.to_thread(
                future.result,
                timeout=PUBLISH_TIMEOUT_SECONDS,
            )
        except TimeoutError as exc:
            if not tracked:
                await self._save_status(task_id, RefillStatus.UNKNOWN)
            if tracked:
                raise AsphaltTaskPublishError(
                    f"Could not confirm whether the task was queued. Check task {task_id} before retrying."
                ) from exc
            raise AsphaltTaskPublishError("Could not confirm whether the Asphalt task was queued.") from exc
        except GoogleAPICallError as exc:
            await self._save_status(task_id, RefillStatus.FAILED)
            raise AsphaltTaskPublishError(
                "Pub/Sub is unavailable. The Asphalt task was not sent."
            ) from exc

        if not tracked:
            await self._save_status(task_id, RefillStatus.SUBMITTED)

        return PublishedAsphaltTask(
            type=task_type,
            repeat=repeat,
            topic=topic,
            message_id=message_id,
            task_id=task_id if tracked else None,
        )

    async def _save_status(self, task_id: UUID, status: RefillStatus) -> None:
        try:
            await asyncio.to_thread(self._tasks.apply, RefillResult(task_id=task_id, status=status))
        except GoogleAPICallError:
            logger.exception("Could not save task status for %s", task_id)
