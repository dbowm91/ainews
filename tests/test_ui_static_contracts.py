"""Static contracts for the public user interface.

These assertions guard against regressions in the shipped CSS and templates;
rendered behavior is covered by ``tests/test_frontend_rendering_browser.py``.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
CSS_DIR = ROOT / "static/css"
TEMPLATE_DIR = ROOT / "templates"

SOURCE_MODULES = (
    "variables.css",
    "base.css",
    "layout.css",
    "components.css",
    "articles.css",
    "pages.css",
    "utilities.css",
    "critical.css",
)

# Selectors that must meet the pointer-fine minimum target size.
POINTER_FINE_TARGETS = (
    ".filter-btn",
    ".tag-pill",
    ".search-input",
    ".search-clear",
    ".sort-select",
    ".share-btn",
    ".subscribe-btn",
    ".subscribe-input",
    ".btn-primary",
    ".btn-secondary",
    ".theme-toggle",
    ".nav-toggle-label",
    ".pill-close",
)


def _read(path: Path) -> str:
    return path.read_text()


def _strip_comments(css: str) -> str:
    return re.sub(r"/\*.*?\*/", "", css, flags=re.DOTALL)


def _iter_rules(css: str, context: tuple[str, ...] = ()):
    """Yield ``(context, selector, body)`` for every style rule."""
    index = 0
    length = len(css)
    buffer = ""

    while index < length:
        char = css[index]
        if char == "{":
            prelude = buffer.strip()
            buffer = ""
            depth = 1
            cursor = index + 1
            while cursor < length and depth:
                inner = css[cursor]
                if inner == "{":
                    depth += 1
                elif inner == "}":
                    depth -= 1
                cursor += 1
            body = css[index + 1 : cursor - 1]

            if prelude.startswith("@"):
                keyword = prelude.split(None, 1)[0].lower()
                if keyword in ("@media", "@supports", "@layer", "@container"):
                    yield from _iter_rules(body, context + (prelude,))
            else:
                yield context, prelude, body

            index = cursor
            continue

        if char == "}":
            index += 1
            continue

        buffer += char
        index += 1


def _normalise_selector(selector: str) -> tuple[str, ...]:
    return tuple(sorted(part.strip() for part in selector.split(",") if part.strip()))


def _css_rule(css: str, selector: str) -> str:
    match = re.search(re.escape(selector) + r"\s*\{([^}]*)\}", _strip_comments(css))
    assert match, f"the {selector} rule is missing"
    return match.group(1)


class TestTargetSizes:
    """WCAG 2.2 SC 2.5.8 -- 24x24 CSS px on pointer-fine devices."""

    def test_pointer_fine_floor_exists(self):
        layout = _read(CSS_DIR / "layout.css")

        assert "@media (pointer: fine)" in layout

    @pytest.mark.parametrize("selector", POINTER_FINE_TARGETS)
    def test_selector_is_included_in_the_pointer_fine_floor(self, selector):
        layout = _read(CSS_DIR / "layout.css")
        match = re.search(r"@media \(pointer: fine\)\s*\{", layout)
        assert match, "no @media (pointer: fine) block"

        depth = 1
        cursor = match.end()
        while cursor < len(layout) and depth:
            if layout[cursor] == "{":
                depth += 1
            elif layout[cursor] == "}":
                depth -= 1
            cursor += 1
        block = layout[match.end() : cursor - 1]

        assert selector in block, f"{selector} is missing from the pointer-fine floor"

    def test_pointer_fine_floor_sets_a_24px_minimum(self):
        layout = _read(CSS_DIR / "layout.css")

        assert re.search(r"min-height:\s*24px", layout)
        assert re.search(r"min-width:\s*24px", layout)

    def test_coarse_pointer_floor_is_preserved(self):
        layout = _read(CSS_DIR / "layout.css")

        assert "@media (pointer: coarse)" in layout
        assert re.search(r"min-height:\s*44px", layout)
        assert re.search(r"min-width:\s*44px", layout)

    def test_coarse_floor_comes_after_the_pointer_fine_floor(self):
        """The coarse rule must be able to override the fine one."""
        layout = _read(CSS_DIR / "layout.css")

        assert layout.index("@media (pointer: coarse)") > layout.index(
            "@media (pointer: fine)"
        )


class TestCategoryFilterSemantics:
    """The category filter is navigation, not a tab widget."""

    def test_filter_does_not_use_tab_roles(self):
        feed = _read(TEMPLATE_DIR / "partials/feed.html")

        assert 'role="tablist"' not in feed
        assert 'role="tab"' not in feed
        assert "aria-selected" not in feed

    def test_filter_is_a_navigation_group(self):
        feed = _read(TEMPLATE_DIR / "partials/feed.html")

        assert 'id="category-filter"' in feed
        assert "aria-label=\"Category filter\"" in feed
        assert "<nav " in feed

    def test_active_filter_link_marks_the_current_page(self):
        feed = _read(TEMPLATE_DIR / "partials/feed.html")

        assert 'aria-current="page"' in feed

    def test_no_template_uses_tab_roles(self):
        offenders = []
        for path in TEMPLATE_DIR.rglob("*.html"):
            text = path.read_text()
            if 'role="tab"' in text or 'role="tablist"' in text:
                offenders.append(str(path.relative_to(ROOT)))
        assert not offenders, offenders


class TestUserPreferences:
    def test_critical_css_carries_a_reduced_motion_rule(self):
        critical = _read(CSS_DIR / "critical.css")

        assert "@media (prefers-reduced-motion: reduce)" in critical
        assert "animation-duration: 0.01ms !important" in critical

    def test_shipped_modules_cover_reduced_motion(self):
        utilities = _read(CSS_DIR / "utilities.css")

        assert "@media (prefers-reduced-motion: reduce)" in utilities
        assert "animation-duration: 0.01ms !important" in utilities

    def test_high_contrast_override_covers_text_and_accent(self):
        variables = _read(CSS_DIR / "variables.css")

        assert "@media (prefers-contrast: high)" in variables
        for token in (
            "--text-primary",
            "--text-secondary",
            "--text-muted",
            "--accent",
            "--link",
        ):
            assert re.search(rf"{re.escape(token)}\s*:", variables), token

    def test_high_contrast_override_is_important(self):
        """A layered override would lose to the unlayered theme palette."""
        variables = _read(CSS_DIR / "variables.css")
        match = re.search(r"@media \(prefers-contrast: high\)\s*\{", variables)
        assert match

        depth = 1
        cursor = match.end()
        while cursor < len(variables) and depth:
            if variables[cursor] == "{":
                depth += 1
            elif variables[cursor] == "}":
                depth -= 1
            cursor += 1
        block = variables[match.end() : cursor - 1]

        assert "!important" in block
        assert re.search(r"--text-muted\s*:[^;]*!important", block)


class TestNoDuplicateRules:
    """A duplicated selector silently discards the first declaration set."""

    @pytest.mark.parametrize("module", SOURCE_MODULES)
    def test_module_has_no_duplicate_selectors(self, module):
        css = _strip_comments(_read(CSS_DIR / module))
        seen: set[tuple[tuple[str, ...], tuple[str, ...]]] = set()
        duplicates: list[str] = []

        for context, selector, _body in _iter_rules(css):
            key = (context, _normalise_selector(selector))
            if key in seen:
                duplicates.append(f"{' > '.join(context)} :: {selector}")
            seen.add(key)

        assert not duplicates, f"{module}: {duplicates}"


class TestSearchControls:
    """The search field's chrome must not collide with the text."""

    def test_input_reserves_room_for_the_clear_button_and_spinner(self):
        articles = _read(CSS_DIR / "articles.css")

        match = re.search(r"\.search-container \.search-input\s*\{([^}]*)\}", articles)
        assert match, "no .search-container .search-input rule"

        body = match.group(1)
        padding = re.search(r"padding-right:\s*([\d.]+rem)", body)
        assert padding, "no right padding reserved"
        assert float(padding.group(1).removesuffix("rem")) >= 2.5

    def test_clear_button_has_explicit_geometry(self):
        articles = _read(CSS_DIR / "articles.css")

        match = re.search(r"\.search-clear\s*\{([^}]*)\}", articles)
        assert match, "no .search-clear rule"

        body = match.group(1)
        assert re.search(r"width:\s*\d+px", body)
        assert re.search(r"height:\s*\d+px", body)
        assert "background" in body

    def test_native_search_cancel_button_is_hidden(self):
        articles = _read(CSS_DIR / "articles.css")

        assert "::-webkit-search-cancel-button" in articles

    def test_clear_button_and_spinner_share_one_slot(self):
        """They swap in the same slot rather than stacking."""
        articles = _read(CSS_DIR / "articles.css")

        spinner = re.search(r"#search-spinner\s*\{([^}]*)\}", articles)
        assert spinner, "no #search-spinner rule"
        clear = re.search(r"\.search-clear\s*\{([^}]*)\}", articles)
        assert clear, "no .search-clear rule"

        spinner_right = re.search(r"right:\s*([\d.]+rem)", spinner.group(1))
        clear_right = re.search(r"right:\s*([\d.]+rem)", clear.group(1))
        assert spinner_right and clear_right
        assert spinner_right.group(1) == clear_right.group(1)

    def test_keyboard_hint_lives_outside_the_field(self):
        """The hint must not be clipped by the field edge."""
        articles = _read(CSS_DIR / "articles.css")

        match = re.search(r"\.feed-search \.search-kbd\s*\{([^}]*)\}", articles)
        assert match, "no .feed-search .search-kbd rule"
        assert "position: static" in match.group(1)


class TestSpinnerVisibility:
    """An indicator hidden with opacity must not animate opacity."""

    def test_htmx_indicator_is_hidden_at_rest(self):
        critical = _read(CSS_DIR / "critical.css")

        match = re.search(r"\.htmx-indicator\s*\{([^}]*)\}", critical)
        assert match, "no .htmx-indicator rule"
        assert "opacity:0" in match.group(1).replace(" ", "")

    def test_indicator_animation_does_not_target_opacity(self):
        layout = _read(CSS_DIR / "layout.css")

        match = re.search(r"@keyframes pulse-scale\s*\{(.*?)\n\}", layout, re.DOTALL)
        assert match, "no @keyframes pulse-scale"
        assert "opacity" not in match.group(1)

    def test_pulse_keyframes_do_not_drive_the_htmx_indicator(self):
        layout = _read(CSS_DIR / "layout.css")

        match = re.search(r"\.htmx-indicator\.spinner\s*\{([^}]*)\}", layout)
        assert match, "no .htmx-indicator.spinner rule"
        assert "pulse-scale" in match.group(1)
        assert "animation: pulse " not in match.group(1)


class TestTopStoriesGrid:
    def test_lead_story_is_a_single_leading_item(self):
        template = _read(TEMPLATE_DIR / "partials/top_impact.html")

        assert "top-impact-card--lead" in template
        assert "top_impact[0]" in template
        assert "top_impact[1:]" in template

    def test_secondary_row_uses_an_intrinsic_track(self):
        articles = _read(CSS_DIR / "articles.css")

        match = re.search(r"\.top-impact-secondary\s*\{([^}]*)\}", articles)
        assert match, "no .top-impact-secondary rule"
        assert "auto-fit" in match.group(1) or "auto-fill" in match.group(1)

    def test_lead_headline_uses_the_display_scale(self):
        articles = _read(CSS_DIR / "articles.css")

        match = re.search(
            r"\.top-impact-card--lead \.top-impact-headline\s*\{([^}]*)\}", articles
        )
        assert match, "no lead headline rule"
        assert "var(--text-2xl)" in match.group(1)


class TestAccessibleNames:
    def test_card_title_link_has_no_redundant_aria_label(self):
        card = _read(TEMPLATE_DIR / "partials/article_card.html")

        assert "aria-label=\"Read article:" not in card

    def test_subscribe_spinner_is_decorative(self):
        subscribe = _read(TEMPLATE_DIR / "partials/subscribe_box.html")

        match = re.search(r"<span id=\"subscribe-spinner\"[^>]*>", subscribe)
        assert match, "no subscribe spinner"
        assert "aria-hidden=\"true\"" in match.group(0)

    def test_error_pages_have_a_descriptive_heading(self):
        for name in ("404.html", "500.html"):
            template = _read(TEMPLATE_DIR / "errors" / name)
            assert "<h1" in template, name
            heading = re.search(r"<h1[^>]*>(.*?)</h1>", template, re.DOTALL)
            assert heading, name
            assert heading.group(1).strip(), name
            assert heading.group(1).strip() not in ("404", "500"), name


class TestBundleArtifact:
    def test_bundle_min_js_is_not_loaded_by_any_template(self):
        offenders = []
        for path in TEMPLATE_DIR.rglob("*.html"):
            if "bundle.min.js" in path.read_text():
                offenders.append(str(path.relative_to(ROOT)))
        assert not offenders, offenders


class TestShareDropdownControls:
    """The share panel must stay open while the reader interacts with it."""

    def test_dropdown_is_opaque(self):
        body = _css_rule(_read(CSS_DIR / "components.css"), ".share-dropdown")
        assert "var(--bg-elevated)" in body
        assert "var(--surface-glass" not in body

    def test_toggle_does_not_steal_focus_from_the_summary(self):
        app_js = _read(ROOT / "static/js/app.js")
        start = app_js.index("Update aria-expanded on share details toggle")
        end = app_js.index("Copy button", start)
        assert ".focus()" not in app_js[start:end]

    def test_escape_closes_and_returns_focus(self):
        app_js = _read(ROOT / "static/js/app.js")
        start = app_js.index("Keyboard navigation for share dropdown")
        end = app_js.index("Close share dropdown on focusout", start)
        handler = app_js[start:end]
        assert 'e.key === "Escape"' in handler
        assert "summary.focus()" in handler

    def test_arrow_keys_wrap_through_every_share_link(self):
        app_js = _read(ROOT / "static/js/app.js")
        start = app_js.index("Keyboard navigation for share dropdown")
        end = app_js.index("Close share dropdown on focusout", start)
        handler = app_js[start:end]
        assert "Array.prototype.indexOf.call(links, document.activeElement)" in handler
        assert "links[nextIndex].focus()" in handler

    def test_focusout_tolerates_a_null_related_target(self):
        app_js = _read(ROOT / "static/js/app.js")
        assert "if (!relatedTarget || details.contains(relatedTarget)) return;" in app_js

    def test_outside_click_closes_the_panel(self):
        app_js = _read(ROOT / "static/js/app.js")
        assert 'document.querySelectorAll(".share-details[open]")' in app_js
        assert "if (!details.contains(e.target)) details.open = false;" in app_js


class TestThemeSelectorLayout:
    def test_every_option_wraps_its_name(self):
        template = _read(TEMPLATE_DIR / "partials/theme_selector.html")
        assert '<span class="theme-selector-name">system</span>' in template
        assert '<span class="theme-selector-name">{{ tinfo.name }}</span>' in template

    def test_panel_is_responsive_and_opaque(self):
        body = _css_rule(_read(CSS_DIR / "components.css"), ".theme-selector-panel")
        assert "width: min(22rem, calc(100vw - 2rem))" in body
        assert "var(--bg-elevated)" in body
        assert "var(--surface-glass" not in body

    def test_options_share_a_reserved_check_column(self):
        css = _strip_comments(_read(CSS_DIR / "components.css"))
        option = _css_rule(css, ".theme-selector-option")
        assert "display: grid" in option
        assert "grid-template-columns: 1rem minmax(0, 1fr) auto" in option
        assert re.search(
            r"\.theme-selector-option::before\s*\{[^}]*content:\s*'';",
            css,
        )
        assert re.search(
            r"\.theme-selector-option-active::before\s*\{[^}]*content:\s*'\\2713';",
            css,
        )

    def test_selector_reports_when_no_themes_match(self):
        template = _read(TEMPLATE_DIR / "partials/theme_selector.html")
        assert 'class="theme-selector-empty"' in template
        assert 'aria-live="polite"' in template
        assert "data-theme-name" in template
        assert template.index("ns.bundled|sort") < template.index("ns.custom|sort")
        theme_js = _read(ROOT / "static/js/theme.js")
        assert "emptyState.hidden = !(q && visibleCount === 0);" in theme_js

    def test_cross_tab_preference_change_refreshes_the_selector(self):
        theme_js = _read(ROOT / "static/js/theme.js")
        assert "document.dispatchEvent(new CustomEvent(PREFERENCE_CHANGE_EVENT))" in theme_js
        assert "document.addEventListener(PREFERENCE_CHANGE_EVENT, updateSelectorState)" in theme_js

    def test_long_names_ellipsize(self):
        body = _css_rule(_read(CSS_DIR / "components.css"), ".theme-selector-name")
        assert "overflow: hidden" in body
        assert "text-overflow: ellipsis" in body
        assert "white-space: nowrap" in body


class TestToastVisibility:
    def test_hidden_toast_disables_the_entrance_animation(self):
        body = _css_rule(_read(CSS_DIR / "components.css"), ".toast-hidden")
        assert "animation: none" in body

    def test_admin_critical_css_hides_the_toast_cleanly(self):
        admin_critical = _read(TEMPLATE_DIR / "partials/critical_css_admin.html")
        match = re.search(r"\.toast-hidden\s*\{([^}]*)\}", admin_critical)
        assert match
        assert "animation: none" in match.group(1)


class TestStandalonePages:
    def test_standalone_pages_use_the_bundled_stylesheet(self):
        for template in (
            "offline.html",
            "admin/login.html",
            "admin/setup_2fa.html",
            "admin/verify_2fa.html",
        ):
            html = _read(TEMPLATE_DIR / template)
            assert "css/style.bundled.css" in html, template
            assert "css/style.css" not in html, template

    def test_offline_retry_is_a_link(self):
        html = _read(TEMPLATE_DIR / "offline.html")
        assert '<a href="/" class="login-btn offline-retry">retry</a>' in html
        assert "onclick=" not in html

    def test_login_controls_use_accessible_contrast(self):
        css = _read(CSS_DIR / "pages.css")
        button = _css_rule(css, ".login-btn")
        assert "color: var(--accent-contrast)" in button
        assert "background: var(--accent)" in button
        assert "background: var(--accent-hover)" in _css_rule(css, ".login-btn:hover")
        container = _css_rule(css, ".login-container")
        assert "padding: 1.5rem" in container
        back = _css_rule(css, ".login-back-link")
        assert "font-size: var(--text-sm)" in back
        assert "color: var(--text-secondary)" in back

    def test_offline_retry_uses_button_geometry(self):
        body = _css_rule(_read(CSS_DIR / "pages.css"), ".offline-retry")
        assert "display: block" in body
        assert "text-align: center" in body
        assert "text-decoration: none" in body

    def test_two_factor_qr_panel_is_contained(self):
        css = _read(CSS_DIR / "pages.css")
        container = _css_rule(css, ".qr-container")
        assert "background: #fff" in container
        assert "width: fit-content" in container
        img = _css_rule(css, ".qr-container img")
        assert "max-width: 220px" in img
        assert "height: auto" in img
        instruction = _css_rule(css, ".setup-instruction")
        assert "color: var(--text-muted)" in instruction


class TestContentSecurityPolicy:
    def _templates(self):
        return sorted(TEMPLATE_DIR.rglob("*.html"))

    def test_every_executable_inline_script_carries_a_nonce(self):
        offenders = []
        for path in self._templates():
            html = path.read_text()
            for match in re.finditer(r"<script\b([^>]*)>(.*?)</script>", html, re.DOTALL):
                attrs = match.group(1)
                if "src=" in attrs or re.search(r'type="application/(?:ld\+)?json"', attrs):
                    continue
                if "nonce=" not in attrs:
                    offenders.append(str(path.relative_to(ROOT)))
        assert not offenders, offenders

    def test_templates_have_no_inline_event_handlers(self):
        offenders = []
        pattern = re.compile(r"<[^>]+\s(on[a-z]+)\s*=", re.IGNORECASE)
        for path in self._templates():
            html = path.read_text()
            for match in pattern.finditer(html):
                line = html[: match.start()].count("\n") + 1
                offenders.append(f"{path.relative_to(ROOT)}:{line}: {match.group(1)}")
        assert not offenders, "\n".join(offenders)

    def test_admin_inline_scripts_are_nonce_protected(self):
        for name in ("admin/newsletter_settings.html", "admin/agent_access.html"):
            html = _read(TEMPLATE_DIR / name)
            assert re.search(r'<script nonce="\{\{ csp_nonce\(\) \}\}">', html), name

    def test_pipelines_confirm_uses_the_shared_handler(self):
        html = _read(TEMPLATE_DIR / "admin/pipelines.html")
        assert 'data-confirm="Stop pipeline run #{{ run.id }}' in html
        assert "onsubmit=" not in html


class TestSharedUtilityClasses:
    def test_utilities_cover_admin_and_public_markup(self):
        css = _read(CSS_DIR / "utilities.css")
        for selector in (".flex", ".gap-05", ".mono", ".text-center", ".text-sm", ".mt-1"):
            assert re.search(re.escape(selector) + r"\s*\{", css), selector
        hidden = _css_rule(css, ".visually-hidden")
        assert "clip: rect(0, 0, 0, 0)" in hidden


class TestUnsubscribePageStyling:
    def test_card_and_form_layout(self):
        css = _read(CSS_DIR / "articles.css")
        page = _css_rule(css, ".unsubscribe-page")
        assert "padding: 2rem 1.75rem" in page
        assert "background: var(--surface-card)" in page
        assert "border: 1px solid var(--surface-border)" in page
        form = _css_rule(css, ".unsubscribe-page form")
        assert "flex-direction: column" in form
        assert "align-items: center" in form

    def test_confirm_button_has_contrast(self):
        button = _css_rule(_read(CSS_DIR / "pages.css"), ".unsubscribe-confirm-btn")
        assert "color: var(--bg-primary)" in button
        assert "background: var(--red)" in button


class TestMobileNavToggle:
    def test_toggle_is_right_aligned_on_mobile(self):
        critical = _read(CSS_DIR / "critical.css")
        assert re.search(r"\.nav-toggle-label\s*\{[^}]*margin-left:\s*auto", critical)


class TestAdminFilterButtons:
    def test_filter_handler_updates_inputs_before_htmx_reads_them(self):
        app_js = _read(ROOT / "static/js/app.js")
        start = app_js.index("Admin filter button groups")
        end = app_js.index("Password visibility toggle", start)
        handler = app_js[start:end]
        assert 'document.addEventListener("click", function (e) {' in handler
        assert "}, true);" in handler

    def test_spinner_survives_the_table_swap(self):
        page_template = _read(TEMPLATE_DIR / "admin/articles.html")
        partial = _read(TEMPLATE_DIR / "admin/partials/articles_table.html")
        assert 'id="articles-table-spinner"' not in page_template
        assert partial.count('id="articles-table-spinner"') == 1

    def test_filter_controls_preserve_the_date_range(self):
        template = _read(TEMPLATE_DIR / "admin/articles.html")
        buttons = re.findall(
            r"<button[^>]*data-filter-name[^>]*>",
            template,
            re.DOTALL,
        )
        assert buttons
        for button in buttons:
            assert "[name='date_from']" in button
            assert "[name='date_to']" in button
            assert "aria-pressed=" in button
        tag_select = re.search(
            r'<select[^>]*name="tag"[^>]*>',
            template,
            re.DOTALL,
        )
        assert tag_select
        assert "[name='date_from']" in tag_select.group(0)
        assert "[name='date_to']" in tag_select.group(0)


class TestAdminSettingsNavigation:
    def test_settings_jump_nav_is_sticky(self):
        css = _strip_comments(_read(CSS_DIR / "pages.css"))
        nav = _css_rule(css, ".settings-nav")
        assert "position: sticky" in nav
        section = _css_rule(css, ".settings-section")
        assert "scroll-margin-top" in section

    def test_settings_jump_nav_tracks_the_active_section(self):
        css = _strip_comments(_read(CSS_DIR / "pages.css"))
        active = _css_rule(css, ".settings-nav a.active")
        assert "var(--accent)" in active
        admin_js = _read(ROOT / "static/js/admin.js")
        assert "IntersectionObserver" in admin_js
        assert "aria-current" in admin_js


class TestStickyRailLayout:
    def test_desktop_rail_sticks_within_the_viewport(self):
        css = _strip_comments(_read(CSS_DIR / "pages.css"))
        match = re.search(
            r"@media \(min-width: 1024px\)\s*\{.*?\.page-rail\s*\{([^}]*)\}",
            css,
            re.DOTALL,
        )
        assert match, "the desktop .page-rail rule is missing"
        body = match.group(1)
        assert "position: sticky" in body
        assert "overflow-y: auto" in body
