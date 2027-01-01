from celery import shared_task
from celery.utils.log import get_task_logger
from sqlalchemy.exc import SQLAlchemyError
import math

from constants import PipelineStatus, truncate_for_log, CELERY_TASK_MAX_RETRIES
from schemas.llm_responses import ResearchBrief
from services.llm.errors import ProviderServerError
from utils.text import esc_xml_text

logger = get_task_logger(__name__)


def _is_degenerate_research(brief: ResearchBrief) -> bool:
    """Return True when the brief fails the quality gate.

    Degenerate means no substantive key claims or an impact score below 10.
    """
    if not brief.key_claims:
        return True
    if any(claim.claim.strip() for claim in brief.key_claims):
        has_valid_claims = True
    else:
        has_valid_claims = False
    if brief.impact_score < 10:
        return True
    return not has_valid_claims

# Error convention: leaf tasks and pipeline stages re-raise for Celery retry;
# orchestration tasks return an error dict with aggregated results.


def _format_web_results(web_results: list[dict]) -> str:
    if not web_results:
        return "(no web results)"
    parts = []
    for wr in web_results:
        parts.append(f"Source: {esc_xml_text(wr.get('title', 'Unknown'))}")
        parts.append(f"URL: {esc_xml_text(wr.get('url', ''))}")
        parts.append(f"Retrieval state: {esc_xml_text(wr.get('source_kind', 'lead_only'))}")
        if wr.get("evidence_source_id"):
            parts.append(f"Trusted evidence handle: {esc_xml_text(wr['evidence_source_id'])}")
        parts.append(f"Retrieved excerpt: {esc_xml_text(wr.get('snippet', '')[:1800])}")
        parts.append("")
    return "\n".join(parts)


def _perform_web_search_and_synthesis(article, rc):
    web_results = []
    web_synthesis = ""
    if not rc.web_search:
        return web_results, web_synthesis
    from services.editorial_evidence import (
        build_research_queries,
        persist_dossier,
        retrieve_search_candidates,
        source_prompt_records,
    )
    from services.pipeline_optimizations import prepare_web_evidence

    max_results = min(5, max(1, rc.web_search_max_results or 5))
    queries = build_research_queries(article.original_title or "", article.topics or [])
    from services.search import search_web_detailed

    search_results = []
    for query in queries:
        outcome = search_web_detailed(
            query,
            max_results=max_results,
            provider_id=rc.web_search_provider or None,
        )
        logger.info(
            "Research web search completed",
            extra={
                "article_id": article.id,
                "search_status": outcome.status.value,
                "search_provider_attempts": outcome.provider_attempts,
                "search_fallback_used": outcome.fallback_used,
                "search_deadline_exceeded": outcome.deadline_exceeded,
                "search_failure_classes": outcome.provider_failures,
                "search_warning_codes": outcome.warnings,
                "search_capabilities": outcome.enforced_capabilities,
            },
        )
        search_results.extend(outcome.results)

    # Clustered feed entries are discovery candidates only; retrieve their
    # pages again through the safe evidence path before using any content.
    cluster = getattr(article, "story_cluster", None)
    if cluster is not None:
        from services.search.base import SearchResult

        search_results.extend(
            SearchResult(title=lead.title, url=lead.url or "", snippet="", source="discovery_lead")
            for lead in cluster.leads
            if lead.url
        )

    leads = prepare_web_evidence(
        [{"title": s.title, "url": s.url, "snippet": s.snippet} for s in search_results],
        limit=6,
        per_domain=2,
    )
    # Resolve the bounded leads back to provider result records before fetching.
    by_url = {s.url: s for s in search_results}
    normalized_candidates = []
    for lead in leads:
        candidate = by_url.get(lead["url"])
        if candidate:
            normalized_candidates.append(candidate)
    sources = retrieve_search_candidates(normalized_candidates, limit=6)
    web_results = source_prompt_records(sources)
    if article.id:
        persist_dossier(article, sources, status="collecting")
        # Retrieval/cache and dossier writes must not remain in an open
        # SQLite transaction while optional synthesis or later verification
        # makes provider calls. The dossier is durable before any LLM sees it.
        from extensions import db

        try:
            db.session.commit()
        except SQLAlchemyError:
            db.session.rollback()
            raise
    if not web_results:
        return web_results, web_synthesis
    from schemas.pipeline import load_pipeline_config
    from services.pipeline_optimizations import should_synthesize_web_results
    optimization_config = load_pipeline_config().optimizations
    if (
        optimization_config.conditional_research_synthesis_enabled
        and not should_synthesize_web_results(article, web_results)
    ):
        from services.metrics import get_metrics

        get_metrics().counter_inc("pipeline.optional_subagent", labels={"stage": "research", "decision": "skipped", "reason": "routine_evidence"})
        return web_results, web_synthesis
    from services.optional_llm_budget import reserve_optional_llm_call
    if not reserve_optional_llm_call(article.id, "research_synthesis"):
        return web_results, web_synthesis
    from schemas.llm_responses import ResearchSynthesisResponse
    from schemas.pipeline import resolve_subagent_config
    from services.subagent import run_subagent, run_subagent_with_tools
    stage_config = resolve_subagent_config("research", default_role="researcher")
    if stage_config.tools:
        from services.subagent import initialize_tool_registry
        from services.tool_selection import StageAwareToolSelector
        selector = StageAwareToolSelector(stage_config.tools)
        tools = initialize_tool_registry(
            selector=selector, context={"category_id": article.category, "stage": "research"}
        )
        web_synthesis_result = run_subagent_with_tools(
            task_type="research_synthesis",
            stage="research",
            prompt_data={
                "title": article.original_title or "",
                "body": article.extracted_text or "",
                "web_results": _format_web_results(web_results),
            },
            response_model=ResearchSynthesisResponse,
            tools=tools,
            article_id=article.id,
        )
    else:
        web_synthesis_result = run_subagent(
            task_type="research_synthesis",
            stage="research",
            prompt_data={
                "title": article.original_title or "",
                "body": article.extracted_text or "",
                "web_results": _format_web_results(web_results),
            },
            response_model=ResearchSynthesisResponse,
            article_id=article.id,
        )
    web_synthesis = web_synthesis_result.synthesis
    from services.metrics import get_metrics

    get_metrics().counter_inc(
        "pipeline.optional_subagent",
        labels={
            "stage": "research",
            "decision": "called",
            "reason": "evidence_complexity" if optimization_config.conditional_research_synthesis_enabled else "legacy_policy",
        },
    )
    if web_synthesis_result.used_fallback:
        logger.warning(
            "Research web synthesis subagent failed, proceeding without synthesis",
            extra={"article_id": article.id},
        )
    return web_results, web_synthesis


def _get_related_and_context(article, rc):
    from services.related import find_related_articles_dicts
    related = find_related_articles_dicts(
        article.topics or [], article.id, limit=rc.db_related_max or 5,
    )
    topic_notes = ""
    trend_memory = ""
    if article.topics:
        from services.context_service import get_topic_notes_for_topics
        from schemas.pipeline import load_pipeline_config

        memory_config = load_pipeline_config().memory
        topic_notes_dict = get_topic_notes_for_topics(article.topics)
        if topic_notes_dict:
            topic_notes = "\n".join(
                f"- {note}" for notes in topic_notes_dict.values() for note in notes
            )
        from services.memory.context_builder import fit_context_text

        topic_notes = fit_context_text(topic_notes, memory_config.research_token_budget)
        remaining_memory_budget = max(
            0,
            memory_config.research_token_budget - math.ceil(len(topic_notes) / 3),
        )
        if memory_config.memory_v2_enabled:
            from services.memory import memory_context
            from services.memory.preflight import ensure_memory_schema

            ensure_memory_schema()

            trend_memory = memory_context(
                article.category or "uncategorized",
                article.id,
                remaining_memory_budget,
                "research",
                query=f"{article.original_title or ''} {article.summary or ''}",
            ).rendered
        else:
            from services.trend_memory import _format_memory_for_prompt, get_memory_for_topics

            trend_memory = _format_memory_for_prompt(
                get_memory_for_topics(article.topics, min_importance=1),
                token_budget=remaining_memory_budget,
                stage="research",
            )
    return related, topic_notes, trend_memory


def _generate_research_brief(
    article,
    rc,
    web_results,
    web_synthesis,
    related,
    topic_notes,
    trend_memory,
    provider,
    model,
    max_tokens,
):
    from services.researcher import build_research_prompt, get_researcher_system_prompt
    from services.logging_utils import traced_llm_call
    from services.metrics import time_histogram
    prompt = build_research_prompt(
        title=article.original_title or "",
        extracted_text=article.extracted_text or "",
        original_url=article.original_url or "",
        author=article.original_author or "",
        topics=article.topics or [],
        web_results=web_results,
        related_articles=related,
        max_text_length=rc.max_article_text_length or 6000,
        web_synthesis=web_synthesis,
        topic_notes=topic_notes,
        trend_memory=trend_memory,
    )
    with traced_llm_call(provider=provider.__class__.__name__, model=model, stage="researcher"):
        with time_histogram(
            "pipeline.stage_duration_seconds", labels={"stage": "researcher"},
        ):
            brief = provider.chat_structured(
                messages=[{"role": "user", "content": prompt}],
                response_model=ResearchBrief,
                model=model,
                system=get_researcher_system_prompt(),
                temperature=rc.temperature,
                max_tokens=max_tokens,
                stage="researcher",
            )
    return brief


def _unresolved_claim_texts(brief, ledger: dict) -> list[str]:
    """Return unresolved claim text for the single gap-directed search round."""
    accepted = {"corroborated", "primary_supported", "single_source_supported"}
    unresolved: list[str] = []
    claims = ledger.get("claims") if isinstance(ledger, dict) else None
    has_ledger_claims = False
    if isinstance(claims, list):
        for item in claims:
            if not isinstance(item, dict):
                continue
            has_ledger_claims = True
            if item.get("status") in accepted:
                continue
            text = str(item.get("claim") or "").strip()
            if text and text not in unresolved:
                unresolved.append(text)
    if not has_ledger_claims:
        for claim in getattr(brief, "key_claims", None) or []:
            text = str(getattr(claim, "claim", "") or "").strip()
            if text and text not in unresolved:
                unresolved.append(text)
    return unresolved


def _perform_quality_assessment(article, brief):
    try:
        from services.quality import lightweight_quality_signals
        brief_text = " ".join(
            claim.claim for claim in (brief.key_claims or []) if claim.claim
        )
        if brief_text:
            quality_score = lightweight_quality_signals(brief_text)
            logger.info(
                "Research quality (shadow): article_id=%s overall=%.2f groundedness=%.2f coherence=%.2f completeness=%.2f safety=%.2f",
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


def _handle_quality_gate_and_transition(brief, article, run_id, article_id, db):
    from tasks.pipeline import _transition_article_status, _log_pipeline, _dispatch_next
    if _is_degenerate_research(brief):
        logger.warning(
            "Research brief failed quality gate, routing to review",
            extra={
                "article_id": article.id,
                "has_key_claims": bool(brief.key_claims),
                "impact_score": brief.impact_score,
            },
        )
        _transition_article_status(article, PipelineStatus.REVIEW)
        try:
            db.session.commit()
        except SQLAlchemyError:
            db.session.rollback()
            raise
        if run_id:
            _log_pipeline(
                run_id,
                "research",
                "warning",
                "Research failed quality gate, routed to review: %s",
                truncate_for_log(article.original_title),
                article_id=article.id,
            )
        _dispatch_next(article_id, run_id=run_id, next_status=PipelineStatus.REVIEW)
        return {"article_id": article_id, "quality_gate": "review"}

    _transition_article_status(article, PipelineStatus.WRITING)
    try:
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        raise
    if run_id:
        _log_pipeline(
            run_id,
            "research",
            "info",
            "Researched: %s (score: %s)",
            truncate_for_log(article.original_title),
            brief.impact_score,
            article_id=article.id,
        )
    _dispatch_next(article_id, run_id=run_id, next_status=PipelineStatus.WRITING)
    return {"article_id": article_id}


@shared_task(
    bind=True,
    acks_late=True,
    task_reject_on_worker_lost=True,
    max_retries=CELERY_TASK_MAX_RETRIES,
    default_retry_delay=60,
    # Research includes optional multi-iteration synthesis and a structured
    # brief. Keep Celery's hard limit above the bounded provider retry budget
    # so a slow-but-progressing run is not killed and redelivered mid-call.
    soft_time_limit=21600,
    time_limit=21660,
    autoretry_for=(ConnectionError, TimeoutError, ProviderServerError),
    retry_backoff=True,
    retry_backoff_max=300,
    retry_jitter=True,
)
def research_article(self, article_id: int, run_id=None, _signature=None, task_name=None):
    from extensions import db
    from schemas.pipeline import get_role_config
    from tasks.pipeline import run_stage, _transition_article_status

    def work(article, provider, model, max_tokens):
        rc = get_role_config("researcher")
        _transition_article_status(article, PipelineStatus.RESEARCHING)
        try:
            db.session.commit()
        except SQLAlchemyError:
            db.session.rollback()
            raise

        web_results, web_synthesis = _perform_web_search_and_synthesis(article, rc)

        related, topic_notes, trend_memory = _get_related_and_context(article, rc)

        brief = _generate_research_brief(
            article=article,
            rc=rc,
            web_results=web_results,
            web_synthesis=web_synthesis,
            related=related,
            topic_notes=topic_notes,
            trend_memory=trend_memory,
            provider=provider,
            model=model,
            max_tokens=max_tokens,
        )

        from services.editorial_evidence import verify_claims

        ledger = verify_claims(
            article,
            [claim.claim for claim in brief.key_claims],
            provider,
            model,
            max_tokens=min(max_tokens, 1800),
            allow_partial=True,
        )
        if ledger["status"] != "verified":
            try:
                db.session.commit()
            except SQLAlchemyError:
                db.session.rollback()
                raise
            from services.editorial_evidence import follow_up_research

            follow_up_research(
                article,
                _unresolved_claim_texts(brief, ledger),
                provider_id=rc.web_search_provider,
            )
            # Release the dossier/cache write lock before the verification model call.
            try:
                db.session.commit()
            except SQLAlchemyError:
                db.session.rollback()
                raise
            ledger = verify_claims(
                article,
                [claim.claim for claim in brief.key_claims],
                provider,
                model,
                max_tokens=min(max_tokens, 1800),
                allow_partial=True,
            )

        article.research_brief = brief.model_dump_json()
        article.impact_score = brief.impact_score

        _perform_quality_assessment(article, brief)

        if ledger["status"] != "verified":
            from tasks.pipeline import _dispatch_next, _log_pipeline

            article.last_error = "Research did not produce a publishable final article"
            _transition_article_status(article, PipelineStatus.REVIEW)
            try:
                db.session.commit()
            except SQLAlchemyError:
                db.session.rollback()
                raise
            if run_id:
                _log_pipeline(run_id, "research", "warning", "Research evidence held article %s", article.id, article_id=article.id)
            _dispatch_next(article_id, run_id=run_id, next_status=PipelineStatus.REVIEW)
            return {"article_id": article_id, "quality_gate": "hold", "evidence_status": ledger["status"]}

        return _handle_quality_gate_and_transition(
            brief=brief,
            article=article,
            run_id=run_id,
            article_id=article_id,
            db=db,
        )

    return run_stage(
        "researcher",
        article_id,
        work,
        task_self=self,
        run_id=run_id,
        skip_next=PipelineStatus.WRITING,
    )
