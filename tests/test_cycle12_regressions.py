"""Regression tests for cycle 12 confirmed defects."""

from __future__ import annotations

import json
import os
import subprocess
import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from services.llm.base import BaseLLMProvider, ToolCall, ToolDefinition
from tests.test_config_validation import _base_config


class TestConfigValidationStrictTypes:
    @pytest.mark.parametrize("key", ["max_tokens", "concurrency", "timeout_seconds"])
    def test_role_numeric_boolean_is_rejected(self, key):
        from ainews_config.validation import validate_cross_file

        cfg = _base_config()
        cfg["pipeline"]["pipeline"]["selector"][key] = True
        result = validate_cross_file(cfg)

        assert not result.is_valid
        assert any(
            error.code == "SCHEDULE_OUT_OF_RANGE"
            and error.key == f"pipeline.selector.{key}"
            for error in result.errors
        )

    def test_schedule_boolean_is_rejected(self):
        from ainews_config.validation import validate_cross_file

        cfg = _base_config()
        cfg["pipeline"]["schedule"]["crawl_interval_minutes"] = True
        result = validate_cross_file(cfg)

        assert not result.is_valid
        assert any(
            error.key == "schedule.crawl_interval_minutes"
            and "must be an integer" in error.message
            for error in result.errors
        )

    @pytest.mark.parametrize("value", [True, "hot", -0.1, 2.01])
    def test_role_temperature_invalid_is_rejected(self, value):
        from ainews_config.validation import validate_cross_file

        cfg = _base_config()
        cfg["pipeline"]["pipeline"]["selector"]["temperature"] = value
        result = validate_cross_file(cfg)

        assert not result.is_valid
        assert any(
            error.key == "pipeline.selector.temperature"
            for error in result.errors
        )

    @pytest.mark.parametrize("value", [0, 0.7, 2])
    def test_role_temperature_in_range_is_accepted(self, value):
        from ainews_config.validation import validate_cross_file

        cfg = _base_config()
        cfg["pipeline"]["pipeline"]["selector"]["temperature"] = value
        result = validate_cross_file(cfg)

        assert result.is_valid, [error.message for error in result.errors]

    @pytest.mark.parametrize("value", ["", 123, ["ollama-local"], {"id": "x"}])
    def test_role_invalid_provider_value_is_rejected(self, value):
        from ainews_config.validation import validate_cross_file

        cfg = _base_config()
        cfg["pipeline"]["pipeline"]["selector"]["provider"] = value
        result = validate_cross_file(cfg)

        assert not result.is_valid
        assert any(
            error.code == "ROLE_PROVIDER_MISSING"
            and error.key == "pipeline.selector.provider"
            and "invalid provider value" in error.message
            for error in result.errors
        )


class TestArticleIdValidation:
    def test_validate_article_id_rejects_boolean(self):
        from services.validation import ValidationError, validate_article_id

        with pytest.raises(ValidationError):
            validate_article_id(True)
        assert validate_article_id(1) == 1

    def test_validate_bulk_ids_rejects_boolean(self):
        from services.validation import ValidationError, validate_bulk_ids

        with pytest.raises(ValidationError):
            validate_bulk_ids([True])
        assert validate_bulk_ids([1, 2]) == [1, 2]


class TestBootstrapBooleanValidation:
    @staticmethod
    def _valid_data():
        return {
            "version": 1,
            "deployment": {
                "profile": "docker-local",
                "port": 5000,
                "site_url": "http://localhost:5000",
            },
            "admin": {
                "username": "admin",
                "password_env": "ADMIN_PASSWORD",
            },
            "provider": {
                "type": "ollama",
                "id": "ollama-local",
                "base_url": "http://localhost:11434/v1",
                "default_model": "auto",
            },
            "pipeline": {"profile": "balanced"},
            "sources": {"profile": "minimal"},
            "newsletter": {"enabled": False},
            "start": False,
        }

    def test_boolean_version_is_rejected(self):
        from ainews_cli.schema import BootstrapValidationError, validate_bootstrap

        data = self._valid_data()
        data["version"] = True
        with pytest.raises(BootstrapValidationError, match="Unsupported schema version"):
            validate_bootstrap(data)

    def test_boolean_port_is_rejected(self):
        from ainews_cli.schema import BootstrapValidationError, validate_bootstrap

        data = self._valid_data()
        data["deployment"]["port"] = True
        with pytest.raises(BootstrapValidationError, match="Invalid port"):
            validate_bootstrap(data)

    def test_valid_bootstrap_still_passes(self):
        from ainews_cli.schema import validate_bootstrap

        assert validate_bootstrap(self._valid_data())["version"] == 1


class TestThemeManifestValidation:
    @pytest.mark.parametrize("version", [True, False, "1", None, 2, 999, 1.0])
    def test_load_manifest_rejects_invalid_schema_version(self, tmp_path, version):
        from services.themes.manifest import load_manifest

        path = tmp_path / "manifest.json"
        path.write_text(
            json.dumps({"schema_version": version, "entries": []}),
            encoding="utf-8",
        )
        with pytest.raises(ValueError):
            load_manifest(path)

    def test_load_manifest_accepts_supported_schema_version(self, tmp_path):
        from services.themes.manifest import MANIFEST_SCHEMA_VERSION, load_manifest

        path = tmp_path / "manifest.json"
        path.write_text(
            json.dumps({"schema_version": 1, "entries": []}),
            encoding="utf-8",
        )
        manifest = load_manifest(path)
        assert manifest.schema_version == MANIFEST_SCHEMA_VERSION

    @pytest.mark.parametrize(
        ("version", "expected_code"),
        [
            (True, "themes.manifest.invalid_schema_version"),
            ("bad", "themes.manifest.invalid_schema_version"),
            (None, "themes.manifest.invalid_schema_version"),
            (999, "themes.manifest.unsupported_schema_version"),
        ],
    )
    def test_load_bundled_manifest_reports_bad_schema_version(
        self, tmp_path, monkeypatch, version, expected_code
    ):
        import services.themes.loader as loader
        from services.themes.manifest import MANIFEST_SCHEMA_VERSION

        monkeypatch.setattr(loader, "_BUNDLED_PACKAGE", "missing_cycle12_themes")
        (tmp_path / "manifest.json").write_text(
            json.dumps({"schema_version": version, "entries": []}),
            encoding="utf-8",
        )
        manifest, diagnostics = loader.load_bundled_manifest(theme_dir=tmp_path)

        assert manifest.entries == ()
        assert manifest.schema_version == MANIFEST_SCHEMA_VERSION
        assert any(
            diagnostic.code == expected_code
            and diagnostic.severity.value == "error"
            for diagnostic in diagnostics
        )


class _FakeToolProvider(BaseLLMProvider):
    default_model = "fake-tool-model"

    def __init__(self, responses):
        super().__init__("fake-tool-provider", {})
        self._responses = list(responses)
        self.recorded_successes = []
        self.captured_messages = []

    def _create_client(self):
        return None

    def chat(self, *args, **kwargs):
        raise NotImplementedError

    def chat_streaming(self, *args, **kwargs):
        return iter(())

    def _chat_with_schema(self, *args, **kwargs):
        raise NotImplementedError

    def _call_api_with_tools(self, **kwargs):
        self.captured_messages.append([dict(message) for message in kwargs["messages"]])
        return self._responses.pop(0)

    def _extract_text_and_tool_calls(self, response):
        return response

    def _format_tool_result(self, tool_call, result_content):
        return {"role": "tool", "tool_call_id": tool_call.id, "content": result_content}

    def _record_success(self, model, **kwargs):
        self.recorded_successes.append({"model": model, **kwargs})


class TestChatWithTools:
    def test_tool_runtime_error_is_returned_to_model(self):
        def explode(**_kwargs):
            raise RuntimeError("kaboom")

        provider = _FakeToolProvider([
            (
                ("thinking", [ToolCall(id="call-1", name="explode", arguments={})]),
                {
                    "usage": {
                        "prompt_tokens": 10,
                        "completion_tokens": 5,
                        "total_tokens": 15,
                        "cached_tokens": 2,
                    }
                },
            ),
            (
                ("final answer", []),
                {
                    "usage": {
                        "prompt_tokens": 8,
                        "completion_tokens": 4,
                        "total_tokens": 12,
                    }
                },
            ),
        ])
        tools = [
            ToolDefinition(
                name="explode",
                description="raises",
                parameters={},
                fn=explode,
            )
        ]
        result = provider.chat_with_tools(
            messages=[{"role": "user", "content": "hi"}],
            tools=tools,
            tool_choice=None,
            model=None,
            system=None,
            temperature=0.0,
            max_tokens=100,
            max_iterations=5,
        )

        assert result.text == "final answer"
        assert result.model == "fake-tool-model"
        assert result.tokens_used == 27
        assert result.input_tokens == 18
        assert result.output_tokens == 9
        assert result.cached_tokens == 2
        assert result.latency_ms > 0
        assert result.tool_calls == []
        assert any(
            message.get("content") == "Error: kaboom"
            for message in provider.captured_messages[1]
        )
        assert len(provider.recorded_successes) == 2
        first = provider.recorded_successes[0]
        assert first["model"] == "fake-tool-model"
        assert first["tokens_used"] == 15
        assert first["input_tokens"] == 10
        assert first["output_tokens"] == 5
        assert first["cached_tokens"] == 2
        assert first["latency_ms"] > 0
        assert provider.recorded_successes[1]["tokens_used"] == 12

    def test_exhausted_loop_preserves_text_and_usage(self):
        def ping(**_kwargs):
            return "pong"

        provider = _FakeToolProvider([
            (
                ("partial one", [ToolCall(id="call-1", name="ping", arguments={})]),
                {"usage": {"prompt_tokens": 10, "completion_tokens": 7, "total_tokens": 17}},
            ),
            (
                ("partial two", [ToolCall(id="call-2", name="ping", arguments={})]),
                {"usage": {"prompt_tokens": 20, "completion_tokens": 8, "total_tokens": 28}},
            ),
        ])
        result = provider.chat_with_tools(
            messages=[{"role": "user", "content": "hi"}],
            tools=[ToolDefinition(name="ping", description="", parameters={}, fn=ping)],
            tool_choice=None,
            model=None,
            system=None,
            temperature=0.0,
            max_tokens=100,
            max_iterations=2,
        )

        assert result.text == "partial one\npartial two"
        assert result.tokens_used == 45
        assert result.input_tokens == 30
        assert result.output_tokens == 15
        assert result.cached_tokens == 0
        assert result.latency_ms > 0
        assert result.tool_calls == []
        assert len(provider.recorded_successes) == 2
        assert any(
            message.get("content") == "pong"
            for message in provider.captured_messages[1]
        )

    def test_final_response_populates_usage_and_records_success(self):
        provider = _FakeToolProvider([
            (
                ("hello", []),
                {
                    "usage": {
                        "input_tokens": 4,
                        "output_tokens": 6,
                        "prompt_tokens_details": {"cached_tokens": 2},
                    }
                },
            ),
        ])
        result = provider.chat_with_tools(
            messages=[{"role": "user", "content": "hi"}],
            tools=[],
            tool_choice=None,
            model=None,
            system=None,
            temperature=0.0,
            max_tokens=100,
        )

        assert result.text == "hello"
        assert result.tokens_used == 10
        assert result.input_tokens == 4
        assert result.output_tokens == 6
        assert result.cached_tokens == 2
        assert result.latency_ms > 0
        assert len(provider.recorded_successes) == 1
        entry = provider.recorded_successes[0]
        assert entry["model"] == "fake-tool-model"
        assert entry["tokens_used"] == 10
        assert entry["input_tokens"] == 4
        assert entry["output_tokens"] == 6
        assert entry["cached_tokens"] == 2
        assert entry["latency_ms"] > 0


class TestTokenUsageExtraction:
    def test_openai_dict_and_attribute_formats(self):
        from services.llm.base import _extract_token_usage

        assert _extract_token_usage(
            {"usage": {"prompt_tokens": 10, "completion_tokens": 5}}
        ) == (15, 10, 5, 0)
        response = SimpleNamespace(
            usage=SimpleNamespace(
                prompt_tokens=10,
                completion_tokens=5,
                prompt_tokens_details=SimpleNamespace(cached_tokens=4),
            )
        )
        assert _extract_token_usage(response) == (15, 10, 5, 4)

    def test_provider_specific_usage_formats(self):
        from services.llm.base import _extract_token_usage

        anthropic = SimpleNamespace(
            usage=SimpleNamespace(input_tokens=10, output_tokens=5)
        )
        assert _extract_token_usage(anthropic) == (15, 10, 5, 0)
        ollama = {"prompt_eval_count": 10, "eval_count": 5}
        assert _extract_token_usage(ollama) == (15, 10, 5, 0)
        gemini = SimpleNamespace(
            usage_metadata=SimpleNamespace(
                prompt_token_count=10,
                candidates_token_count=5,
                total_token_count=20,
                cached_content_token_count=3,
            )
        )
        assert _extract_token_usage(gemini) == (20, 10, 5, 3)

    def test_invalid_usage_values_become_zero(self):
        from services.llm.base import _extract_token_usage

        raw = {"usage": {"prompt_tokens": True, "completion_tokens": "bad"}}
        assert _extract_token_usage(raw) == (0, 0, 0, 0)


class TestLikePatternEscaping:
    def test_search_articles_treats_wildcards_literally(self, app):
        from extensions import db
        from services.subagent.tools import _context_tool_search_articles
        from tests.factories import create_article, create_source

        db.create_all()
        source = create_source(
            source_key="cycle12-like-search",
            name="Cycle12 search",
        )
        create_article(source=source, original_title="100% literal marker")
        create_article(source=source, original_title="100 percent wildcard target")
        create_article(source=source, original_title="a_b literal marker")
        create_article(source=source, original_title="axb wildcard target")
        db.session.commit()

        percent_matches = json.loads(
            _context_tool_search_articles("100%", limit=10)
        )
        percent_titles = {item["title"] for item in percent_matches}
        assert "100% literal marker" in percent_titles
        assert "100 percent wildcard target" not in percent_titles

        underscore_matches = json.loads(
            _context_tool_search_articles("a_b", limit=10)
        )
        underscore_titles = {item["title"] for item in underscore_matches}
        assert "a_b literal marker" in underscore_titles
        assert "axb wildcard target" not in underscore_titles

    def test_trend_memory_topic_filter_escapes_wildcards(self, app, auth_client):
        from extensions import db
        from models import TrendMemory

        db.create_all()
        db.session.add_all([
            TrendMemory(
                topic="cycle12_a_b_literal",
                signal="literal-signal-marker",
                importance=1,
            ),
            TrendMemory(
                topic="cycle12_axb_wildcard",
                signal="wildcard-signal-marker",
                importance=1,
            ),
        ])
        db.session.commit()

        response = auth_client.get("/admin/trend-memory?topic=cycle12_a_b")
        assert response.status_code == 200
        body = response.get_data(as_text=True)
        assert "literal-signal-marker" in body
        assert "wildcard-signal-marker" not in body


class TestValidateOpusFailures:
    @staticmethod
    def _probe_output(duration: str = "1.0") -> str:
        return (
            "codec_name=opus\n"
            "format_name=ogg\n"
            "sample_rate=48000\n"
            "channels=1\n"
            f"duration={duration}\n"
        )

    @staticmethod
    def _audio_file(tmp_path):
        path = tmp_path / "sample.ogg"
        path.write_bytes(b"OggS-test-data")
        return path

    def test_ffprobe_timeout_maps_to_probe_invalid(self, app, tmp_path, monkeypatch):
        from extensions import db
        from services.tts import storage

        db.create_all()
        path = self._audio_file(tmp_path)
        mock_run = MagicMock(
            side_effect=subprocess.TimeoutExpired("ffprobe", 15)
        )
        monkeypatch.setattr(storage.subprocess, "run", mock_run)
        with pytest.raises(ValueError, match="audio_probe_invalid"):
            storage.validate_opus(path)

    def test_ffprobe_process_error_maps_to_probe_invalid(
        self, app, tmp_path, monkeypatch
    ):
        from extensions import db
        from services.tts import storage

        db.create_all()
        path = self._audio_file(tmp_path)
        mock_run = MagicMock(
            side_effect=subprocess.CalledProcessError(1, "ffprobe")
        )
        monkeypatch.setattr(storage.subprocess, "run", mock_run)
        with pytest.raises(ValueError, match="audio_probe_invalid"):
            storage.validate_opus(path)

    def test_malformed_duration_maps_to_duration_invalid(
        self, app, tmp_path, monkeypatch
    ):
        from extensions import db
        from services.tts import storage

        db.create_all()
        path = self._audio_file(tmp_path)
        probe = SimpleNamespace(
            stdout=self._probe_output("not-a-number"),
            returncode=0,
            stderr="",
        )
        monkeypatch.setattr(storage.subprocess, "run", MagicMock(return_value=probe))
        with pytest.raises(ValueError, match="audio_duration_invalid"):
            storage.validate_opus(path)

    def test_missing_ffmpeg_maps_to_ffmpeg_unavailable(
        self, app, tmp_path, monkeypatch
    ):
        from extensions import db
        from services.tts import storage

        db.create_all()
        path = self._audio_file(tmp_path)
        probe = SimpleNamespace(
            stdout=self._probe_output(),
            returncode=0,
            stderr="",
        )
        mock_run = MagicMock(side_effect=[probe, FileNotFoundError("ffmpeg")])
        monkeypatch.setattr(storage.subprocess, "run", mock_run)
        with pytest.raises(ValueError, match="ffmpeg_unavailable"):
            storage.validate_opus(path)

    def test_ffmpeg_timeout_maps_to_decode_invalid(
        self, app, tmp_path, monkeypatch
    ):
        from extensions import db
        from services.tts import storage

        db.create_all()
        path = self._audio_file(tmp_path)
        probe = SimpleNamespace(
            stdout=self._probe_output(),
            returncode=0,
            stderr="",
        )
        mock_run = MagicMock(
            side_effect=[probe, subprocess.TimeoutExpired("ffmpeg", 60)]
        )
        monkeypatch.setattr(storage.subprocess, "run", mock_run)
        with pytest.raises(ValueError, match="audio_decode_invalid"):
            storage.validate_opus(path)


class TestCleanupTTSUsesUTC:
    def test_retention_uses_utc_epoch_in_non_utc_timezone(self, app, monkeypatch):
        from extensions import db
        from services.tts.storage import storage_root
        from tasks.tts import cleanup_tts_storage

        db.create_all()
        app.config["TTS_STORAGE_ROOT"] = "tts-cycle12-cleanup"
        monkeypatch.setattr(
            "services.tts.settings.value",
            lambda name, fallback: 1 if name == "retention_days" else fallback,
        )
        root = storage_root()
        now = time.time()
        recent = root / "recent-cycle12.ogg"
        recent.write_bytes(b"recent")
        os.utime(recent, (now - 23 * 3600, now - 23 * 3600))
        expired = root / "expired-cycle12.ogg"
        expired.write_bytes(b"expired")
        os.utime(expired, (now - 25 * 3600, now - 25 * 3600))

        previous_tz = os.environ.get("TZ")
        os.environ["TZ"] = "America/New_York"
        time.tzset()
        try:
            result = cleanup_tts_storage.run()
        finally:
            if previous_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = previous_tz
            time.tzset()

        assert recent.exists()
        assert not expired.exists()
        assert result["removed_files"] == 1
