"""Forward a local console stream to Cloud Logging in bounded batches."""

import argparse
from datetime import datetime, timezone
import os
from pathlib import Path
from queue import Empty, Full, Queue
import re
import sys
from threading import Thread
import time

import requests
import google.auth
from google.auth.transport.requests import AuthorizedSession

PROJECT = "jasonapp-xm0830"
ENDPOINT = "https://logging.googleapis.com/v2/entries:write"
ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
SCOPE = "https://www.googleapis.com/auth/logging.write"


def upload(queue, log_id):
    default_key = Path.home() / ".config/jasonapp/service-account.json"
    if "GOOGLE_APPLICATION_CREDENTIALS" not in os.environ and default_key.is_file():
        os.environ["GOOGLE_APPLICATION_CREDENTIALS"] = str(default_key)

    session = None
    failure_reported = False
    while (entry := queue.get()) is not None:
        entries = [entry]
        deadline = time.monotonic() + 0.5
        finished = False
        while len(entries) < 64:
            try:
                entry = queue.get(timeout=max(0, deadline - time.monotonic()))
            except Empty:
                break
            if entry is None:
                finished = True
                break
            entries.append(entry)
        try:
            if session is None:
                credentials, _ = google.auth.default(scopes=[SCOPE])
                session = AuthorizedSession(credentials, refresh_timeout=5)
            response = session.post(
                ENDPOINT,
                json={
                    "resource": {"type": "global", "labels": {"project_id": PROJECT}},
                    "entries": entries,
                },
                timeout=5,
            )
            response.raise_for_status()
            failure_reported = False
        except (google.auth.exceptions.GoogleAuthError, requests.RequestException) as exc:
            if not failure_reported:
                print(f"Cloud Logging upload failed for {log_id}: {exc}", file=sys.stderr)
                failure_reported = True
        if finished:
            break


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("log_id", choices=("jasonui", "jasonpython"))
    parser.add_argument("--echo", action="store_true")
    args = parser.parse_args()

    queue = Queue(maxsize=256)
    worker = Thread(target=upload, args=(queue, args.log_id))
    worker.start()
    try:
        for raw in iter(lambda: sys.stdin.buffer.readline(8192), b""):
            if args.echo:
                try:
                    sys.stdout.buffer.write(raw)
                    sys.stdout.buffer.flush()
                except BrokenPipeError:
                    args.echo = False
            message = ANSI.sub("", raw.decode("utf-8", errors="replace")).strip()
            if not message:
                continue
            severity = re.match(r"^(WARNING|ERROR|CRITICAL)\b", message)
            timestamp = datetime.now(timezone.utc)
            hour = timestamp.strftime("%Y-%m-%d-%H")
            try:
                queue.put_nowait({
                    "logName": f"projects/{PROJECT}/logs/{args.log_id}-{hour}",
                    "timestamp": timestamp.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
                    "textPayload": message,
                    "severity": severity.group(1) if severity else "DEFAULT",
                })
            except Full:
                continue
    finally:
        queue.put(None)
        worker.join()


if __name__ == "__main__":
    main()
