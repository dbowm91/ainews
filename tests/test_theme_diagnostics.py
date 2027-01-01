"""Tests for theme diagnostics, contrast checks, and accessibility features."""

from __future__ import annotations

import re

from services.themes.colors import contrast_ratio, parse_hex_color
from services.themes.errors import (
    THEME_DIAGNOSTIC_CODES,
    Severity,
    ThemeDiagnostic,
    get_diagnostic_description,
)
from services.themes.models import AinewsTheme
from services.themes.translate import (
    classify_accessibility_findings,
    classify_contrast_findings,
    to_css_variables,
)


def _good_dark_theme() -> AinewsTheme:
    return AinewsTheme(
        bg_primary="#0d1117",
        bg_secondary="#161b22",
        bg_tertiary="#21262d",
        bg_subtle="#1c2128",
        bg_input="#0d1117",
        bg_hover="#21262d",
        bg_selected="#2d333b",
        border="#30363d",
        border_light="#3d444d",
        border_focus="#58a6ff",
        text_primary="#e6edf3",
        text_secondary="#c9d1d9",
        text_muted="#8b949e",
        text_dim="#adbac7",
        text_inverse="#0d1117",
        accent="#58a6ff",
        accent_hover="#79b8ff",
        accent_active="#1f6feb",
        accent_contrast="#0d1117",
        link="#58a6ff",
        link_hover="#79b8ff",
        focus_ring="#58a6ff",
        success="#3fb950",
        warning="#d29922",
        error="#f85149",
        info="#58a6ff",
        category_ai="#bc8cff",
        category_privacy="#d29922",
        category_security="#f85149",
        category_programming="#3fb950",
        category_hardware="#58a6ff",
        category_other="#8b949e",
        skeleton_base="#161b22",
        skeleton_shine="#21262d",
        selection="#2d333b",
        overlay="#00000080",
        appearance="dark",
    )


def _good_light_theme() -> AinewsTheme:
    return AinewsTheme(
        bg_primary="#ffffff",
        bg_secondary="#f6f8fa",
        bg_tertiary="#eaeef2",
        bg_subtle="#f0f2f5",
        bg_input="#ffffff",
        bg_hover="#eaeef2",
        bg_selected="#ddf4ff",
        border="#d0d7de",
        border_light="#d8dee4",
        border_focus="#0969da",
        text_primary="#1f2328",
        text_secondary="#656d76",
        text_muted="#6e7781",
        text_dim="#8c959f",
        text_inverse="#ffffff",
        accent="#0969da",
        accent_hover="#0550ae",
        accent_active="#034914",
        accent_contrast="#0d1117",
        link="#0969da",
        link_hover="#0550ae",
        focus_ring="#0969da",
        success="#1a7f37",
        warning="#9a6700",
        error="#cf222e",
        info="#0969da",
        category_ai="#8250df",
        category_privacy="#9a6700",
        category_security="#cf222e",
        category_programming="#1a7f37",
        category_hardware="#0969da",
        category_other="#6e7781",
        skeleton_base="#f6f8fa",
        skeleton_shine="#eaeef2",
        selection="#ddf4ff",
        overlay="#00000020",
        appearance="light",
    )


def _all_same_color_theme(hex_color: str = "#ffffff") -> AinewsTheme:
    """Return a theme where every color is the same (contrast = 1.0)."""
    return AinewsTheme(
        bg_primary=hex_color,
        bg_secondary=hex_color,
        bg_tertiary=hex_color,
        bg_subtle=hex_color,
        bg_input=hex_color,
        bg_hover=hex_color,
        bg_selected=hex_color,
        border=hex_color,
        border_light=hex_color,
        border_focus=hex_color,
        text_primary=hex_color,
        text_secondary=hex_color,
        text_muted=hex_color,
        text_dim=hex_color,
        text_inverse="#000000",
        accent=hex_color,
        accent_hover=hex_color,
        accent_active=hex_color,
        accent_contrast=hex_color,
        link=hex_color,
        link_hover=hex_color,
        focus_ring=hex_color,
        success=hex_color,
        warning=hex_color,
        error=hex_color,
        info=hex_color,
        category_ai=hex_color,
        category_privacy=hex_color,
        category_security=hex_color,
        category_programming=hex_color,
        category_hardware=hex_color,
        category_other=hex_color,
        skeleton_base=hex_color,
        skeleton_shine=hex_color,
        selection=hex_color,
        overlay="#00000080",
        appearance="light",
    )


class TestDiagnosticCodes:
    def test_all_codes_are_strings(self):
        for code, desc in THEME_DIAGNOSTIC_CODES.items():
            assert isinstance(code, str), f"Code {code!r} is not a string"
            assert isinstance(desc, str), f"Description for {code!r} is not a string"

    def test_all_codes_nonempty(self):
        for code, desc in THEME_DIAGNOSTIC_CODES.items():
            assert len(code) > 0, "Empty code"
            assert len(desc) > 0, f"Empty description for {code!r}"

    def test_get_diagnostic_description_known(self):
        desc = get_diagnostic_description("THEME_PARSE_INVALID_TOML")
        assert "TOML" in desc
        assert desc == THEME_DIAGNOSTIC_CODES["THEME_PARSE_INVALID_TOML"]

    def test_get_diagnostic_description_unknown(self):
        desc = get_diagnostic_description("NONEXISTENT_CODE")
        assert "Unknown" in desc
        assert "NONEXISTENT_CODE" in desc

    def test_required_parser_codes_present(self):
        required = [
            "THEME_PARSE_INVALID_TOML",
            "THEME_COLOR_INVALID",
            "THEME_ID_COLLISION",
        ]
        for code in required:
            assert code in THEME_DIAGNOSTIC_CODES, f"Missing required code: {code}"

    def test_required_contrast_codes_present(self):
        required = [
            "THEME_CONTRAST_WARNING",
            "THEME_CONTRAST_CRITICAL",
        ]
        for code in required:
            assert code in THEME_DIAGNOSTIC_CODES, f"Missing required code: {code}"

    def test_required_resource_codes_present(self):
        required = [
            "THEME_RESOURCE_MISSING",
            "THEME_DEFAULT_MISSING",
        ]
        for code in required:
            assert code in THEME_DIAGNOSTIC_CODES, f"Missing required code: {code}"

    def test_required_emergency_codes_present(self):
        assert "THEME_EMERGENCY_FALLBACK" in THEME_DIAGNOSTIC_CODES

    def test_required_registry_codes_present(self):
        required = [
            "THEME_REGISTRY_EMPTY",
            "THEME_BUNDLED_EMPTY",
        ]
        for code in required:
            assert code in THEME_DIAGNOSTIC_CODES, f"Missing required code: {code}"

    def test_custom_directory_codes_present(self):
        required = [
            "themes.custom_dir.missing",
            "themes.custom_dir.symlink",
            "themes.custom_dir.not_directory",
        ]
        for code in required:
            assert code in THEME_DIAGNOSTIC_CODES, f"Missing required code: {code}"

    def test_contrast_pairing_codes_present(self):
        required = [
            "contrast.primary_text",
            "contrast.secondary_text",
            "contrast.accent_link",
            "contrast.button_text",
            "contrast.focus_ring",
            "contrast.error",
            "contrast.success",
        ]
        for code in required:
            assert code in THEME_DIAGNOSTIC_CODES, f"Missing required code: {code}"

    def test_translate_default_code_present(self):
        assert "translate.default" in THEME_DIAGNOSTIC_CODES


class TestThemeDiagnostic:
    def test_creation(self):
        d = ThemeDiagnostic(
            severity=Severity.WARNING,
            field="test_field",
            message="test message",
            code="THEME_CONTRAST_WARNING",
        )
        assert d.severity == Severity.WARNING
        assert d.field == "test_field"
        assert d.message == "test message"
        assert d.code == "THEME_CONTRAST_WARNING"

    def test_repr(self):
        d = ThemeDiagnostic(
            severity=Severity.ERROR,
            field="f",
            message="m",
            code="c",
        )
        r = repr(d)
        assert "severity" in r
        assert "field" in r
        assert "message" in r
        assert "code" in r


class TestEnhancedContrast:
    """Test classify_contrast_findings() with 14 contrast pairings."""

    def test_good_dark_theme_no_critical(self):
        theme = _good_dark_theme()
        findings = classify_contrast_findings(theme)
        critical = [f for f in findings if f.severity == Severity.ERROR]
        assert len(critical) == 0

    def test_good_light_theme_no_critical(self):
        theme = _good_light_theme()
        findings = classify_contrast_findings(theme)
        critical = [f for f in findings if f.severity == Severity.ERROR]
        assert len(critical) == 0

    def test_findings_are_theme_diagnostics(self):
        theme = _good_dark_theme()
        findings = classify_contrast_findings(theme)
        for f in findings:
            assert isinstance(f, ThemeDiagnostic)
            assert f.severity in (Severity.ERROR, Severity.WARNING)

    def test_all_findings_have_contrast_codes(self):
        theme = _good_dark_theme()
        findings = classify_contrast_findings(theme)
        for f in findings:
            assert f.code.startswith("contrast."), f"Unexpected code: {f.code}"

    def test_bad_primary_text_on_white_detected(self):
        theme = _all_same_color_theme("#ffffff")
        findings = classify_contrast_findings(theme)
        critical = [f for f in findings if f.severity == Severity.ERROR]
        codes = [f.code for f in critical]
        assert "contrast.primary_text" in codes

    def test_bad_primary_text_on_black_detected(self):
        theme = _all_same_color_theme("#000000")
        findings = classify_contrast_findings(theme)
        critical = [f for f in findings if f.severity == Severity.ERROR]
        codes = [f.code for f in critical]
        assert "contrast.primary_text" in codes

    def test_contrast_ratio_measurement(self):
        white = parse_hex_color("#ffffff")
        black = parse_hex_color("#000000")
        ratio = contrast_ratio(white, black)
        # WCAG defines white/black contrast as 21:1
        assert abs(ratio - 21.0) < 0.1

    def test_low_contrast_secondary_detected(self):
        theme = _good_dark_theme()
        theme = theme.model_copy(
            update={
                "text_secondary": theme.bg_secondary,
            }
        )
        findings = classify_contrast_findings(theme)
        secondary_findings = [
            f for f in findings if "secondary_text" in f.code
        ]
        assert len(secondary_findings) >= 1

    def test_button_text_contrast_checked(self):
        """Button text (text on accent) should be checked."""
        theme = _all_same_color_theme("#808080")
        findings = classify_contrast_findings(theme)
        assert any(f.code == "contrast.button_text" for f in findings)

    def test_focus_ring_contrast_checked(self):
        theme = _all_same_color_theme("#808080")
        findings = classify_contrast_findings(theme)
        assert any(f.code == "contrast.focus_ring" for f in findings)

    def test_error_color_contrast_checked(self):
        theme = _all_same_color_theme("#808080")
        findings = classify_contrast_findings(theme)
        assert any(f.field == "error" for f in findings)

    def test_success_color_contrast_checked(self):
        theme = _all_same_color_theme("#808080")
        findings = classify_contrast_findings(theme)
        assert any(f.field == "success" for f in findings)

    def test_link_contrast_checked(self):
        theme = _all_same_color_theme("#808080")
        findings = classify_contrast_findings(theme)
        assert any(f.field == "link" for f in findings)

    def test_accent_contrast_checked(self):
        theme = _all_same_color_theme("#808080")
        findings = classify_contrast_findings(theme)
        assert any(f.field == "accent" for f in findings)

    def test_input_contrast_checked(self):
        theme = _all_same_color_theme("#808080")
        findings = classify_contrast_findings(theme)
        assert any(f.code == "contrast.input_text" for f in findings)

    def test_selection_contrast_checked(self):
        theme = _all_same_color_theme("#808080")
        findings = classify_contrast_findings(theme)
        assert any(f.code == "contrast.selection" for f in findings)

    def test_muted_text_contrast_checked(self):
        theme = _all_same_color_theme("#808080")
        findings = classify_contrast_findings(theme)
        assert any(f.field == "text_muted" for f in findings)

    def test_total_pairings_at_least_14(self):
        theme = _all_same_color_theme("#808080")
        findings = classify_contrast_findings(theme)
        assert len(findings) >= 14


class TestAccessibilityFindings:
    """Test classify_accessibility_findings() for category badges and status colors."""

    def test_returns_list(self):
        theme = _good_dark_theme()
        findings = classify_accessibility_findings(theme)
        assert isinstance(findings, list)

    def test_findings_are_theme_diagnostics(self):
        theme = _good_dark_theme()
        findings = classify_accessibility_findings(theme)
        for f in findings:
            assert isinstance(f, ThemeDiagnostic)

    def test_category_badges_checked(self):
        theme = _all_same_color_theme("#808080")
        findings = classify_accessibility_findings(theme)
        checked_fields = {f.field for f in findings}
        assert {
            "category_ai",
            "category_privacy",
            "category_security",
            "category_programming",
            "category_hardware",
            "category_other",
        } <= checked_fields

    def test_status_colors_checked(self):
        theme = _all_same_color_theme("#808080")
        findings = classify_accessibility_findings(theme)
        found_fields = {f.field for f in findings}
        assert {"success", "error", "warning", "info"} <= found_fields

    def test_focus_ring_surfaces_checked(self):
        """Focus ring should be checked against bg_primary, bg_secondary, bg_input."""
        theme = _all_same_color_theme("#808080")
        findings = classify_accessibility_findings(theme)
        ring_findings = [f for f in findings if f.field == "focus_ring"]
        assert len(ring_findings) == 3

    def test_bad_category_badge_detected(self):
        """A category badge with same color as background should fail 3:1."""
        theme = _good_dark_theme()
        theme = theme.model_copy(
            update={"category_ai": theme.bg_primary}
        )
        findings = classify_accessibility_findings(theme)
        category_findings = [
            f for f in findings if f.field == "category_ai"
        ]
        assert len(category_findings) >= 1

    def test_bad_status_color_detected(self):
        """A status color with same as bg should fail 4.5:1."""
        theme = _good_dark_theme()
        theme = theme.model_copy(
            update={"error": theme.bg_primary}
        )
        findings = classify_accessibility_findings(theme)
        error_findings = [
            f for f in findings if f.field == "error"
        ]
        assert len(error_findings) >= 1

    def test_all_category_fields_present(self):
        theme = _good_dark_theme()
        for field in (
            "category_ai",
            "category_privacy",
            "category_security",
            "category_programming",
            "category_hardware",
            "category_other",
        ):
            assert getattr(theme, field)

    def test_status_fields_present(self):
        theme = _all_same_color_theme("#808080")
        findings = classify_accessibility_findings(theme)
        status_fields = {f.field for f in findings}
        assert {"success", "error", "warning", "info"} <= status_fields

    def test_empty_theme_all_bad(self):
        theme = _all_same_color_theme("#808080")
        findings = classify_accessibility_findings(theme)
        assert len(findings) >= 6


class TestAdminDiagnosticsAuth:
    def test_diagnostics_requires_auth(self, client):
        resp = client.get("/api/v1/themes/diagnostics")
        assert resp.status_code in (302, 401, 403)

    def test_diagnostics_authorized_returns_json(self, auth_client):
        resp = auth_client.get("/api/v1/themes/diagnostics")
        assert resp.status_code in (200, 503)
        assert resp.content_type.startswith("application/json")

    def test_diagnostics_no_store_cache(self, auth_client):
        resp = auth_client.get("/api/v1/themes/diagnostics")
        if resp.status_code == 200:
            assert resp.headers.get("Cache-Control") == "no-store"


class TestAdminDiagnosticsStructure:
    def test_response_has_data_key(self, auth_client):
        resp = auth_client.get("/api/v1/themes/diagnostics")
        if resp.status_code == 200:
            data = resp.get_json()
            assert "data" in data

    def test_data_has_registry(self, auth_client):
        resp = auth_client.get("/api/v1/themes/diagnostics")
        if resp.status_code == 200:
            data = resp.get_json()
            assert "registry" in data["data"]
            registry = data["data"]["registry"]
            assert "theme_count_total" in registry
            assert "theme_count_bundled" in registry
            assert "theme_count_custom" in registry
            assert "emergency_fallback_active" in registry

    def test_data_has_themes_list(self, auth_client):
        resp = auth_client.get("/api/v1/themes/diagnostics")
        if resp.status_code == 200:
            data = resp.get_json()
            assert "themes" in data["data"]
            assert isinstance(data["data"]["themes"], list)

    def test_data_has_diagnostics_counts(self, auth_client):
        resp = auth_client.get("/api/v1/themes/diagnostics")
        if resp.status_code == 200:
            data = resp.get_json()
            assert "diagnostics" in data["data"]
            diag = data["data"]["diagnostics"]
            assert "errors" in diag
            assert "warnings" in diag
            assert "codes" in diag

    def test_theme_entry_has_required_fields(self, auth_client):
        resp = auth_client.get("/api/v1/themes/diagnostics")
        if resp.status_code == 200:
            data = resp.get_json()
            for theme in data["data"]["themes"]:
                assert "id" in theme
                assert "display_name" in theme
                assert "appearance" in theme
                assert "origin" in theme
                assert "valid" in theme
                assert "issue_count" in theme
                assert "warning_codes" in theme
                assert "content_digest" in theme

    def test_built_at_is_real_timestamp(self, auth_client):
        """built_at should be a real ISO timestamp, not response time."""
        resp = auth_client.get("/api/v1/themes/diagnostics")
        if resp.status_code == 200:
            data = resp.get_json()
            built_at = data["data"]["registry"].get("built_at", "")
            assert built_at, "built_at should be present"
            assert built_at.endswith("Z"), f"built_at should end with Z: {built_at}"
            from datetime import datetime
            dt = datetime.fromisoformat(built_at.replace("Z", "+00:00"))
            assert dt.tzinfo is not None, "built_at should be timezone-aware"


class TestAdminDiagnosticsRedaction:
    def test_no_absolute_paths_in_response(self, auth_client):
        resp = auth_client.get("/api/v1/themes/diagnostics")
        if resp.status_code == 200:
            text = resp.get_data(as_text=True)
            assert "/home/" not in text
            assert "/usr/" not in text
            assert "/var/" not in text

    def test_no_toml_content_in_response(self, auth_client):
        resp = auth_client.get("/api/v1/themes/diagnostics")
        if resp.status_code == 200:
            text = resp.get_data(as_text=True)
            assert "[general]" not in text
            assert "[buffer]" not in text
            assert "[text]" not in text

    def test_no_css_content_in_response(self, auth_client):
        resp = auth_client.get("/api/v1/themes/diagnostics")
        if resp.status_code == 200:
            text = resp.get_data(as_text=True)
            assert ":root {" not in text
            assert "--bg-primary:" not in text

    def test_no_source_ref_paths(self, auth_client):
        resp = auth_client.get("/api/v1/themes/diagnostics")
        if resp.status_code == 200:
            data = resp.get_json()
            for theme in data["data"]["themes"]:
                origin = theme["origin"]
                assert isinstance(origin, str)
                assert origin in {"bundled", "external", "emergency"}
                assert "/" not in origin
                assert ".toml" not in origin


class TestAdminDiagnosticsCounts:
    def test_bundled_count_positive(self, auth_client):
        resp = auth_client.get("/api/v1/themes/diagnostics")
        if resp.status_code == 200:
            data = resp.get_json()
            registry = data["data"]["registry"]
            assert registry["theme_count_bundled"] >= 40

    def test_emergency_fallback_active(self, auth_client):
        resp = auth_client.get("/api/v1/themes/diagnostics")
        if resp.status_code == 200:
            data = resp.get_json()
            registry = data["data"]["registry"]
            assert registry["emergency_fallback_active"] is True

    def test_emergency_theme_in_themes_list(self, auth_client):
        resp = auth_client.get("/api/v1/themes/diagnostics")
        if resp.status_code == 200:
            data = resp.get_json()
            theme_ids = [t["id"] for t in data["data"]["themes"]]
            assert "__emergency__" in theme_ids

    def test_emergency_theme_marked(self, auth_client):
        resp = auth_client.get("/api/v1/themes/diagnostics")
        if resp.status_code == 200:
            data = resp.get_json()
            emergency = [
                t for t in data["data"]["themes"]
                if t["id"] == "__emergency__"
            ]
            assert len(emergency) == 1
            assert emergency[0].get("emergency") is True

    def test_default_ids_present(self, auth_client):
        resp = auth_client.get("/api/v1/themes/diagnostics")
        if resp.status_code == 200:
            data = resp.get_json()
            registry = data["data"]["registry"]
            assert registry["default_id"]
            assert registry["default_dark_id"]
            assert registry["default_light_id"]


class TestAdminDiagnosticsOverrideDetection:
    def test_overrides_bundled_not_present_by_default(self, auth_client):
        resp = auth_client.get("/api/v1/themes/diagnostics")
        if resp.status_code == 200:
            data = resp.get_json()
            for theme in data["data"]["themes"]:
                if theme.get("origin") == "external":
                    continue
                assert "overrides_bundled" not in theme or not theme.get("overrides_bundled")

    def test_overrides_bundled_flagged_when_present(self, auth_client):
        from unittest.mock import patch
        from services.themes.registry import (
            ThemeRegistry,
            ThemeOrigin,
            RegisteredTheme,
            RegistryDiagnostics,
            EMERGENCY_RESERVED_ID,
        )

        emergency = RegisteredTheme(
            id=EMERGENCY_RESERVED_ID,
            display_name="Emergency",
            appearance="dark",
            origin=ThemeOrigin(kind="emergency", source_ref="code"),
            theme=object(),
            css=":root {}",
            warnings=(),
            content_digest="abc",
        )
        theme_a = RegisteredTheme(
            id="custom-theme",
            display_name="Custom",
            appearance="dark",
            origin=ThemeOrigin(kind="external", source_ref="custom.toml"),
            theme=object(),
            css=":root {}",
            warnings=(),
            content_digest="def",
        )
        fake_registry = ThemeRegistry(
            themes={EMERGENCY_RESERVED_ID: emergency, "custom-theme": theme_a},
            default_id="custom-theme",
            default_dark_id="custom-theme",
            default_light_id="custom-theme",
            built_at="2025-01-01T00:00:00Z",
        )
        fake_diagnostics = RegistryDiagnostics(
            diagnostics=(),
            overrides=("custom-theme",),
            built_at="2025-01-01T00:00:00Z",
        )

        with (
            patch("services.themes.loader.get_app_registry", return_value=fake_registry),
            patch("services.themes.loader.get_diagnostics", return_value=fake_diagnostics),
        ):
            resp = auth_client.get("/api/v1/themes/diagnostics")
            assert resp.status_code == 200
            data = resp.get_json()
            custom = [t for t in data["data"]["themes"] if t["id"] == "custom-theme"]
            assert len(custom) == 1
            assert custom[0]["overrides_bundled"] is True


class TestCssOutputForContrastThemes:
    def test_good_theme_produces_css(self):
        theme = _good_dark_theme()
        css = to_css_variables(theme)
        assert css.startswith(":root {")
        assert "--bg-primary" in css

    def test_css_deterministic(self):
        theme = _good_dark_theme()
        css1 = to_css_variables(theme)
        css2 = to_css_variables(theme)
        assert css1 == css2


def _build_fake_registry(themes=None, *, built_at="2025-01-01T00:00:00Z"):
    from services.themes.registry import (
        ThemeRegistry,
        ThemeOrigin,
        RegisteredTheme,
        EMERGENCY_RESERVED_ID,
    )

    if themes is None:
        emergency = RegisteredTheme(
            id=EMERGENCY_RESERVED_ID,
            display_name="Emergency",
            appearance="dark",
            origin=ThemeOrigin(kind="emergency", source_ref="code"),
            theme=object(),
            css=":root {}",
            warnings=(),
            content_digest="abc",
        )
        themes = {EMERGENCY_RESERVED_ID: emergency}

    return ThemeRegistry(
        themes=themes,
        default_id=EMERGENCY_RESERVED_ID,
        default_dark_id=EMERGENCY_RESERVED_ID,
        default_light_id=EMERGENCY_RESERVED_ID,
        built_at=built_at,
    )


def _build_fake_diagnostics(*, overrides=(), built_at="2025-01-01T00:00:00Z"):
    from services.themes.registry import RegistryDiagnostics

    return RegistryDiagnostics(diagnostics=(), overrides=overrides, built_at=built_at)


class TestDiagnosticsRegistryUnavailable:
    """When get_app_registry() returns None, diagnostics returns 503."""

    def test_returns_503(self, auth_client):
        from unittest.mock import patch

        with (
            patch("services.themes.loader.get_app_registry", return_value=None),
            patch("services.themes.loader.get_diagnostics", return_value=_build_fake_diagnostics()),
        ):
            resp = auth_client.get("/api/v1/themes/diagnostics")
            assert resp.status_code == 503

    def test_error_message_indicates_registry_unavailable(self, auth_client):
        from unittest.mock import patch

        with (
            patch("services.themes.loader.get_app_registry", return_value=None),
            patch("services.themes.loader.get_diagnostics", return_value=_build_fake_diagnostics()),
        ):
            resp = auth_client.get("/api/v1/themes/diagnostics")
            data = resp.get_json()
            assert "error" in data
            assert "registry" in data["error"].lower() or "not available" in data["error"].lower()


class TestDiagnosticsGracefulDegradation:
    """When get_diagnostics() returns None, endpoint still works."""

    def test_returns_200_with_none_diagnostics(self, auth_client):
        from unittest.mock import patch

        fake_registry = _build_fake_registry()
        with (
            patch("services.themes.loader.get_app_registry", return_value=fake_registry),
            patch("services.themes.loader.get_diagnostics", return_value=None),
        ):
            resp = auth_client.get("/api/v1/themes/diagnostics")
            assert resp.status_code == 200

    def test_built_at_falls_back_to_registry(self, auth_client):
        from unittest.mock import patch

        fake_registry = _build_fake_registry(built_at="2025-06-15T12:00:00Z")
        with (
            patch("services.themes.loader.get_app_registry", return_value=fake_registry),
            patch("services.themes.loader.get_diagnostics", return_value=None),
        ):
            resp = auth_client.get("/api/v1/themes/diagnostics")
            assert resp.status_code == 200
            data = resp.get_json()
            assert data["data"]["registry"]["built_at"] == "2025-06-15T12:00:00Z"

    def test_themes_list_still_populated(self, auth_client):
        from unittest.mock import patch
        from services.themes.registry import ThemeOrigin, RegisteredTheme, EMERGENCY_RESERVED_ID

        emergency = RegisteredTheme(
            id=EMERGENCY_RESERVED_ID,
            display_name="Emergency",
            appearance="dark",
            origin=ThemeOrigin(kind="emergency", source_ref="code"),
            theme=object(),
            css=":root {}",
            warnings=(),
            content_digest="abc",
        )
        fake_registry = _build_fake_registry(themes={EMERGENCY_RESERVED_ID: emergency})

        with (
            patch("services.themes.loader.get_app_registry", return_value=fake_registry),
            patch("services.themes.loader.get_diagnostics", return_value=None),
        ):
            resp = auth_client.get("/api/v1/themes/diagnostics")
            assert resp.status_code == 200
            data = resp.get_json()
            assert isinstance(data["data"]["themes"], list)
            assert len(data["data"]["themes"]) == 1


class TestDiagnosticsEmptyRegistry:
    def test_empty_registry_returns_valid_structure(self, auth_client):
        from unittest.mock import patch
        from services.themes.registry import ThemeRegistry

        empty_registry = ThemeRegistry(
            themes={},
            default_id="",
            default_dark_id="",
            default_light_id="",
            built_at="2025-01-01T00:00:00Z",
        )
        fake_diag = _build_fake_diagnostics()

        with (
            patch("services.themes.loader.get_app_registry", return_value=empty_registry),
            patch("services.themes.loader.get_diagnostics", return_value=fake_diag),
        ):
            resp = auth_client.get("/api/v1/themes/diagnostics")
            assert resp.status_code == 200
            data = resp.get_json()
            registry = data["data"]["registry"]
            assert registry["theme_count_total"] == 0
            assert registry["theme_count_bundled"] == 0
            assert registry["theme_count_custom"] == 0
            assert registry["emergency_fallback_active"] is False
            assert data["data"]["themes"] == []
            assert data["data"]["diagnostics"]["errors"] == 0
            assert data["data"]["diagnostics"]["warnings"] == 0


class TestDiagnosticsRegistryFieldPresence:
    def test_emergency_fallback_active_is_bool(self, auth_client):
        resp = auth_client.get("/api/v1/themes/diagnostics")
        if resp.status_code == 200:
            data = resp.get_json()
            assert isinstance(data["data"]["registry"]["emergency_fallback_active"], bool)

    def test_theme_count_fields_are_integers(self, auth_client):
        resp = auth_client.get("/api/v1/themes/diagnostics")
        if resp.status_code == 200:
            data = resp.get_json()
            registry = data["data"]["registry"]
            for field in ("theme_count_total", "theme_count_bundled", "theme_count_custom"):
                assert isinstance(registry[field], int), f"{field} should be int"
                assert registry[field] >= 0, f"{field} should be non-negative"

    def test_built_at_is_string(self, auth_client):
        resp = auth_client.get("/api/v1/themes/diagnostics")
        if resp.status_code == 200:
            data = resp.get_json()
            assert isinstance(data["data"]["registry"]["built_at"], str)

    def test_default_ids_are_strings(self, auth_client):
        resp = auth_client.get("/api/v1/themes/diagnostics")
        if resp.status_code == 200:
            data = resp.get_json()
            registry = data["data"]["registry"]
            for field in ("default_id", "default_dark_id", "default_light_id"):
                assert isinstance(registry[field], str), f"{field} should be str"

class TestAdminThemesPage:
    """The admin themes page summarizes the registry without leaking internals."""

    def test_page_requires_auth(self, client):
        resp = client.get("/admin/themes")
        assert resp.status_code in (302, 401, 403)

    def test_page_renders_registry_summary_and_swatches(self, auth_client):
        resp = auth_client.get("/admin/themes")
        assert resp.status_code == 200
        html = resp.get_data(as_text=True)
        assert "Registered themes" in html
        assert "theme-swatch" in html
        assert "--swatch-bg:" in html
        assert "default dark" in html
        assert "default light" in html
        assert "themes-issues" in html
        assert "translate.default" in html

    def test_page_does_not_expose_paths_toml_or_css(self, auth_client):
        resp = auth_client.get("/admin/themes")
        text = resp.get_data(as_text=True)
        for marker in ("/home/", "/usr/", "/var/", "[general]", ":root {", "--bg-primary:"):
            assert marker not in text
        assert not re.search(r'style="[^"]*color:\s*#[0-9a-fA-F]', text)

    def test_page_survives_unavailable_registry(self, auth_client):
        from unittest.mock import patch

        with (
            patch("services.themes.loader.get_app_registry", return_value=None),
            patch("services.themes.loader.get_diagnostics", return_value=None),
        ):
            resp = auth_client.get("/admin/themes")
        assert resp.status_code == 200
        assert "registry unavailable" in resp.get_data(as_text=True)
