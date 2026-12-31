"""Public immutable newsletter edition archive."""
from flask import abort, current_app, render_template, request
from sqlalchemy import select

from extensions import db
from models import NewsletterEdition
from routes.public import _get_categories, _rail_stats, public_bp
from services.newsletter_editions import get_public_edition, serialize_edition


def _enabled():
    if not current_app.config.get("NEWSLETTER_ARCHIVE_ENABLED", False):
        abort(404)


def _render_archive(category: str | None):
    page = max(request.args.get("page", 1, type=int), 1)
    profile = category if category is not None else request.args.get("profile", "").strip()
    query = select(NewsletterEdition).where(
        NewsletterEdition.status == "published",
        NewsletterEdition.published_at.is_not(None),
    )
    if profile:
        query = query.where(NewsletterEdition.profile_key == profile)
    rows = db.session.scalars(
        query.order_by(
            NewsletterEdition.published_at.desc(),
            NewsletterEdition.id.desc(),
        )
        .offset((page - 1) * 20)
        .limit(21)
    ).all()
    return render_template(
        "newsletters/archive.html",
        editions=rows[:20],
        has_more=len(rows) > 20,
        page=page,
        profile=profile,
        categories=_get_categories(),
        show_rail=True,
        feed_stats=_rail_stats(),
    )


@public_bp.route("/newsletters")
def newsletter_archive():
    _enabled()
    return _render_archive(None)


@public_bp.route("/newsletters/category/<category>")
def newsletter_category_archive(category: str):
    _enabled()
    return _render_archive(category)


def newsletter_archive_filtered(category: str):
    return _render_archive(category)


@public_bp.route("/newsletters/<public_id>")
def newsletter_detail(public_id: str):
    _enabled()
    edition = get_public_edition(public_id)
    if edition is None:
        abort(404)
    try:
        from services.tts.jobs import ready_audio_url
        audio_url = ready_audio_url(edition, kind="edition")
    except Exception:  # noqa: BLE001 - optional audio must not break archive rendering
        audio_url = None
    return render_template(
        "newsletters/detail.html",
        edition=edition,
        dto=serialize_edition(edition),
        narration_audio_url=audio_url,
        categories=_get_categories(),
        show_rail=True,
        feed_stats=_rail_stats(),
    )
