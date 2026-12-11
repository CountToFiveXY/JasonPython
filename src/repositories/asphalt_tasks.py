from uuid import UUID, uuid5
from dataclasses import dataclass

from firebase_admin import firestore
from google.cloud.firestore_v1 import Client

from src.schemas.asphalt_tasks import (
    AsphaltSequenceRequest, AsphaltTaskHistoryEntry, AsphaltTaskSnapshot, AsphaltTaskType, RefillResult, RefillStatus,
)


@dataclass(frozen=True)
class AsphaltRun:
    parent_id: UUID
    task_type: AsphaltTaskType
    number: int

    @property
    def task_id(self) -> UUID:
        return uuid5(self.parent_id, str(self.number))


class AsphaltTasks:
    def __init__(self, client: Client):
        self.client = client

    def _document(self, task_id: UUID):
        return self.client.collection("asphalt_tasks").document(str(task_id))

    def _run_document(self, task_id: UUID):
        return self.client.collection("asphalt_task_runs").document(str(task_id))

    @staticmethod
    def _stored_type(value: str) -> AsphaltTaskType:
        if value == "MUTE":
            return AsphaltTaskType.GAME_MODE
        return AsphaltTaskType(value)

    def create(self, task_id: UUID, task_type: AsphaltTaskType, repeat: int | None = None) -> None:
        data = {
            "type": task_type.value,
            "status": RefillStatus.QUEUED.value,
            "created_at": firestore.SERVER_TIMESTAMP,
            "updated_at": firestore.SERVER_TIMESTAMP,
        }
        if repeat is not None:
            data["repeat"] = repeat
        if not task_type.supports_repeat or repeat is None:
            self._document(task_id).create(data)
            return
        data["completed_runs"] = 0
        batch = self.client.batch()
        batch.create(self._document(task_id), data)
        for number in range(1, repeat + 1):
            run = AsphaltRun(task_id, task_type, number)
            batch.create(self._run_document(run.task_id), {
                "parent_id": str(task_id), "number": number, "type": task_type.value,
            })
        batch.commit()

    def create_sequence(self, request: AsphaltSequenceRequest) -> None:
        document = self._document(request.job_id)

        @firestore.transactional
        def create(transaction):
            existing = document.get(transaction=transaction).to_dict()
            if existing is not None:
                if existing.get("expression") != request.expression or existing.get("steps") != request.steps:
                    raise ValueError("This job ID belongs to a different task")
                return
            transaction.create(document, {
                "type": AsphaltTaskType.SEQUENCE.value,
                "status": RefillStatus.QUEUED.value,
                "created_at": firestore.SERVER_TIMESTAMP,
                "updated_at": firestore.SERVER_TIMESTAMP,
                "expression": request.expression,
                "steps": request.steps,
                "total_steps": len(request.steps),
                "completed_steps": 0,
                "sequence_revision": 0,
            })

        create(self.client.transaction())

    @staticmethod
    def _sequence_fields(data: dict) -> dict:
        return {key: data.get(key) for key in ("expression", "total_steps", "completed_steps", "current_step")}

    def get(self, task_id: UUID) -> AsphaltTaskSnapshot | None:
        data = self._document(task_id).get().to_dict()
        if data is None:
            return None
        return AsphaltTaskSnapshot(
            task_id=task_id, type=self._stored_type(data["type"]), status=data["status"],
            error=data.get("error"), repeat=data.get("repeat"), completed_runs=data.get("completed_runs"),
            **self._sequence_fields(data),
        )

    def apply(self, result: RefillResult) -> AsphaltRun | None:
        run_data = self._run_document(result.task_id).get().to_dict()
        if run_data is not None:
            run = AsphaltRun(UUID(run_data["parent_id"]), self._stored_type(run_data["type"]), run_data["number"])
            return self._apply_run(run, result)

        document = self._document(result.task_id)

        @firestore.transactional
        def update(transaction):
            data = document.get(transaction=transaction).to_dict()
            if data is None:
                return
            if data["type"] == AsphaltTaskType.SEQUENCE:
                if data["status"] not in (RefillStatus.QUEUED, RefillStatus.SUBMITTED, RefillStatus.RUNNING):
                    return
                if result.status == RefillStatus.QUEUED:
                    return
                revision = result.sequence_revision
                if revision is None or revision <= data["sequence_revision"]:
                    return
                if result.completed_steps is None or not data["completed_steps"] <= result.completed_steps <= data["total_steps"]:
                    return
                if result.status == RefillStatus.SUCCEEDED and result.completed_steps != data["total_steps"]:
                    return
                transaction.update(document, {
                    "sequence_revision": revision,
                    "completed_steps": result.completed_steps,
                    "current_step": result.current_step,
                    "status": result.status.value,
                    "error": result.error,
                    "updated_at": firestore.SERVER_TIMESTAMP,
                })
                return
            if data["status"] not in (RefillStatus.QUEUED, RefillStatus.RUNNING):
                return
            if "completed_runs" in data and result.status != RefillStatus.FAILED:
                return
            if result.status == RefillStatus.QUEUED or data["status"] == result.status:
                return
            transaction.update(document, {
                "status": result.status.value,
                "error": result.error,
                "updated_at": firestore.SERVER_TIMESTAMP,
            })

        update(self.client.transaction())
        return None

    def _apply_run(self, run: AsphaltRun, result: RefillResult) -> AsphaltRun | None:
        document = self._document(run.parent_id)

        @firestore.transactional
        def update(transaction):
            data = document.get(transaction=transaction).to_dict()
            if data is None or data["status"] not in (RefillStatus.QUEUED, RefillStatus.RUNNING):
                return None

            completed = data["completed_runs"]
            if result.status == RefillStatus.SUCCEEDED and completed == run.number:
                # The previous delivery may have committed before publishing the successor.
                return AsphaltRun(run.parent_id, run.task_type, completed + 1)
            if run.number != completed + 1:
                return None

            status = result.status
            if status == RefillStatus.SUCCEEDED:
                completed += 1
                if completed < data["repeat"]:
                    status = RefillStatus.RUNNING
            elif status not in (RefillStatus.RUNNING, RefillStatus.FAILED, RefillStatus.CANCELLED, RefillStatus.UNKNOWN):
                return None

            transaction.update(document, {
                "completed_runs": completed,
                "status": status.value,
                "error": result.error,
                "updated_at": firestore.SERVER_TIMESTAMP,
            })
            if result.status == RefillStatus.SUCCEEDED and status == RefillStatus.RUNNING:
                return AsphaltRun(run.parent_id, run.task_type, completed + 1)
            return None

        return update(self.client.transaction())

    def recent(self) -> list[AsphaltTaskHistoryEntry]:
        collection = self.client.collection("asphalt_tasks")
        documents = list(collection.order_by("created_at", direction="DESCENDING").limit(10).stream())
        if len(documents) < 10:
            # Existing refill records predate the created_at field.
            documents.extend(
                doc for doc in collection.order_by("updated_at", direction="DESCENDING").limit(20).stream()
                if "created_at" not in doc.to_dict()
            )
        entries = []
        for doc in documents:
            data = doc.to_dict()
            entries.append(AsphaltTaskHistoryEntry(
                task_id=UUID(doc.id), type=self._stored_type(data["type"]), status=data["status"],
                error=data.get("error"), repeat=data.get("repeat"), completed_runs=data.get("completed_runs"),
                requested_at=data.get("created_at") or doc.create_time,
                **self._sequence_fields(data),
            ))
        return sorted(entries, key=lambda entry: entry.requested_at, reverse=True)[:10]
