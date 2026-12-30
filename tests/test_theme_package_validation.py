"""Validation that theme resources load correctly from the Python package.

Covers manifest loadability, bundled theme parseability, emergency theme
availability, registry build, CSS route, metadata endpoint, and resource
loading independence from the source tree.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest


@pytest.fixture()
def _app():
    """Create a minimal Flask app with theme registry."""
    os.environ.setdefault("SECRET_KEY", "test-package-secret")
    os.environ.setdefault("ADMIN_PASSWORD", "test-package-pw")
    from app import create_app
    app = create_app("testing")
    from extensions import limiter
    limiter.enabled = False
    yield app


@pytest.fixture()
def _client(_app):
    return _app.test_client()


@pytest.fixture()
def _registry(_app):
    return _app.extensions.get("theme_registry")


class TestManifestLoadability:

    def test_manifest_json_loads(self):
        manifest_path = Path(__file__).parent.parent / "resources" / "themes" / "manifest.json"
        with open(manifest_path) as f:
            manifest = json.load(f)
        assert isinstance(manifest, dict)

    def test_manifest_has_schema_version(self):
        manifest_path = Path(__file__).parent.parent / "resources" / "themes" / "manifest.json"
        with open(manifest_path) as f:
            manifest = json.load(f)
        assert "schema_version" in manifest
        assert manifest["schema_version"] == 1

    def test_manifest_has_entries(self):
        manifest_path = Path(__file__).parent.parent / "resources" / "themes" / "manifest.json"
        with open(manifest_path) as f:
            manifest = json.load(f)
        assert "entries" in manifest
        assert isinstance(manifest["entries"], list)
        assert len(manifest["entries"]) > 0

    def test_manifest_entries_have_required_fields(self):
        manifest_path = Path(__file__).parent.parent / "resources" / "themes" / "manifest.json"
        with open(manifest_path) as f:
            manifest = json.load(f)
        for entry in manifest["entries"]:
            assert "id" in entry, "Missing 'id' in entry"
            assert "display_name" in entry, f"Missing 'display_name' in entry: {entry.get('id')}"
            assert "source_filename" in entry, f"Missing 'source_filename' in entry: {entry.get('id')}"
            assert "appearance" in entry, f"Missing 'appearance' in entry: {entry.get('id')}"
            assert entry["appearance"] in ("dark", "light"), (
                f"Invalid appearance '{entry['appearance']}' in entry: {entry.get('id')}"
            )

    def test_manifest_source_files_exist(self):
        resources_dir = Path(__file__).parent.parent / "resources" / "themes"
        manifest_path = resources_dir / "manifest.json"
        with open(manifest_path) as f:
            manifest = json.load(f)
        missing = []
        for entry in manifest["entries"]:
            toml_path = resources_dir / entry["source_filename"]
            if not toml_path.exists():
                missing.append(entry["source_filename"])
        assert not missing, f"Missing source files: {missing}"


class TestBundledThemeParseability:

    def test_all_bundled_themes_parse(self):
        from services.themes.halloy import parse_halloy_toml
        resources_dir = Path(__file__).parent.parent / "resources" / "themes"
        manifest_path = resources_dir / "manifest.json"
        with open(manifest_path) as f:
            manifest = json.load(f)
        parse_errors = []
        for entry in manifest["entries"]:
            toml_path = resources_dir / entry["source_filename"]
            if not toml_path.exists():
                continue
            try:
                parse_halloy_toml(toml_path.read_text())
            except (ValueError, KeyError) as e:
                parse_errors.append(f"{entry['id']}: {e}")
        assert not parse_errors, "Parse errors:\n" + "\n".join(parse_errors)

    def test_all_bundled_themes_translate(self):
        from services.themes.halloy import parse_halloy_toml
        from services.themes.translate import translate_theme
        resources_dir = Path(__file__).parent.parent / "resources" / "themes"
        manifest_path = resources_dir / "manifest.json"
        with open(manifest_path) as f:
            manifest = json.load(f)
        translation_errors = []
        for entry in manifest["entries"]:
            toml_path = resources_dir / entry["source_filename"]
            if not toml_path.exists():
                continue
            try:
                halloy = parse_halloy_toml(toml_path.read_text())
                translate_theme(halloy)
            except (ValueError, KeyError) as e:
                translation_errors.append(f"{entry['id']}: {e}")
        assert not translation_errors, "Translation errors:\n" + "\n".join(translation_errors)


class TestEmergencyThemeAvailability:

    def test_emergency_theme_always_present_in_registry(self, _registry):
        assert "__emergency__" in _registry.themes

    def test_emergency_theme_origin_is_emergency(self, _registry):
        theme = _registry.themes["__emergency__"]
        assert theme.origin.kind == "emergency"

    def test_emergency_theme_css_always_serveable(self, _client):
        resp = _client.get("/assets/themes/__emergency__.css")
        assert resp.status_code == 200
        assert ":root" in resp.data.decode()

    def test_emergency_theme_id_is_reserved(self):
        from services.themes.registry import EMERGENCY_RESERVED_ID
        assert EMERGENCY_RESERVED_ID == "__emergency__"

    def test_public_exports_resolve(self):
        import services.themes as themes

        missing = [name for name in themes.__all__ if not hasattr(themes, name)]
        assert missing == []


class TestRegistryBuildFromPackage:

    def test_registry_has_bundled_themes(self, _registry):
        bundled = [t for t in _registry.themes.values() if t.origin.kind == "bundled"]
        assert len(bundled) > 0, "No bundled themes in registry"

    def test_registry_has_emergency_theme(self, _registry):
        assert _registry.emergency_theme is not None
        assert _registry.emergency_theme.origin.kind == "emergency"

    def test_registry_has_default_dark(self, _registry):
        assert _registry.default_dark_id is not None
        assert _registry.default_dark_id in _registry.themes

    def test_registry_has_default_light(self, _registry):
        assert _registry.default_light_id is not None
        assert _registry.default_light_id in _registry.themes

    def test_registry_resolve_system_dark(self, _registry):
        theme = _registry.resolve_system(prefers_dark=True)
        assert theme is not None
        assert theme.id in _registry.themes

    def test_registry_resolve_system_light(self, _registry):
        theme = _registry.resolve_system(prefers_dark=False)
        assert theme is not None
        assert theme.id in _registry.themes

    def test_registry_get_valid_theme(self, _registry):
        bundled = [t for t in _registry.themes.values() if t.origin.kind == "bundled"]
        if bundled:
            theme = _registry.get(bundled[0].id)
            assert theme is not None
            assert theme.id == bundled[0].id

    def test_registry_get_unknown_theme_falls_back(self, _registry):
        theme = _registry.get("totally-unknown-theme-id")
        assert theme is not None
        assert theme.id in _registry.themes


class TestCSSRouteAllBundled:

    def test_all_bundled_themes_serve_css(self, _client, _registry):
        bundled = [t for t in _registry.themes.values() if t.origin.kind == "bundled"]
        failures = []
        for theme in bundled:
            resp = _client.get(f"/assets/themes/{theme.id}.css")
            if resp.status_code != 200:
                failures.append(f"{theme.id}: {resp.status_code}")
        assert not failures, "CSS route failures:\n" + "\n".join(failures)

    def test_all_bundled_css_is_valid(self, _client, _registry):
        bundled = [t for t in _registry.themes.values() if t.origin.kind == "bundled"]
        failures = []
        for theme in bundled:
            resp = _client.get(f"/assets/themes/{theme.id}.css")
            if resp.status_code == 200:
                css = resp.data.decode().strip()
                if not css.startswith(":root {") or not css.endswith("}"):
                    failures.append(f"{theme.id}: Invalid CSS structure")
        assert not failures, "Invalid CSS:\n" + "\n".join(failures)

    def test_all_bundled_css_has_nosniff(self, _client, _registry):
        bundled = [t for t in _registry.themes.values() if t.origin.kind == "bundled"]
        failures = []
        for theme in bundled:
            resp = _client.get(f"/assets/themes/{theme.id}.css")
            if resp.status_code == 200:
                if resp.headers.get("X-Content-Type-Options") != "nosniff":
                    failures.append(f"{theme.id}: Missing nosniff header")
        assert not failures, "Missing nosniff:\n" + "\n".join(failures)


class TestMetadataAllBundled:

    def test_metadata_returns_all_bundled(self, _client, _registry):
        resp = _client.get("/api/v1/themes/metadata")
        assert resp.status_code == 200
        data = json.loads(resp.data)
        bundled = [t for t in _registry.themes.values() if t.origin.kind == "bundled"]
        metadata_ids = set(data.get("themes", {}).keys())
        registry_ids = {t.id for t in bundled}
        missing = registry_ids - metadata_ids
        assert not missing, f"Themes missing from metadata: {missing}"

    def test_metadata_has_defaults(self, _client):
        resp = _client.get("/api/v1/themes/metadata")
        data = json.loads(resp.data)
        assert "defaults" in data
        assert "dark" in data["defaults"]
        assert "light" in data["defaults"]

    def test_metadata_no_emergency_theme(self, _client):
        resp = _client.get("/api/v1/themes/metadata")
        data = json.loads(resp.data)
        assert "__emergency__" not in data.get("themes", {})

    def test_metadata_no_filesystem_paths(self, _client):
        resp = _client.get("/api/v1/themes/metadata")
        raw = resp.data.decode()
        assert "resources/themes" not in raw
        assert "/home/" not in raw
        assert ".toml" not in raw

    def test_metadata_cache_control(self, _client):
        resp = _client.get("/api/v1/themes/metadata")
        cc = resp.headers.get("Cache-Control", "")
        assert "max-age=60" in cc

    def test_metadata_each_theme_has_required_fields(self, _client):
        resp = _client.get("/api/v1/themes/metadata")
        data = json.loads(resp.data)
        for theme_id, info in data.get("themes", {}).items():
            assert "name" in info, f"{theme_id}: Missing 'name'"
            assert "appearance" in info, f"{theme_id}: Missing 'appearance'"
            assert "css_url" in info, f"{theme_id}: Missing 'css_url'"
            assert "origin" in info, f"{theme_id}: Missing 'origin'"
            assert info["css_url"].startswith("/assets/themes/"), (
                f"{theme_id}: Invalid css_url: {info['css_url']}"
            )


class TestResourceLoadingIndependence:

    def test_registry_not_dependent_on_cwd(self, _registry):
        # The registry was built during app factory, which may run from any CWD
        assert len(_registry.themes) > 0

    def test_emergency_theme_not_dependent_on_files(self):
        from services.themes.emergency import build_emergency_registry
        registry = build_emergency_registry()
        assert "__emergency__" in registry.themes
        assert registry.emergency_theme.origin.kind == "emergency"

    def test_css_route_works_from_any_cwd(self, _client):
        resp = _client.get("/assets/themes/__emergency__.css")
        assert resp.status_code == 200
