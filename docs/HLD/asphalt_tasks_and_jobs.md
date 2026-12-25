# Asphalt Tasks and Jobs

This design covers dispatch, execution, progress, and recovery across JasonApp
(macOS), JasonPython, Pub/Sub, Firestore, and the JasonJava Windows worker.
See the [Asphalt Tasks API](../apis/asphalt_tasks.md) for HTTP requests,
responses, and validation rules.

## Execution ownership

| Work | Who advances it | Tracking ID | When the Mac sleeps |
| --- | --- | --- | --- |
| Start, Window, Packs, Route, Reset, Close | JasonJava executes the one accepted command | One task UUID | A submitted command can finish on Windows |
| Event or Refill with a repeat count | JasonPython dispatches the next run after a successful result | Parent task UUID and one `<task_id>-r<number>` per run | The current run can finish. Dispatch waits for JasonPython |
| Game Mode and Stop | JasonJava handles one command from the Windows operations subscription | Task History records submission | A submitted command can still be delivered |
| Job submitted with Run | JasonJava saves and advances the whole plan | One job UUID and a step cursor | After Windows accepts it, the job can continue on an awake Windows worker |
| Built-in RESET | JasonJava runs `reset + wait100 + window` as one job | One job UUID | The job continues after Windows accepts it |
| Built-in REFILL | JasonJava runs `start + ad x 8 + close` as one job | One job UUID | The job continues after Windows accepts it |

JasonApp sends HTTP requests and polls JasonPython for status. It restores
the last equation after relaunch. The local equation field is independent of
an accepted Windows job.

## Transport and persistence

| Topic | Publisher | Subscriber | Purpose |
| --- | --- | --- | --- |
| `asphalt_task_requests` | JasonPython | JasonJava via `asphalt_task_requests_sub` | Tracked single tasks, individual Event and Refill runs, and complete jobs |
| `windows_operations` | JasonPython | JasonJava via `windows_operations_sub` | Game Mode and Stop |
| `asphalt_task_results` | JasonJava | JasonPython via `asphalt_task_results_sub` | Task and run results, and job status snapshots |

Firestore stores the client-facing state:

- `asphalt_tasks/{task_id}` holds a regular task's type, status, and timestamps.
  Repeated tasks also store `repeat` and `completed_runs`.
- `asphalt_task_runs/{run_id}` maps each individual run to its parent ID, task
  type, and one-based run number. It stores Windows-recorded `start_time` and
  `finish_time` when available.
- `asphalt_tasks/{job_id}` holds a `JOB` record with its equation, ordered
  steps, total and completed step counts, latest worker revision, and result.
  Waits count as steps.

- `asphalt_job_presets` stores shared names, equations, and validated
  execution plans. JasonApp reads the presets from JasonPython and submits
  a new job when the user clicks a preset. The same list includes the built-in
  RESET and REFILL presets unless a user has deleted them from the shared list.
  Firestore creates each
  case-insensitive name atomically and enforces a shared limit of eight custom
  presets. JasonApp expands preset references into their saved steps before
  submitting the job, so Windows receives a complete plan.

JasonJava keeps its claims and final task results on disk under
`%USERPROFILE%\.jasonjava\refills`. It stores job plans, execution checkpoints,
and the latest job result under `%USERPROFILE%\.jasonjava\sequences`.

## Regular tracked tasks

For Start, Window, Packs, Route, Reset, and Close, JasonPython creates one
task UUID. It publishes a body such as `{"type":"ROUTE"}` with that UUID in
the Pub/Sub `task_id` attribute and returns the same UUID to JasonApp. Java
executes one script, records the result locally, publishes it under the same
UUID, then ACKs the request. Python applies that result to the task record.

Game Mode and Stop use the separate operations topic without a completion
tracking attribute. Their history status `SUBMITTED` records Pub/Sub
acceptance. Stop can interrupt the active Windows task or job, including a
job wait. Other queued jobs remain queued.

### Event and Refill repeats

For Event × 8, Python creates the parent UUID and eight run records together,
then publishes run 1. Java receives a single script invocation at a time.

```json
{
  "data": {"type": "EVENT", "repeat": 1},
  "attributes": {"task_id": "11111111-1111-4111-8111-111111111111-r3"}
}
```

This is run 3. `data` is shown decoded from the Pub/Sub bytes. The request
attribute `task_id` carries the run ID. Java uses that ID in its logs,
script output, and local journal. A result for the same run uses the parent
UUID as `task_id` and the full identifier as `run_id`:

```json
{
  "task_id": "11111111-1111-4111-8111-111111111111",
  "run_id": "11111111-1111-4111-8111-111111111111-r3",
  "status": "SUCCEEDED",
  "start_time": "2026-12-11T08:30:00Z",
  "finish_time": "2026-12-11T08:32:22Z"
}
```

```mermaid
sequenceDiagram
    participant App as JasonApp
    participant Python as JasonPython
    participant DB as Firestore
    participant Requests as Pub/Sub requests
    participant Worker as JasonJava on Windows
    participant Results as Pub/Sub results

    App->>Python: POST Event x 8
    Python->>DB: Create parent and eight run records
    Python->>Requests: Publish run 1
    Python-->>App: 202 with parent UUID
    loop Each successful run, up to eight
        Requests->>Worker: Deliver one run ID
        Worker->>Worker: Claim, execute once, save result
        Worker->>Results: Publish run result
        Worker-->>Requests: ACK request
        Results->>Python: Deliver result
        Python->>DB: Record timing and advance parent count
        opt More runs after success
            Python->>Requests: Publish next run with its stable ID
        end
        Python-->>Results: ACK result
    end
    App->>Python: Poll status by parent UUID
```

Python advances the parent count transactionally. If publishing the next
run fails, Python leaves the result available for redelivery and retries the
same successor ID. Duplicate results cannot increment the count twice.
A failed, cancelled, or unknown run ends the batch, preserving its successful
count. A run reported as successful counts through the result message. The
request ACK settles the Pub/Sub delivery.

## Overnight jobs

JasonApp parses the equation into ordered steps and submits the entire job
with a client-generated job UUID. For `(ad + event x 3)`, Python publishes
one request with this decoded body:

```json
{"type":"JOB","steps":["REFILL_ADS","EVENT","EVENT","EVENT"]}
```

The Pub/Sub attributes are `task_id=<job_id>` and `job_kind=job`.
Python stores the job for history and publishes the request. Windows
persists the job before acknowledging it. The worker reports `SUBMITTED`
as its durable acceptance status, or `RUNNING` once it has started.
JasonApp displays **Accepted by Windows** or **Running on Windows**. Either
status means the Mac can go offline.

```mermaid
sequenceDiagram
    participant App as JasonApp
    participant Python as JasonPython
    participant Bus as Pub/Sub requests and results
    participant Worker as JasonJava on Windows

    App->>Python: POST whole job and job UUID
    Python->>Bus: Publish one sequence request
    Python-->>App: 202 Queued
    Bus->>Worker: Deliver complete plan
    Worker->>Worker: Save plan on disk
    Worker-->>Bus: ACK request
    Worker->>Bus: Publish acceptance or running snapshot
    Bus->>Python: Deliver snapshot
    App->>Python: Poll and see Windows acceptance
    Note over App,Python: The Mac can sleep
    loop Ordered actions and waits
        Worker->>Worker: Execute step and save checkpoint
        Worker->>Bus: Publish latest snapshot
    end
    Note over App,Python: The Mac wakes and result consumption resumes
    Bus->>Python: Deliver pending snapshots
    App->>Python: Read job status in Task History
```

Each script action gets the worker's 10-minute timeout. Wait deadlines and
completed steps are checkpointed. Worker snapshots carry the current
`wait_until` deadline so JasonApp can render a local countdown between polls. A Windows restart during an in-flight
script leaves the outcome uncertain, so the worker reports `UNKNOWN` and
stops that job. A completed step is never intentionally replayed. The worker
uses a separate reporting loop, so temporary publish failures leave the saved
snapshot available for retry without blocking execution. Python applies only
newer snapshots and rejects a completed count that moves backward.

## Recovery and rollout

- Closing or restarting JasonApp clears live button indicators. The app
  reloads saved status from Task History. An accepted Windows job can keep
  running, and Python can keep dispatching a regular batch if it stays online.
- If JasonPython is offline, Windows can finish a delivered regular run.
  Python resumes dispatch after processing the pending result. A job continues
  on Windows and can report while the Mac is offline.
- Java uses a durable claim and saved result to replay the result after
  redelivery without repeating the script. Keep one active Windows worker
  per request subscription and preserve its local journals.
- Older UUIDv5 runs retain their original identifiers and dispatch format.
  Update JasonJava before using a backend that publishes readable run IDs,
  tracks Route, or submits overnight jobs.

Finish any jobs using the retired wire type before updating the three
components. New job requests and history entries use `JOB`. Records with
the retired type are excluded from Task History and are left in Firestore.

Local backend startup uses `GOOGLE_APPLICATION_CREDENTIALS`, commonly with
`~/.config/jasonapp/service-account.json`. The backend account needs publish
access on both request topics, subscriber access on
`asphalt_task_results_sub`, and read/write access to the task, run, and preset
collections. The Windows account needs subscriber access on both request
subscriptions and publish access on `asphalt_task_results`.
