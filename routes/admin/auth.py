import logging
from urllib.parse import urlparse

from flask import current_app, redirect, render_template, request, session, url_for
from sqlalchemy.exc import SQLAlchemyError
from werkzeug.wrappers import Response

from extensions import limiter
from models import AdminUser
from routes import limit_content_length
from routes.admin import (
    _check_and_record_attempt,
    _clear_attempts,
    _is_locked_out,
    _verify_password,
    admin_bp,
)
from services.totp import (
    consume_backup_code,
    generate_backup_codes,
    generate_secret,
    get_provisioning_uri,
    verify_backup_code,
    verify_token,
)

logger = logging.getLogger(__name__)


def _safe_redirect_url(next_url: str) -> str:
    """Return a safe relative redirect target, or the admin dashboard.

    Rejects absolute and protocol-relative URLs to prevent open redirects.
    """
    if not next_url:
        return url_for("admin.dashboard")
    if "\\" in next_url or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in next_url):
        return url_for("admin.dashboard")
    try:
        parsed = urlparse(next_url)
    except ValueError:
        return url_for("admin.dashboard")
    if parsed.scheme or parsed.netloc:
        return url_for("admin.dashboard")
    if not next_url.startswith("/") or next_url.startswith("//"):
        return url_for("admin.dashboard")
    return next_url


@admin_bp.route("/login", methods=["GET", "POST"])
@limiter.limit("10 per minute")
@limit_content_length(1024)
def login() -> str | Response:
    if session.get("admin"):
        return redirect(url_for("admin.dashboard"))

    ip = request.remote_addr or "unknown"

    error = None
    if request.method == "POST":
        if _is_locked_out(ip):
            error = "Too many failed attempts. Try again later."
            try:
                from services.audit import log_admin_action

                log_admin_action("admin_login_failed_locked", user="admin", details={"ip": ip})
            except (SQLAlchemyError, RuntimeError) as e:
                logger.error("Failed to log admin login lockout: %s", e)
            return render_template("admin/login.html", error=error), 429  # type: ignore[return-value]

        password = request.form.get("password", "")
        admin_password = current_app.config.get("ADMIN_PASSWORD", "")
        if admin_password and _verify_password(admin_password, password):
            _clear_attempts(ip)
            admin_user = AdminUser.query.filter_by(username="admin").first()
            if admin_user and admin_user.totp_enabled:
                session.clear()
                session["partial_login"] = True
                session["ip"] = ip
                session["user_agent"] = request.headers.get("User-Agent", "")
                return redirect(url_for("admin.verify_2fa"))
            session.clear()
            session["admin"] = True
            session["ip"] = ip
            session["user_agent"] = request.headers.get("User-Agent", "")
            try:
                from services.audit import log_admin_action

                log_admin_action("admin_login", user="admin")
            except (SQLAlchemyError, RuntimeError) as e:
                logger.error("Failed to log admin login action: %s", e)
            next_url = request.args.get("next", "")
            return redirect(_safe_redirect_url(next_url))
        locked = _check_and_record_attempt(ip)
        if locked:
            error = "Too many failed attempts. Try again later."
            try:
                from services.audit import log_admin_action

                log_admin_action("admin_login_failed_locked", user="admin", details={"ip": ip})
            except (SQLAlchemyError, RuntimeError) as e:
                logger.error("Failed to log admin login failure: %s", e)
            return render_template("admin/login.html", error=error), 429  # type: ignore[return-value]
        else:
            error = "Invalid password"
            try:
                from services.audit import log_admin_action

                log_admin_action("admin_login_failed", user="admin", details={"ip": ip})
            except Exception as e:  # noqa: BLE001
                logger.error("Failed to log admin login failure: %s", e)
    return render_template("admin/login.html", error=error)


@admin_bp.route("/verify-2fa", methods=["GET", "POST"])
@limiter.limit("10 per minute")
@limit_content_length(1024)
def verify_2fa() -> str | Response:
    if session.get("admin"):
        return redirect(url_for("admin.dashboard"))
    if not session.get("partial_login"):
        return redirect(url_for("admin.login"))

    error = None
    admin_user = AdminUser.query.filter_by(username="admin").first()

    if request.method == "POST":
        token = request.form.get("token", "")
        backup_code = request.form.get("backup_code", "")
        stored_ip = session.get("ip")
        stored_user_agent = session.get("user_agent")

        if admin_user and admin_user.totp_secret and verify_token(admin_user.totp_secret, token):
            session.clear()
            session["admin"] = True
            session["ip"] = stored_ip
            session["user_agent"] = stored_user_agent
            try:
                from services.audit import log_admin_action

                log_admin_action("admin_login_2fa", user="admin")
            except Exception as e:  # noqa: BLE001
                logger.error("Failed to log admin 2FA login: %s", e)
            return redirect(url_for("admin.dashboard"))

        if admin_user and admin_user.backup_codes and backup_code:
            if verify_backup_code(admin_user.backup_codes, backup_code):
                new_codes = consume_backup_code(admin_user.backup_codes, backup_code)
                if new_codes is not None:
                    admin_user.backup_codes = new_codes
                    from extensions import db

                    db.session.commit()
                session.clear()
                session["admin"] = True
                session["ip"] = stored_ip
                session["user_agent"] = stored_user_agent
                try:
                    from services.audit import log_admin_action

                    log_admin_action("admin_login_backup_code", user="admin")
                except Exception as e:  # noqa: BLE001
                    logger.error("Failed to log admin backup code login: %s", e)
                return redirect(url_for("admin.dashboard"))
            error = "Invalid backup code"
        else:
            error = "Invalid 2FA token"
    return render_template("admin/verify_2fa.html", error=error)


@admin_bp.route("/setup-2fa", methods=["GET", "POST"])
def setup_2fa() -> str | Response | tuple[Response, int]:
    from routes.decorators import authenticate_request

    auth_result = authenticate_request()
    if auth_result is not None:
        return auth_result

    admin_user = AdminUser.query.filter_by(username="admin").first()
    if not admin_user:
        return redirect(url_for("admin.dashboard"))

    error = None
    if request.method == "POST":
        token = request.form.get("token", "")
        if admin_user.totp_secret and verify_token(admin_user.totp_secret, token):
            admin_user.totp_enabled = True
            admin_user.backup_codes = generate_backup_codes()
            from extensions import db

            db.session.commit()
            try:
                from services.audit import log_admin_action

                log_admin_action("admin_2fa_enabled", user="admin")
            except Exception as e:  # noqa: BLE001
                logger.error("Failed to log 2FA enable: %s", e)
            return redirect(url_for("admin.dashboard"))
        error = "Invalid 2FA token"

    if not admin_user.totp_secret:
        admin_user.totp_secret = generate_secret()
        from extensions import db

        db.session.commit()

    qr_uri = get_provisioning_uri(admin_user.totp_secret, "admin", "ainews")
    import base64
    import segno

    qr = segno.make(qr_uri)
    qr_svg = qr.svg_inline(scale=6, dark="#000", light="#fff")
    # segno's inline SVG omits the XML namespace, so a data: image URL renders blank.
    if "xmlns=" not in qr_svg:
        qr_svg = qr_svg.replace("<svg ", '<svg xmlns="http://www.w3.org/2000/svg" ', 1)
    qr_svg_b64 = base64.b64encode(qr_svg.encode("utf-8")).decode("ascii")
    return render_template("admin/setup_2fa.html", qr_svg_b64=qr_svg_b64, error=error)


@admin_bp.route("/logout", methods=["POST"])
def logout() -> Response:
    try:
        from services.audit import log_admin_action

        log_admin_action("admin_logout", user="admin")
    except Exception as e:  # noqa: BLE001
        logger.error("Failed to log admin logout action: %s", e)
    session.clear()
    return redirect("/")
