"""Contract tests for the public page layout."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
TEMPLATES_DIR = REPO_ROOT / "templates"
STATIC_DIR = REPO_ROOT / "static" / "css"

PUBLIC_PAGES = ("/", "/topic/ai", "/tag/", "/article/")


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _css(filename: str) -> str:
    return _read(STATIC_DIR / filename)


def _strip_css_comments(text: str) -> str:
    """Strip CSS comments so assertions ignore text quoted inside them."""
    return re.sub(r"/\*.*?\*/", "", text, flags=re.DOTALL)


def _strip_jinja_comments(text: str) -> str:
    return re.sub(r"\{#.*?#\}", "", text, flags=re.DOTALL)


def _css_rule(css: str, selector: str) -> str:
    match = re.search(re.escape(selector) + r"\s*\{([^}]*)\}", _strip_css_comments(css))
    assert match, f"the {selector} rule is missing"
    return match.group(1)


class TestNoInvisibleLayoutPlaceholders:
    """Nothing may be invisible but still occupy space."""

    def test_the_article_fragment_has_no_loading_skeleton(self):
        """A skeleton in the response arrives after the request it covers, so it only reserves space."""
        html = _strip_jinja_comments(
            _read(TEMPLATES_DIR / "partials" / "article_detail.html")
        )
        assert "skeleton" not in html.lower(), (
            "the article detail fragment still renders a loading skeleton. "
            "It cannot be seen -- it arrives with the response -- but it "
            "still reserves its box and pushes the headline down the page."
        )

    def test_the_article_skeleton_partial_is_gone(self):
        assert not (TEMPLATES_DIR / "partials" / "skeleton_article_detail.html").exists()

    def test_an_idle_indicator_is_taken_out_of_the_flow(self):
        """``opacity: 0`` alone leaves the element in the layout."""
        css = _strip_css_comments(_css("critical.css"))
        rule = re.search(r"\.htmx-indicator\s*\{([^}]*)\}", css)
        assert rule, "the .htmx-indicator rule is missing"
        assert "display: none" in rule.group(1), (
            ".htmx-indicator hides itself with opacity only, so an idle "
            "indicator still occupies its box. It needs `display: none` and "
            "a `display: revert` while the request is in flight."
        )
        assert re.search(
            r"\.htmx-request[^{]*\.htmx-indicator[^{]*\{[^}]*display:\s*revert", css
        ), (
            ".htmx-indicator must come back with `display: revert` while "
            "the request is in flight, otherwise the loading state is "
            "invisible."
        )

    def test_the_skip_link_is_hidden_by_a_transform(self):
        """Transform hiding avoids a visible sliver because the link height is unknown."""
        body = _css_rule(_css("critical.css"), ".skip-link")
        assert "translateY(-100%)" in body, (
            ".skip-link must be hidden with a transform, not with a "
            "negative top offset: its height is unknown, so the offset "
            "left a visible sliver along the top of the page."
        )
        assert "top: -" not in body


class TestTheRailIsOnEveryPublicPage:
    """The page frame must not change when the reader navigates."""

    def test_every_public_route_asks_for_the_rail(self):
        """Routes must set show_rail; base.html renders the rail for pages that request it."""
        for module in ("routes/public/feeds.py", "routes/public/links.py"):
            source = _read(REPO_ROOT / module)
            contexts = re.findall(r'ctx\s*=\s*\{.*?\n    \}', source, re.DOTALL)
            assert contexts, f"no route context found in {module}"
            for context in contexts:
                assert '"show_rail": True' in context, (
                    f"a public route in {module} does not set show_rail, so "
                    "the page renders without the sidebar"
                )

    def test_the_base_template_renders_the_rail_block_by_default(self):
        html = _read(TEMPLATES_DIR / "base.html")
        assert "partials/feed_rail.html" in html, (
            "base.html must include the feed rail itself, so that every "
            "page with show_rail gets the same sidebar"
        )

    @pytest.mark.parametrize(
        "path",
        ["/", "/topic/ai"],
    )
    def test_rendered_pages_carry_the_rail(self, client, create_article, path):
        from tests.factories import create_source

        source = create_source()
        create_article(
            source=source, pipeline_status="done", category="ai",
            published_at=datetime.now(timezone.utc),
        )

        response = client.get(path)
        assert response.status_code == 200
        body = response.get_data(as_text=True)
        assert 'class="page-rail"' in body, f"{path} rendered without the sidebar"

    def test_the_article_page_carries_the_rail(self, client, create_article):
        from tests.factories import create_source

        source = create_source()
        article = create_article(
            source=source, pipeline_status="done", category="ai",
            published_at=datetime.now(timezone.utc),
        )

        response = client.get(f"/article/{article.public_id}")
        assert response.status_code == 200
        body = response.get_data(as_text=True)
        assert 'class="page-rail"' in body, "the article page rendered without the sidebar"

    def test_the_tag_page_carries_the_rail(self, client, create_article, create_tag):
        from tests.factories import create_source

        source = create_source()
        article = create_article(
            source=source, pipeline_status="done", category="ai",
            published_at=datetime.now(timezone.utc),
        )
        tag = create_tag(name="layout-tag", slug="layout-tag")
        article.tags.append(tag)

        response = client.get("/tag/layout-tag")
        assert response.status_code == 200
        body = response.get_data(as_text=True)
        assert 'class="page-rail"' in body, "the tag page rendered without the sidebar"


class TestSubscribeLivesInTheFooter:
    """The subscribe form belongs at the end of the page."""

    def test_the_rail_does_not_carry_the_subscribe_form(self):
        html = _read(TEMPLATES_DIR / "partials" / "feed_rail.html")
        assert "subscribe_box.html" not in html, (
            "the subscribe form is back in the sidebar, where it competes "
            "with the discovery links"
        )

    def test_the_topic_header_does_not_carry_the_subscribe_form(self):
        html = _read(TEMPLATES_DIR / "topic.html")
        assert "subscribe_box.html" not in html

    def test_the_footer_carries_the_subscribe_form(self):
        html = _read(TEMPLATES_DIR / "base.html")
        assert "subscribe_box.html" in html
        assert "footer-subscribe" in html

    def test_the_admin_pages_do_not_carry_the_public_subscribe_form(self):
        html = _read(TEMPLATES_DIR / "base_admin.html")
        assert "subscribe_box.html" not in html

    @pytest.mark.parametrize(
        "name",
        ["404.html", "429.html", "500.html"],
    )
    def test_the_error_pages_suppress_the_subscribe_form(self, name):
        html = _read(TEMPLATES_DIR / "errors" / name)
        assert "footer_subscribe" in html, (
            f"the {name} error page inherits the footer's subscribe form"
        )

    def test_the_unsubscribe_page_suppresses_the_subscribe_form(self):
        html = _read(TEMPLATES_DIR / "unsubscribe.html")
        assert "footer_subscribe" in html

    def test_a_404_page_renders_without_the_subscribe_form(self, client):
        response = client.get("/this-page-does-not-exist-ainews")
        assert response.status_code == 404
        body = response.get_data(as_text=True)
        # The class names also appear in the inlined critical stylesheet, so
        # match the elements themselves.
        assert 'class="subscribe-box"' not in body, (
            "the 404 page renders a subscribe form"
        )
        assert 'class="footer-subscribe"' not in body, (
            "the 404 page renders the footer's subscribe strip"
        )


class TestWhatToWatchIsNotADisclosure:
    """"What to watch" is part of the summary, not a hidden extra."""

    def test_the_condensed_article_has_no_details_element(self):
        html = _strip_jinja_comments(
            _read(TEMPLATES_DIR / "partials" / "condensed_article.html")
        )
        assert "<details" not in html, (
            '"what to watch" is a disclosure again; it belongs inline with '
            "the rest of the summary"
        )
        assert "details-arrow" not in html

    def test_what_to_watch_is_a_section(self):
        html = _read(TEMPLATES_DIR / "partials" / "condensed_article.html")
        assert 'class="article-what-to-watch"' in html
        assert "<summary" not in html

    def test_the_disclosure_styling_is_gone(self):
        css = _strip_css_comments(_css("articles.css"))
        assert "details-arrow" not in css
        assert "article-what-to-watch > summary" not in css


class TestArticleSummaryPresentation:
    def test_tldr_is_plain_italic_text_directly_after_the_title(self):
        html = _read(TEMPLATES_DIR / "partials" / "condensed_article.html")
        assert '<div class="article-tldr">' not in html
        assert '<p class="article-tldr"><span class="tldr-label">tl;dr</span> <em>' in html
        assert html.index('class="article-title"') < html.index('class="article-tldr"')

    def test_summary_boxes_match_and_reference_label_spans_the_box(self):
        css = _strip_css_comments(_css("articles.css"))
        assert ".article-why-matters,\n.article-what-to-watch {" in css
        assert "border-left: 3px solid var(--accent)" not in css
        assert "width: 100%" in css[css.index(".reference-label {"):]

    def test_body_heading_identifies_ai_authorship(self):
        html = _read(TEMPLATES_DIR / "partials" / "condensed_article.html")
        assert ">AI summary</h2>" in html
        assert "condensed article</h2>" not in html


class TestTheNavigationIsTheSameOnEveryPage:
    """The header lists the topic taxonomy everywhere."""

    def test_the_article_route_passes_the_categories(self):
        source = _read(REPO_ROOT / "routes" / "public" / "links.py")
        assert '"categories": _get_categories()' in source, (
            "the article route does not pass the categories, so the header "
            "renders without the topic links and the frame changes"
        )

    def test_the_article_page_lists_the_topic_links(self, client, create_article):
        from tests.factories import create_source

        source = create_source()
        article = create_article(
            source=source, pipeline_status="done", category="ai",
            published_at=datetime.now(timezone.utc),
        )

        response = client.get(f"/article/{article.public_id}")
        body = response.get_data(as_text=True)
        assert "/topic/ai" in body, (
            "the article page header does not link to the topic pages"
        )


class TestFeedToolbarLayout:
    """The sort control belongs in the search row."""

    def test_the_sort_control_sits_in_the_search_row(self):
        html = _read(TEMPLATES_DIR / "partials" / "feed.html")
        row_match = re.search(
            r'<div class="feed-toolbar-row">(.*?)</div>\s*\n\s*<nav',
            html,
            re.DOTALL,
        )
        assert row_match, "the feed toolbar has no search row"
        row = row_match.group(1)
        assert "sort-select" in row, (
            "the sort control is not in the search row, so it wraps onto a "
            "line of its own"
        )

    def test_the_toolbar_is_a_column(self):
        css = _css("articles.css")
        rule = re.search(r"\.feed-toolbar\s*\{[^}]*\}", css)
        assert rule, "the .feed-toolbar rule is missing"
        assert "flex-direction: column" in rule.group(0)


class TestArticleBodiesAreRendered:
    """The condensed article is Markdown, rendered as HTML."""

    def test_the_body_goes_through_the_markdown_filter(self):
        html = _read(TEMPLATES_DIR / "partials" / "condensed_article.html")
        assert "body_html" in html
        assert "markdown_html" in html

    def test_the_body_is_not_printed_raw(self):
        html = _read(TEMPLATES_DIR / "partials" / "condensed_article.html")
        assert "{{ fa.body }}" not in html, (
            "the condensed article body is printed without rendering, so the "
            "reader sees the raw Markdown"
        )


class TestProseHasAReadableMeasure:
    """A 868px line of body text is unreadable."""

    def test_the_prose_blocks_are_capped(self):
        css = _css("articles.css")
        match = re.search(
            r"\.article-body,\s*\n(.*?)\{([^}]*)\}",
            _strip_css_comments(css),
            re.DOTALL,
        )
        assert match, "no prose measure rule found"
        body = match.group(2)
        assert "max-width" in body
        assert "ch" in body, (
            "the prose measure must be expressed in characters, not pixels"
        )


class TestDevelopmentDoesNotCacheRenderedPages:
    """A cached document hides the change you just made."""

    def test_the_development_config_disables_the_response_cache(self):
        source = _read(REPO_ROOT / "config.py")
        dev_block = source.split("class DevelopmentConfig", 1)[1].split("\nclass ", 1)[0]
        assert "RESPONSE_CACHE_ENABLED = False" in dev_block, (
            "the development configuration caches rendered pages, so a "
            "template or CSS change keeps serving the previous markup -- "
            "including the inlined critical stylesheet -- until the entry "
            "expires"
        )


class TestThemesStillDriveThePalette:
    """The glass surfaces must follow the theme, not replace it."""

    def test_the_derived_surface_tokens_are_derived_from_the_palette(self):
        css = _css("variables.css")
        for token in ("--surface-glass", "--surface-glass-strong", "--surface-border"):
            match = re.search(re.escape(token) + r":\s*([^;]+);", css)
            assert match, f"{token} is not defined"
            assert "color-mix" in match.group(1), (
                f"{token} must be derived from a palette token with "
                "color-mix(), so it follows whichever theme is active"
            )

    def test_the_theme_stylesheet_is_still_palette_only(self):
        """Theme CSS output is a :root block of custom properties only."""
        source = _read(REPO_ROOT / "services" / "themes" / "translate.py")
        assert "color-mix" not in source, (
            "the theme translation layer must not derive colours: the theme "
            "CSS output is palette-only"
        )
        assert "to_css_variables" in source

    def test_the_page_background_is_a_gradient(self):
        css = _css("critical.css")
        assert "radial-gradient" in css, (
            "the page background has no gradient"
        )
        assert "background-image" in css

    def test_the_sticky_header_is_translucent(self):
        css = _css("critical.css")
        rule = re.search(r"\.site-header\s*\{[^}]*\}", css)
        assert rule, "the .site-header rule is missing"
        body = rule.group(0)
        assert "var(--surface-glass-strong)" in body
        assert "backdrop-filter" in body, (
            "the sticky header must blur what scrolls under it, otherwise "
            "the feed does not glide beneath it"
        )

    def test_the_surfaces_use_the_derived_tokens(self):
        for filename, selector in (
            ("pages.css", ".dash-card"),
            ("components.css", ".subscribe-box"),
        ):
            css = _css(filename)
            rule = re.search(re.escape(selector) + r"\s*\{[^}]*\}", css)
            assert rule, f"the {selector} rule is missing from {filename}"
            assert "var(--surface-glass" in rule.group(0), (
                f"{selector} does not use the derived surface token, so it "
                "does not become translucent"
            )


class TestRelatedArticleBadges:
    def test_related_category_uses_the_shared_badge_class(self):
        html = _read(TEMPLATES_DIR / "partials" / "related_articles.html")
        assert 'class="category-badge related-category cat-{{ rel.category }}"' in html

    def test_related_badge_aligns_to_the_top_of_the_card(self):
        body = _css_rule(_css("articles.css"), ".related-category")
        assert "align-self: flex-start" in body


class TestArticleHeaderChrome:
    def test_header_top_aligns_the_topic_icon(self):
        body = _css_rule(_css("articles.css"), ".article-header")
        assert "align-items: flex-start" in body

    def test_meta_flexes_and_share_control_sits_at_the_trailing_edge(self):
        css = _css("articles.css")
        meta = _css_rule(css, ".article-meta")
        assert "flex: 1" in meta
        assert "min-width: 0" in meta
        share = _css_rule(css, ".article-meta .share-details")
        assert "margin-left: auto" in share

    def test_tldr_is_part_of_the_prose_measure(self):
        css = _strip_css_comments(_css("articles.css"))
        match = re.search(r"\.article-body,\s*\n(.*?)\{", css, re.DOTALL)
        assert match and ".article-tldr," in match.group(1)

    def test_newsletter_preview_button_is_reset_to_a_text_action(self):
        css = _strip_css_comments(_css("articles.css"))
        body = _css_rule(css, "button.newsletter-preview-link")
        assert "background: none" in body
        assert "border: none" in body
        assert "padding: 0" in body
        assert "cursor: pointer" in body
        hover = _css_rule(css, "button.newsletter-preview-link:hover")
        assert "text-decoration: underline" in hover

    def test_top_impact_truncates_on_a_word_boundary(self):
        html = _read(TEMPLATES_DIR / "partials" / "top_impact.html")
        assert "truncate(160, false, '…')" in html
        assert "tldr[:160]" not in html


class TestFooterSubscribeSizing:
    def test_subscribe_input_has_a_readable_height(self):
        body = _css_rule(_css("components.css"), ".subscribe-input")
        assert "min-height: 34px" in body
        assert "font-size: var(--text-md)" in body

    def test_subscribe_label_uses_muted_text(self):
        body = _css_rule(_css("components.css"), ".subscribe-label")
        assert "color: var(--text-muted)" in body


class TestNewsletterPages:
    def test_templates_do_not_nest_a_main_element(self):
        for name in ("archive.html", "detail.html"):
            html = _read(TEMPLATES_DIR / "newsletters" / name)
            assert "<main" not in html, name

    def test_archive_uses_styled_archive_classes(self):
        html = _read(TEMPLATES_DIR / "newsletters" / "archive.html")
        for cls in (
            "newsletter-archive-page",
            "newsletter-archive-item",
            "newsletter-archive-link",
            "newsletter-archive-meta",
            "newsletter-more",
        ):
            assert cls in html, cls

    def test_detail_uses_styled_story_classes(self):
        html = _read(TEMPLATES_DIR / "newsletters" / "detail.html")
        for cls in (
            "newsletter-edition",
            "newsletter-edition-nav",
            "newsletter-stories",
            "newsletter-story",
            "newsletter-story-title",
        ):
            assert cls in html, cls

    def test_newsletter_layout_uses_surface_tokens_and_measure(self):
        css = _strip_css_comments(_css("articles.css"))
        assert re.search(
            r"\.newsletter-archive-page,\s*\.newsletter-edition\s*\{[^}]*max-width:\s*72ch",
            css,
        )
        story = _css_rule(css, ".newsletter-story")
        assert "var(--surface-card)" in story
        assert "var(--surface-border)" in story


class TestNewsletterRoutesKeepThePageFrame:
    @staticmethod
    def _seed_edition():
        from extensions import db
        from models import (
            NewsletterEdition,
            NewsletterEditionItem,
            NewsletterProfile,
        )

        profile = NewsletterProfile(
            key="main", scope="unified", title="AInews", enabled=True
        )
        db.session.add(profile)
        db.session.flush()
        edition = NewsletterEdition(
            profile_id=profile.id,
            profile_key="main",
            profile_title="AInews",
            occurrence_key="visual-regression-edition",
            status="published",
            subject="Visual regression edition",
            summary="A summary of the edition.",
            published_at=datetime.now(timezone.utc).replace(tzinfo=None),
        )
        db.session.add(edition)
        db.session.flush()
        edition.items.append(
            NewsletterEditionItem(
                article_id=None,
                article_public_id="visual-public-id",
                position=0,
                headline="A story headline",
                why_it_matters="Why it matters.",
                paragraph="Story paragraph.",
                canonical_url="https://example.com/story",
                source_name="Example",
                source_url="https://example.com",
                category="ai",
                citations=[],
            )
        )
        db.session.commit()
        return edition.public_id

    def test_archive_renders_with_the_shared_page_frame(self, app, client):
        app.config["NEWSLETTER_ARCHIVE_ENABLED"] = True
        self._seed_edition()

        response = client.get("/newsletters")

        assert response.status_code == 200
        html = response.get_data(as_text=True)
        assert 'class="page-rail"' in html
        assert 'class="newsletter-archive-page"' in html
        assert "/topic/ai" in html
        assert html.count("<main") == 1

    def test_detail_renders_with_the_shared_page_frame(self, app, client):
        app.config["NEWSLETTER_ARCHIVE_ENABLED"] = True
        public_id = self._seed_edition()

        response = client.get(f"/newsletters/{public_id}")

        assert response.status_code == 200
        html = response.get_data(as_text=True)
        assert 'class="page-rail"' in html
        assert 'class="newsletter-edition"' in html
        assert 'class="newsletter-story"' in html
        assert "/topic/ai" in html
        assert html.count("<main") == 1


class TestUnsubscribeKeepsThePageFrame:
    def test_invalid_link_renders_the_shared_page_frame(self, client):
        response = client.get("/unsubscribe/nonexistent-token")

        assert response.status_code == 200
        html = response.get_data(as_text=True)
        assert 'class="page-rail"' in html
        assert 'class="unsubscribe-page"' in html
        assert 'class="subscribe-box"' not in html

    def test_valid_link_renders_the_confirm_card_with_the_frame(
        self, client, create_subscriber
    ):
        from extensions import db

        token = "a" * 43
        create_subscriber(unsubscribe_token=token)
        db.session.commit()

        response = client.get(f"/unsubscribe/{token}")

        assert response.status_code == 200
        html = response.get_data(as_text=True)
        assert 'class="page-rail"' in html
        assert "confirm unsubscribe" in html
        assert "unsubscribe-confirm-btn" in html

    def test_confirm_post_renders_the_shared_page_frame(
        self, client, create_subscriber, monkeypatch
    ):
        from extensions import db

        token = "b" * 43
        create_subscriber(unsubscribe_token=token)
        db.session.commit()
        monkeypatch.setattr("routes.public.subscribe.validate_csrf", lambda token: None)

        response = client.post(f"/unsubscribe/{token}", data={"csrf_token": "test"})

        assert response.status_code == 200
        html = response.get_data(as_text=True)
        assert 'class="page-rail"' in html
        assert "unsubscribe-confirm-btn" not in html
        assert "unsubscribed" in html
