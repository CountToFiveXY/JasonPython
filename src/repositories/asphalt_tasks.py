from uuid import UUID, uuid5
from dataclasses import dataclass, replace
from hashlib import sha256
from datetime import datetime, timedelta, timezone

from firebase_admin import firestore
from google.api_core.exceptions import AlreadyExists
from google.cloud.firestore_v1 import Client, FieldFilter

from src.schemas.asphalt_tasks import (
    BUILT_IN_JOB_PRESETS, AsphaltJobPreset, AsphaltRunTiming, AsphaltSequenceRequest, AsphaltTaskHistoryEntry, AsphaltTaskSnapshot, AsphaltTaskType, RefillResult, RefillStatus,
)


MAX_CUSTOM_JOB_PRESETS = 8
TASK_RETENTION = timedelta(days=1)
TASK_HISTORY_LIMIT = 8


class JobPresetLimitReached(ValueError):
    pass


@dataclass(frozen=True)
class AsphaltRun:
    parent_id: UUID
    task_type: AsphaltTaskType
    number: int

    legacy: bool = False

    @property
    def run_id(self) -> str:
        if self.legacy:
            return str(uuid5(self.parent_id, str(self.number)))
        return f"{self.parent_id}-r{self.number}"


class AsphaltTasks:
    def __init__(self, client: Client):
        self.client = client

    def _document(self, task_id: UUID):
        return self.client.collection("asphalt_tasks").document(str(task_id))

    def _run_document(self, run_id: str):
        return self.client.collection("asphalt_task_runs").document(run_id)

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
            "expires_at": datetime.now(timezone.utc) + TASK_RETENTION,
            "updated_at": firestore.SERVER_TIMESTAMP,
        }
        if repeat is not None:
            data["repeat"] = repeat
        if not task_type.supports_repeat or repeat is None:
            self._document(task_id).create(data)
            return
        data["completed_runs"] = 0
        data["readable_run_ids"] = True
        batch = self.client.batch()
        batch.create(self._document(task_id), data)
        for number in range(1, repeat + 1):
            run = AsphaltRun(task_id, task_type, number)
            batch.create(self._run_document(run.run_id), {
                "parent_id": str(task_id), "number": number, "type": task_type.value,
                "expires_at": data["expires_at"],
            })
        batch.commit()

    @staticmethod
    def _preset_key(name: str) -> str:
        return sha256(name.casefold().encode("utf-8")).hexdigest()

    def create_preset(self, preset: AsphaltJobPreset) -> None:
        collection = self.client.collection("asphalt_job_presets")
        document = collection.document(self._preset_key(preset.name))
        guard = self.client.collection("asphalt_settings").document("job_presets")

        @firestore.transactional
        def create(transaction):
            # Every save reads and writes the same document to serialize concurrent saves.
            guard.get(transaction=transaction)
            if document.get(transaction=transaction).exists:
                raise AlreadyExists("A saved job already uses that name.")
            existing = list(collection.limit(MAX_CUSTOM_JOB_PRESETS).stream(transaction=transaction))
            if len(existing) >= MAX_CUSTOM_JOB_PRESETS:
                raise JobPresetLimitReached("At most 8 shared job presets can be saved.")
            transaction.create(document, preset.model_dump())
            transaction.set(guard, {"updated_at": firestore.SERVER_TIMESTAMP}, merge=True)

        create(self.client.transaction())

    def delete_preset(self, name: str) -> None:
        if any(name.casefold() == preset.name.casefold() for preset in BUILT_IN_JOB_PRESETS):
            settings = self.client.collection("asphalt_settings").document("job_presets")
            settings.set({"deleted_built_ins": firestore.ArrayUnion([name.casefold()])}, merge=True)
            return
        self.client.collection("asphalt_job_presets").document(self._preset_key(name)).delete()

    def presets(self) -> list[AsphaltJobPreset]:
        settings = self.client.collection("asphalt_settings").document("job_presets").get().to_dict() or {}
        deleted_built_ins = set(settings.get("deleted_built_ins", []))
        documents = self.client.collection("asphalt_job_presets").order_by("name").stream()
        return [
            *(preset for preset in BUILT_IN_JOB_PRESETS if preset.name.casefold() not in deleted_built_ins),
            *(AsphaltJobPreset.model_validate(document.to_dict()) for document in documents),
        ]

    def create_sequence(self, request: AsphaltSequenceRequest) -> None:
        document = self._document(request.job_id)

        @firestore.transactional
        def create(transaction):
            existing = document.get(transaction=transaction).to_dict()
            if existing is not None:
                if (
                    existing.get("type") != AsphaltTaskType.JOB
                    or existing.get("expression") != request.expression
                    or existing.get("steps") != request.steps
                ):
                    raise ValueError("This job ID belongs to a different task")
                return
            transaction.create(document, {
                "type": AsphaltTaskType.JOB.value,
                "status": RefillStatus.QUEUED.value,
                "created_at": firestore.SERVER_TIMESTAMP,
                "expires_at": datetime.now(timezone.utc) + TASK_RETENTION,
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
        return {key: data.get(key) for key in ("expression", "total_steps", "completed_steps", "current_step", "wait_until")}

    def get(self, task_id: UUID) -> AsphaltTaskSnapshot | None:
        data = self._document(task_id).get().to_dict()
        if data is None:
            return None
        try:
            task_type = self._stored_type(data["type"])
        except ValueError:
            return None
        return AsphaltTaskSnapshot(
            task_id=task_id, type=task_type, status=data["status"],
            error=data.get("error"), repeat=data.get("repeat"), completed_runs=data.get("completed_runs"),
            **self._sequence_fields(data),
        )

    def run_timings(self, task_id: UUID) -> list[AsphaltRunTiming] | None:
        data = self._document(task_id).get().to_dict()
        if data is None:
            return None
        if data["type"] not in (AsphaltTaskType.EVENT, AsphaltTaskType.REFILL_ADS):
            return []
        task_type = self._stored_type(data["type"])
        if "completed_runs" not in data:
            return []

        runs = [AsphaltRun(task_id, task_type, number, legacy=not data.get("readable_run_ids"))
                for number in range(1, data["repeat"] + 1)]
        documents = self.client.get_all([self._run_document(run.run_id) for run in runs])
        timings = {document.id: document.to_dict() or {} for document in documents}
        return [
            AsphaltRunTiming(
                run_id=run.run_id, number=run.number,
                start_time=timings.get(run.run_id, {}).get("start_time"),
                finish_time=timings.get(run.run_id, {}).get("finish_time"),
            )
            for run in runs
        ]

    def apply(self, result: RefillResult) -> AsphaltRun | None:
        wire_id = result.run_id or str(result.task_id)
        run_data = self._run_document(wire_id).get().to_dict()
        if run_data is not None:
            parent = UUID(run_data["parent_id"])
            if result.run_id is not None and parent != result.task_id:
                return None
            run = AsphaltRun(parent, self._stored_type(run_data["type"]), run_data["number"],
                             legacy=result.run_id is None)
            if wire_id == run.run_id:
                return self._apply_run(run, result)
            return None
        if result.run_id is not None:
            return None

        document = self._document(result.task_id)

        @firestore.transactional
        def update(transaction):
            data = document.get(transaction=transaction).to_dict()
            if data is None:
                return
            try:
                task_type = self._stored_type(data["type"])
            except ValueError:
                return
            if task_type == AsphaltTaskType.JOB:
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
                    "wait_until": result.wait_until if result.status == RefillStatus.RUNNING else None,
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

        run_document = self._run_document(run.run_id)
        time_fields = {
            key: value for key, value in (
                ("start_time", result.start_time), ("finish_time", result.finish_time)
            ) if value is not None
        }

        @firestore.transactional
        def update(transaction):
            data = document.get(transaction=transaction).to_dict()
            if data is None or (
                data.get("expires_at") is not None
                and data["expires_at"] <= datetime.now(timezone.utc)
            ):
                return None
            if time_fields:
                recorded = run_document.get(transaction=transaction).to_dict() or {}
                missing = {key: value for key, value in time_fields.items() if key not in recorded}
                if missing:
                    if data.get("expires_at") is not None:
                        missing["expires_at"] = data["expires_at"]
                    transaction.set(run_document, missing, merge=True)
            if data["status"] not in (RefillStatus.QUEUED, RefillStatus.RUNNING):
                return None

            completed = data["completed_runs"]
            if result.status == RefillStatus.SUCCEEDED and completed == run.number:
                # The previous delivery may have committed before publishing the successor.
                return replace(run, number=completed + 1)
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
                return replace(run, number=completed + 1)
            return None

        return update(self.client.transaction())

    def recent(self) -> list[AsphaltTaskHistoryEntry]:
        collection = self.client.collection("asphalt_tasks")
        cutoff = datetime.now(timezone.utc) - TASK_RETENTION
        documents = (
            collection.where(filter=FieldFilter("created_at", ">", cutoff))
            .order_by("created_at", direction="DESCENDING")
            .limit(TASK_HISTORY_LIMIT)
            .stream()
        )
        entries = []
        for doc in documents:
            data = doc.to_dict()
            try:
                task_type = self._stored_type(data["type"])
            except ValueError:
                continue
            entries.append(AsphaltTaskHistoryEntry(
                task_id=UUID(doc.id), type=task_type, status=data["status"],
                error=data.get("error"), repeat=data.get("repeat"), completed_runs=data.get("completed_runs"),
                requested_at=data["created_at"],
                **self._sequence_fields(data),
            ))
        return entries
