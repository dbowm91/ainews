import threading
import time
import math

from celery import shared_task
from celery.utils.log import get_task_logger

from constants import PipelineStatus, CELERY_TASK_MAX_RETRIES
from services.llm.errors import ProviderServerError

logger = get_task_logger(__name__)

# Error convention: leaf tasks and pipeline stages re-raise for Celery retry;
# orchestration tasks return an error dict with aggregated results.


_TAG_CACHE: list[str] | None = None
_TAG_CACHE_TIME: float = 0
_TAG_CACHE_TTL = 300
_TAG_CACHE_LOCK = threading.Lock()


def _format_topic_notes(notes_by_topic: dict[str, list[str]]) -> str:
    if not notes_by_topic:
        return "(no topic notes)"
    parts = []
    for topic, notes in notes_by_topic.items():
        parts.append(f"Topic: {topic}")
        for note in notes:
            parts.append(f"  - {note}")
    return "\n".join(parts) if parts else "(no topic notes)"


def _format_related_articles(articles: list[dict]) -> str:
    if not articles:
        return "(no related articles)"
    parts = []
    for a in articles:
        parts.append(f"- {a.get('title', 'Unknown')} ({a.get('category', 'general')})")
        if a.get("snippet"):
            parts.append(f"  {a['snippet'][:200]}")
    return "\n".join(parts) if parts else "(no related articles)"


def _get_cached_tag_names() -> list[str]:
    global _TAG_CACHE, _TAG_CACHE_TIME
    now = time.time()
    if _TAG_CACHE is not None and (now - _TAG_CACHE_TIME) < _TAG_CACHE_TTL:
        return _TAG_CACHE
    from models import Tag

    tags = Tag.query.order_by(Tag.name).limit(100).all()
    fresh_tags = [t.name for t in tags]
    with _TAG_CACHE_LOCK:
        _TAG_CACHE = fresh_tags
        _TAG_CACHE_TIME = now
    return fresh_tags


def clear_tag_cache() -> None:
    """Clear the tag cache (call after tag changes)."""
    global _TAG_CACHE, _TAG_CACHE_TIME
    with _TAG_CACHE_LOCK:
        _TAG_CACHE = None
        _TAG_CACHE_TIME = 0


def _gather_editor_context(article, _existing_tags: list[str]) -> str:
    """Gather editor contextualization; return an empty string when none applies."""
    from schemas.pipeline import resolve_subagent_config
    from services.context_service import (
        get_related_articles_for_edit,
        get_topic_notes_for_topics,
    )
    from services.subagent import (
        EditContextualizationResponse,
        run_subagent,
        run_subagent_with_tools,
    )

    if not article.topics:
        return ""

    topic_notes = get_topic_notes_for_topics(article.topics)
    related_articles = get_related_articles_for_edit(
        article.topics, article.id, limit=5,
    )
    from schemas.pipeline import load_pipeline_config

    memory_config = load_pipeline_config().memory
    optimization_config = load_pipeline_config().optimizations
    from services.memory.context_builder import fit_context_text

    formatted_topic_notes = fit_context_text(
        _format_topic_notes(topic_notes), memory_config.editor_token_budget
    )
    remaining_memory_budget = max(
        0,
        memory_config.editor_token_budget - math.ceil(len(formatted_topic_notes) / 3),
    )
    if memory_config.memory_v2_enabled:
        from services.memory import memory_context
        from services.memory.preflight import ensure_memory_schema

        ensure_memory_schema()

        trend_memory = memory_context(
            article.category or "uncategorized",
            article.id,
            remaining_memory_budget,
            "edit",
            query=f"{article.original_title or ''} {article.summary or ''}",
        ).rendered
    else:
        from services.trend_memory import _format_memory_for_prompt, get_memory_for_topics

        trend_memory = _format_memory_for_prompt(
            get_memory_for_topics(article.topics, min_importance=1),
            token_budget=remaining_memory_budget,
            stage="edit",
        )
    has_memory = bool(trend_memory and trend_memory.strip() and "No prior trend memory" not in trend_memory)
    if not topic_notes and not related_articles and not has_memory:
        return ""

    from services.pipeline_optimizations import should_contextualize_editor

    def direct_evidence_pack() -> str:
        blocks = []
        if topic_notes:
            blocks.append("Editorial notes:\n" + _format_topic_notes(topic_notes))
        if related_articles:
            blocks.append("Related published coverage:\n" + _format_related_articles(related_articles))
        if has_memory:
            blocks.append("Historical editorial memory (not independent verification):\n" + trend_memory)
        return fit_context_text("\n".join(blocks), memory_config.editor_token_budget)

    if optimization_config.conditional_edit_contextualization_enabled and not should_contextualize_editor(
        article, related_articles, topic_notes, trend_memory,
    ):
        from services.metrics import get_metrics

        get_metrics().counter_inc("pipeline.optional_subagent", labels={"stage": "edit", "decision": "skipped", "reason": "no_detected_gap"})
        return direct_evidence_pack()

    stage_config = resolve_subagent_config("edit", default_role="editor")
    from services.memory.repository import normalize_category

    trusted_category = normalize_category(article.category)
    memory_is_tool_backed = memory_config.memory_tools_enabled and trusted_category != "uncategorized" and bool(
        {"memory_search", "memory_get"} & set(stage_config.tools)
    )
    prompt_memory = "" if memory_is_tool_backed else trend_memory
    from services.optional_llm_budget import reserve_optional_llm_call
    if not reserve_optional_llm_call(article.id, "edit_contextualization"):
        from services.metrics import get_metrics

        get_metrics().counter_inc("pipeline.optional_subagent", labels={"stage": "edit", "decision": "skipped", "reason": "call_cap"})
        return direct_evidence_pack()
    if stage_config.tools:
        from services.subagent import initialize_tool_registry
        from services.tool_selection import StageAwareToolSelector

        selector = StageAwareToolSelector(stage_config.tools)
        tools = initialize_tool_registry(
            selector=selector,
            context={
                "category_id": article.category,
                "stage": "edit",
                "memory_tool_max_tokens": remaining_memory_budget,
            },
        )
        context_result = run_subagent_with_tools(
            task_type="edit_contextualization",
            stage="edit",
            prompt_data={
                "draft": article.draft_article or "",
                "brief": article.research_brief or "",
                "topic_notes": formatted_topic_notes,
                "related_articles": _format_related_articles(related_articles),
                "trend_memory": prompt_memory,
            },
            response_model=EditContextualizationResponse,
            tools=tools,
            article_id=article.id,
        )
    else:
        context_result = run_subagent(
            task_type="edit_contextualization",
            stage="edit",
            prompt_data={
                "draft": article.draft_article or "",
                "brief": article.research_brief or "",
                "topic_notes": formatted_topic_notes,
                "related_articles": _format_related_articles(related_articles),
                "trend_memory": prompt_memory,
            },
            response_model=EditContextualizationResponse,
            article_id=article.id,
        )
    if context_result.used_fallback:
        logger.warning(
            "Edit contextualization subagent failed, proceeding without context",
            extra={"article_id": article.id},
        )
    from services.metrics import get_metrics

    get_metrics().counter_inc(
        "pipeline.optional_subagent",
        labels={
            "stage": "edit",
            "decision": "called",
            "reason": "detected_gap" if optimization_config.conditional_edit_contextualization_enabled else "legacy_policy",
        },
    )
    return context_result.synthesis


def _route_edit_to_review(
    article, db, run_id: int | None, *,
    level: str,
    review_message: str,
    published_message: str,
    extra_args: tuple = (),
    error_message: str | None = None,
) -> dict:
    """Commit a review transition, reporting auto-review publication when it occurs."""
    from sqlalchemy.exc import SQLAlchemyError

    from constants import PipelineStatus, truncate_for_log
    from tasks.pipeline import _dispatch_next, _log_pipeline, _transition_article_status

    if error_message is not None:
        article.last_error = error_message
    _transition_article_status(article, PipelineStatus.REVIEW)
    if error_message is not None and article.pipeline_status != PipelineStatus.DONE:
        article.last_error = error_message
    try:
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        raise

    published = article.pipeline_status == PipelineStatus.DONE
    if run_id:
        message = published_message if published else review_message
        _log_pipeline(
            run_id,
            "edit",
            level,
            message,
            *extra_args,
            truncate_for_log(article.original_title),
            article_id=article.id,
        )
    if not published:
        _dispatch_next(article.id, run_id=run_id, next_status=PipelineStatus.REVIEW)
    return {"article_id": article.id, "status": "done" if published else "review"}


def _handle_validation_and_routing(
    article, db, run_id: int | None = None,
) -> dict | None:
    """Return a routing status dict when validation reroutes, else None."""
    from services.article_validation import ValidationError, validate_and_raise
    from tasks.pipeline import _should_route_to_review

    try:
        validate_and_raise(article.final_article)
    except ValidationError as e:
        logger.warning(
            "Article validation failed, routing to review: %s",
            e,
            extra={"article_id": article.id},
        )
        return _route_edit_to_review(
            article, db, run_id,
            level="info",
            review_message="Validation failed, queued for review: %s",
            published_message="Validation failed, auto-published: %s",
            error_message=f"Content validation failed: {e}",
        )

    if _should_route_to_review(article):
        return _route_edit_to_review(
            article, db, run_id,
            level="info",
            review_message="Queued for review: %s",
            published_message="Auto-published: %s",
        )

    return None


def _post_finalize_article(article, run_id: int | None = None) -> bool:
    """Post-finalize article: trend memory, webhooks, SLA metrics."""
    from services.pipeline_degradation import post_finalize_article
    from tasks.pipeline import _transition_article_status

    _transition_article_status(article, PipelineStatus.DONE)
    if article.pipeline_status != PipelineStatus.DONE:
        return False
    published = post_finalize_article(article, run_id=run_id)
    if not published:
        from extensions import db

        db.session.refresh(article)
        return article.pipeline_status == PipelineStatus.DONE and article.published_at is not None
    return True


def _draft_trim_candidates(parsed: dict) -> list[tuple[int, str, int | str]]:
    """Return shrinkable draft fields ordered by current length."""
    candidates: list[tuple[int, str, int | str]] = []
    for key in ("body", "tldr", "why_it_matters", "what_to_watch", "headline"):
        value = parsed.get(key)
        if isinstance(value, str) and len(value) > 24:
            candidates.append((len(value), "top", key))
    key_points = parsed.get("key_points")
    if isinstance(key_points, list):
        for index, value in enumerate(key_points):
            if isinstance(value, str) and len(value) > 24:
                candidates.append((len(value), "key_point", index))
    citations = parsed.get("citations")
    if isinstance(citations, list):
        for index, citation in enumerate(citations):
            if isinstance(citation, dict):
                title = citation.get("title")
                if isinstance(title, str) and len(title) > 24:
                    candidates.append((len(title), "citation_title", index))
    return candidates


def _trim_draft_field(parsed: dict, kind: str, location: int | str, keep: int) -> None:
    """Shrink one draft field in place, keeping attribution metadata intact."""
    if kind == "top":
        original = str(parsed.get(str(location)) or "")
        parsed[str(location)] = original[:keep].rstrip() + "…"
    elif kind == "key_point":
        key_points = parsed["key_points"]
        original = str(key_points[int(location)] or "")
        key_points[int(location)] = original[:keep].rstrip() + "…"
    else:
        citation = parsed["citations"][int(location)]
        original = str(citation.get("title") or "")
        citation["title"] = original[:keep].rstrip() + "…"


def _truncate_draft_for_prompt(draft: str, *, max_chars: int, model: str) -> str:
    """Preserve draft JSON structure when shrinking an oversized editor prompt."""
    import json

    from services.prompts import sliding_window_truncate

    if not draft:
        return ""
    try:
        parsed = json.loads(draft)
    except (TypeError, ValueError):
        return sliding_window_truncate(draft, max_chars=max_chars, model=model)
    if not isinstance(parsed, dict):
        return sliding_window_truncate(draft, max_chars=max_chars, model=model)
    if len(draft) <= max_chars:
        return draft
    encoded = json.dumps(parsed, ensure_ascii=False, separators=(",", ":"))
    while len(encoded) > max_chars:
        candidates = _draft_trim_candidates(parsed)
        if not candidates:
            break
        length, kind, location = max(candidates, key=lambda item: item[0])
        overage = max(1, len(encoded) - max_chars)
        keep = max(16, length - overage - 8)
        _trim_draft_field(parsed, kind, location, keep)
        encoded = json.dumps(parsed, ensure_ascii=False, separators=(",", ":"))
    if len(encoded) > max_chars:
        return sliding_window_truncate(draft, max_chars=max_chars, model=model)
    return encoded


def _final_claim_repair_context(
    claim_audit: dict, artifact_audit: dict | None = None,
) -> list[str] | None:
    """Return bounded claim and deterministic-audit feedback for one repair."""
    claims = claim_audit.get("claims")
    finding_guidance = {
        "UNSUPPORTED_NUMBER": "Remove numbers that are not directly supported by the evidence packet.",
        "LONG_VERBATIM_OVERLAP": "Rewrite overlapping prose in original language without adding unsupported facts.",
        "QUOTE_NOT_VERBATIM": "Remove the quote or present it as an attributed paraphrase.",
        "CITATION_NOT_IN_DOSSIER": "Use only exact citation URLs supplied in the evidence packet.",
    }
    candidates: list[str] = []
    for finding in (artifact_audit or {}).get("findings", []):
        code = finding.get("code") if isinstance(finding, dict) else finding
        guidance = finding_guidance.get(str(code))
        if guidance and guidance not in candidates:
            candidates.append(guidance)
    if isinstance(claims, list):
        for claim in claims:
            if (
                isinstance(claim, dict)
                and claim.get("status") not in {
                    "corroborated", "primary_supported", "single_source_supported",
                }
                and str(claim.get("claim", "")).strip()
            ):
                item = "Unverified final statement: " + str(claim.get("claim", ""))[:500]
                if item not in candidates:
                    candidates.append(item)
    context: list[str] = []
    total = 0
    for item in candidates:
        if len(context) >= 24 or total + len(item) > 4000:
            break
        context.append(item)
        total += len(item)
    return context or None


def _execute_editor_work(article, provider, model, max_tokens, article_id: int, run_id: int | None = None):  # noqa: C901
    """Run the editor LLM work and return an article_id/status dict."""
    from sqlalchemy.exc import SQLAlchemyError

    from extensions import db
    from schemas.llm_responses import CondensedArticle
    from schemas.pipeline import get_role_config
    from services.editor import (
        build_editor_prompt_with_context,
        get_editor_system_prompt,
    )
    from services.logging_utils import traced_llm_call
    from services.metrics import time_histogram
    from tasks.pipeline import _assign_tags

    existing_tags = _get_cached_tag_names()
    # Historical memory and related coverage may aid search, but are not
    # corroborating evidence for this article's factual claims.
    contextualization = ""

    draft_truncated = _truncate_draft_for_prompt(
        article.draft_article or "", max_chars=8000, model=model,
    )

    from services.editorial_evidence import build_verified_packet
    import json

    packet = build_verified_packet(article)
    rc = get_role_config("editor")
    prompt = build_editor_prompt_with_context(
        draft_json=draft_truncated,
        research_brief=json.dumps({"verified_editorial_packet": packet}, ensure_ascii=False),
        existing_tags=existing_tags,
        max_tags=rc.max_tags or 3,
        contextualization=contextualization,
    )

    with traced_llm_call(provider=provider.__class__.__name__, model=model, stage="editor"):
        with time_histogram(
            "pipeline.stage_duration_seconds", labels={"stage": "editor"},
        ):
            result = provider.chat_structured(
                messages=[{"role": "user", "content": prompt}],
                response_model=CondensedArticle,
                model=model,
                system=get_editor_system_prompt(article),
                temperature=rc.temperature,
                max_tokens=max_tokens,
                stage="editor",
            )

    from services.article import create_article_version, sanitize_final_article
    from services.editorial_audit import audit_final_artifact
    from services.editorial_evidence import audit_final_claims

    result_json = result.model_dump_json()
    create_article_version(
        article, change_reason="pipeline_edit", changed_by="pipeline:editor",
    )
    article.final_article = sanitize_final_article(result_json)
    article.original_ai_article = result_json
    claim_audit = audit_final_claims(article, provider, model, max_tokens=min(max_tokens, 2400))
    audit = audit_final_artifact(article)
    for _repair_attempt in range(3):
        if claim_audit.get("status") == "verified" and audit.get("passed") is True:
            break
        repair_context = _final_claim_repair_context(claim_audit, audit)
        if not repair_context:
            break
        from utils.text import esc_xml_text
        from services.metrics import get_metrics

        repair_prompt = (
            prompt
            + "\n\n<final_verification_feedback>"
            + "The final artifact failed exact evidence or originality checks. Correct these issues by "
            + "removing unsupported statements and numbers, using original prose, and preserving only "
            + "claims grounded in the supplied evidence packet. Keep citations within that packet.\n<issues>"
            + "".join(f"<issue>{esc_xml_text(text)}</issue>" for text in repair_context)
            + "</issues></final_verification_feedback>"
        )
        with traced_llm_call(provider=provider.__class__.__name__, model=model, stage="editor_repair"):
            with time_histogram(
                "pipeline.stage_duration_seconds", labels={"stage": "editor_repair"},
            ):
                repaired = provider.chat_structured(
                    messages=[{"role": "user", "content": repair_prompt}],
                    response_model=CondensedArticle,
                    model=model,
                    system=get_editor_system_prompt(article),
                    temperature=rc.temperature,
                    max_tokens=max_tokens,
                    stage="editor_repair",
                )
        result = repaired
        result_json = repaired.model_dump_json()
        article.final_article = sanitize_final_article(result_json)
        article.original_ai_article = result_json
        claim_audit = audit_final_claims(article, provider, model, max_tokens=min(max_tokens, 2400))
        audit = audit_final_artifact(article)
        try:
            get_metrics().counter_inc(
                "editorial.final_artifact_repair",
                labels={
                    "result": "passed"
                    if claim_audit.get("status") == "verified" and audit.get("passed") is True
                    else "held",
                },
            )
        except Exception:  # noqa: BLE001 - metrics never affect the publication gate
            pass

    if claim_audit.get("status") != "verified":
        audit["passed"] = False
        audit.setdefault("findings", []).append({
            "code": "FINAL_CLAIM_UNVERIFIED",
            "reason": claim_audit.get("reason", "one or more final statements lack verified support"),
        })
    metadata = dict(article.raw_metadata or {}) if isinstance(article.raw_metadata, dict) else {}
    metadata["editorial_audit"] = audit
    metadata["final_claim_audit"] = claim_audit
    article.raw_metadata = metadata
    if not audit["passed"]:
        article.last_error = "Editorial diagnostics: final artifact audit reported findings"
        logger.warning(
            "Final artifact audit findings are advisory for article %s: %s",
            article.id,
            [finding.get("code") if isinstance(finding, dict) else finding
             for finding in audit.get("findings", [])[:5]],
        )

    try:
        from services.quality import lightweight_quality_signals

        import json

        final_data = (
            json.loads(article.final_article) if article.final_article else {}
        )
        final_text = final_data.get("body", "") if isinstance(final_data, dict) else ""
        if final_text:
            quality_score = lightweight_quality_signals(final_text)
            logger.info(
                "Edit quality (shadow): article_id=%s overall=%.2f groundedness=%.2f coherence=%.2f completeness=%.2f safety=%.2f",
                article.id,
                quality_score.overall,
                quality_score.groundedness,
                quality_score.coherence,
                quality_score.completeness,
                quality_score.safety,
            )
    except Exception as e:  # noqa: BLE001 - shadow quality assessment is non-critical
        logger.warning(
            "Quality assessment failed for article %s: %s", article.id, e
        )

    _assign_tags(article, result.tags or [], db)

    routing_result = _handle_validation_and_routing(article, db, run_id)
    if routing_result:
        return routing_result

    from services.quality_report import build_quality_report, persist_quality_report

    try:
        quality_result = build_quality_report(article)
        if quality_result is None:
            raise ValueError("quality report builder returned no result")
        persist_quality_report(article, quality_result, stage="edit")
    except Exception as e:
        logger.exception("Quality report unavailable for article %s", article.id)
        return _route_edit_to_review(
            article, db, run_id,
            level="warning",
            review_message="Quality report unavailable; queued for review: %s",
            published_message="Quality report unavailable; auto-published: %s",
            error_message=f"Quality report unavailable: {str(e)[:300]}",
        )

    logger.info(
        "Quality report: article_id=%s passed=%s needs_review=%s overall=%.3f citation=%.3f claim=%.3f findings=%d",
        article.id,
        quality_result.passed,
        quality_result.needsreview,
        quality_result.overall_score,
        quality_result.citation_score,
        quality_result.claim_score,
        len(quality_result.findings),
    )
    if not quality_result.passed or quality_result.needsreview:
        finding_message = (
            quality_result.findings[0].message
            if quality_result.findings
            else "quality report requires manual review"
        )
        gate_status = "failed" if not quality_result.passed else "requires review"
        return _route_edit_to_review(
            article, db, run_id,
            level="info",
            review_message="Quality gate %s, queued for review: %s",
            published_message="Quality gate %s, auto-published: %s",
            extra_args=(gate_status,),
            error_message=f"Quality gate {gate_status}: {finding_message}",
        )

    article.last_error = None
    if not _post_finalize_article(article, run_id):
        try:
            db.session.commit()
        except SQLAlchemyError:
            db.session.rollback()
            raise
        return {"article_id": article_id, "status": "review"}

    try:
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        raise

    return {"article_id": article_id, "status": "done"}


@shared_task(
    bind=True,
    acks_late=True,
    task_reject_on_worker_lost=True,
    max_retries=CELERY_TASK_MAX_RETRIES,
    default_retry_delay=60,
    # Editing can make several evidence-repair calls. Leave enough time for a
    # slow local provider before Celery kills the worker and strands the row.
    soft_time_limit=900,
    time_limit=960,
    autoretry_for=(ConnectionError, TimeoutError, ProviderServerError),
    retry_backoff=True,
    retry_backoff_max=300,
    retry_jitter=True,
)
def edit_article(self, article_id: int, run_id=None, _signature=None, task_name=None):
    from tasks.pipeline import run_stage

    def work(article, provider, model, max_tokens):
        return _execute_editor_work(
            article,
            provider,
            model,
            max_tokens,
            article_id,
            run_id=run_id,
        )

    return run_stage(
        "editor", article_id, work, task_self=self, run_id=run_id, skip_next="finalize",
    )
