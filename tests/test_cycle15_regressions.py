"""Regression tests for cycle 15 confirmed defects."""

from __future__ import annotations

import hashlib
from unittest.mock import MagicMock

import pytest
import requests
from typer.testing import CliRunner

from ainews_cli import exit_codes
from ainews_cli.main import app

runner = CliRunner()


@pytest.fixture
def cli_paths(tmp_path):
    from ainews_cli.main import _ctx as global_ctx

    global_ctx.config = None
    global_ctx.paths = None
    global_ctx._explicit_paths = {
        "env_file": tmp_path / ".env",
        "providers_file": tmp_path / "providers.yaml",
        "pipeline_file": tmp_path / "pipeline.yaml",
        "sources_file": tmp_path / "sources.yaml",
        "topics_file": tmp_path / "topics.yaml",
        "config_dir": tmp_path,
        "data_dir": tmp_path,
        "state_dir": tmp_path,
        "backup_dir": tmp_path,
    }
    yield tmp_path
    global_ctx.config = None
    global_ctx.paths = None
    global_ctx._explicit_paths = {}


def _write_cli_files(paths, providers_yaml: str) -> None:
    (paths / ".env").write_text("SECRET_KEY=test-secret\n")
    (paths / "providers.yaml").write_text(providers_yaml)
    (paths / "pipeline.yaml").write_text("pipeline: {}\n")
    (paths / "sources.yaml").write_text("- name: test\n  type: rss\n")
    (paths / "topics.yaml").write_text("ai:\n  display_name: AI\n")


class TestNormalizeUrlMalformedInput:
    @pytest.mark.parametrize("url", ["//[", "http://[::1"])
    def test_malformed_bracket_urls_return_empty(self, url):
        from utils.url import normalize_url

        assert normalize_url(url) == ""

    def test_valid_url_normalization_is_unchanged(self):
        from utils.url import normalize_url

        assert (
            normalize_url("HTTPS://www.Example.com/path/?utm_source=x&b=2&a=1#frag")
            == "https://example.com/path?a=1&b=2"
        )

    def test_adapter_hash_falls_back_to_title_for_malformed_url(self):
        from adapters.base import BaseSourceAdapter

        expected = hashlib.sha256(b"Fallback title").hexdigest()[:16]
        assert BaseSourceAdapter._hash_ext_id("http://[", "Fallback title") == expected


def _redirect_session(location: str):
    from utils.pinned_http import PinnedSSRFSessionMixin

    class RedirectSession(PinnedSSRFSessionMixin, requests.Session):
        def __init__(self):
            super().__init__()
            self.location = location
            self.responses = []

        def _resolve_pinned_ip(self, url: str, allow_private: bool) -> str:
            raise AssertionError("resolve should not run for malformed redirects")

        def _send_hop(self, request, allow_private, **kwargs):
            resp = requests.Response()
            resp.status_code = 302
            resp.url = request.url
            resp.headers["Location"] = self.location
            resp.raw = MagicMock()
            self.responses.append(resp)
            return resp

    return RedirectSession()


class TestPinnedHttpMalformedRedirect:
    @pytest.mark.parametrize("location", ["http://[", "http://example.com:bad"])
    def test_malformed_location_raises_unsafe_url_and_closes_response(self, location):
        from utils.url import UnsafeURLError

        request = requests.Request("GET", "https://example.com/start").prepare()
        with _redirect_session(location) as session:
            with pytest.raises(UnsafeURLError, match="Invalid redirect location"):
                session.send(request, allow_redirects=True)
            assert session.responses
            assert session.responses[0].raw.close.called
            assert session.responses[0].raw.release_conn.called


class TestDeserializeEmbeddingValidation:
    @pytest.mark.parametrize(
        "payload",
        [
            '"text"',
            "123",
            "true",
            "null",
            '{"a": 1}',
            '[1, "2"]',
            "[true]",
            "[null]",
            "[[1]]",
            "not-json",
            "",
            "NaN",
            "[NaN]",
            "[Infinity]",
            "[" + "9" * 400 + "]",
        ],
    )
    def test_malformed_payloads_return_none(self, payload):
        from services.embeddings import deserialize_embedding

        assert deserialize_embedding(payload) is None

    @pytest.mark.parametrize(
        ("payload", "expected"),
        [
            ("[1, 2.5, -3]", [1.0, 2.5, -3.0]),
            ("[]", []),
            ("[0, 1e3]", [0.0, 1000.0]),
        ],
    )
    def test_valid_numeric_lists_return_floats(self, payload, expected):
        from services.embeddings import deserialize_embedding

        assert deserialize_embedding(payload) == expected


class TestProviderEndpointValidation:
    @pytest.mark.parametrize(
        "endpoint",
        [
            "http://localhost:bad",
            "http://localhost:99999",
            "localhost:11434",
            "://",
            "",
            "   ",
            "http://[",
        ],
    )
    def test_ollama_rejects_invalid_endpoint(self, endpoint):
        from ainews_cli.providers.ollama import OllamaProviderAdapter

        with pytest.raises(ValueError):
            OllamaProviderAdapter().normalize_endpoint({"endpoint": endpoint})

    @pytest.mark.parametrize("endpoint", ["http://eggpool:bad", "eggpool:11300", ""])
    def test_eggpool_rejects_invalid_endpoint(self, endpoint):
        from ainews_cli.providers.eggpool import EggPoolProviderAdapter

        with pytest.raises(ValueError):
            EggPoolProviderAdapter().normalize_endpoint({"endpoint": endpoint})

    @pytest.mark.parametrize(
        "adapter_path",
        [
            "ainews_cli.providers.openai:OpenAIProviderAdapter",
            "ainews_cli.providers.anthropic:AnthropicProviderAdapter",
            "ainews_cli.providers.generic:GenericProviderAdapter",
        ],
    )
    @pytest.mark.parametrize("url_value", ["not-a-url", "", "ftp://example.com", "http://["])
    def test_base_url_adapters_reject_invalid_endpoints(self, adapter_path, url_value):
        import importlib

        module_name, class_name = adapter_path.split(":")
        adapter_cls = getattr(importlib.import_module(module_name), class_name)
        with pytest.raises(ValueError):
            adapter_cls().normalize_endpoint({"base_url": url_value})

    def test_valid_endpoints_normalize_without_trailing_slash(self):
        from ainews_cli.providers.generic import GenericProviderAdapter
        from ainews_cli.providers.ollama import OllamaProviderAdapter

        ollama = OllamaProviderAdapter().normalize_endpoint(
            {"endpoint": "http://custom:9999/"}
        )
        assert ollama.base_url == "http://custom:9999"
        assert ollama.display_url == "http://custom:9999"

        generic = GenericProviderAdapter().normalize_endpoint(
            {"base_url": "http://local:8000/v1/"}
        )
        assert generic.base_url == "http://local:8000/v1"


class TestProviderCliValidationErrors:
    def test_providers_add_rejects_malformed_endpoint(self, cli_paths):
        providers_yaml = "default_provider: null\nproviders: {}\n"
        _write_cli_files(cli_paths, providers_yaml)
        result = runner.invoke(
            app,
            ["providers-add", "--type", "ollama", "--skip-probe"],
            input="http://localhost:bad\n\n",
            env={"HOME": str(cli_paths)},
        )

        assert result.exit_code == exit_codes.VALIDATION_ERROR
        combined = result.output + (getattr(result, "stderr", "") or "")
        assert "Invalid provider configuration" in combined
        assert (cli_paths / "providers.yaml").read_text() == providers_yaml

    def test_probe_single_reports_invalid_provider_configuration(self):
        from ainews_cli.providers.commands import _probe_single

        result = _probe_single(
            "broken",
            {"type": "ollama", "endpoint": "http://localhost:bad"},
        )
        assert result["success"] is False
        assert "Invalid provider configuration" in result["error"]

    def test_providers_test_reports_invalid_provider_configuration(self, cli_paths):
        providers_yaml = (
            "default_provider: broken\n"
            "providers:\n"
            "  broken:\n"
            "    type: ollama\n"
            "    enabled: true\n"
            "    endpoint: http://localhost:bad\n"
        )
        _write_cli_files(cli_paths, providers_yaml)
        result = runner.invoke(
            app,
            ["providers-test", "broken"],
            env={"HOME": str(cli_paths)},
        )

        assert result.exit_code == exit_codes.GENERAL_ERROR
        combined = result.output + (getattr(result, "stderr", "") or "")
        assert "Invalid provider configuration" in combined

    def test_providers_models_rejects_invalid_provider_configuration(self, cli_paths):
        providers_yaml = (
            "default_provider: broken\n"
            "providers:\n"
            "  broken:\n"
            "    type: ollama\n"
            "    enabled: true\n"
            "    endpoint: http://localhost:bad\n"
        )
        _write_cli_files(cli_paths, providers_yaml)
        result = runner.invoke(
            app,
            ["providers-models", "broken"],
            env={"HOME": str(cli_paths)},
        )

        assert result.exit_code == exit_codes.VALIDATION_ERROR
        combined = result.output + (getattr(result, "stderr", "") or "")
        assert "Invalid provider configuration" in combined
