import logging
import math
from datetime import timezone

from flask import Response, request

from constants import PipelineStatus
from extensions import db
from routes.admin.api.utils import api_response
from routes.admin import admin_api_bp, require_auth

logger = logging.getLogger(__name__)


def _as_utc(value):
    """Return a stored naive-UTC timestamp as timezone-aware UTC."""
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _stage_completion_count(entry: dict) -> int:
    total = 0
    for current_key, legacy_key in (("success_count", "success"), ("failure_count", "failure")):
        value = entry.get(current_key, entry.get(legacy_key, 0))
        try:
            total += int(value or 0)
        except (TypeError, ValueError):
            continue
    return total


@admin_api_bp.route("/pipeline/stats")
@require_auth
def pipeline_stats() -> tuple[Response, int]:
    from services.metrics import get_metrics
    from services.pipeline_monitor import get_all_stages_stats

    minutes = request.args.get("minutes", 15, type=int)
    minutes = max(1, min(minutes, 120))

    stats = get_all_stages_stats(minutes)

    metrics = get_metrics().get_metrics()
    counters = metrics.get("counters", {})

    def _counter_total(name: str) -> float:
        return sum(
            value for key, value in counters.items()
            if key == name or key.startswith(f"{name}{{")
        )

    degradation_count = _counter_total("pipeline.degradation")
    multi_stage_count = _counter_total("pipeline.multi_stage_degradation")
    stages = stats.get("stages") if isinstance(stats.get("stages"), dict) else stats
    total_stage_completions = (
        sum(
            _stage_completion_count(entry)
            for entry in stages.values()
            if isinstance(entry, dict)
        )
        if isinstance(stages, dict)
        else 0
    )
    degradation_rate = (
        round(degradation_count / total_stage_completions * 100, 2)
        if total_stage_completions > 0
        else 0.0
    )

    stats["degradation"] = {
        "total_degradations": degradation_count,
        "multi_stage_degradations": multi_stage_count,
        "rate_percent": degradation_rate,
    }
    return api_response(data=stats)


@admin_api_bp.route("/pipeline/dead-letter/stats")
@require_auth
def dead_letter_stats() -> tuple[Response, int]:
    from datetime import datetime, timedelta, timezone

    from models import Article
    from services.config_unified import get_stuck_threshold_minutes

    threshold = get_stuck_threshold_minutes()
    cutoff = datetime.now(timezone.utc) - timedelta(minutes=threshold)
    stuck = Article.query.filter(
        Article.pipeline_status.in_(
            [
                PipelineStatus.RESEARCHING,
                PipelineStatus.WRITING,
                PipelineStatus.EDITING,
                PipelineStatus.PENDING,
            ],
        ),
        Article.updated_at < cutoff,
    ).count()

    failed = Article.query.filter_by(pipeline_status=PipelineStatus.FAILED).count()

    from services.metrics import get_metrics

    metrics = get_metrics().get_metrics()
    gauge_val = metrics.get("gauges", {}).get("pipeline.stuck_articles", 0)

    return api_response(
        data={
            "stuck_articles": stuck,
            "failed_articles": failed,
            "gauge_stuck": gauge_val,
        },
    )


@admin_api_bp.route("/pipeline/backlog")
@require_auth
def pipeline_backlog() -> tuple[Response, int]:
    """Get pipeline backlog - articles currently being processed or pending."""
    from datetime import datetime, timedelta, timezone

    from models import Article
    from services.config_unified import get_stuck_threshold_minutes

    threshold = get_stuck_threshold_minutes()

    active_statuses = [
        PipelineStatus.PENDING,
        PipelineStatus.SELECTED,
        PipelineStatus.RESEARCHING,
        PipelineStatus.WRITING,
        PipelineStatus.EDITING,
        PipelineStatus.REVIEW,
    ]

    backlog_query = Article.query.filter(Article.pipeline_status.in_(active_statuses))
    backlog_count = backlog_query.count()
    articles = (
        backlog_query.order_by(Article.updated_at.desc())
        .limit(100)
        .all()
    )

    stuck_threshold = datetime.now(timezone.utc) - timedelta(minutes=threshold)

    return api_response(
        data={
            "backlog_count": backlog_count,
            "articles": [
                {
                    "id": a.id,
                    "title": (a.original_title or "")[:80],
                    "pipeline_status": getattr(a.pipeline_status, "value", a.pipeline_status),
                    "updated_at": a.updated_at.isoformat() if a.updated_at else None,
                    "is_stuck": _as_utc(a.updated_at) < stuck_threshold if a.updated_at else False,
                    "retry_count": a.retry_count or 0,
                    "last_error": a.last_error[:100] if a.last_error else None,
                }
                for a in articles
            ],
        },
    )


@admin_api_bp.route("/costs")
@require_auth
def cost_summary() -> tuple[Response, int]:
    from services.cost_tracker import get_cost_summary

    summary = get_cost_summary()
    return api_response(
        data={
            "total_tokens": summary.total_tokens,
            "total_cost_usd": summary.total_cost_usd,
            "total_calls": summary.total_calls,
            "input_tokens": summary.input_tokens,
            "output_tokens": summary.output_tokens,
            "stages": summary.stages,
            "models": [
                {
                    "provider": m.provider,
                    "model": m.model,
                    "total_tokens": m.total_tokens,
                    "input_tokens": m.input_tokens,
                    "output_tokens": m.output_tokens,
                    "estimated_cost_usd": m.estimated_cost_usd,
                    "call_count": m.call_count,
                    "stages": m.stages,
                }
                for m in summary.models
            ],
        },
    )


@admin_api_bp.route("/sources/health")
@require_auth
def sources_health() -> tuple[Response, int]:
    from models import Source

    sources = Source.query.order_by(Source.name).all()
    return api_response(
        data=[
            {
                "id": s.id,
                "source_key": s.source_key,
                "name": s.name,
                "active": s.active,
                "consecutive_failures": s.consecutive_failures or 0,
                "last_success_at": s.last_success_at.isoformat()
                if s.last_success_at
                else None,
                "last_error": s.last_error,
                "disabled_at": s.disabled_at.isoformat() if s.disabled_at else None,
            }
            for s in sources
        ],
    )


@admin_api_bp.route("/pipeline/sla")
@require_auth
def pipeline_sla() -> tuple[Response, int]:
    from datetime import datetime, timedelta, timezone

    from sqlalchemy import func

    from models import Article
    from services.metrics import get_metrics

    days = request.args.get("days", 7, type=int)
    days = max(1, min(days, 30))
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)

    def _compute_duration_stats(session, Article, cutoff, start_col, end_col, base_filters=None):
        if base_filters is None:
            base_filters = []

        duration_expr = (func.julianday(end_col) - func.julianday(start_col)) * 86400
        base_filters = base_filters + [start_col.isnot(None), end_col.isnot(None)]

        total = session.query(func.count()).filter(*base_filters).scalar()
        if total == 0:
            return {"avg": None, "p50": None, "p95": None}

        avg = session.query(func.avg(duration_expr)).filter(*base_filters).scalar()

        p50_subq = session.query(
            duration_expr.label('duration'),
            func.row_number().over(order_by=duration_expr).label('rn'),
        ).filter(*base_filters).subquery()

        p50_offset = max(1, math.ceil(total * 0.5))
        p95_offset = max(1, min(total, math.ceil(total * 0.95)))

        p50 = session.query(p50_subq.c.duration).filter(p50_subq.c.rn == p50_offset).scalar()
        p95 = session.query(p50_subq.c.duration).filter(p50_subq.c.rn == p95_offset).scalar()

        return {
            "avg": round(avg, 1) if avg else None,
            "p50": round(p50, 1) if p50 else None,
            "p95": round(p95, 1) if p95 else None,
        }

    base_filters = [Article.published_at.isnot(None), Article.published_at >= cutoff]

    c2s = _compute_duration_stats(db.session, Article, cutoff, Article.crawled_at, Article.selected_at, base_filters)
    s2p = _compute_duration_stats(db.session, Article, cutoff, Article.selected_at, Article.published_at, base_filters)
    c2p = _compute_duration_stats(db.session, Article, cutoff, Article.crawled_at, Article.published_at, base_filters)

    total_count = db.session.query(func.count(Article.id)).filter(*base_filters).scalar() or 0

    return api_response(
        data={
            "period_days": days,
            "article_count": total_count,
            "sla": {
                "crawl_to_select_avg": c2s["avg"],
                "crawl_to_select_p50": c2s["p50"],
                "crawl_to_select_p95": c2s["p95"],
                "select_to_publish_avg": s2p["avg"],
                "select_to_publish_p50": s2p["p50"],
                "select_to_publish_p95": s2p["p95"],
                "crawl_to_publish_avg": c2p["avg"],
                "crawl_to_publish_p50": c2p["p50"],
                "crawl_to_publish_p95": c2p["p95"],
            },
            "histogram": get_metrics().get_metrics().get("histograms", {}).get(
                "pipeline.e2e_duration_seconds", {},
            ),
        },
    )
