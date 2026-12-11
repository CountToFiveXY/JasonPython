"""Collect a console stream into hourly plain-text Google Cloud Storage objects."""

import argparse
from datetime import datetime, timezone
import os
from pathlib import Path
import re
import sys
from threading import Event, Lock, Thread

import google.auth
from google.auth.transport.requests import AuthorizedSession
import requests

ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
SCOPE = "https://www.googleapis.com/auth/devstorage.read_write"
HOUR_FORMAT = "%Y-%m-%d-%H"


def upload_closed_hours(spool, service, bucket, stop, spool_lock):
    default_key = Path.home() / ".config/jasonapp/service-account.json"
    if "GOOGLE_APPLICATION_CREDENTIALS" not in os.environ and default_key.is_file():
        os.environ["GOOGLE_APPLICATION_CREDENTIALS"] = str(default_key)

    session = None
    while True:
        with spool_lock:
            hour = datetime.now(timezone.utc).strftime(HOUR_FORMAT)
            (spool / f"{hour}.log").touch(exist_ok=True)
        for path in sorted(spool.glob("*.log")):
            if path.stem >= hour:
                continue
            try:
                if session is None:
                    credentials, _ = google.auth.default(scopes=[SCOPE])
                    session = AuthorizedSession(credentials, refresh_timeout=5)
                with path.open("rb") as contents:
                    response = session.post(
                        f"https://storage.googleapis.com/upload/storage/v1/b/{bucket}/o",
                        params={"uploadType": "media", "name": f"{service}-{path.name}",
                                "ifGenerationMatch": 0},
                        headers={"Content-Type": "text/plain; charset=utf-8"},
                        data=contents,
                        timeout=15,
                    )
                if response.status_code != 412:
                    response.raise_for_status()
                path.unlink(missing_ok=True)
            except FileNotFoundError:
                continue
            except (OSError, google.auth.exceptions.GoogleAuthError, requests.RequestException) as exc:
                print(f"Cloud Storage upload failed for {service}: {exc}", file=sys.stderr)
                break
        if stop.wait(10):
            return


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("log_id", choices=("jasonui", "jasonpython"))
    parser.add_argument("--echo", action="store_true")
    args = parser.parse_args()
    bucket = os.environ.get("JASON_LOG_STORAGE_BUCKET", "jasonapp_logs")
    service = args.log_id
    spool_name = {"jasonui": "ui", "jasonpython": "python"}[service]
    spool = Path.home() / ".cache" / "jasonapp" / "hourly-logs" / spool_name
    spool.mkdir(mode=0o700, parents=True, exist_ok=True)
    stop = Event()
    spool_lock = Lock()
    worker = Thread(target=upload_closed_hours, args=(spool, service, bucket, stop, spool_lock))
    worker.start()
    try:
        for raw in iter(lambda: sys.stdin.buffer.readline(8192), b""):
            if args.echo:
                try:
                    sys.stdout.buffer.write(raw)
                    sys.stdout.buffer.flush()
                except BrokenPipeError:
                    args.echo = False
            message = ANSI.sub("", raw.decode("utf-8", errors="replace")).rstrip("\r\n")
            with spool_lock:
                timestamp = datetime.now(timezone.utc)
                with (spool / f"{timestamp:{HOUR_FORMAT}}.log").open("a", encoding="utf-8") as output:
                    output.write(f"{timestamp.isoformat(timespec='milliseconds')} {message}\n")
    finally:
        stop.set()
        worker.join()


if __name__ == "__main__":
    main()
