import os

from celery import Celery, Task
from celery.signals import before_task_publish

from celery_support import _app_cache, _app_cache_lock

# Celery CLI (`celery -A celery_app:celery_app`) requires a configured
# module-level app at import time. Each task execution gets its own app
# context via FlaskTask.__call__, which is safe for read-only Flask use.
from logging_config import request_id_var

_celery = Celery("ainews")


class FlaskTask(Task):
    abstract = True

    def __call__(self, *args, **kwargs):
        request_id = None
        if hasattr(self, "request") and self.request and self.request.headers:
            request_id = self.request.headers.get("X-Request-ID")
        token = None
        if request_id:
            token = request_id_var.set(request_id)

        config_name = os.environ.get("FLASK_CONFIG", "development")
        if config_name not in _app_cache:
            with _app_cache_lock:
                if config_name not in _app_cache:
                    from app import create_app

                    _app_cache[config_name] = create_app(config_name)
        app = _app_cache[config_name]
        with app.app_context():
            try:
                return self.run(*args, **kwargs)
            finally:
                from extensions import db

                db.session.remove()
                if token is not None:
                    request_id_var.reset(token)


@before_task_publish.connect
def inject_request_id(headers=None, sender=None, body=None, **kwargs):
    """Inject request ID from Flask context into Celery task headers."""
    request_id = request_id_var.get()
    if headers is not None and request_id and "X-Request-ID" not in headers:
        headers["X-Request-ID"] = request_id
    try:
        from services.pipeline_cancellation import track_published_task

        track_published_task(sender, body, headers)
    except (ImportError, AttributeError):
        # Tracking is supplementary; pipeline execution must not fail to publish
        # because its cancellation index could not be loaded.
        pass


def _init_celery():
    from app import create_app

    app = create_app()

    # CELERY_BEAT_SCHEDULE is empty in static config; populate it from
    # pipeline.yaml before Celery snapshots Flask's config.
    from config import Config

    app.config["CELERY_BEAT_SCHEDULE"] = Config.get_beat_schedule()
    _celery.config_from_object(app.config, namespace="CELERY")
    _celery.Task = FlaskTask

    app.extensions["celery"] = _celery


_init_celery()
celery_app = _celery

# The Celery CLI only imports the app module; import tasks here so worker
# strategies register before the first message. Keep this after ``celery_app``
# so ``@shared_task`` binds to the configured application.
import tasks  # noqa: E402,F401  (register every task module on the worker app)
