"""Tests for metrics service."""

import time


class TestMetricsExpansion:
    def test_time_histogram(self):
        from services.metrics import get_metrics, reset_metrics, time_histogram

        reset_metrics()
        with time_histogram("test.duration"):
            time.sleep(0.01)

        metrics = get_metrics().get_metrics()
        assert "test.duration" in metrics["histograms"]
        assert metrics["histograms"]["test.duration"]["count"] == 1

    def test_record_request(self):
        from services.metrics import get_metrics, record_request, reset_metrics

        reset_metrics()
        record_request("GET", 200, 42.5)

        metrics = get_metrics().get_metrics()
        assert "http_requests_total{method=GET,status=200}" in metrics["counters"]


class _FakeHistogramRedis:
    def __init__(self, histograms: dict[str, list[str]]):
        self.histograms = histograms

    def scan_iter(self, pattern: str):
        prefix = pattern.rstrip("*")
        return [key for key in self.histograms if key.startswith(prefix)]

    def lrange(self, key: str, start: int, end: int) -> list[str]:
        return self.histograms.get(key, [])


class TestRedisHistograms:
    def test_histograms_render_for_metrics_and_prometheus(self):
        from services.metrics import MetricsCollector

        redis = _FakeHistogramRedis(
            {"metrics:histogram:http_request_duration_ms": ["10.0", "20.0"]},
        )
        collector = MetricsCollector(redis_client=redis)

        data = collector.get_metrics()
        histogram = data["histograms"]["http_request_duration_ms"]
        assert histogram["count"] == 2
        assert histogram["avg"] == 15.0

        output = collector.get_prometheus()
        assert "http_request_duration_ms_count 2" in output
        assert "http_request_duration_ms_sum 30.0" in output
