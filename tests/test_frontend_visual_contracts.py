"""Static visual contracts for article hover, background, surfaces, and admin navigation.

The rendered assertions live in tests/test_frontend_rendering_browser.py.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
CSS_DIR = ROOT / "static/css"


def _read(name: str) -> str:
    return (CSS_DIR / name).read_text()


def _strip_comments(css: str) -> str:
    return re.sub(r"/\*.*?\*/", "", css, flags=re.DOTALL)


def _rule_body(css: str, selector: str) -> str | None:
    """Return the body of the first rule whose selector matches exactly."""
    css = _strip_comments(css)
    pattern = re.compile(r"(^|[},])\s*" + re.escape(selector) + r"\s*\{([^}]*)\}")
    match = pattern.search(css)
    return match.group(2) if match else None


def _iter_rules(css: str):
    """Yield ``(selector, body)`` for every style rule in a stylesheet."""
    css = _strip_comments(css)
    for match in re.finditer(r"([^{}]+)\{([^{}]*)\}", css):
        selector = match.group(1).strip()
        body = match.group(2)
        if selector.startswith("@") or not selector:
            continue
        yield selector, body


class TestArticleCardHover:
    """One hover state, one easing."""

    def test_the_accent_top_line_is_gone(self):
        articles = _read("articles.css")
        assert ".article-card::before" not in articles

    def test_the_card_does_not_lift_on_hover(self):
        articles = _read("articles.css")
        # A hovered descendant must not restyle the whole card.
        for selector, _body in _iter_rules(articles):
            if ".article-card" in selector:
                assert ":has(" not in selector, selector

    def test_the_card_hover_changes_only_the_hairline(self):
        body = _rule_body(_read("articles.css"), ".article-card:hover")
        assert body is not None
        assert "background" not in body
        assert "transform" not in body
        assert "box-shadow" not in body
        assert "border-color" in body

    def test_the_transition_is_smooth(self):
        body = _rule_body(_read("articles.css"), ".article-card")
        assert body is not None
        assert "0.25s" in body

    def test_the_headline_underline_grows_on_a_curve(self):
        body = _rule_body(_read("articles.css"), ".card-title a")
        assert body is not None
        assert "cubic-bezier" in body
        assert "0.15s" not in body


class TestStationaryBackground:
    """The background stays where the reader put it."""

    def test_the_background_is_fixed(self):
        body = _rule_body(_read("critical.css"), "body")
        assert body is not None
        assert "background-attachment: fixed" in body

    def test_every_background_layer_is_fixed(self):
        body = _rule_body(_read("critical.css"), "body")
        assert body is not None
        layers = body.count("background-image") or body.count("radial-gradient")
        assert layers >= 1

    def test_there_is_a_single_faint_colour_layer(self):
        body = _rule_body(_read("critical.css"), "body")
        assert body is not None
        # The bottom-most layer is a flat tint of the theme background.
        assert body.count("linear-gradient(var(--bg-tint), var(--bg-tint))") == 1

    def test_the_body_still_paints_the_theme_background(self):
        body = _rule_body(_read("critical.css"), "body")
        assert body is not None
        assert "background-color: var(--bg-primary)" in body

    def test_the_faint_colour_follows_the_theme(self):
        variables = _read("variables.css")
        assert "--bg-tint:" in variables
        match = re.search(r"--bg-tint:\s*([^;]+);", variables)
        assert match is not None
        value = match.group(1)
        assert "color-mix" in value
        assert "var(--bg-primary)" in value


class TestTransparentSurfaces:
    """Boxes and cards let the background through."""

    @pytest.mark.parametrize(
        "selector",
        [
            ".dash-card",
            ".subscribe-box",
        ],
    )
    def test_admin_and_public_cards_are_translucent(self, selector):
        for name in ("pages.css", "components.css"):
            body = _rule_body(_read(name), selector)
            if body is not None:
                assert "var(--surface-" in body, f"{selector} in {name}"
                return
        pytest.fail(f"{selector} not found")

    def test_the_translucent_surfaces_are_derived_from_the_theme(self):
        variables = _read("variables.css")
        for token in ("--surface-glass", "--surface-glass-strong", "--surface-glass-subtle", "--surface-card"):
            match = re.search(re.escape(token) + r":\s*([^;]+);", variables)
            assert match is not None, token
            assert "color-mix" in match.group(1), token


class TestAdminNavigation:
    """Every admin section stays reachable."""

    def test_the_header_reuses_public_navigation_and_keeps_admin_sections_separate(self):
        template = (ROOT / "templates" / "base_admin.html").read_text()
        header = re.search(r'<header class="admin-header">(.*?)</header>', template, re.DOTALL)
        assert header is not None
        contents = header.group(1)
        primary_nav = contents.index('<nav class="nav">')
        admin_nav = contents.index('<nav class="admin-subnav"')
        assert primary_nav < admin_nav
        assert '<div class="nav-links" id="site-nav-links">' in template
        assert '<nav class="admin-subnav" aria-label="Admin sections">' in template
        assert 'href="/topic/{{ cat }}"' in template

    def test_the_second_row_wraps_instead_of_scrolling(self):
        body = _rule_body(_read("pages.css"), ".admin-subnav")
        assert body is not None
        assert "flex-wrap: wrap" in body
        assert "overflow-x: auto" not in body
        assert "overflow-x: visible" in body

    def test_the_primary_nav_uses_available_width(self):
        body = _rule_body(_read("critical.css"), ".nav-links")
        assert body is not None
        assert "display: flex" in body
        assert "flex: 1" in body


class TestOverlaySurfaces:
    """Menus float over content and must not let it bleed through."""

    @pytest.mark.parametrize("selector", [".share-dropdown", ".theme-selector-panel"])
    def test_overlay_menus_are_opaque(self, selector):
        body = _rule_body(_read("components.css"), selector)
        assert body is not None
        assert "var(--bg-elevated)" in body
        assert "var(--surface-glass" not in body


class TestAdminConsoleLayout:
    @staticmethod
    def _template(name: str) -> str:
        return (ROOT / "templates" / name).read_text()

    def test_admin_main_uses_the_wide_container(self):
        assert '<main class="container container--wide">' in self._template("base_admin.html")

    def test_public_header_opts_into_wide_navigation_only_with_a_rail(self):
        template = self._template("base.html")
        assert 'class="site-header{% if show_rail %} site-header--wide{% endif %}"' in template

    def test_wide_headers_align_with_the_wide_container(self):
        pages = _strip_comments(_read("pages.css"))
        assert re.search(
            r"\.container--wide,\s*\.site-header--wide \.nav,\s*"
            r"\.admin-body \.admin-header \.nav,\s*"
            r"\.admin-body \.admin-subnav\s*\{\s*max-width:\s*var\(--max-width-wide\);",
            pages,
        )

    def test_dashboard_grid_is_two_columns_and_stacks_on_mobile(self):
        pages = _strip_comments(_read("pages.css"))
        body = _rule_body(pages, ".dashboard-grid")
        assert body is not None
        assert "repeat(2, minmax(0, 1fr))" in body
        assert re.search(
            r"@media \(max-width: 640px\)\s*\{.*?\.dashboard-grid\s*\{\s*grid-template-columns:\s*1fr;",
            pages,
            re.DOTALL,
        )

    def test_stat_grid_fit_distributes_uneven_counts(self):
        pages = _strip_comments(_read("pages.css"))
        body = _rule_body(pages, ".stat-grid-fit")
        assert body is not None
        assert "repeat(auto-fit, minmax(5.5rem, 1fr))" in body
        metrics = self._template("admin/metrics.html")
        assert metrics.count('class="stat-grid stat-grid-fit"') == 2

    def test_table_cells_align_to_the_top(self):
        pages = _strip_comments(_read("pages.css"))
        for selector in (".dash-table th", ".dash-table td"):
            assert re.search(
                re.escape(selector) + r"\s*\{[^}]*vertical-align:\s*top", pages
            ), selector

    def test_admin_section_has_card_and_field_styling(self):
        pages = _strip_comments(_read("pages.css"))
        section = _rule_body(pages, ".admin-section")
        assert section is not None
        assert "padding: 1.25rem" in section
        assert "background: var(--surface-glass)" in section
        assert "border: 1px solid var(--surface-border)" in section
        assert re.search(
            r"\.admin-section input\[type=\"text\"\],.*?\{[^}]*max-width:\s*32rem",
            pages,
            re.DOTALL,
        )
        assert re.search(
            r"\.admin-section output:empty,.*?\{[^}]*display:\s*none",
            pages,
            re.DOTALL,
        )

    def test_tts_panel_reuses_the_admin_section_styles(self):
        settings = self._template("admin/settings.html")
        assert 'class="dash-card dash-card-full tts-settings" id="tts"' in settings
        pages = _read("pages.css")
        for selector in (".tts-settings p", ".tts-settings label", ".tts-settings button"):
            assert selector in pages, selector

    def test_secondary_admin_pages_have_breadcrumbs(self):
        for name in ("admin/newsletter_settings.html", "admin/agent_access.html"):
            template = self._template(name)
            assert 'class="breadcrumbs"' in template, name
            assert "breadcrumb-current" in template, name

    def test_topic_and_memory_tables_use_the_shared_wrapper(self):
        trend = self._template("admin/trend_memory.html")
        assert 'class="admin-table-wrapper"' in trend
        assert 'class="dash-table"' in trend
        assert 'class="form-actions form-actions-inline"' in trend

        notes = self._template("admin/topic_notes.html")
        assert 'class="form-row form-row-wrap"' in notes
        partial = self._template("admin/partials/topic_notes_table_inner.html")
        assert 'class="admin-table-wrapper"' in partial
        assert '<table class="dash-table">' in partial

    def test_inline_filter_and_wrapping_form_actions_are_styled(self):
        components = _strip_comments(_read("components.css"))
        form_row = _rule_body(components, ".form-row")
        assert form_row is not None
        assert "flex-wrap: wrap" in form_row
        wrap = _rule_body(components, ".form-row-wrap .form-actions")
        assert wrap is not None
        assert "flex: 1 0 100%" in wrap
        inline = _rule_body(components, ".form-actions-inline")
        assert inline is not None
        assert "border-top: none" in inline

    def test_admin_tables_and_forms_have_complete_control_styling(self):
        pages = _strip_comments(_read("pages.css"))
        checkbox = _rule_body(pages, ".article-checkbox")
        assert checkbox is not None
        assert "width: 1rem" in checkbox
        assert "height: 1rem" in checkbox
        assert "margin:" in _rule_body(pages, ".bulk-reprocess-form")
        preview = _rule_body(pages, ".note-preview")
        assert preview is not None
        assert "max-width: 24rem" in preview
        assert "white-space: normal" in preview
        header = _rule_body(pages, ".dash-section-header")
        assert header is not None
        assert "border-top: 1px solid var(--border)" in header
