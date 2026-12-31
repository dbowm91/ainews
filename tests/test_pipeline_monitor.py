"""Tests for services/pipeline_monitor.py."""

import time
from unittest.mock import MagicMock, patch

import pytest
import redis.exceptions


@pytest.fixture
def redis_client():
    """Create a mock Redis client with in-memory store."""
    from tests.mock_redis import MockRedisWithPipelineAssertion

    return MockRedisWithPipelineAssertion()


class TestRecordStageResult:
    def test_records_success(self, redis_client):
        from services.pipeline_monitor import record_stage_result

        with patch("services.pipeline_monitor._get_redis", return_value=redis_client):
            record_stage_result("crawl", success=True)
        redis_client.pipeline.assert_called_once()
        pipe = redis_client.pipeline.return_value
        pipe.incr.assert_called_once()
        pipe.expire.assert_called_once()
        pipe.execute.assert_called_once()

    def test_records_failure(self, redis_client):
        from services.pipeline_monitor import record_stage_result

        with patch("services.pipeline_monitor._get_redis", return_value=redis_client):
            record_stage_result("write", success=False)
        redis_client.pipeline.assert_called_once()
        pipe = redis_client.pipeline.return_value
        pipe.incr.assert_called_once()
        pipe.expire.assert_called_once()
        pipe.execute.assert_called_once()

    def test_redis_error_does_not_raise(self):
        bad_redis = MagicMock()
        bad_redis.pipeline.side_effect = redis.exceptions.ConnectionError("down")
        from services.pipeline_monitor import record_stage_result

        with patch("services.pipeline_monitor._get_redis", return_value=bad_redis):
            record_stage_result("edit", success=True)


class TestGetStageStats:
    def test_returns_defaults_on_empty(self, redis_client):
        from services.pipeline_monitor import get_stage_stats

        with patch("services.pipeline_monitor._get_redis", return_value=redis_client):
            stats = get_stage_stats("crawl", minutes=5)
        assert stats["success_count"] == 0
        assert stats["failure_count"] == 0
        assert stats["success_rate"] is None

    def test_returns_defaults_on_redis_error(self):
        bad_redis = MagicMock()
        bad_redis.mget.side_effect = redis.exceptions.ConnectionError("down")
        from services.pipeline_monitor import get_stage_stats

        with patch("services.pipeline_monitor._get_redis", return_value=bad_redis):
            stats = get_stage_stats("write", minutes=10)
        assert stats["success_count"] == 0
        assert stats["failure_count"] == 0

    def test_aggregates_counts(self, redis_client):
        from services.pipeline_monitor import _PIPELINE_COUNTER_PREFIX, get_stage_stats

        current_minute = int(time.time() // 60)
        redis_client._store[
            f"{_PIPELINE_COUNTER_PREFIX}crawl:{current_minute}:success"
        ] = 5
        redis_client._store[
            f"{_PIPELINE_COUNTER_PREFIX}crawl:{current_minute}:failure"
        ] = 2
        with patch("services.pipeline_monitor._get_redis", return_value=redis_client):
            stats = get_stage_stats("crawl", minutes=5)
        assert stats["success_count"] == 5
        assert stats["failure_count"] == 2


class TestGetAllStagesStats:
    def test_returns_all_stages(self, redis_client):
        from services.pipeline_monitor import get_all_stages_stats

        with patch("services.pipeline_monitor._get_redis", return_value=redis_client):
            stats = get_all_stages_stats(minutes=15)
        assert set(stats.keys()) == {"crawl", "select", "research", "write", "edit"}


class TestClearStageStats:
    def test_clear_specific_stage(self, redis_client):
        from services.pipeline_monitor import (
            _PIPELINE_COUNTER_PREFIX,
            clear_stage_stats,
        )

        redis_client._store[f"{_PIPELINE_COUNTER_PREFIX}crawl:123:success"] = 5
        redis_client._store[f"{_PIPELINE_COUNTER_PREFIX}write:123:success"] = 3
        with patch("services.pipeline_monitor._get_redis", return_value=redis_client):
            clear_stage_stats("crawl")
        assert f"{_PIPELINE_COUNTER_PREFIX}crawl:123:success" not in redis_client._store
        assert f"{_PIPELINE_COUNTER_PREFIX}write:123:success" in redis_client._store

    def test_clear_all(self, redis_client):
        from services.pipeline_monitor import (
            _PIPELINE_COUNTER_PREFIX,
            clear_stage_stats,
        )

        redis_client._store[f"{_PIPELINE_COUNTER_PREFIX}crawl:123:success"] = 5
        with patch("services.pipeline_monitor._get_redis", return_value=redis_client):
            clear_stage_stats()
        assert len(redis_client._store) == 0

    def test_redis_error_does_not_raise(self):
        bad_redis = MagicMock()
        bad_redis.scan_iter.side_effect = redis.exceptions.ConnectionError("down")
        from services.pipeline_monitor import clear_stage_stats

        with patch("services.pipeline_monitor._get_redis", return_value=bad_redis):
            clear_stage_stats()


class TestStageAliases:
    def test_role_names_share_canonical_counters(self, redis_client):
        from services.pipeline_monitor import (
            get_all_stages_failure_reasons,
            get_all_stages_stats,
            get_stage_stats,
            record_stage_result,
        )

        with patch("services.pipeline_monitor._get_redis", return_value=redis_client):
            record_stage_result("writer", success=True)
            record_stage_result("writer", success=False, reason="timeout")
            record_stage_result("selector", success=True)
            all_stats = get_all_stages_stats(minutes=5)
            writer_stats = get_stage_stats("writer", minutes=5)
            reasons = get_all_stages_failure_reasons(minutes=5)

        assert all_stats["write"]["success_count"] == 1
        assert all_stats["write"]["failure_count"] == 1
        assert all_stats["select"]["success_count"] == 1
        assert writer_stats["success_count"] == 1
        assert reasons["write"]["timeout"] == 1

    def test_record_throughput_uses_canonical_stage(self):
        from services.pipeline_monitor import _PIPELINE_COUNTER_PREFIX, record_throughput

        fake_redis = MagicMock()
        pipe = MagicMock()
        fake_redis.pipeline.return_value = pipe
        current_minute = int(time.time() // 60)
        with patch("services.pipeline_monitor._get_redis", return_value=fake_redis):
            record_throughput("writer", 2)

        assert pipe.incrby.call_args.args == (
            f"{_PIPELINE_COUNTER_PREFIX}write:{current_minute}:throughput",
            2,
        )

    def test_get_throughput_alias_reads_canonical_stage(self, redis_client):
        from services.pipeline_monitor import (
            _PIPELINE_COUNTER_PREFIX,
            get_throughput_stats,
        )

        current_minute = int(time.time() // 60)
        redis_client._store[
            f"{_PIPELINE_COUNTER_PREFIX}write:{current_minute}:throughput"
        ] = b"3"
        with patch("services.pipeline_monitor._get_redis", return_value=redis_client):
            stats = get_throughput_stats("writer", minutes=5)

        assert stats["total_items"] == 3

    def test_clear_stage_stats_uses_canonical_stage(self, redis_client):
        from services.pipeline_monitor import _PIPELINE_COUNTER_PREFIX, clear_stage_stats

        redis_client._store[f"{_PIPELINE_COUNTER_PREFIX}write:123:success"] = b"1"
        with patch("services.pipeline_monitor._get_redis", return_value=redis_client):
            clear_stage_stats("writer")

        assert f"{_PIPELINE_COUNTER_PREFIX}write:123:success" not in redis_client._store
