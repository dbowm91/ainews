"""Tests for the admin navigation.

Covers nav links resolving to routes, valid endpoints in admin templates,
and admin pages rendering without BuildError or 405 responses.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
TEMPLATES_DIR = REPO_ROOT / "templates"


def _admin_nav_hrefs() -> list[str]:
    html = (TEMPLATES_DIR / "base_admin.html").read_text(encoding="utf-8")
    return re.findall(r'<a href="(/admin[^"]*)"', html)


class TestAdminNavLinksResolve:
    @pytest.mark.parametrize("href", _admin_nav_hrefs())
    def test_nav_link_matches_a_route(self, app, href):
        adapter = app.url_map.bind("localhost")
        assert adapter.match(href) is not None, (
            f"the admin nav links to {href}, which is not a registered route"
        )

    def test_every_admin_section_is_reachable_from_the_nav(self, app):
        from app import create_app  # noqa: F401 - ensure the app is importable

        sections = {
            "/admin/",
            "/admin/pipelines",
            "/admin/review",
            "/admin/articles",
            "/admin/newsletters",
            "/admin/metrics",
            "/admin/subscribers",
            "/admin/shares",
            "/admin/trend-memory",
            "/admin/sources",
            "/admin/topic-notes",
            "/admin/webhooks",
            "/admin/dead-letters",
            "/admin/themes",
        }
        links = set(_admin_nav_hrefs())
        missing = sorted(sections - links)
        assert not missing, (
            "these admin sections have no navigation entry: " + ", ".join(missing)
        )


class TestAdminTemplatesUseValidEndpoints:
    def test_no_wrong_endpoint_namespace(self):
        """``admin.article_detail`` does not exist; the article detail route
        lives in the public blueprint."""
        offenders = []
        for path in sorted((TEMPLATES_DIR / "admin").rglob("*.html")):
            text = path.read_text(encoding="utf-8")
            if "admin.article_detail" in text:
                offenders.append(path.name)
        assert not offenders, (
            "these admin templates reference the non-existent endpoint "
            "'admin.article_detail': " + ", ".join(offenders)
        )

    def test_no_anchor_to_a_post_only_route(self, app):
        post_only = {
            rule.rule
            for rule in app.url_map.iter_rules()
            if "POST" in (rule.methods or set()) and "GET" not in (rule.methods or set())
        }
        offenders = []
        for path in sorted((TEMPLATES_DIR / "admin").rglob("*.html")):
            text = path.read_text(encoding="utf-8")
            for href in re.findall(r'<a href="(/admin[^"]*)"', text):
                if href in post_only:
                    offenders.append(f"{path.name}: {href}")
        assert not offenders, (
            "these anchors point at POST-only routes: " + ", ".join(offenders)
        )


class TestAdminPagesRender:
    @pytest.mark.parametrize(
        "path",
        [
            "/admin/",
            "/admin/pipelines",
            "/admin/review",
            "/admin/articles",
            "/admin/newsletters",
            "/admin/metrics",
            "/admin/subscribers",
            "/admin/shares",
            "/admin/trend-memory",
            "/admin/sources",
            "/admin/topic-notes",
            "/admin/webhooks",
            "/admin/dead-letters",
            "/admin/themes",
        ],
    )
    def test_admin_page_returns_200(self, app, auth_client, path):
        response = auth_client.get(path)
        assert response.status_code == 200, (
            f"{path} answered {response.status_code}: "
            f"{response.get_data(as_text=True)[:200]}"
        )

    def test_admin_header_renders_public_topic_navigation(self, auth_client):
        from schemas.topic import load_topics

        response = auth_client.get("/admin/")
        assert response.status_code == 200
        html = response.get_data(as_text=True)
        for topic in load_topics().topics:
            assert f'href="/topic/{topic}"' in html
        assert 'aria-label="Admin sections"' in html

    @pytest.mark.parametrize(
        "error",
        [
            OSError("topics file is unreadable"),
            ValueError("topics config is invalid"),
            yaml.YAMLError("topics file is malformed"),
        ],
    )
    def test_admin_categories_fall_back_when_topic_config_cannot_load(
        self, monkeypatch, error
    ):
        from schemas import topic
        from services.utils import get_admin_categories

        def fail_to_load_topics():
            raise error

        monkeypatch.setattr(topic, "load_topics", fail_to_load_topics)
        assert get_admin_categories() == [
            "ai",
            "privacy",
            "security",
            "programming",
            "hardware",
        ]


class TestAdminDeadLetters:
    """The stuck-articles table computes age against ``now()`` only when a stuck article exists."""

    def test_dead_letters_page_renders_with_a_stuck_article(
        self, app, auth_client, create_article
    ):
        from datetime import datetime, timedelta, timezone

        from extensions import db

        article = create_article(pipeline_status="researching")
        article.updated_at = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=3)
        db.session.commit()

        response = auth_client.get("/admin/dead-letters")
        assert response.status_code == 200, (
            f"the dead letters page answered {response.status_code}: "
            f"{response.get_data(as_text=True)[:300]}"
        )

    def test_now_global_is_registered_and_naive(self, app):
        """``db.DateTime`` values come back naive, so ``now()`` must be too."""
        assert "now" in app.jinja_env.globals
        value = app.jinja_env.globals["now"]()
        assert value.tzinfo is None


class TestAdminHtmxBootstrap:
    def test_nonce_config_does_not_touch_htmx_before_it_loads(self):
        """htmx.min.js is deferred, so an inline script that runs during
        parsing raises 'htmx is not defined' on every admin page."""
        html = (TEMPLATES_DIR / "base_admin.html").read_text(encoding="utf-8")
        inline_scripts = re.findall(r"<script nonce=.*?</script>", html, re.DOTALL)
        for script in inline_scripts:
            assert "htmx.config" not in script or "window.htmx" in script, (
                "the inline script configures htmx before the deferred htmx "
                "bundle has executed, which raises 'htmx is not defined'"
            )

    def test_htmx_bundle_is_loaded_with_defer(self):
        html = (TEMPLATES_DIR / "base_admin.html").read_text(encoding="utf-8")
        match = re.search(r"<script[^>]*htmx\.min\.js[^>]*>", html)
        assert match is not None
        assert "defer" in match.group(0)


class TestAdminDashboardRecentArticles:
    """The recent-articles table needs every column its template reads.

    A column missing from the SELECT list renders as an empty cell rather than raising.
    """

    @staticmethod
    def _cells(html: str) -> list[str]:
        """Return the cell texts of the first row of the recent-articles table."""
        match = re.search(
            r'<table class="dash-table" aria-label="Recent articles table">'
            r".*?<tbody>(.*?)</tbody>",
            html,
            re.DOTALL,
        )
        assert match, "the recent articles table is missing"
        row = re.search(r"<tr>(.*?)</tr>", match.group(1), re.DOTALL)
        assert row, "the recent articles table has no rows"
        return [
            re.sub(r"<[^>]+>", "", cell).strip()
            for cell in re.findall(r"<td[^>]*>(.*?)</td>", row.group(1), re.DOTALL)
        ]

    def test_the_table_renders_populated_cells(self, auth_client, create_article):
        from extensions import db

        create_article(
            original_title="A Dashboard Article",
            pipeline_status="done",
            category="ai",
            impact_score=64,
        )
        db.session.commit()

        response = auth_client.get("/admin/")
        assert response.status_code == 200
        cells = self._cells(response.get_data(as_text=True))

        # title, topic, status, source, score, impact, created, audit
        assert len(cells) >= 7, f"unexpected column count: {cells}"
        assert cells[0] == "A Dashboard Article", (
            f"the title cell is empty; the route did not select the column "
            f"the template renders: {cells}"
        )
        assert cells[1].lower() == "ai", f"the topic cell is empty: {cells}"
        assert cells[5] == "64", f"the impact cell is empty: {cells}"
        assert cells[6], f"the created cell is empty: {cells}"

    def test_the_route_selects_every_column_the_template_renders(self):
        """A column missing from the query renders blank instead of failing loudly."""
        source = (REPO_ROOT / "routes" / "admin" / "dashboard.py").read_text(
            encoding="utf-8"
        )
        query = re.search(
            r"recent\s*=\s*\(\s*db\.session\.query\((.*?)\)\s*\.outerjoin",
            source,
            re.DOTALL,
        )
        assert query, "the recent articles query was not found"
        columns = query.group(1)
        for column in (
            "Article.id",
            "Article.original_title",
            "Article.category",
            "Article.pipeline_status",
            "Article.selector_result",
            "Article.impact_score",
            "Article.created_at",
        ):
            assert column in columns, (
                f"{column} is not selected by the recent-articles query, so "
                "the dashboard renders that column empty"
            )

    def test_the_dashboard_links_to_the_article_audit_trail(self, auth_client, create_article):
        from extensions import db

        article = create_article(original_title="Auditable Article")
        db.session.commit()

        response = auth_client.get("/admin/")
        body = response.get_data(as_text=True)
        assert f"/admin/articles/{article.id}/audit" in body


class TestAdminDashboardSources:
    """The sources table reads source metadata selected by the dashboard."""

    @staticmethod
    def _source_rows(html: str) -> dict[str, list[str]]:
        match = re.search(
            r'<table class="dash-table" aria-label="Sources table">'
            r".*?<tbody>(.*?)</tbody>",
            html,
            re.DOTALL,
        )
        assert match, "the sources table is missing"
        rows = {}
        for row_html in re.findall(r"<tr>(.*?)</tr>", match.group(1), re.DOTALL):
            cells = [
                re.sub(r"<[^>]+>", "", cell).strip()
                for cell in re.findall(r"<td[^>]*>(.*?)</td>", row_html, re.DOTALL)
            ]
            if cells:
                rows[cells[0]] = cells
        return rows

    def test_sources_table_renders_type_and_last_crawl(self, auth_client, create_source):
        from datetime import datetime

        from extensions import db

        crawled = create_source(
            source_key="crawled-feed",
            name="Crawled Feed",
            source_type="rss",
        )
        crawled.last_crawled = datetime(2026, 1, 15, 9, 30)
        create_source(source_key="never-feed", name="Never Feed", source_type="web")
        db.session.commit()

        response = auth_client.get("/admin/")
        assert response.status_code == 200
        rows = self._source_rows(response.get_data(as_text=True))

        assert rows["Crawled Feed"][1] == "rss"
        assert rows["Crawled Feed"][2] == "Jan 15 09:30"
        assert rows["Never Feed"][1] == "web"
        assert rows["Never Feed"][2] == "never"

    def test_sources_payload_is_json_safe(self, app, create_source):
        import json
        from datetime import datetime

        from extensions import db
        from routes.admin.dashboard import _compute_dashboard_stats

        source = create_source(source_key="json-safe-source", name="JSON Safe Source")
        source.last_crawled = datetime(2026, 1, 15, 9, 30)
        db.session.commit()

        stats = _compute_dashboard_stats()
        json.dumps(stats)
        entry = next(item for item in stats["sources"] if item["id"] == source.id)
        assert entry["last_crawled"] == "Jan 15 09:30"

class TestAdminSettingsSectionNav:
    """Settings is one long page; the jump nav must cover every section."""

    def test_every_settings_section_has_id_and_nav_link(self, auth_client):
        response = auth_client.get("/admin/settings")
        assert response.status_code == 200
        html = response.get_data(as_text=True)

        section_ids = re.findall(r'<section[^>]*\bid="([^"]+)"', html)
        nav_match = re.search(
            r'<nav class="settings-nav"[^>]*>(.*?)</nav>',
            html,
            re.DOTALL,
        )
        assert nav_match, "the settings jump nav is missing"
        nav_hrefs = re.findall(r'href="#([^"]+)"', nav_match.group(1))

        assert section_ids
        assert nav_hrefs == section_ids
