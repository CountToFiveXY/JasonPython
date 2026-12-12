# Project Reference

## Files

```text
.
├── src/
│   ├── entity/
│   │   ├── __init__.py
│   │   ├── gauntlet.py
│   │   └── order.py
│   ├── infrastructure/
│   │   ├── __init__.py
│   │   ├── clients.py
│   │   ├── gauntlet_cache_watcher.py
│   │   └── scheduler.py
│   ├── messaging/
│   │   ├── __init__.py
│   │   ├── config.py
│   │   ├── events.py
│   │   └── worker.py
│   ├── routers/
│   │   ├── __init__.py
│   │   ├── gauntlet.py
│   │   ├── health.py
│   │   ├── hello.py
│   │   ├── image.py
│   │   ├── leaderboard.py
│   │   ├── messages.py
│   │   ├── order.py
│   │   ├── text_recognition.py
│   │   └── url_shortening.py
│   ├── schemas/
│   │   ├── __init__.py
│   │   ├── gauntlet.py
│   │   ├── health.py
│   │   ├── hello.py
│   │   ├── leaderboard.py
│   │   ├── messages.py
│   │   ├── order.py
│   │   ├── text_recognition.py
│   │   └── url_shortening.py
│   ├── services/
│   │   ├── __init__.py
│   │   ├── gauntlet.py
│   │   ├── health.py
│   │   ├── hello.py
│   │   ├── image.py
│   │   ├── leaderboard.py
│   │   ├── messages.py
│   │   ├── order.py
│   │   ├── text_recognition.py
│   │   └── url_shortening.py
│   ├── temporal/
│   │   ├── activities/
│   │   │   ├── __init__.py
│   │   │   ├── firestore.py
│   │   │   ├── hello.py
│   │   │   ├── order.py
│   │   │   └── payout.py
│   │   ├── workflows/
│   │   │   ├── __init__.py
│   │   │   ├── hello.py
│   │   │   ├── order.py
│   │   │   └── payout.py
│   │   ├── __init__.py
│   │   ├── config.py
│   │   ├── payout_service.py
│   │   └── worker.py
│   ├── __init__.py
│   ├── dependencies.py
│   └── main.py
├── requirements.txt
├── README.md
├── scripts/
│   └── run_local.sh
├── assets/
│   └── metroidzm_map.jpg
├── docs/
│   ├── apis/
│   │   ├── gauntlet.md
│   │   ├── health.md
│   │   ├── hello.md
│   │   ├── image.md
│   │   ├── leaderboard.md
│   │   ├── messages.md
│   │   ├── order.md
│   │   ├── text_recognition.md
│   │   └── url_shortening.md
│   ├── depdency/
│   │   ├── firestore_reference.md
│   │   ├── redis_reference.md
│   │   └── temporal_reference.md
│   ├── how_to_call_api.md
│   ├── how_to_run_server.md
│   └── project_reference.md
└── tests/
    ├── __init__.py
    ├── test_clients.py
    ├── test_firestore_activity.py
    ├── test_gauntlet.py
    ├── test_gauntlet_cache_watcher.py
    ├── test_health.py
    ├── test_messages.py
    ├── test_leaderboard.py
    ├── test_order.py
    ├── test_order_service.py
    ├── test_order_workflow.py
    ├── test_scheduler.py
    ├── test_text_recognition.py
    └── test_url_shortening.py
```

## Endpoints

| Method | Path | Input | Description | Documentation |
| --- | --- | --- | --- | --- |
| `POST` | `/v1/shorten` | JSON `url` field | Creates a unique eight-character key for a URL. | [Guide](apis/url_shortening.md) |
| `GET` | `/go/{shortKey}` | Eight-character short key | Opens the stored URL in a new browser tab, with a current-tab fallback. | [Guide](apis/url_shortening.md) |
| `GET` | `/display` | None | Returns a JPEG image. | [Guide](apis/image.md) |
| `GET` | `/v1/leaderboard` | None | Loads normalized event leaderboards from Galaxy Lens. | [Guide](apis/leaderboard.md) |
| `GET` | `/health` | None | Returns the application's health status. | [Guide](apis/health.md) |
| `POST` | `/workflows/hello` | None | Starts `HelloWorkflow` and returns its result. | [Guide](apis/hello.md) |
| `POST` | `/v1/order` | JSON `user_id` field | Creates an order and starts a signal-waiting `OrderWorkflow`. | [Guide](apis/order.md) |
| `POST` | `/v1/messages` | Typed `EventType` and `detailed_payload` envelope | Publishes order successes to Pub/Sub and applies scheduling commands locally. | [Guide](apis/messages.md) |
| `POST` | `/v1/asphalt-tasks` | JSON `type`: `RESET`, `START_GAME`, `CLOSE_GAME`, `WINDOW`, `GAME_MODE`, or `REFILL_ADS`; refill also accepts `repeat` from 1–99 | Publishes one command to Google Cloud Pub/Sub. | [Guide](apis/asphalt_tasks.md) |
| `GET` | `/v1/gauntlet/maps` | None | Lists the maps, ordered by name. | [Guide](apis/gauntlet.md) |
| `GET` | `/v1/gauntlet/cars` | None | Lists every car holding a time, for the car selector. | [Guide](apis/gauntlet.md) |
| `POST` | `/v1/gauntlet/maps` | JSON `name` and two `tracks` names | Creates a map and its fixed pair of tracks. | [Guide](apis/gauntlet.md) |
| `GET` | `/v1/gauntlet/maps/{map_id}` | Map identifier | Returns every recorded time on each track, fastest first. | [Guide](apis/gauntlet.md) |
| `GET` | `/v1/gauntlet/tracks` | None | Lists every track with its map, for a selector. | [Guide](apis/gauntlet.md) |
| `POST` | `/v1/gauntlet/tracks/lookup` | JSON `names` list | Returns the leaderboards for named tracks, across maps. | [Guide](apis/gauntlet.md) |
| `PUT` | `/v1/gauntlet/maps/{map_id}/tracks/{track_id}/times` | JSON `car` and `seconds` fields | Replaces a car's time on a track. | [Guide](apis/gauntlet.md) |
| `DELETE` | `/v1/gauntlet/maps/{map_id}/tracks/{track_id}/times/{car}` | Map, track, and car | Removes a car's time from a track. | [Guide](apis/gauntlet.md) |
| `POST` | `/v1/text-recognition` | Image bytes as the body | Reads the words out of an image. | [Guide](apis/text_recognition.md) |

## Implementation

The FastAPI application is defined in `src/main.py`. Each API is implemented in
a separate module under `src/routers/` and registered with `app.include_router()`.
Persistent domain models live under `src/entity/`. HTTP request and response
schemas live under `src/schemas/`, messaging contracts remain under
`src/messaging/`, and Temporal input models remain beside their consumers.
Application use cases live under `src/services/`; routers receive these services
through providers in `src/dependencies.py` rather than depending directly on
infrastructure clients. Routers are responsible for HTTP validation, response
formatting, and translating service errors into HTTP status codes.
Python's `secrets` module generates eight random letters and digits. Redis
stores each code-to-URL mapping with an atomic `SET ... NX` command so an
existing code cannot be overwritten.
`src/infrastructure/clients.py` manages the Redis client and shared Pub/Sub publisher for
FastAPI. It also connects FastAPI to Temporal Server and Firestore,
and starts `src/infrastructure/gauntlet_cache_watcher.py` by default to
refresh the cached map list and invalidate affected entries on Firestore
edits. Set `GAUNTLET_WATCH_FIRESTORE=false` to disable it.
`src/temporal/worker.py` registers the capability-specific workflows and
activities under `src/temporal/workflows/` and `src/temporal/activities/`.
`src/messaging/worker.py` consumes Pub/Sub order success events and signals the matching
order workflow. The Gauntlet API is the one feature that reads and writes
Firestore directly from a request: `GauntletService` receives the client
from `get_firestore` and runs the blocking Firestore calls on worker threads.

## Interactive API documentation

While the server is running, FastAPI provides:

- Swagger UI: <http://127.0.0.1:8000/docs>
- OpenAPI schema: <http://127.0.0.1:8000/openapi.json>
