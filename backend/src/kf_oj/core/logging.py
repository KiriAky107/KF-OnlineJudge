import json
import logging
from collections import deque
from datetime import UTC, datetime

from kf_oj.contracts.observability import ApplicationLogEntry


def _admission_timing(record: logging.LogRecord) -> dict[str, int]:
    if record.name != "kf_oj.admission" or record.msg != "admission_timing" or record.args:
        return {}
    return {
        key: value
        for key in ("wait_us", "held_us")
        if type(value := record.__dict__.get(key)) is int and 0 <= value < 2**63
    }


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "timestamp": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
            **_admission_timing(record),
        }
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False)


class ProductionFormatter(logging.Formatter):
    """Closed event vocabulary; arbitrary messages/arguments/tracebacks are private data."""

    EVENTS = {
        ("kf_oj.api", "Platform API started"): "api_started",
        ("kf_oj.api", "Platform API stopped"): "api_stopped",
        ("kf_oj.admission", "admission_timing"): "admission_timing",
        (
            "kf_oj.learning",
            "learning_model_provider_unavailable",
        ): "learning_model_provider_unavailable",
        ("kf_oj.learning", "learning_dependency_unavailable"): "learning_dependency_unavailable",
        ("kf_oj.outbox", "outbox confirmation lease expired"): "outbox_confirmation_lease_expired",
        ("kf_oj.outbox", "rejudge dispatch unavailable"): "rejudge_dispatch_unavailable",
        ("kf_oj.outbox", "outbox broker unavailable"): "outbox_broker_unavailable",
        ("kf_oj.outbox", "outbox database unavailable"): "outbox_database_unavailable",
        (
            "kf_oj.api",
            "Isolated language analysis unavailable; keeping basic completion",
        ): "isolated_language_analysis_unavailable",
        ("kf_oj.infra.redis", "Redis unavailable; using local mode"): "redis_unavailable",
        (
            "kf_oj.infra.redis",
            "Invalid Redis configuration; using local mode",
        ): "redis_configuration_invalid",
        (
            "kf_oj.infra.cache_revisions",
            "Public cache revision listener disconnected",
        ): "cache_revision_listener_disconnected",
    }
    LOGGERS = {name for name, _ in EVENTS} | {"uvicorn", "uvicorn.error", "uvicorn.access"}
    LEVELS = {
        logging.DEBUG: "DEBUG",
        logging.INFO: "INFO",
        logging.WARNING: "WARNING",
        logging.ERROR: "ERROR",
        logging.CRITICAL: "CRITICAL",
    }

    @classmethod
    def entry(cls, record: logging.LogRecord) -> ApplicationLogEntry:
        # Do not call getMessage/formatException: library errors can contain
        # connection URIs, query parameters, source or diagnostic body bytes.
        event = "infrastructure_event"
        if isinstance(record.msg, str) and not record.args:
            event = cls.EVENTS.get((record.name, record.msg), event)
        return ApplicationLogEntry(
            timestamp=datetime.fromtimestamp(record.created, UTC),
            level=cls.LEVELS.get(record.levelno, "UNKNOWN"),
            logger=record.name if record.name in cls.LOGGERS else "infrastructure",
            message=event,
        )

    def format(self, record: logging.LogRecord) -> str:
        return json.dumps(
            {
                **self.entry(record).model_dump(),
                **_admission_timing(record),
                "exception_present": record.exc_info is not None,
            },
            ensure_ascii=False,
            default=datetime.isoformat,
        )


class ApplicationLogBuffer(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.INFO)
        self._entries: deque[ApplicationLogEntry] = deque(maxlen=500)

    def emit(self, record: logging.LogRecord) -> None:
        # Handler.handle holds the same lock used by snapshot().
        self._entries.append(ProductionFormatter.entry(record))

    def snapshot(self) -> tuple[ApplicationLogEntry, ...]:
        with self.lock:
            return tuple(reversed(self._entries))


def configure_logging(level: str, *, production: bool = False) -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(ProductionFormatter() if production else JsonFormatter())
    logging.basicConfig(level=level, handlers=[handler], force=True)
    if production:
        # Uvicorn installs its own handlers before lifespan, which otherwise
        # bypass the root formatter when reporting an unhandled application error.
        for name in ("uvicorn", "uvicorn.error"):
            logger = logging.getLogger(name)
            logger.handlers.clear()
            logger.propagate = True
        access = logging.getLogger("uvicorn.access")
        access.handlers.clear()
        access.propagate = False
