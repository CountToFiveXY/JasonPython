import json
import unittest
from concurrent.futures import Future
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock, patch
from uuid import uuid4

from fastapi import HTTPException
from google.api_core.exceptions import ServiceUnavailable
from pydantic import ValidationError

from src.routers.asphalt_tasks import delete_job_preset, job_presets, publish_task, save_job_preset
from src.messaging.refill_results import SUBSCRIPTION, consume_results
from src.repositories.asphalt_tasks import AsphaltRun, AsphaltTasks
from src.schemas.asphalt_tasks import AsphaltJobPresetCreate, AsphaltJobPresetDelete, AsphaltSequenceRequest, AsphaltTaskRequest, AsphaltTaskType, RefillResult, RefillStatus
from src.services.asphalt_tasks import (
    AsphaltTaskService,
)


class FakePublisher:
    def __init__(self, error=None) -> None:
        self.calls = []
        self.error = error
        self.attributes = []

    @staticmethod
    def topic_path(project_id, topic_id):
        return f"projects/{project_id}/topics/{topic_id}"

    def publish(self, topic, data, **attributes):
        self.calls.append((topic, data))
        self.attributes.append(attributes)
        future = Future()
        if self.error is None:
            future.set_result("message-123")
        else:
            future.set_exception(self.error)
        return future


class AsphaltTaskTests(unittest.IsolatedAsyncioTestCase):
    def service(self, publisher):
        return AsphaltTaskService(publisher, "jasonapp-xm0830", Mock())

    def test_stores_and_reads_task_type_in_shared_collection(self):
        client = Mock()
        collection = client.collection.return_value
        document = collection.document.return_value
        task_id = uuid4()
        tasks = AsphaltTasks(client)

        tasks.create(task_id, AsphaltTaskType.REFILL_ADS, 2)

        writes = client.batch.return_value.create.call_args_list
        data = writes[0].args[1]
        self.assertEqual([write.args[1]["number"] for write in writes[1:]], [1, 2])
        client.batch.return_value.commit.assert_called_once()
        self.assertAlmostEqual(
            (data["expires_at"] - datetime.now(timezone.utc)).total_seconds(),
            timedelta(days=1).total_seconds(),
            delta=1,
        )
        self.assertTrue(all(write.args[1]["expires_at"] == data["expires_at"] for write in writes[1:]))
        self.assertEqual(data["completed_runs"], 0)
        self.assertEqual(data["type"], "REFILL_ADS")
        self.assertEqual(data["status"], "QUEUED")
        self.assertEqual(data["repeat"], 2)

        document.get.return_value.to_dict.return_value = data
        result = tasks.get(task_id)
        self.assertEqual(result.type, AsphaltTaskType.REFILL_ADS)
        self.assertEqual(result.status, RefillStatus.QUEUED)

    def test_recent_tasks_use_one_query_for_at_most_eight_rows_in_the_last_day(self):
        client = Mock()
        collection = client.collection.return_value
        now = datetime.now(timezone.utc)
        newer = Mock(id=str(uuid4()))
        newer.to_dict.return_value = {"type": "MUTE", "status": "SUBMITTED", "created_at": now}
        retired_job = Mock(id=str(uuid4()))
        retired_job.to_dict.return_value = {"type": "SEQUENCE", "status": "RUNNING", "created_at": now}
        filtered = collection.where.return_value
        ordered = filtered.order_by.return_value
        ordered.limit.return_value.stream.return_value = [retired_job, newer]

        rows = AsphaltTasks(client).recent()

        self.assertEqual([str(row.task_id) for row in rows], [newer.id])
        self.assertEqual(rows[0].status, RefillStatus.SUBMITTED)
        collection.where.assert_called_once()
        cutoff = collection.where.call_args.kwargs["filter"]
        self.assertEqual((cutoff.field_path, cutoff.op_string), ("created_at", ">"))
        self.assertAlmostEqual((now - cutoff.value).total_seconds(), 86400, delta=1)
        filtered.order_by.assert_called_once_with("created_at", direction="DESCENDING")
        ordered.limit.assert_called_once_with(8)
        collection.order_by.assert_not_called()

    def test_consumer_acknowledges_only_after_storing_result(self):
        subscriber, tasks = Mock(), Mock()
        service = Mock()
        consume_results(subscriber, tasks, service)
        self.assertEqual(subscriber.subscribe.call_args.args, (SUBSCRIPTION,))
        callback = subscriber.subscribe.call_args.kwargs["callback"]
        task_id = uuid4()
        payload = json.dumps({"task_id": str(task_id), "status": "SUCCEEDED"}).encode()
        message = Mock(data=payload)

        def store(result):
            message.ack.assert_not_called()
            self.assertEqual(result.task_id, task_id)
            self.assertEqual(result.status, RefillStatus.SUCCEEDED)

        tasks.apply.side_effect = store
        callback(message)
        message.ack.assert_called_once()

        retry = Mock(data=payload)
        tasks.apply.side_effect = ServiceUnavailable("offline")
        with self.assertLogs("src.messaging.refill_results", level="ERROR"):
            callback(retry)
        retry.ack.assert_not_called()
        retry.nack.assert_called_once()

    def test_repeated_task_counts_only_current_run_and_stops_on_failure(self):
        for terminal in (RefillStatus.SUCCEEDED, RefillStatus.FAILED, RefillStatus.CANCELLED):
            with self.subTest(terminal=terminal), patch(
                "src.repositories.asphalt_tasks.firestore.transactional", lambda fn: fn
            ):
                client = Mock()
                tasks = AsphaltTasks(client)
                parent = uuid4()
                first = AsphaltRun(parent, AsphaltTaskType.EVENT, 1)
                second = AsphaltRun(parent, AsphaltTaskType.EVENT, 2)
                data = {"status": "QUEUED", "completed_runs": 0, "repeat": 2}
                parent_doc = client.collection.return_value.document.return_value
                parent_doc.get.return_value.to_dict.return_value = data
                update = client.transaction.return_value.update
                update.side_effect = lambda _, fields: data.update(fields)

                def apply(run, status):
                    return tasks._apply_run(run, RefillResult(task_id=run.parent_id, run_id=run.run_id, status=status))

                self.assertIsNone(apply(second, RefillStatus.SUCCEEDED))
                self.assertEqual(apply(first, RefillStatus.SUCCEEDED), second)
                self.assertEqual(apply(first, RefillStatus.SUCCEEDED), second)
                self.assertEqual(data["completed_runs"], 1)
                self.assertEqual(data["status"], "RUNNING")
                update.assert_called_once()
                self.assertIsNone(apply(second, terminal))
                self.assertEqual(data["completed_runs"], 2 if terminal == RefillStatus.SUCCEEDED else 1)
                self.assertEqual(data["status"], terminal.value)
                self.assertIsNone(apply(second, RefillStatus.SUCCEEDED))
                self.assertEqual(update.call_count, 2)

    def test_run_timestamps_survive_out_of_order_and_duplicate_results(self):
        client = Mock()
        tasks = AsphaltTasks(client)
        run = AsphaltRun(uuid4(), AsphaltTaskType.REFILL_ADS, 1)
        parent, child = Mock(), Mock()
        client.collection.side_effect = lambda name: Mock(
            **{"document.return_value": parent if name == "asphalt_tasks" else child}
        )
        batch = {"type": "REFILL_ADS", "status": "RUNNING", "repeat": 1,
                 "completed_runs": 0, "readable_run_ids": True}
        timing = {"parent_id": str(run.parent_id), "type": "REFILL_ADS", "number": 1}
        parent.get.return_value.to_dict.return_value = batch
        child.get.return_value.to_dict.return_value = timing
        client.transaction.return_value.update.side_effect = lambda _, fields: batch.update(fields)
        client.transaction.return_value.set.side_effect = lambda _, fields, **kwargs: timing.update(fields)
        start = datetime.now(timezone.utc)
        finish = start + timedelta(seconds=12)

        with patch("src.repositories.asphalt_tasks.firestore.transactional", lambda fn: fn):
            tasks.apply(RefillResult(task_id=run.parent_id, run_id=run.run_id, status="SUCCEEDED", finish_time=finish))
            tasks.apply(RefillResult(task_id=run.parent_id, run_id=run.run_id, status="RUNNING", start_time=start))
            tasks.apply(RefillResult(
                task_id=run.parent_id, run_id=run.run_id, status="RUNNING", start_time=start + timedelta(seconds=1)
            ))

        client.get_all.return_value = [Mock(id=run.run_id, **{"to_dict.return_value": timing})]
        (row,) = tasks.run_timings(run.parent_id)
        self.assertEqual(row.run_id, f"{run.parent_id}-r1")
        self.assertEqual(row.start_time, start)
        self.assertEqual(row.finish_time, finish)
        self.assertEqual(batch["status"], "SUCCEEDED")
        self.assertEqual(batch["completed_runs"], 1)

    def test_legacy_run_progress_keeps_uuid_for_next_dispatch(self):
        tasks = AsphaltTasks(Mock())
        run = AsphaltRun(uuid4(), AsphaltTaskType.EVENT, 1, legacy=True)
        lookup = tasks.client.collection.return_value.document.return_value
        lookup.get.return_value.to_dict.return_value = {
            "parent_id": str(run.parent_id), "type": "EVENT", "number": 1,
            "status": "RUNNING", "completed_runs": 0, "repeat": 2,
        }
        result = RefillResult(task_id=run.run_id, status="SUCCEEDED")
        with patch("src.repositories.asphalt_tasks.firestore.transactional", lambda fn: fn):
            next_run = tasks.apply(result)
        self.assertEqual(next_run, AsphaltRun(run.parent_id, AsphaltTaskType.EVENT, 2, legacy=True))
        self.assertNotIn("r", next_run.run_id)

    def test_result_redelivery_retries_dispatch_before_ack(self):
        subscriber, tasks, service = Mock(), Mock(), Mock()
        consume_results(subscriber, tasks, service)
        callback = subscriber.subscribe.call_args.kwargs["callback"]
        run = AsphaltRun(uuid4(), AsphaltTaskType.EVENT, 2)
        tasks.apply.return_value = run
        payload = RefillResult(task_id=uuid4(), status="SUCCEEDED").model_dump_json()
        first, retry = Mock(data=payload), Mock(data=payload)
        service.publish_run.return_value.result.side_effect = [TimeoutError(), "published"]

        with self.assertLogs("src.messaging.refill_results", level="ERROR"):
            callback(first)
        first.ack.assert_not_called()
        first.nack.assert_called_once()
        callback(retry)
        retry.ack.assert_called_once()
        self.assertEqual([call.args for call in service.publish_run.call_args_list], [(run,), (run,)])

    async def test_shared_presets_save_and_list_the_same_plan(self):
        client = Mock()
        collection = client.collection.return_value
        settings = Mock()
        settings.get.return_value.to_dict.return_value = {}
        settings.set.side_effect = lambda data, **kwargs: settings.get.return_value.to_dict.return_value.update(
            deleted_built_ins=data["deleted_built_ins"].values
        )
        client.collection.side_effect = lambda name: Mock(document=Mock(return_value=settings)) if name == "asphalt_settings" else collection
        documents = {}
        collection.document.side_effect = lambda key: Mock(
            id=key, **{
                "get.return_value": Mock(exists=key in documents),
                "delete.side_effect": lambda: documents.pop(key, None),
            }
        )
        client.transaction.return_value.create.side_effect = lambda doc, data: documents.update({doc.id: data})
        collection.limit.return_value.stream.side_effect = lambda **kwargs: iter(documents)

        collection.order_by.return_value.stream.side_effect = lambda: [
            Mock(**{"to_dict.return_value": data}) for data in documents.values()
        ]
        preset = AsphaltJobPresetCreate(
            name=" Normal Run ", expression="ad + event x 3",
            steps=["REFILL_ADS", "EVENT", "EVENT", "EVENT"],
        )

        with patch("src.repositories.asphalt_tasks.firestore.transactional", lambda fn: fn):
            self.assertEqual(await save_job_preset(preset, client), preset)
        self.assertEqual(preset.name, "NORMAL RUN")
        presets = await job_presets(client)
        self.assertEqual([entry.name for entry in presets], ["RESET", "REFILL", "NORMAL RUN"])
        self.assertEqual(presets[0].steps, ["RESET", 100, "WINDOW"])
        self.assertEqual(presets[1].steps, ["START_GAME", *["REFILL_ADS"] * 8, "CLOSE_GAME"])
        self.assertEqual(presets[2].model_dump(), preset.model_dump())
        with patch("src.repositories.asphalt_tasks.firestore.transactional", lambda fn: fn):
            with self.assertRaises(HTTPException) as duplicate:
                await save_job_preset(preset.model_copy(update={"name": "normal run"}), client)
            self.assertEqual(duplicate.exception.status_code, 409)
            self.assertEqual(await job_presets(client), presets)
            for number in range(2, 9):
                await save_job_preset(preset.model_copy(update={"name": f"Run {number}"}), client)
            with self.assertRaises(HTTPException) as limit:
                await save_job_preset(preset.model_copy(update={"name": "Run 9"}), client)
            self.assertEqual(limit.exception.status_code, 409)
            self.assertEqual(len(await job_presets(client)), 10)
            self.assertEqual((await delete_job_preset(AsphaltJobPresetDelete(name="normal run"), client)).status_code, 204)
            await save_job_preset(preset.model_copy(update={"name": "Run 9"}), client)
            self.assertEqual(len(await job_presets(client)), 10)
            self.assertEqual((await delete_job_preset(AsphaltJobPresetDelete(name="reset"), client)).status_code, 204)
            remaining = await job_presets(client)
            self.assertEqual(len(remaining), 9)
            self.assertEqual(remaining[0].name, "REFILL")
            self.assertNotIn("RESET", [entry.name for entry in remaining])

    def test_presets_use_job_validation_and_reserve_builtin_names(self):
        for name, steps in (("reset", ["RESET"]), ("Normal Run", [86400, 1])):
            with self.subTest(name=name), self.assertRaises(ValidationError):
                AsphaltJobPresetCreate(name=name, expression="reset", steps=steps)

    async def test_publishes_entire_sequence_once_with_stable_job_id(self):
        publisher, tasks = FakePublisher(), Mock()
        service = AsphaltTaskService(publisher, "jasonapp-xm0830", tasks)
        job = AsphaltSequenceRequest(
            job_id=uuid4(), expression="event + wait90 + route", steps=["EVENT", 90, "ROUTE"]
        )
        await service.publish_sequence(job)
        tasks.create_sequence.assert_called_once_with(job)
        self.assertEqual(publisher.attributes, [{"task_id": str(job.job_id), "job_kind": "job"}])
        self.assertEqual(json.loads(publisher.calls[0][1]), {"type": "JOB", "steps": ["EVENT", 90, "ROUTE"]})

    def test_sequence_result_is_monotonic_and_terminal(self):
        client = Mock()
        tasks = AsphaltTasks(client)
        task_id = uuid4()
        data = {"type": "JOB", "status": "QUEUED", "sequence_revision": 0,
                "completed_steps": 0, "total_steps": 3}

        def get_collection(name):
            collection = Mock()
            if name == "asphalt_tasks":
                collection.document.return_value.get.return_value.to_dict.return_value = data
            else:
                collection.document.return_value.get.return_value.to_dict.return_value = None
            return collection

        client.collection.side_effect = get_collection
        client.transaction.return_value.update.side_effect = lambda _, fields: data.update(fields)

        def apply(revision, completed, status, wait_until=None):
            return tasks.apply(RefillResult(
                task_id=task_id, status=status, sequence_revision=revision, completed_steps=completed,
                wait_until=wait_until
            ))

        with patch("src.repositories.asphalt_tasks.firestore.transactional", lambda fn: fn):
            deadline = datetime.now(timezone.utc) + timedelta(seconds=90)
            self.assertIsNone(apply(3, 2, "RUNNING", deadline))
            apply(2, 0, "SUBMITTED")
            self.assertEqual(data["wait_until"], deadline)
            self.assertEqual(data["completed_steps"], 2)
            apply(4, 2, "SUCCEEDED")
            self.assertEqual(data["status"], "RUNNING")
            apply(5, 3, "SUCCEEDED")
            apply(6, 3, "RUNNING")
            self.assertEqual(data["status"], "SUCCEEDED")
            self.assertEqual(data["completed_steps"], 3)
            self.assertIsNone(data["wait_until"])

    async def test_publishes_reset_with_one_field(self) -> None:
        publisher = FakePublisher()
        response = await publish_task(
            AsphaltTaskRequest(type="RESET"),
            self.service(publisher),
        )

        self.assertEqual(response.type, AsphaltTaskType.RESET)
        self.assertIsNotNone(response.task_id)
        self.assertEqual(publisher.attributes, [{"task_id": str(response.task_id)}])
        self.assertEqual(response.message_id, "message-123")
        self.assertEqual(
            response.topic,
            "projects/jasonapp-xm0830/topics/asphalt_task_requests",
        )
        topic, data = publisher.calls[0]
        self.assertEqual(topic, response.topic)
        self.assertEqual(json.loads(data), {"type": "RESET"})
        self.assertEqual(len(json.loads(data)), 1)
        self.assertEqual(response.repeat, None)

    async def test_tracks_reset_and_close_when_requested(self) -> None:
        for task_type in ("RESET", "CLOSE_GAME"):
            with self.subTest(task_type=task_type):
                publisher = FakePublisher()
                response = await publish_task(
                    AsphaltTaskRequest(type=task_type, track_completion=True),
                    self.service(publisher),
                )

                self.assertIsNotNone(response.task_id)
                self.assertEqual(publisher.attributes, [{"task_id": str(response.task_id)}])
                self.assertEqual(json.loads(publisher.calls[0][1]), {"type": task_type})

    async def test_publishes_refill_ads(self) -> None:
        publisher = FakePublisher()
        tasks = Mock()
        service = AsphaltTaskService(publisher, "jasonapp-xm0830", tasks)
        published = await publish_task(AsphaltTaskRequest(type="REFILL_ADS", repeat=12), service)

        self.assertEqual(published.type, AsphaltTaskType.REFILL_ADS)
        self.assertEqual(published.repeat, 12)
        tasks.create.assert_called_once_with(published.task_id, AsphaltTaskType.REFILL_ADS, 12)
        self.assertIsNotNone(published.task_id)
        first = AsphaltRun(published.task_id, AsphaltTaskType.REFILL_ADS, 1)
        self.assertEqual(publisher.attributes, [{"task_id": first.run_id}])
        self.assertEqual(len(publisher.calls), 1)
        self.assertEqual(json.loads(publisher.calls[0][1]), {"type": "REFILL_ADS", "repeat": 1})

    async def test_publishes_start_game_as_one_message(self) -> None:
        publisher = FakePublisher()
        service = self.service(publisher)

        published = await service.publish(AsphaltTaskType.START_GAME)

        self.assertEqual(published.type, AsphaltTaskType.START_GAME)
        self.assertIsNotNone(published.task_id)
        self.assertEqual(publisher.attributes, [{"task_id": str(published.task_id)}])
        self.assertEqual(published.repeat, None)
        self.assertEqual(len(publisher.calls), 1)
        self.assertEqual(
            json.loads(publisher.calls[0][1]),
            {"type": "START_GAME"},
        )

    async def test_publishes_close_and_route_as_single_tracked_messages(self) -> None:
        for task_type in (AsphaltTaskType.CLOSE_GAME, AsphaltTaskType.ROUTE):
            with self.subTest(task_type=task_type):
                publisher = FakePublisher()
                published = await self.service(publisher).publish(task_type)

                self.assertEqual(published.type, task_type)
                self.assertIsNone(published.repeat)
                self.assertIsNotNone(published.task_id)
                self.assertEqual(publisher.attributes, [{"task_id": str(published.task_id)}])
                self.assertEqual(len(publisher.calls), 1)
                self.assertEqual(json.loads(publisher.calls[0][1]), {"type": task_type.value})

    async def test_publishes_window_as_one_message(self) -> None:
        publisher = FakePublisher()
        service = self.service(publisher)

        published = await service.publish(AsphaltTaskType.WINDOW)

        self.assertEqual(published.type, AsphaltTaskType.WINDOW)
        self.assertIsNotNone(published.task_id)
        self.assertEqual(publisher.attributes, [{"task_id": str(published.task_id)}])
        self.assertEqual(published.repeat, None)
        self.assertEqual(len(publisher.calls), 1)
        self.assertEqual(
            json.loads(publisher.calls[0][1]),
            {"type": "WINDOW"},
        )

    async def test_publishes_packs_as_one_tracked_message(self) -> None:
        publisher = FakePublisher()
        service = self.service(publisher)

        published = await service.publish(AsphaltTaskType.PACKS)

        self.assertEqual(published.type, AsphaltTaskType.PACKS)
        self.assertIsNotNone(published.task_id)
        self.assertEqual(publisher.attributes, [{"task_id": str(published.task_id)}])
        self.assertEqual(published.repeat, None)
        self.assertEqual(len(publisher.calls), 1)
        self.assertEqual(
            json.loads(publisher.calls[0][1]),
            {"type": "PACKS"},
        )

    async def test_publishes_game_mode_on_windows_operations_topic(self) -> None:
        task_type = AsphaltTaskType.GAME_MODE
        publisher = FakePublisher()
        service = self.service(publisher)

        published = await service.publish(task_type)

        self.assertEqual(published.type, task_type)
        self.assertIsNone(published.repeat)
        self.assertEqual(published.topic, "projects/jasonapp-xm0830/topics/windows_operations")
        self.assertEqual(len(publisher.calls), 1)
        self.assertEqual(publisher.calls[0][0], published.topic)
        self.assertEqual(json.loads(publisher.calls[0][1]), {"type": "GAME_MODE"})


    async def test_publishes_stop_on_windows_operations_topic(self) -> None:
        publisher = FakePublisher()
        published = await self.service(publisher).publish(AsphaltTaskType.STOP)

        self.assertEqual(published.topic, "projects/jasonapp-xm0830/topics/windows_operations")
        self.assertEqual(len(publisher.calls), 1)
        self.assertEqual(json.loads(publisher.calls[0][1]), {"type": "STOP"})

    def test_rejects_legacy_mute_requests(self) -> None:
        with self.assertRaises(ValidationError):
            AsphaltTaskRequest(type="MUTE")

    def test_defaults_refill_repeat_to_eight(self) -> None:
        request = AsphaltTaskRequest(type="REFILL_ADS")

        self.assertEqual(request.repeat, 8)

    def test_rejects_refill_repeat_outside_one_to_ninety_nine(self) -> None:
        for repeat in (0, 100):
            with self.subTest(repeat=repeat), self.assertRaises(ValidationError):
                AsphaltTaskRequest(type="REFILL_ADS", repeat=repeat)

    def test_rejects_repeat_for_reset(self) -> None:
        for task_type in ("RESET", "START_GAME", "CLOSE_GAME", "WINDOW", "GAME_MODE"):
            with self.subTest(task_type=task_type), self.assertRaises(ValidationError):
                AsphaltTaskRequest(type=task_type, repeat=8)

    def test_rejects_unknown_type(self) -> None:
        with self.assertRaises(ValidationError):
            AsphaltTaskRequest(type="UNKNOWN")

    async def test_translates_pubsub_failure(self) -> None:
        publisher = FakePublisher(ServiceUnavailable("offline"))
        service = self.service(publisher)

        with self.assertRaises(HTTPException) as raised:
            await publish_task(
                AsphaltTaskRequest(type="RESET"),
                service,
            )

        self.assertEqual(raised.exception.status_code, 503)
        self.assertIn("not sent", raised.exception.detail)


if __name__ == "__main__":
    unittest.main()
