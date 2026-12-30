"""Server-side accessibility validation for theme templates and CSS tokens.

Covers WCAG contrast for bundled themes, category badges, status colors and
focus rings, plus ARIA attributes, keyboard navigation, reduced motion, and
non-color cues.
"""
from __future__ import annotations

import json
import re

import pytest

from services.themes.colors import contrast_ratio, parse_hex_color
from services.themes.emergency import get_emergency_ainews_theme
from services.themes.translate import (
    classify_accessibility_findings,
    classify_contrast_findings,
    to_css_variables,
    translate_theme,
)
from services.themes.halloy import parse_halloy_toml


@pytest.fixture()
def _app():
    import os
    os.environ.setdefault("SECRET_KEY", "test-accessibility-secret")
    os.environ.setdefault("ADMIN_PASSWORD", "test-accessibility-pw")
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


class TestBundledThemeContrast:
    """Every bundled theme must pass critical WCAG contrast checks."""

    def _get_all_bundled_themes(self):
        from pathlib import Path
        resources_dir = Path(__file__).parent.parent / "resources" / "themes"
        manifest_path = resources_dir / "manifest.json"
        with open(manifest_path) as f:
            manifest = json.load(f)
        themes = []
        for entry in manifest["entries"]:
            toml_path = resources_dir / entry["source_filename"]
            if not toml_path.exists():
                continue
            try:
                halloy = parse_halloy_toml(toml_path.read_text())
                result = translate_theme(halloy)
                themes.append((entry["id"], result.theme))
            except (ValueError, KeyError):
                continue
        return themes

    def test_all_bundled_themes_pass_primary_text_contrast(self):
        """Primary text vs bg_primary must meet 4.5:1 AA for all bundled themes."""
        themes = self._get_all_bundled_themes()
        assert len(themes) > 0, "No bundled themes found"
        failures = []
        for theme_id, theme in themes:
            tp = parse_hex_color(theme.text_primary)
            bg = parse_hex_color(theme.bg_primary)
            ratio = contrast_ratio(tp, bg)
            if ratio < 4.5:
                failures.append(f"{theme_id}: {ratio:.2f}:1")
        assert not failures, "Primary text contrast failures:\n" + "\n".join(failures)

    def test_all_bundled_themes_pass_secondary_text_contrast(self):
        """Secondary text vs bg_secondary should meet 4.5:1 AA (warning, not fatal)."""
        themes = self._get_all_bundled_themes()
        warnings = []
        for theme_id, theme in themes:
            ts = parse_hex_color(theme.text_secondary)
            bg2 = parse_hex_color(theme.bg_secondary)
            ratio = contrast_ratio(ts, bg2)
            if ratio < 4.5:
                warnings.append(f"{theme_id}: {ratio:.2f}:1")
        # Many themes intentionally use lower contrast for secondary text.
        if warnings:
            import warnings as w
            w.warn(f"Secondary text contrast warnings (non-blocking): {warnings}", stacklevel=2)

    def test_all_bundled_themes_pass_link_contrast(self):
        """Link color vs bg_primary should meet 4.5:1 AA (warning, not fatal)."""
        themes = self._get_all_bundled_themes()
        warnings = []
        for theme_id, theme in themes:
            link = parse_hex_color(theme.link)
            bg = parse_hex_color(theme.bg_primary)
            ratio = contrast_ratio(link, bg)
            if ratio < 4.5:
                warnings.append(f"{theme_id}: {ratio:.2f}:1")
        if warnings:
            import warnings as w
            w.warn(f"Link contrast warnings (non-blocking): {warnings}", stacklevel=2)

    def test_emergency_theme_passes_all_contrast_checks(self):
        theme = get_emergency_ainews_theme()
        findings = classify_contrast_findings(theme)
        critical = [f for f in findings if f.severity.value == "error"]
        assert not critical, f"Emergency theme has critical contrast failures: {critical}"


class TestCategoryBadgeContrast:
    """Category badges must have 3:1 contrast against page background."""

    def test_emergency_theme_category_badges_pass(self):
        theme = get_emergency_ainews_theme()
        findings = classify_accessibility_findings(theme)
        badge_failures = [
            f for f in findings
            if "category" in f.code and f.severity.value == "error"
        ]
        assert not badge_failures, f"Category badge failures: {badge_failures}"

    def test_emergency_theme_status_colors_pass(self):
        """Emergency theme status colors meet 4.5:1."""
        theme = get_emergency_ainews_theme()
        findings = classify_accessibility_findings(theme)
        status_failures = [
            f for f in findings
            if f.field in ("success", "error", "warning", "info")
            and f.severity.value == "error"
        ]
        assert not status_failures, f"Status color failures: {status_failures}"

    def test_emergency_theme_focus_ring_passes(self):
        """Emergency theme focus ring meets 3:1 on all surfaces."""
        theme = get_emergency_ainews_theme()
        findings = classify_accessibility_findings(theme)
        ring_failures = [
            f for f in findings
            if f.field == "focus_ring" and f.severity.value == "error"
        ]
        assert not ring_failures, f"Focus ring failures: {ring_failures}"


class TestTemplateAccessibility:
    """Templates must have proper ARIA attributes, roles, and labels."""

    def test_theme_selector_has_group_role(self, _client):
        resp = _client.get("/")
        html = resp.data.decode()
        assert 'role="group"' in html

    def test_theme_selector_has_aria_label(self, _client):
        resp = _client.get("/")
        html = resp.data.decode()
        assert 'aria-label="Theme selection"' in html

    def test_theme_selector_has_radiogroup(self, _client):
        resp = _client.get("/")
        html = resp.data.decode()
        assert 'role="radiogroup"' in html
        assert 'aria-label="Theme options"' in html

    def test_search_input_has_label(self, _client):
        resp = _client.get("/")
        html = resp.data.decode()
        assert 'aria-label="Filter themes"' in html

    def test_trigger_has_aria_expanded(self, _client):
        resp = _client.get("/")
        html = resp.data.decode()
        assert 'aria-expanded="false"' in html
        assert 'aria-controls="theme-selector-panel"' in html

    def test_options_have_aria_checked(self, _client):
        resp = _client.get("/")
        html = resp.data.decode()
        assert 'aria-checked="' in html

    def test_panel_hidden_by_default(self, _client):
        resp = _client.get("/")
        html = resp.data.decode()
        match = re.search(r'id="theme-selector-panel"[^>]*hidden', html)
        assert match is not None, "Selector panel should be hidden by default"

    def test_admin_login_has_dual_stylesheets(self, _client):
        resp = _client.get("/admin/login")
        html = resp.data.decode()
        assert 'id="ainews-app-stylesheet"' in html
        assert 'id="ainews-theme-stylesheet"' in html

    def test_metadata_json_script_has_correct_type(self, _client):
        """Metadata script tag uses type=application/json (non-executable)."""
        resp = _client.get("/")
        html = resp.data.decode()
        assert 'type="application/json"' in html


class TestReducedMotionContract:
    """CSS and templates must support prefers-reduced-motion."""

    def test_theme_transition_uses_css_class(self):
        from pathlib import Path

        root = Path(__file__).resolve().parent.parent
        css = (root / "static" / "css" / "base.css").read_text()
        js = (root / "static" / "js" / "theme.js").read_text()
        assert ".theme-transitioning" in css
        assert "classList.add('theme-transitioning')" in js
        assert "classList.remove('theme-transitioning')" in js

    def test_theme_js_respects_reduced_motion(self):
        from pathlib import Path
        js_path = Path(__file__).parent.parent / "static" / "js" / "theme.js"
        js_content = js_path.read_text()
        assert "prefers-reduced-motion" in js_content
        assert "prefersReduced" in js_content or "prefers_reduced" in js_content


class TestNonColorCues:
    """Important states must have non-color signals (labels, icons, borders)."""

    def test_theme_selector_has_text_labels(self, _client):
        resp = _client.get("/")
        html = resp.data.decode()
        assert "System" in html or "system" in html.lower()

    def test_theme_selector_has_data_theme_action(self, _client):
        resp = _client.get("/")
        html = resp.data.decode()
        assert 'data-theme-action="system"' in html

    def test_theme_selector_has_data_theme_id(self, _client):
        resp = _client.get("/")
        html = resp.data.decode()
        assert 'data-theme-id="' in html

    def test_theme_selector_has_data_theme_appearance(self, _client):
        resp = _client.get("/")
        html = resp.data.decode()
        assert 'data-theme-appearance="' in html


class TestKeyboardNavigation:
    """Theme selector must support keyboard navigation."""

    def test_theme_js_handles_keyboard_events(self):
        """theme.js handles ArrowDown, ArrowUp, Enter, Escape for keyboard nav."""
        from pathlib import Path
        js_path = Path(__file__).parent.parent / "static" / "js" / "theme.js"
        js_content = js_path.read_text()
        assert "ArrowDown" in js_content
        assert "ArrowUp" in js_content
        assert "Enter" in js_content
        assert "Escape" in js_content

    def test_theme_js_handles_focus(self):
        from pathlib import Path
        js_path = Path(__file__).parent.parent / "static" / "js" / "theme.js"
        js_content = js_path.read_text()
        assert ".focus()" in js_content
        assert "document.activeElement" in js_content

    def test_theme_selector_panel_keyboard_handler(self, _client):
        resp = _client.get("/")
        html = resp.data.decode()
        assert "theme.js" in html


class TestFocusRingVisibility:
    """Focus rings must be visible on all interactive elements."""

    def test_focus_ring_token_defined(self, _client):
        resp = _client.get("/assets/themes/__emergency__.css")
        css = resp.data.decode()
        assert "--focus-ring" in css

    def test_focus_ring_border_focus_defined(self, _client):
        resp = _client.get("/assets/themes/__emergency__.css")
        css = resp.data.decode()
        assert "--border-focus" in css

    def test_theme_js_has_focus_management(self):
        from pathlib import Path
        js_path = Path(__file__).parent.parent / "static" / "js" / "theme.js"
        js_content = js_path.read_text()
        assert "searchInput.focus()" in js_content or "focus()" in js_content


class TestScreenReaderSupport:
    """Templates must have proper screen reader support."""

    def test_theme_selector_has_role_group(self, _client):
        resp = _client.get("/")
        html = resp.data.decode()
        assert 'role="group"' in html

    def test_theme_selector_has_aria_label(self, _client):
        resp = _client.get("/")
        html = resp.data.decode()
        assert 'aria-label="Theme selection"' in html

    def test_search_input_has_aria_label(self, _client):
        resp = _client.get("/")
        html = resp.data.decode()
        assert 'aria-label="Filter themes"' in html

    def test_options_have_aria_roles(self, _client):
        resp = _client.get("/")
        html = resp.data.decode()
        assert 'role="radiogroup"' in html


class TestExtendedContrastMatrix:
    """Secondary, muted and link text must stay legible on rendered surfaces."""

    def _theme_with(self, **overrides):
        from services.themes.models import AinewsTheme

        base = {
            "bg_primary": "#0d1117",
            "bg_secondary": "#161b22",
            "bg_tertiary": "#21262d",
            "bg_subtle": "#1c2128",
            "bg_input": "#0d1117",
            "bg_hover": "#21262d",
            "bg_selected": "#2d333b",
            "border": "#30363d",
            "border_light": "#3d444d",
            "border_focus": "#58a6ff",
            "text_primary": "#e6edf3",
            "text_secondary": "#c9d1d9",
            "text_muted": "#8b949e",
            "text_dim": "#adbac7",
            "text_inverse": "#0d1117",
            "accent": "#58a6ff",
            "accent_hover": "#79b8ff",
            "accent_active": "#1f6feb",
            "accent_contrast": "#0d1117",
            "link": "#58a6ff",
            "link_hover": "#79b8ff",
            "focus_ring": "#58a6ff",
            "success": "#3fb950",
            "warning": "#d29922",
            "error": "#f85149",
            "info": "#58a6ff",
            "category_ai": "#bc8cff",
            "category_privacy": "#d29922",
            "category_security": "#f85149",
            "category_programming": "#3fb950",
            "category_hardware": "#58a6ff",
            "category_other": "#8b949e",
            "skeleton_base": "#161b22",
            "skeleton_shine": "#21262d",
            "selection": "#2d333b",
            "overlay": "#161b22",
            "appearance": "dark",
        }
        base.update(overrides)
        return AinewsTheme(**base)

    def test_secondary_text_contrast_reported(self):
        theme = self._theme_with(text_secondary="#3a3a3a")
        findings = classify_contrast_findings(theme)
        codes = [f.code for f in findings]
        assert "THEME_CONTRAST_SECONDARY_AA" in codes

    def test_muted_text_contrast_reported(self):
        theme = self._theme_with(text_muted="#3a3a3a")
        findings = classify_contrast_findings(theme)
        codes = [f.code for f in findings]
        assert "THEME_CONTRAST_MUTED_AA" in codes

    def test_link_contrast_reported(self):
        theme = self._theme_with(link="#3a3a3a")
        findings = classify_contrast_findings(theme)
        codes = [f.code for f in findings]
        assert "THEME_CONTRAST_ACCENT_AA" in codes

    def test_passing_theme_produces_no_new_diagnostics(self):
        theme = self._theme_with()
        findings = classify_contrast_findings(theme)
        codes = [f.code for f in findings]
        for code in (
            "THEME_CONTRAST_SECONDARY_AA",
            "THEME_CONTRAST_MUTED_AA",
            "THEME_CONTRAST_ACCENT_AA",
        ):
            assert code not in codes

    def test_new_codes_are_registered(self):
        from services.themes.errors import THEME_DIAGNOSTIC_CODES

        for code in (
            "THEME_CONTRAST_SECONDARY_AA",
            "THEME_CONTRAST_MUTED_AA",
            "THEME_CONTRAST_ACCENT_AA",
        ):
            assert code in THEME_DIAGNOSTIC_CODES
            assert THEME_DIAGNOSTIC_CODES[code]

    def test_new_codes_are_strict_promotable(self):
        from services.themes.errors import Severity, ThemeDiagnostic, is_strict_promotable

        for code in (
            "THEME_CONTRAST_SECONDARY_AA",
            "THEME_CONTRAST_MUTED_AA",
            "THEME_CONTRAST_ACCENT_AA",
        ):
            diagnostic = ThemeDiagnostic(
                severity=Severity.WARNING, field="text_muted", message="x", code=code
            )
            assert is_strict_promotable(diagnostic) is True

    def test_new_codes_are_advisory_by_default(self):
        """Warn by default; strict mode promotes these codes to failures."""
        from services.themes.errors import (
            Severity,
            ThemeDiagnostic,
            is_advisory_by_default,
            is_fatal_diagnostic,
        )

        for code in (
            "THEME_CONTRAST_SECONDARY_AA",
            "THEME_CONTRAST_MUTED_AA",
            "THEME_CONTRAST_ACCENT_AA",
        ):
            diagnostic = ThemeDiagnostic(
                severity=Severity.WARNING, field="text_muted", message="x", code=code
            )
            assert is_fatal_diagnostic(diagnostic) is False
            assert is_advisory_by_default(diagnostic) is True

    def test_diagnostic_description_is_human_readable(self):
        from services.themes.errors import get_diagnostic_description

        for code in (
            "THEME_CONTRAST_SECONDARY_AA",
            "THEME_CONTRAST_MUTED_AA",
            "THEME_CONTRAST_ACCENT_AA",
        ):
            description = get_diagnostic_description(code)
            assert description
            assert description != code


class TestBundledThemesMeetExtendedMatrix:
    def test_all_bundled_themes_meet_aa_text_contrast(self):
        from pathlib import Path

        from services.themes.halloy import parse_halloy_toml

        root = Path(__file__).resolve().parent.parent / "resources/themes"
        failures = []
        for path in sorted(root.rglob("*.toml")):
            halloy = parse_halloy_toml(path.read_text())
            theme = translate_theme(halloy).theme
            findings = classify_contrast_findings(theme)
            aa = [f for f in findings if f.code.startswith("THEME_CONTRAST_")]
            if aa:
                failures.append(
                    f"{path.name}: {sorted({f.code for f in aa})}"
                )
        assert not failures, failures

    def test_derived_tokens_are_reported_in_provenance(self):
        from pathlib import Path

        from services.themes.halloy import parse_halloy_toml

        root = Path(__file__).resolve().parent.parent / "resources/themes"
        path = root / "Nord.toml"
        halloy = parse_halloy_toml(path.read_text())
        result = translate_theme(halloy)

        # Nord declares an unreadable secondary tone; the translation layer
        # floors it, and the provenance must record the derivation.
        assert result.provenance["text_secondary"].source.value == "derived"
        assert result.provenance["text_muted"].source.value == "derived"
        assert result.provenance["link"].source.value == "derived"


class TestAccentSurfaceLabel:
    """Every bundled theme must label a filled accent surface legibly.

    The accent colour is the background of the primary and subscribe
    buttons. The label colour is chosen by the translation layer
    independently of the theme's text palette, because no single text token
    can be legible on both a light and a dark accent fill.
    """

    def test_on_accent_colour_is_legible_on_light_and_dark_accents(self):
        from services.themes.colors import on_accent_color

        light = on_accent_color([parse_hex_color("#58a6ff")])
        dark = on_accent_color([parse_hex_color("#0858b8")])

        assert contrast_ratio(light, parse_hex_color("#58a6ff")) >= 4.5
        assert contrast_ratio(dark, parse_hex_color("#0858b8")) >= 4.5

    def test_bundled_themes_emit_a_legible_accent_contrast_token(self):
        from pathlib import Path

        from services.themes.translate import translate_theme

        resources_dir = Path(__file__).parent.parent / "resources" / "themes"
        manifest_path = resources_dir / "manifest.json"
        with open(manifest_path) as handle:
            manifest = json.load(handle)

        failures: list[str] = []
        checked = 0
        for entry in manifest["entries"]:
            toml_path = resources_dir / entry["source_filename"]
            if not toml_path.exists():
                continue
            try:
                halloy = parse_halloy_toml(toml_path.read_text())
                theme = translate_theme(halloy).theme
            except (ValueError, KeyError):
                continue
            checked += 1
            css = to_css_variables(theme)
            match = re.search(r"--accent-contrast:\s*(#[0-9a-fA-F]{6,8});", css)
            if not match:
                failures.append(f"{entry['id']}: --accent-contrast not emitted")
                continue
            label = parse_hex_color(match.group(1))
            for fill_name in ("accent", "accent_hover"):
                fill = getattr(theme, fill_name, None)
                if not fill:
                    continue
                ratio = contrast_ratio(label, parse_hex_color(fill))
                if ratio < 4.5:
                    failures.append(
                        f"{entry['id']}: --accent-contrast on --{fill_name} "
                        f"is {ratio:.2f}:1"
                    )
        assert checked > 0, "no bundled themes were checked"
        assert not failures, "\n".join(failures)
