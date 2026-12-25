# Asphalt Tasks API

See the [Task and Job design](../HLD/asphalt_tasks_and_jobs.md) for ownership,
message schemas, persistence, and recovery.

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

`GET /v1/asphalt-tasks/{task_id}` reports the tracked task's type and status.
For repeated tasks, it includes `repeat` and `completed_runs`. A parent is
`SUCCEEDED` once all runs succeed. A failed, cancelled, or unknown run ends the
batch and retains the number of successful runs. Older records may omit
`completed_runs`.

`GET /v1/asphalt-tasks` returns up to eight requests from the past 24 hours,
newest first. JasonApp refreshes this list every 12 seconds while the view is open.
New task and run documents store an `expires_at` timestamp 24 hours after
task creation. Enable Firestore TTL on `expires_at` for the `asphalt_tasks`
and `asphalt_task_runs` collection groups to clean them up automatically.
History stops showing old requests before Firestore finishes deleting them.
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

The response is `202 Accepted` with `{"task_id":"<job_id>"}`. This means
Pub/Sub accepted the request. Use `GET /v1/asphalt-tasks/{task_id}` to check
whether Windows accepted it. A job status of `SUBMITTED` or `RUNNING` confirms
that Windows saved the plan.

Jobs have type `JOB` in status and recent history. These responses expose `expression`, `total_steps`,
`completed_steps`, and `current_step` or the failure `error` when available.
During a timed wait, `wait_until` is the UTC deadline from Windows.

### Shared saved jobs

`GET /v1/asphalt-tasks/presets` lists the built-in Reset and Refill presets
first, followed by saved presets shared by clients using the same Firestore
project. `POST /v1/asphalt-tasks/presets` creates
one and returns it with HTTP 201:

```json
{
  "name": "NORMAL RUN",
  "expression": "ad + event x 3",
  "steps": ["REFILL_ADS", "EVENT", "EVENT", "EVENT"]
}
```

Names are trimmed, uppercased, limited to 15 characters, and unique regardless of case.
The built-in names `RESET` and `REFILL` are reserved. At most eight custom presets can be
saved per Firestore project, in addition to the two built-ins. An existing
name or a full preset list returns HTTP 409.
Saving a preset does not run it. A client submits its saved plan to the
regular job endpoint with a job ID when the user clicks the preset button.

`DELETE /v1/asphalt-tasks/presets` accepts `{"name":"Normal Run"}` and returns
HTTP 204. Deleting a custom preset frees a custom slot. Deleting `RESET` or
`REFILL` removes it from the shared list. Existing jobs keep their submitted plans.
