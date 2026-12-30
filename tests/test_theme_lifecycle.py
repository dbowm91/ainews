"""Server-side validation of dual-stylesheet DOM and template contracts.

No browser or JS runtime is required.
"""
from __future__ import annotations

import json
import re

import pytest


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


def _find_theme_href(html: str) -> str | None:
    """Return the href of the #ainews-theme-stylesheet link."""
    match = re.search(
        r'id="ainews-theme-stylesheet"[^>]*href="([^"]*)"',
        html,
    )
    return match.group(1) if match else None


def _find_app_href(html: str) -> str | None:
    """Return the href of the #ainews-app-stylesheet link."""
    match = re.search(
        r'id="ainews-app-stylesheet"[^>]*href="([^"]*)"',
        html,
    )
    return match.group(1) if match else None


def _render_template(app, template, **kwargs):
    with app.test_request_context("/"):
        from flask import render_template
        return render_template(template, **kwargs)


class TestStylesheetOwnershipContract:
    """Core dual-stylesheet contract: app and palette are separate elements."""

    def test_base_template_has_app_stylesheet(self, _client):
        resp = _client.get("/")
        html = resp.data.decode("utf-8")
        assert 'id="ainews-app-stylesheet"' in html

    def test_base_template_has_palette_stylesheet(self, _client):
        resp = _client.get("/")
        html = resp.data.decode("utf-8")
        assert 'id="ainews-theme-stylesheet"' in html

    def test_admin_template_has_app_stylesheet(self, _client):
        resp = _client.get("/admin/login")
        html = resp.data.decode("utf-8")
        assert 'id="ainews-app-stylesheet"' in html

    def test_admin_template_has_palette_stylesheet(self, _client):
        resp = _client.get("/admin/login")
        html = resp.data.decode("utf-8")
        assert 'id="ainews-theme-stylesheet"' in html

    def test_app_stylesheet_href_is_static_css(self, _client):
        resp = _client.get("/")
        href = _find_app_href(resp.data.decode("utf-8"))
        assert href is not None, "App stylesheet link not found"
        assert "style.css" in href, f"App stylesheet href should reference style.css: {href}"

    def test_palette_stylesheet_href_is_empty_or_theme(self, _client):
        """Palette stylesheet starts empty (JS fills it at runtime)."""
        resp = _client.get("/")
        href = _find_theme_href(resp.data.decode("utf-8"))
        assert href is not None, "Palette stylesheet link not found"
        assert href == "", f"Palette href should be empty initially, got: {href}"

    def test_metadata_script_tag_exists(self, _client):
        resp = _client.get("/")
        html = resp.data.decode("utf-8")
        assert 'id="ainews-theme-metadata"' in html

    def test_metadata_script_has_correct_type(self, _client):
        resp = _client.get("/")
        html = resp.data.decode("utf-8")
        assert 'type="application/json"' in html

    def test_theme_js_loaded_after_stylesheets(self, _client):
        resp = _client.get("/")
        html = resp.data.decode("utf-8")
        app_pos = html.find('id="ainews-app-stylesheet"')
        palette_pos = html.find('id="ainews-theme-stylesheet"')
        theme_js_pos = html.find("theme.js")
        assert app_pos > 0, "App stylesheet not found"
        assert palette_pos > 0, "Palette stylesheet not found"
        assert theme_js_pos > 0, "theme.js not found"
        assert theme_js_pos > app_pos, "theme.js must appear after app stylesheet"
        assert theme_js_pos > palette_pos, "theme.js must appear after palette stylesheet"

    def test_theme_selector_partial_included(self, _client):
        resp = _client.get("/")
        html = resp.data.decode("utf-8")
        assert "theme-selector" in html
        assert "theme-selector-panel" in html


class TestStandalonePages:
    """Standalone templates (login, verify, share) carry both stylesheets."""

    def test_login_template_has_theme_support(self, _client):
        resp = _client.get("/admin/login")
        html = resp.data.decode("utf-8")
        assert 'id="ainews-app-stylesheet"' in html
        assert 'id="ainews-theme-stylesheet"' in html

    def test_verify_template_has_theme_support(self, _client):
        resp = _client.get("/verify/test-token-123")
        html = resp.data.decode("utf-8")
        assert 'id="ainews-app-stylesheet"' in html
        assert 'id="ainews-theme-stylesheet"' in html

    def test_share_redirect_template_has_theme_support(self, _client, _app):
        # Render the template directly since the route requires a real Article
        with _app.test_request_context("/"):
            from flask import render_template

            class _FakeArticle:
                id = 1
                short_id = "abc123"
                original_title = "Test"
                _fa = None

            html = render_template(
                "share_redirect.html",
                article=_FakeArticle(),
                share_configs=[],
            )
        assert 'id="ainews-app-stylesheet"' in html
        assert 'id="ainews-theme-stylesheet"' in html

    def test_standalone_templates_have_metadata(self, _client):
        pages = ["/", "/admin/login"]
        for url in pages:
            resp = _client.get(url)
            html = resp.data.decode("utf-8")
            data = _extract_metadata_json(html)
            assert data is not None, f"Metadata missing from {url}"
            assert "defaults" in data, f"Metadata missing 'defaults' on {url}"
            assert "themes" in data, f"Metadata missing 'themes' on {url}"


class TestCssRouteIntegration:
    """CSS delivery route meets security and caching contracts."""

    def test_css_route_serves_valid_css(self, _client, _registry):
        resp = _client.get("/assets/themes/__emergency__.css")
        assert resp.status_code == 200
        data = resp.data.decode("utf-8").strip()
        assert data.startswith(":root {")
        assert data.endswith("}")

    def test_css_route_has_nosniff_header(self, _client):
        resp = _client.get("/assets/themes/__emergency__.css")
        assert resp.headers.get("X-Content-Type-Options") == "nosniff"

    def test_css_route_has_cache_control(self, _client):
        resp = _client.get("/assets/themes/__emergency__.css")
        cc = resp.headers.get("Cache-Control", "")
        assert "public" in cc
        assert "max-age=" in cc

    def test_css_route_returns_304_with_etag(self, _client):
        resp = _client.get("/assets/themes/__emergency__.css")
        etag = resp.headers["ETag"]
        resp2 = _client.get(
            "/assets/themes/__emergency__.css",
            headers={"If-None-Match": etag},
        )
        assert resp2.status_code == 304

    def test_css_route_returns_404_for_unknown(self, _client):
        resp = _client.get("/assets/themes/nonexistent-theme-xyz.css")
        assert resp.status_code == 404

    def test_css_route_no_filesystem_leakage(self, _client):
        resp = _client.get("/assets/themes/__emergency__.css")
        data = resp.data.decode("utf-8")
        assert "/home/" not in data
        assert "resources/themes" not in data
        assert ".toml" not in data


class TestDualStylesheetArchitecture:
    """Two distinct link tags with accessible selector UI."""

    def test_app_and_palette_are_separate_elements(self, _client):
        resp = _client.get("/")
        html = resp.data.decode("utf-8")
        assert 'id="ainews-app-stylesheet"' in html
        assert 'id="ainews-theme-stylesheet"' in html
        # They must be separate elements, not the same tag
        app_count = html.count('id="ainews-app-stylesheet"')
        palette_count = html.count('id="ainews-theme-stylesheet"')
        assert app_count == 1, f"Expected 1 app-stylesheet, found {app_count}"
        assert palette_count == 1, f"Expected 1 theme-stylesheet, found {palette_count}"

    def test_theme_selector_has_aria_attributes(self, _client):
        resp = _client.get("/")
        html = resp.data.decode("utf-8")
        assert 'role="group"' in html
        assert 'aria-label="Theme selection"' in html

    def test_theme_selector_has_search_input(self, _client):
        resp = _client.get("/")
        html = resp.data.decode("utf-8")
        assert "theme-selector-search" in html
        assert 'type="search"' in html
        assert 'aria-label="Filter themes"' in html

    def test_theme_selector_has_grouped_options(self, _client):
        resp = _client.get("/")
        html = resp.data.decode("utf-8")
        assert 'role="radiogroup"' in html
        assert 'aria-label="Theme options"' in html
        assert "theme-selector-system" in html


class TestAppStylesheetPersistence:
    """App stylesheet must never be replaced or removed by theme switching."""

    def test_app_stylesheet_never_removed_on_home(self, _client):
        resp = _client.get("/")
        html = resp.data.decode("utf-8")
        assert html.count('id="ainews-app-stylesheet"') == 1

    def test_app_stylesheet_never_removed_on_admin(self, _client):
        resp = _client.get("/admin/login")
        html = resp.data.decode("utf-8")
        assert html.count('id="ainews-app-stylesheet"') == 1

    def test_palette_never_points_to_style_css(self, _client):
        resp = _client.get("/")
        href = _find_theme_href(resp.data.decode("utf-8"))
        assert href is not None
        assert "style.css" not in href, "Palette must not point to style.css"
        assert "style.bundled.css" not in href, "Palette must not point to style.bundled.css"


class TestMetadataIntegrity:
    """Metadata JSON embedded in templates is well-formed and safe."""

    def test_metadata_json_parseable(self, _client):
        resp = _client.get("/")
        data = _extract_metadata_json(resp.data.decode("utf-8"))
        assert data is not None
        assert isinstance(data, dict)

    def test_metadata_has_defaults_and_themes(self, _client):
        resp = _client.get("/")
        data = _extract_metadata_json(resp.data.decode("utf-8"))
        assert data is not None
        assert "defaults" in data
        assert "themes" in data

    def test_metadata_excludes_emergency_theme(self, _client):
        resp = _client.get("/")
        data = _extract_metadata_json(resp.data.decode("utf-8"))
        assert data is not None
        assert "__emergency__" not in data["themes"]

    def test_metadata_no_file_paths_leaked(self, _client):
        resp = _client.get("/")
        match = re.search(
            r'<script\s+id="ainews-theme-metadata"\s+type="application/json">(.*?)</script>',
            resp.data.decode("utf-8"),
            re.DOTALL,
        )
        assert match is not None
        json_str = match.group(1)
        assert "resources/themes" not in json_str
        assert "/home/" not in json_str
        assert ".toml" not in json_str

    def test_metadata_css_urls_are_valid(self, _client):
        resp = _client.get("/")
        data = _extract_metadata_json(resp.data.decode("utf-8"))
        assert data is not None
        for theme_id, info in data["themes"].items():
            assert info["css_url"].startswith("/assets/themes/"), (
                f"css_url for {theme_id} invalid: {info['css_url']}"
            )

    def test_metadata_theme_fields_complete(self, _client):
        resp = _client.get("/")
        data = _extract_metadata_json(resp.data.decode("utf-8"))
        assert data is not None
        for theme_id, info in data["themes"].items():
            assert "name" in info, f"Missing 'name' for {theme_id}"
            assert "appearance" in info, f"Missing 'appearance' for {theme_id}"
            assert "css_url" in info, f"Missing 'css_url' for {theme_id}"
            assert "origin" in info, f"Missing 'origin' for {theme_id}"


class TestRaceConditionContracts:
    """theme.js guards against stale async activations overwriting newer selections."""

    def test_theme_js_has_generation_counter(self):
        from pathlib import Path
        js_path = Path(__file__).parent.parent / "static" / "js" / "theme.js"
        js_content = js_path.read_text()
        assert "_activationGeneration" in js_content
        assert "++_activationGeneration" in js_content

    def test_theme_js_checks_generation_on_load(self):
        from pathlib import Path
        js_path = Path(__file__).parent.parent / "static" / "js" / "theme.js"
        js_content = js_path.read_text()
        assert "generation !== _activationGeneration" in js_content

    def test_theme_js_pending_link_cleanup_on_success(self):
        from pathlib import Path
        js_path = Path(__file__).parent.parent / "static" / "js" / "theme.js"
        js_content = js_path.read_text()
        assert "removeChild" in js_content
        assert "PALETTE_STYLESHEET_ID" in js_content

    def test_theme_js_pending_link_cleanup_on_error(self):
        from pathlib import Path
        js_path = Path(__file__).parent.parent / "static" / "js" / "theme.js"
        js_content = js_path.read_text()
        assert "errorHandler" in js_content
        assert "Stylesheet load failed" in js_content

    def test_theme_js_max_error_count(self):
        from pathlib import Path
        js_path = Path(__file__).parent.parent / "static" / "js" / "theme.js"
        js_content = js_path.read_text()
        assert "_stylesheetErrorCount" in js_content
        assert "_maxStylesheetErrors" in js_content

    def test_theme_js_error_count_resets_on_success(self):
        from pathlib import Path
        js_path = Path(__file__).parent.parent / "static" / "js" / "theme.js"
        js_content = js_path.read_text()
        assert "_stylesheetErrorCount = 0" in js_content

    def test_theme_js_cross_tab_sync_checks_key(self):
        from pathlib import Path
        js_path = Path(__file__).parent.parent / "static" / "js" / "theme.js"
        js_content = js_path.read_text()
        assert "e.key !== PREFERENCE_KEY" in js_content

    def test_theme_js_cross_tab_sync_avoids_loop(self):
        from pathlib import Path
        js_path = Path(__file__).parent.parent / "static" / "js" / "theme.js"
        js_content = js_path.read_text()
        # skipPersist: true prevents writing back to storage
        assert "skipPersist: true" in js_content

    def test_theme_js_system_mode_ignores_os_changes_when_explicit(self):
        from pathlib import Path
        js_path = Path(__file__).parent.parent / "static" / "js" / "theme.js"
        js_content = js_path.read_text()
        assert "isExplicitPreference(_currentPreference)" in js_content

    def test_css_routes_independent_for_concurrent_requests(self, _client):
        resp1 = _client.get("/assets/themes/__emergency__.css")
        resp2 = _client.get("/assets/themes/__emergency__.css")
        assert resp1.status_code == 200
        assert resp2.status_code == 200
        assert ":root" in resp1.data.decode()
        assert ":root" in resp2.data.decode()


class TestMetadataUnderLoad:

    def test_metadata_consistent_across_requests(self, _client):
        responses = []
        for _ in range(5):
            resp = _client.get("/api/v1/themes/metadata")
            data = json.loads(resp.data)
            responses.append(data)
        theme_sets = [set(r.get("themes", {}).keys()) for r in responses]
        assert all(s == theme_sets[0] for s in theme_sets), "Metadata inconsistent across requests"

    def test_css_route_consistent_across_requests(self, _client):
        responses = []
        for _ in range(5):
            resp = _client.get("/assets/themes/__emergency__.css")
            responses.append(resp.data.decode())
        assert all(r == responses[0] for r in responses), "CSS output inconsistent"
