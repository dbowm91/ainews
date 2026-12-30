"""Test data factories for creating test fixtures."""

import json
import secrets
import uuid
from datetime import datetime, timezone
from typing import Optional

from extensions import db
from models import Article, Citation, Newsletter, PipelineRun, Source, Subscriber, Tag, TopicNote

# Counter for generating unique IDs within a test session
_counter = 0
_UNSET = object()


def _next_id() -> int:
    global _counter
    _counter += 1
    return _counter



def create_source(
    source_key: str = "test_source",
    name: str = "Test Source",
    source_type: str = "rss",
    url: str = "",
    feed_url: str = "",
    active: bool = True,
) -> Source:
    """Create and flush a source for tests."""
    source = Source(
        source_key=source_key,
        name=name,
        source_type=source_type,
        url=url,
        feed_url=feed_url,
        active=active,
    )
    db.session.add(source)
    db.session.flush()
    return source



def create_article(
    source: Optional[Source] = None,
    source_id: Optional[int] = None,
    pipeline_status: str = "done",
    category: Optional[str] = None,
    impact_score: int = 0,
    original_title: str = "Test Article",
    original_url: str = "https://example.com/article",
    external_id: Optional[str] = None,
    final_article: Optional[str] = None,
    extracted_text: Optional[str] = None,
    created_at: Optional[datetime] = None,
    short_id: Optional[str] = None,
    research_brief: Optional[str] = None,
    topics: Optional[list] = None,
    published_at: Optional[datetime] = None,
    selector_result: Optional[dict] = None,
    draft_article: Optional[str] = None,
) -> Article:
    """Create and flush a test article.

    ``source`` and ``source_id`` are mutually exclusive; if neither is
    given a default source is created. ``external_id`` and ``short_id``
    are generated when omitted.
    """
    if source:
        source_id = source.id
    elif source_id is None:
        src = create_source()
        source_id = src.id

    if final_article is None:
        final_article = json.dumps({"headline": original_title, "tldr": "Test summary"})

    article = Article(
        source_id=source_id,
        pipeline_status=pipeline_status,
        publicly_visible=(pipeline_status == "done"),
        category=category,
        impact_score=impact_score,
        original_title=original_title,
        original_url=original_url,
        external_id=external_id or f"ext-{uuid.uuid4().hex[:12]}",
        final_article=final_article,
        extracted_text=extracted_text,
        created_at=created_at or datetime.now(timezone.utc),
        short_id=short_id or secrets.token_hex(6),
        research_brief=research_brief,
        topics=topics,
        published_at=published_at,
        selector_result=selector_result,
        draft_article=draft_article,
    )
    db.session.add(article)
    db.session.flush()
    return article



def create_tag(name: str = "test-tag", slug: Optional[str] = None) -> Tag:
    """Create and flush a tag; slug defaults to slugify(name)."""
    from models import slugify

    if slug is None:
        slug = slugify(name)

    tag = Tag(name=name, slug=slug)
    db.session.add(tag)
    db.session.flush()
    return tag



def create_subscriber(
    email: Optional[str] = None,
    newsletter_type: str = "main",
    active: bool = True,
    unsubscribe_token: Optional[str] = None,
    confirmed_at: Optional[datetime] | object = _UNSET,
    verification_token: Optional[str] = None,
) -> Subscriber:
    """Create and flush a subscriber.

    Omit ``confirmed_at`` for a verified subscriber, or pass ``None`` for
    an unverified one.
    """
    if email is None:
        email = f"test-{_next_id()}@example.com"
    if unsubscribe_token is None:
        unsubscribe_token = f"token-{secrets.token_hex(8)}"
    if confirmed_at is _UNSET:
        confirmed_at = datetime.now(timezone.utc)
    if verification_token is None:
        verification_token = f"verify-{secrets.token_hex(8)}"

    subscriber = Subscriber(
        email=email,
        newsletter_type=newsletter_type,
        active=active,
        unsubscribe_token=unsubscribe_token,
        confirmed_at=confirmed_at,
        verification_token=verification_token,
    )
    db.session.add(subscriber)
    db.session.flush()
    return subscriber



def create_newsletter(
    newsletter_type: str = "main",
    subject: str = "Test Newsletter",
    html_content: str = "<html><body>Test</body></html>",
    article_count: int = 0,
    recipients: int = 0,
    sent_at: Optional[datetime] = None,
) -> Newsletter:
    """Create and flush a newsletter."""
    newsletter = Newsletter(
        newsletter_type=newsletter_type,
        subject=subject,
        html_content=html_content,
        article_count=article_count,
        recipients=recipients,
        sent_at=sent_at,
    )
    db.session.add(newsletter)
    db.session.flush()
    return newsletter



def create_pipeline_run(
    task_id: str = "test-task-123",
    run_type: str = "crawl",
    status: str = "running",
    triggered_by: str = "manual",
) -> PipelineRun:
    """Create and flush a pipeline run."""
    run = PipelineRun(
        task_id=task_id,
        run_type=run_type,
        status=status,
        triggered_by=triggered_by,
    )
    db.session.add(run)
    db.session.flush()
    return run



def seed_articles(count: int = 5, **kwargs) -> list[Article]:
    """Create several flushed articles with unique titles and external IDs."""
    batch_id = _next_id()
    articles = []
    for i in range(count):
        article = create_article(
            original_title=f"Test Article {batch_id}-{i + 1}",
            external_id=f"test-{batch_id}-{i + 1}",
            **kwargs,
        )
        articles.append(article)
    db.session.flush()
    return articles


def create_pipeline_run_with_logs(
    task_id: str = "test-task-logs",
    run_type: str = "crawl",
    status: str = "completed",
    triggered_by: str = "manual",
    article: Optional[Article] = None,
) -> PipelineRun:
    """Create and flush a pipeline run with one crawl log entry."""
    from models import PipelineLog

    run = create_pipeline_run(
        task_id=task_id,
        run_type=run_type,
        status=status,
        triggered_by=triggered_by,
    )
    db.session.flush()

    log = PipelineLog(
        run_id=run.id,
        article_id=article.id if article else None,
        stage="crawl",
        level="info",
        message="Test log entry",
    )
    db.session.add(log)
    db.session.flush()
    return run



def create_citation(
    article: Optional[Article] = None,
    article_id: Optional[int] = None,
    url: str = "https://example.com/citation",
    title: str = "Citation Title",
    context: Optional[str] = None,
    position: int = 1,
) -> Citation:
    """Create and flush a citation."""
    if article is not None and article_id is None:
        article_id = article.id
    citation = Citation(
        article_id=article_id,
        url=url,
        title=title,
        context=context,
        position=position,
    )
    db.session.add(citation)
    db.session.flush()
    return citation



def create_topic_note(
    topic: str = "AI",
    note: str = "Test topic note",
    source: Optional[str] = None,
) -> TopicNote:
    """Create and flush a topic note."""
    topic_note = TopicNote(
        topic=topic,
        note=note,
        source=source,
    )
    db.session.add(topic_note)
    db.session.flush()
    return topic_note



def create_article_with_relations(
    source: Optional[Source] = None,
    pipeline_status: str = "done",
    with_citations: bool = False,
    with_metrics: bool = False,
    with_versions: bool = False,
    with_tags: bool = False,
    tag_names: Optional[list[str]] = None,
) -> Article:
    """Create and flush an article with the requested related rows."""
    from models import ArticleMetric, ArticleVersion, Citation

    article = create_article(source=source, pipeline_status=pipeline_status)
    db.session.flush()

    if with_citations:
        citation = Citation(
            article_id=article.id,
            url="https://example.com/ref",
            title="Reference",
            position=1,
        )
        db.session.add(citation)

    if with_metrics:
        metric = ArticleMetric(
            article_id=article.id,
            page_loads=10,
            share_button_clicks=5,
        )
        db.session.add(metric)

    if with_versions:
        version = ArticleVersion(
            article_id=article.id,
            version_number=1,
            final_article='{"headline": "Version 1"}',
            change_reason="initial",
        )
        db.session.add(version)

    if with_tags:
        if tag_names is None:
            tag_names = ["test-tag-1", "test-tag-2"]
        for tag_name in tag_names:
            tag = create_tag(name=tag_name)
            article.tags.append(tag)

    db.session.flush()
    return article



def batch_create(factory_fn, count: int = 5, **kwargs):
    """Create several flushed instances through factory_fn.

    ``original_title`` and ``external_id`` kwargs receive a per-batch suffix.
    """
    batch_id = _next_id()
    instances = []
    for i in range(count):
        kwargs_copy = dict(kwargs)
        if "original_title" in kwargs_copy:
            kwargs_copy["original_title"] = (
                f"{kwargs_copy['original_title']} {batch_id}-{i + 1}"
            )
        if "external_id" in kwargs_copy:
            kwargs_copy["external_id"] = (
                f"{kwargs_copy['external_id']}-{batch_id}-{i + 1}"
            )
        instance = factory_fn(**kwargs_copy)
        instances.append(instance)
    db.session.flush()
    return instances
