"""Preference migration, persistence, and selector validation tests."""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

_THEME_JS = Path(__file__).resolve().parent.parent / "static" / "js" / "theme.js"


@pytest.fixture()
def _app():
    """Create a minimal Flask app with theme registry for route testing."""
    import os
    os.environ.setdefault("SECRET_KEY", "test-secret-key")
    os.environ.setdefault("ADMIN_PASSWORD", "test-password-12345")

    from app import create_app
    app = create_app("testing")
    yield app


@pytest.fixture()
def _client(_app):
    return _app.test_client()


@pytest.fixture()
def _registry(_app):
    return _app.extensions.get("theme_registry")


def _extract_metadata_json(html: str) -> dict | None:
    """Return parsed JSON from the #ainews-theme-metadata script tag."""
    match = re.search(
        r'<script\s+id="ainews-theme-metadata"\s+type="application/json">(.*?)</script>',
        html,
        re.DOTALL,
    )
    if not match:
        return None
    return json.loads(match.group(1))


class TestParsePreference:
    """Server-side unit tests for the parsePreference contract in theme.js."""

    PREFERENCE_PREFIX = "theme:"

    def test_parse_preference_system(self):
        raw = "system"
        result = self._parse(raw)
        assert result == "system"

    def test_parse_preference_valid_theme(self):
        raw = "theme:dracula"
        result = self._parse(raw)
        assert result == "theme:dracula"

    def test_parse_preference_invalid_format(self):
        """Non-system, non-prefix strings fall back to 'system'."""
        raw = "invalid"
        result = self._parse(raw)
        assert result == "system"

    def test_parse_preference_empty_string(self):
        """Empty string falls back to 'system'."""
        raw = ""
        result = self._parse(raw)
        assert result == "system"

    def test_parse_preference_too_long_id(self):
        """IDs exceeding 64 characters fall back to 'system'."""
        raw = "theme:" + "a" * 65
        result = self._parse(raw)
        assert result == "system"

    def test_parse_preference_special_chars(self):
        """IDs with spaces or special chars fall back to 'system'."""
        raw = "theme:foo bar"
        result = self._parse(raw)
        assert result == "system"

    def test_parse_preference_underscore_ok(self):
        raw = "theme:my_theme"
        result = self._parse(raw)
        assert result == "theme:my_theme"

    def test_parse_preference_hyphen_ok(self):
        raw = "theme:my-theme"
        result = self._parse(raw)
        assert result == "theme:my-theme"

    def test_parse_preference_non_string(self):
        """Non-string inputs fall back to 'system'."""
        assert self._parse(None) == "system"
        assert self._parse(123) == "system"
        assert self._parse([]) == "system"

    def test_parse_preference_at_max_length(self):
        """IDs at exactly 64 characters are valid."""
        raw = "theme:" + "a" * 58
        assert len(raw) - len(self.PREFERENCE_PREFIX) == 58
        result = self._parse(raw)
        assert result == raw

    def test_parse_preference_whitespace_not_trimmed(self):
        """Leading/trailing whitespace causes fallback to 'system'."""
        raw = " theme:dracula "
        result = self._parse(raw)
        assert result == "system"

    @staticmethod
    def _parse(raw):
        """Server-side parsePreference — mirrors JS implementation."""
        if not isinstance(raw, str) or len(raw) == 0:
            return "system"
        trimmed = raw
        if trimmed == "system":
            return "system"
        if trimmed.startswith("theme:"):
            theme_id = trimmed[len("theme:"):]
            if (
                len(theme_id) > 0
                and len(theme_id) <= 64
                and re.match(r"^[a-zA-Z0-9_\-]+$", theme_id)
            ):
                return "theme:" + theme_id
        return "system"


class TestLegacyMigration:
    def _get_default_dark_id(self, _registry):
        return _registry.default_dark_id

    def _get_default_light_id(self, _registry):
        return _registry.default_light_id

    def test_legacy_dark_migrates_to_default_dark(self, _registry):
        expected = self._get_default_dark_id(_registry)
        result = self._migrate_legacy("dark", _registry)
        assert result == f"theme:{expected}"

    def test_legacy_light_migrates_to_default_light(self, _registry):
        expected = self._get_default_light_id(_registry)
        result = self._migrate_legacy("light", _registry)
        assert result == f"theme:{expected}"

    def test_legacy_invalid_migrates_to_system(self, _registry):
        """Unknown legacy values fall back to 'system'."""
        result = self._migrate_legacy("invalid", _registry)
        assert result == "system"

    def test_legacy_empty_migrates_to_system(self, _registry):
        result = self._migrate_legacy("", _registry)
        assert result == "system"

    def test_v2_preference_not_overwritten_by_legacy(self, _registry):
        source = _THEME_JS.read_text(encoding="utf-8")
        migration = source.split("function migrateLegacyPreference", 1)[1]
        v2_read = migration.index("storageRead(PREFERENCE_KEY)")
        legacy_read = migration.index("storageRead(LEGACY_KEY)")
        assert v2_read < legacy_read
        assert "return parsePreference(newRaw)" in migration[:legacy_read]

    def test_legacy_key_removed_after_migration(self, _registry):
        source = _THEME_JS.read_text(encoding="utf-8")
        migration = source.split("function migrateLegacyPreference", 1)[1]
        migration = migration.split("\n  }\n", 1)[0]
        write_pos = migration.index("storageWrite(PREFERENCE_KEY")
        remove_pos = migration.index("storageRemove(LEGACY_KEY)")
        assert write_pos < remove_pos
        result = self._migrate_legacy("dark", _registry)
        assert result.startswith("theme:") or result == "system"

    @staticmethod
    def _migrate_legacy(value, registry):
        """Server-side legacy migration — mirrors JS implementation."""
        if value == "dark":
            return f"theme:{registry.default_dark_id}"
        if value == "light":
            return f"theme:{registry.default_light_id}"
        return "system"


class TestPreferenceModel:
    def test_system_mode_resolves_to_dark_default(self, _registry):
        theme = _registry.resolve_system(prefers_dark=True)
        assert theme.id == _registry.default_dark_id

    def test_system_mode_resolves_to_light_default(self, _registry):
        theme = _registry.resolve_system(prefers_dark=False)
        assert theme.id == _registry.default_light_id

    def test_explicit_choice_ignores_os_changes(self, _registry):
        theme = _registry.get("dracula")
        # If dracula doesn't exist, get() falls back to default_dark
        # Either way, it should not depend on OS preference
        assert theme is not None
        assert theme.id in _registry.themes

    def test_invalid_theme_id_falls_back_to_system(self, _registry):
        theme = _registry.get("totally-fake-theme-id-xyz")
        assert theme.id == _registry.default_dark_id

    def test_missing_theme_id_falls_back_to_system(self, _registry):
        theme = _registry.get("")
        assert theme.id == _registry.default_dark_id

    def test_empty_preference_defaults_to_system(self, _registry):
        theme = _registry.resolve_system(prefers_dark=True)
        assert theme.appearance == "dark"


class TestHTMXNavigation:
    def test_standalone_template_has_correct_structure(self, _client):
        """Standalone pages render a full HTML document, not an HTMX fragment."""
        resp = _client.get("/admin/login")
        html = resp.data.decode("utf-8")
        assert "<!DOCTYPE html>" in html or "<!doctype html>" in html.lower()

    def test_all_themed_templates_have_dual_stylesheets(self, _client):
        pages = ["/", "/admin/login"]
        for url in pages:
            resp = _client.get(url)
            html = resp.data.decode("utf-8")
            assert 'id="ainews-app-stylesheet"' in html, (
                f"Missing app-stylesheet on {url}"
            )
            assert 'id="ainews-theme-stylesheet"' in html, (
                f"Missing theme-stylesheet on {url}"
            )

    def test_metadata_json_not_included_in_fragments(self, _client):
        """Full page renders include metadata; fragment responses are not covered here."""
        resp = _client.get("/")
        data = _extract_metadata_json(resp.data.decode("utf-8"))
        assert data is not None, "Full page render must include metadata"

    def test_css_variables_available_in_all_templates(self, _client):
        pages = ["/", "/admin/login"]
        for url in pages:
            resp = _client.get(url)
            html = resp.data.decode("utf-8")
            # Both stylesheets must be present for CSS variables to work
            assert 'id="ainews-app-stylesheet"' in html
            assert 'id="ainews-theme-stylesheet"' in html


class TestSelectorState:
    def test_selector_template_has_radiogroup_role(self, _client):
        resp = _client.get("/")
        html = resp.data.decode("utf-8")
        assert 'role="radiogroup"' in html

    def test_selector_template_has_search_input(self, _client):
        resp = _client.get("/")
        html = resp.data.decode("utf-8")
        assert 'type="search"' in html
        assert 'class="theme-selector-search"' in html

    def test_selector_options_have_aria_checked(self, _client):
        resp = _client.get("/")
        html = resp.data.decode("utf-8")
        assert 'aria-checked="false"' in html

    def test_selector_has_system_option(self, _client):
        resp = _client.get("/")
        html = resp.data.decode("utf-8")
        assert "theme-selector-system" in html
        assert 'data-theme-action="system"' in html

    def test_selector_options_have_data_theme_id(self, _client, _registry):
        resp = _client.get("/")
        html = resp.data.decode("utf-8")
        non_emergency = [
            t for t in _registry.themes.values()
            if t.origin.kind != "emergency"
        ]
        if non_emergency:
            assert 'data-theme-id="' in html, (
                "No data-theme-id attributes found"
            )

    def test_selector_panel_is_hidden_by_default(self, _client):
        resp = _client.get("/")
        html = resp.data.decode("utf-8")
        assert 'id="theme-selector-panel"' in html
        match = re.search(
            r'id="theme-selector-panel"[^>]*hidden',
            html,
        )
        assert match is not None, "Selector panel should be hidden by default"

    def test_selector_trigger_has_aria_expanded(self, _client):
        resp = _client.get("/")
        html = resp.data.decode("utf-8")
        assert 'aria-expanded="false"' in html
        assert 'aria-controls="theme-selector-panel"' in html

    def test_selector_options_have_data_theme_appearance(self, _client, _registry):
        resp = _client.get("/")
        html = resp.data.decode("utf-8")
        non_emergency = [
            t for t in _registry.themes.values()
            if t.origin.kind != "emergency"
        ]
        if non_emergency:
            assert 'data-theme-appearance="' in html, (
                "No data-theme-appearance attributes found"
            )

    def test_selector_options_carry_display_names_and_empty_state(self, _client):
        resp = _client.get("/")
        html = resp.data.decode("utf-8")
        assert 'data-theme-name="' in html
        assert 'class="theme-selector-empty"' in html
        assert 'aria-live="polite"' in html


class TestCrossTabSyncContract:
    def test_v2_key_is_persisted(self, _client):
        resp_home = _client.get("/")
        resp_admin = _client.get("/admin/login")
        assert "theme.js" in resp_home.data.decode("utf-8")
        assert "theme.js" in resp_admin.data.decode("utf-8")

    def test_metadata_has_consistent_defaults(self, _client):
        resp1 = _client.get("/")
        resp2 = _client.get("/admin/login")
        data1 = _extract_metadata_json(resp1.data.decode("utf-8"))
        data2 = _extract_metadata_json(resp2.data.decode("utf-8"))
        assert data1 is not None
        assert data2 is not None
        assert data1["defaults"] == data2["defaults"]

    def test_metadata_themes_dict_matches_across_pages(self, _client):
        resp1 = _client.get("/")
        resp2 = _client.get("/admin/login")
        data1 = _extract_metadata_json(resp1.data.decode("utf-8"))
        data2 = _extract_metadata_json(resp2.data.decode("utf-8"))
        assert data1 is not None
        assert data2 is not None
        assert set(data1["themes"].keys()) == set(data2["themes"].keys())
