# Asphalt Tasks API

## Regular tasks and repeats

`POST /v1/asphalt-tasks` queues a command to the Google
Cloud Pub/Sub topic `asphalt_task_requests`. Game Mode and Stop go to
`windows_operations`. Publishing uses the same Google credentials
and project as Firestore.

The `type` field accepts `RESET`, `START_GAME`, `CLOSE_GAME`, `WINDOW`, `GAME_MODE`,
`PACKS`, `ROUTE`, `STOP`, `EVENT`, and `REFILL_ADS`. Event and Refill accept an integer `repeat` from 1 through 99;
when omitted, it defaults to 8:

```bash
curl -X POST http://127.0.0.1:8000/v1/asphalt-tasks \
  -H 'Content-Type: application/json' \
  -d '{"type":"RESET"}'
```

```bash
curl -X POST http://127.0.0.1:8000/v1/asphalt-tasks \
  -H 'Content-Type: application/json' \
  -d '{"type":"REFILL_ADS","repeat":8}'
```

The API returns `202 Accepted` after Pub/Sub acknowledges the publish:

```json
{
  "type": "RESET",
  "topic": "projects/jasonapp-xm0830/topics/asphalt_task_requests",
  "message_id": "1234567890",
  "task_id": "3f529554-9b42-48da-82cd-e69a49a038b9"
}
```

Start, Window, Packs, Route, Reset, and Close each send one request and use
the same `task_id` UUID in the HTTP response, Pub/Sub attributes, and the
worker result. The legacy `track_completion` flag is still accepted for
Reset and Close.

The initial publish queues the whole command for ordinary tasks, or the first
run for `EVENT` and `REFILL_ADS`. For a repeated task, the HTTP response contains
the parent `task_id`, requested `repeat`, and the first Pub/Sub `message_id`.
Each run uses `repeat: 1`. Its Pub/Sub `task_id` attribute and Firestore
document key use the parent UUID followed by `-r` and the one-based run
number, for example `<task_id>-r3`. The worker logs that identifier and
publishes it as `run_id`, with the parent UUID as `task_id` in its result.
Existing UUIDv5 runs keep their original IDs. Deploy the updated worker
before submitting new batches through the updated backend.

`GET /v1/asphalt-tasks/{task_id}` reports the tracked task's type and status.
For repeated tasks, it includes `repeat` and `completed_runs`. A parent is
`SUCCEEDED` once all runs succeed. A failed, cancelled, or unknown run ends the
batch and retains the number of successful runs. Older records may omit
`completed_runs`.

The Windows worker publishes updates to the existing `asphalt_task_results`
topic. JasonPython consumes `asphalt_task_results_sub` in both startup modes
and stores the parent and run mapping in Firestore. The backend account needs
subscriber access on that subscription and read/write access to
`asphalt_tasks` and `asphalt_task_runs`.

`GET /v1/asphalt-tasks` returns the last 10 requests in newest-first order.
Each entry includes the task type, request time, and status. Untracked
commands show `SUBMITTED` after Pub/Sub accepts them. Tracked status updates
continue to come from the worker.

Start game uses:

```json
{"type":"START_GAME"}
```

Close game uses:

```json
{"type":"CLOSE_GAME"}
```

Window uses:

```json
{"type":"WINDOW"}
```

Mute uses:

```json
{"type":"GAME_MODE"}
```

An unsupported type returns `422`. Missing Google credentials or a Pub/Sub
publish failure returns `503`.

## Credentials and permission

Local startup reads `~/.config/jasonapp/service-account.json` through
`GOOGLE_APPLICATION_CREDENTIALS`. Grant that file's `client_email` the
`Pub/Sub Publisher` (`roles/pubsub.publisher`) role on
`asphalt_task_requests`. Scope its subscriber access to the result subscription.

The Windows worker uses a separate service account with
`roles/pubsub.subscriber` on `asphalt_task_requests_sub` and
`roles/pubsub.publisher` on `asphalt_task_results`.

## Task request and result flow

For Event and Refill, JasonPython creates one parent record and a mapping
for each run before publishing run 1. The worker runs one script invocation,
saves and publishes its result, then ACKs the request. Each invocation has the
worker's 10-minute script timeout.

The result consumer increments the parent count in a Firestore transaction
only when the current run succeeds. If runs remain, it publishes the next run
and ACKs the result after the publish succeeds. If that publish fails, result
redelivery retries the same run ID. Duplicate results do not increment the
count again. The Windows worker uses its local claim and saved result to
prevent re-execution on duplicate request delivery. Keep one active Windows
worker per subscription and preserve its local result directory across restarts.

The clients poll by parent ID. Progress extends the wait for a final result,
and a built-in one-click action proceeds to its next step only after the parent succeeds.
Tracked tasks already in progress when upgrading retain their existing
one-message result handling. The current worker supports both message formats.

### Per-run timing

`GET /v1/asphalt-tasks/{task_id}/runs` lists Event and Refill runs in order.
Each row has a `number` and a display `run_id` such as `<task_id>-r1`.
The Windows worker sends `start_time` and `finish_time` as UTC timestamps
on the existing results topic. A field is omitted until it is available.
Older worker results may have neither timestamp.

## Overnight batch actions

`POST /v1/asphalt-tasks/sequences` accepts the entire job in one request:

```json
{
  "job_id": "3f529554-9b42-48da-82cd-e69a49a038b9",
  "expression": "event x 2 + wait90 + route",
  "steps": ["EVENT", "EVENT", 90, "ROUTE"]
}
```

The expression is a history label. The ordered steps are the executable
plan. Strings are supported Asphalt action names and integers are wait
durations in seconds. A job can contain up to 1,000 actions and waits
combined, with at most 24 hours of explicit waits. The same job ID can be
retried with the same expression and steps after an uncertain response.

The API stores a `SEQUENCE` record and publishes one request to
`asphalt_task_requests` with `job_kind=sequence` and the job ID as `task_id`.
HTTP 202 confirms the Pub/Sub publish. Status `SUBMITTED` confirms that the
worker saved it. `RUNNING` also confirms acceptance, so either worker status
means the Mac can go offline.

Windows runs the whole plan and sends status snapshots via
`asphalt_task_results`. JasonPython does not dispatch the individual steps.
When it comes back online, the consumer applies the latest worker revision.
Retries, duplicates, and older reports cannot move the count backward.
`GET /v1/asphalt-tasks/{task_id}` and recent history expose the expression,
`total_steps`, `completed_steps`, and the current step or failure.

Deploy the updated Windows worker before exposing sequence submission to
clients. An older worker cannot execute the sequence message.
