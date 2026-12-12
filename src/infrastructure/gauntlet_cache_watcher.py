"""Keep cached Gauntlet data in sync with Firestore changes."""

import asyncio
import logging
from asyncio import AbstractEventLoop
from collections.abc import Iterable
from contextlib import suppress

from google.api_core.exceptions import GoogleAPICallError
from google.cloud.firestore_v1 import Client as FirestoreClient
from redis.asyncio import Redis
from redis.exceptions import RedisError

from src.services.gauntlet import (
    GAUNTLET_CACHE_TTL_SECONDS,
    LAP_TIME_COLLECTION,
    MAP_COLLECTION,
    MAPS_CACHE_KEY,
    TRACK_COLLECTION,
    GauntletService,
    cache_keys_for_path,
)


logger = logging.getLogger(__name__)


class GauntletCacheWatcher:
    """Refreshes the map list and invalidates derived data on changes."""

    def __init__(
        self,
        firestore_client: FirestoreClient,
        redis_client: Redis,
        loop: AbstractEventLoop,
    ) -> None:
        self._firestore = firestore_client
        self._redis = redis_client
        self._loop = loop
        self._watches: list = []
        self._service = GauntletService(firestore_client, redis_client)
        self._refresh_task: asyncio.Task | None = None

    def start(self) -> None:
        """Listen to maps, their tracks, and every recorded time."""

        self._watches = [
            self._firestore.collection(MAP_COLLECTION).on_snapshot(self.handle_maps),
            self._firestore.collection_group(TRACK_COLLECTION).on_snapshot(
                self.handle_changes
            ),
            self._firestore.collection_group(LAP_TIME_COLLECTION).on_snapshot(
                self.handle_changes
            ),
        ]
        if GAUNTLET_CACHE_TTL_SECONDS > 0:
            self._refresh_task = self._loop.create_task(self._keep_maps_warm())

    async def stop(self) -> None:
        if self._refresh_task is not None:
            self._refresh_task.cancel()
            with suppress(asyncio.CancelledError):
                await self._refresh_task
            self._refresh_task = None
        for watch in self._watches:
            watch.unsubscribe()
        self._watches = []

    async def _keep_maps_warm(self) -> None:
        interval = GAUNTLET_CACHE_TTL_SECONDS / 2
        delay = interval
        while True:
            await asyncio.sleep(delay)
            try:
                await self._service.refresh_maps()
            except GoogleAPICallError:
                logger.warning("Could not refresh the Gauntlet map cache", exc_info=True)
                delay = min(interval, 60)
            else:
                delay = interval

    def handle_maps(self, snapshots, changes: Iterable, read_time) -> None:
        keys = {
            key
            for change in changes
            for key in cache_keys_for_path(change.document.reference.path)
        }
        keys.discard(MAPS_CACHE_KEY)
        asyncio.run_coroutine_threadsafe(self._publish_maps(snapshots, keys), self._loop)

    async def _publish_maps(self, snapshots, keys: Iterable[str]) -> None:
        await self._service.cache_maps(snapshots)
        if keys:
            await self._forget(keys)

    def handle_changes(self, snapshots, changes: Iterable, read_time) -> None:
        """Firestore calls this on one of its own threads, not the event loop."""

        keys = {
            key
            for change in changes
            for key in cache_keys_for_path(change.document.reference.path)
        }
        if not keys:
            return
        asyncio.run_coroutine_threadsafe(self._forget(keys), self._loop)

    async def _forget(self, keys: Iterable[str]) -> None:
        try:
            await self._redis.delete(*keys)
        except RedisError:
            # A cache that cannot be cleared still expires on its own.
            pass
