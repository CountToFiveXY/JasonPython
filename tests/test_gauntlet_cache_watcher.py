import asyncio
import unittest

from src.infrastructure.gauntlet_cache_watcher import GauntletCacheWatcher
from src.services.gauntlet import (
    CARS_CACHE_KEY,
    MAPS_CACHE_KEY,
    cache_keys_for_path,
    TRACKS_CACHE_KEY,
    _map_details_cache_key,
    _track_times_cache_key,
)
from tests.test_gauntlet import FakeFirestore, FakeRedis, FakeSnapshot


class FakeReference:
    def __init__(self, path: str) -> None:
        self.path = path


class FakeChange:
    """Stands in for a Firestore DocumentChange."""

    def __init__(self, path: str) -> None:
        self.document = type("Snapshot", (), {"reference": FakeReference(path)})()


class CacheKeyTests(unittest.TestCase):
    def test_a_changed_map_clears_the_list_and_that_map(self) -> None:
        self.assertEqual(
            cache_keys_for_path("maps/new-york"),
            [MAPS_CACHE_KEY, TRACKS_CACHE_KEY, _map_details_cache_key("new-york")],
        )

    def test_a_changed_track_clears_its_map(self) -> None:
        self.assertEqual(
            cache_keys_for_path("maps/new-york/tracks/the-tunnel"),
            [TRACKS_CACHE_KEY, _map_details_cache_key("new-york")],
        )

    def test_a_changed_time_clears_its_map_and_the_car_roster(self) -> None:
        self.assertEqual(
            cache_keys_for_path("maps/new-york/tracks/the-tunnel/times/c2"),
            [CARS_CACHE_KEY, _track_times_cache_key("new-york", "the-tunnel")],
        )

    def test_documents_of_other_features_clear_nothing(self) -> None:
        for path in ["orders/order-123", "maps", "", "short_url:abc"]:
            self.assertEqual(cache_keys_for_path(path), [], path)


class CacheWatcherTests(unittest.IsolatedAsyncioTestCase):
    async def watcher(self, redis: FakeRedis) -> GauntletCacheWatcher:
        return GauntletCacheWatcher(
            FakeFirestore(), redis, asyncio.get_running_loop()
        )

    async def test_map_snapshots_fill_and_replace_the_cached_list(self) -> None:
        redis = FakeRedis()
        redis.values[TRACKS_CACHE_KEY] = "[]"
        watcher = await self.watcher(redis)
        change = FakeChange("maps/rome")

        watcher.handle_maps(
            [FakeSnapshot({"id": "rome", "name": "Rome", "tracks": []})],
            [change],
            None,
        )
        await asyncio.sleep(0.01)

        self.assertIn("Rome", redis.values[MAPS_CACHE_KEY])
        self.assertNotIn(TRACKS_CACHE_KEY, redis.values)

        watcher.handle_maps([], [change], None)
        await asyncio.sleep(0.01)
        self.assertEqual(redis.values[MAPS_CACHE_KEY], "[]")

    async def test_an_edit_made_outside_the_api_clears_the_cache(self) -> None:
        redis = FakeRedis()
        redis.values = {
            MAPS_CACHE_KEY: "[]",
            _map_details_cache_key("auckland"): "{}",
            _map_details_cache_key("rome"): "{}",
        }
        watcher = await self.watcher(redis)

        # What a Chinese name edited in the Firebase console looks like.
        watcher.handle_changes(
            None, [FakeChange("maps/auckland/tracks/straight-sprint")], None
        )
        await asyncio.sleep(0.01)

        self.assertNotIn(_map_details_cache_key("auckland"), redis.values)
        # Untouched maps keep their cached copy.
        self.assertIn(_map_details_cache_key("rome"), redis.values)
        self.assertIn(MAPS_CACHE_KEY, redis.values)

    async def test_changes_elsewhere_in_firestore_are_ignored(self) -> None:
        redis = FakeRedis()
        redis.values = {MAPS_CACHE_KEY: "[]"}
        watcher = await self.watcher(redis)

        watcher.handle_changes(None, [FakeChange("orders/order-123")], None)
        await asyncio.sleep(0.01)

        self.assertIn(MAPS_CACHE_KEY, redis.values)

    async def test_one_batch_of_changes_clears_every_affected_key(self) -> None:
        redis = FakeRedis()
        redis.values = {
            MAPS_CACHE_KEY: "[]",
            CARS_CACHE_KEY: "[]",
            _track_times_cache_key("rome", "roman-tumble"): "[]",
            _map_details_cache_key("paris"): "{}",
        }
        watcher = await self.watcher(redis)

        watcher.handle_changes(
            None,
            [
                FakeChange("maps/rome/tracks/roman-tumble/times/c2"),
                FakeChange("maps/paris"),
            ],
            None,
        )
        await asyncio.sleep(0.01)

        self.assertEqual(redis.values, {})

    async def test_a_redis_failure_does_not_escape(self) -> None:
        class BrokenRedis(FakeRedis):
            async def delete(self, *keys: str) -> None:
                from redis.exceptions import RedisError

                raise RedisError("down")

        watcher = await self.watcher(BrokenRedis())
        watcher.handle_changes(None, [FakeChange("maps/rome")], None)
        await asyncio.sleep(0.01)


if __name__ == "__main__":
    unittest.main()
