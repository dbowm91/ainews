"""Redis minute-bucket counters for pipeline stage success, failure and throughput."""

import logging
import time
from typing import Optional

import redis.exceptions

from constants import PIPELINE_STAGES

logger = logging.getLogger(__name__)

_PIPELINE_COUNTER_PREFIX = "ainews:pipeline:counters:"
_PIPELINE_WINDOW_SECONDS = 60  # 1 minute buckets
_STAGE_ALIASES = {
    "selector": "select",
    "researcher": "research",
    "writer": "write",
    "editor": "edit",
}


def _canonical_stage(stage: str) -> str:
    return _STAGE_ALIASES.get(stage, stage)


def _get_redis():
    from extensions import get_redis

    return get_redis()


def record_stage_result(
    stage: str, success: bool, run_id: Optional[int] = None, reason: Optional[str] = None,
) -> None:
    """Record a stage success or failure in the current minute bucket."""
    stage = _canonical_stage(stage)
    try:
        redis_client = _get_redis()
        current_minute = int(time.time() // _PIPELINE_WINDOW_SECONDS)

        success_key = f"{_PIPELINE_COUNTER_PREFIX}{stage}:{current_minute}:success"
        failure_key = f"{_PIPELINE_COUNTER_PREFIX}{stage}:{current_minute}:failure"

        pipe = redis_client.pipeline()
        if success:
            pipe.incr(success_key)
            pipe.expire(success_key, 1800)
        else:
            pipe.incr(failure_key)
            pipe.expire(failure_key, 1800)
            if reason:
                reason_key = f"{_PIPELINE_COUNTER_PREFIX}{stage}:{current_minute}:failure:{reason}"
                pipe.incr(reason_key)
                pipe.expire(reason_key, 1800)
        pipe.execute()

        logger.debug(
            "Pipeline stage %s: %s", stage, "success" if success else "failure",
        )

    except redis.exceptions.RedisError as e:
        logger.warning("Failed to record pipeline stage result: %s", e)


def get_stage_stats(stage: str, minutes: int = 15) -> dict:
    """Return success_count, failure_count and success_rate for the window.

    Uses one mget for all minute buckets.
    """
    stage = _canonical_stage(stage)
    try:
        redis_client = _get_redis()
        current_minute = int(time.time() // _PIPELINE_WINDOW_SECONDS)

        keys = []
        for i in range(minutes):
            minute = current_minute - i
            keys.append(f"{_PIPELINE_COUNTER_PREFIX}{stage}:{minute}:success")
            keys.append(f"{_PIPELINE_COUNTER_PREFIX}{stage}:{minute}:failure")

        values = redis_client.mget(keys)

        total_success = 0
        total_failure = 0

        for i in range(minutes):
            success_val = values[i * 2]
            failure_val = values[i * 2 + 1]
            if success_val:
                total_success += int(success_val)
            if failure_val:
                total_failure += int(failure_val)

        total = total_success + total_failure
        success_rate = (total_success / total * 100) if total > 0 else None

        return {
            "success_count": total_success,
            "failure_count": total_failure,
            "success_rate": round(success_rate, 2)
            if success_rate is not None
            else None,
            "window_minutes": minutes,
        }

    except redis.exceptions.RedisError as e:
        logger.error("Failed to get pipeline stage stats: %s", e)
        return {
            "success_count": 0,
            "failure_count": 0,
            "success_rate": None,
            "window_minutes": minutes,
        }


def get_all_stages_stats(minutes: int = 15) -> dict:
    """Return recent statistics for every pipeline stage."""
    stages = list(PIPELINE_STAGES)
    return {stage: get_stage_stats(stage, minutes) for stage in stages}


def record_throughput(stage: str, count: int = 1) -> None:
    """Record items processed for a stage in the current minute bucket."""
    stage = _canonical_stage(stage)
    try:
        redis_client = _get_redis()
        current_minute = int(time.time() // _PIPELINE_WINDOW_SECONDS)
        throughput_key = f"{_PIPELINE_COUNTER_PREFIX}{stage}:{current_minute}:throughput"

        pipe = redis_client.pipeline()
        pipe.incrby(throughput_key, count)
        pipe.expire(throughput_key, 1800)
        pipe.execute()

        logger.debug("Pipeline throughput: %s items for stage %s", count, stage)

    except redis.exceptions.RedisError as e:
        logger.warning("Failed to record pipeline throughput: %s", e)


def get_throughput_stats(stage: str, minutes: int = 15) -> dict:
    """Return total_items and items_per_minute for the recent window."""
    stage = _canonical_stage(stage)
    try:
        redis_client = _get_redis()
        current_minute = int(time.time() // _PIPELINE_WINDOW_SECONDS)

        keys = []
        for i in range(minutes):
            minute = current_minute - i
            keys.append(f"{_PIPELINE_COUNTER_PREFIX}{stage}:{minute}:throughput")

        values = redis_client.mget(keys)

        total_items = 0
        for val in values:
            if val:
                total_items += int(val)

        items_per_minute = total_items / minutes if minutes > 0 else 0

        return {
            "total_items": total_items,
            "items_per_minute": round(items_per_minute, 2),
            "window_minutes": minutes,
        }

    except redis.exceptions.RedisError as e:
        logger.error("Failed to get pipeline throughput stats: %s", e)
        return {
            "total_items": 0,
            "items_per_minute": 0,
            "window_minutes": minutes,
        }


def get_all_throughput_stats(minutes: int = 15) -> dict:
    """Return recent throughput statistics for every pipeline stage."""
    stages = list(PIPELINE_STAGES)
    return {stage: get_throughput_stats(stage, minutes) for stage in stages}


def get_stage_failure_reasons(stage: str, minutes: int = 15) -> dict[str, int]:
    """Return {reason: count} for a stage over the recent window."""
    stage = _canonical_stage(stage)
    try:
        redis_client = _get_redis()
        current_minute = int(time.time() // _PIPELINE_WINDOW_SECONDS)

        reason_counts: dict[str, int] = {}
        for i in range(minutes):
            minute = current_minute - i
            pattern = f"{_PIPELINE_COUNTER_PREFIX}{stage}:{minute}:failure:*"
            for key in redis_client.scan_iter(match=pattern, count=100):
                reason = key.split(":")[-1]
                count = int(redis_client.get(key) or 0)
                reason_counts[reason] = reason_counts.get(reason, 0) + count

        return reason_counts

    except redis.exceptions.RedisError as e:
        logger.error("Failed to get stage failure reasons: %s", e)
        return {}


def get_all_stages_failure_reasons(minutes: int = 15) -> dict[str, dict[str, int]]:
    """Return failure-reason counts for every pipeline stage."""
    stages = list(PIPELINE_STAGES)
    return {stage: get_stage_failure_reasons(stage, minutes) for stage in stages}


def clear_stage_stats(stage: Optional[str] = None) -> None:
    """Delete counter keys for one stage, or all stages when stage is None."""
    try:
        redis_client = _get_redis()

        if stage:
            pattern = f"{_PIPELINE_COUNTER_PREFIX}{_canonical_stage(stage)}:*"
        else:
            pattern = f"{_PIPELINE_COUNTER_PREFIX}*"

        # Use scan_iter to avoid blocking Redis with keys()
        keys = list(redis_client.scan_iter(match=pattern, count=500))
        if keys:
            redis_client.delete(*keys)
            logger.info("Cleared %d pipeline counter keys", len(keys))

    except redis.exceptions.RedisError as e:
        logger.error("Failed to clear pipeline stats: %s", e)
