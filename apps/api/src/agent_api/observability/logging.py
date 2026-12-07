"""Structured JSON logs. Every record carries the request id and run id of the current context.

Callers log redacted text only: raw user input and tool results never go to a logger (see
guardrails.pii). The formatter does not try to scrub messages, so that rule stays explicit.
"""

from __future__ import annotations

import json
import logging
import sys
from datetime import UTC, datetime
from typing import Any

from agent_api.observability.context import request_id_var, run_id_var

_RESERVED = set(vars(logging.makeLogRecord({}))) | {"message", "asctime"}


class ContextFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = request_id_var.get()
        record.run_id = run_id_var.get()
        return True


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
            "request_id": getattr(record, "request_id", None),
            "run_id": getattr(record, "run_id", None),
        }
        for key, value in vars(record).items():
            if key not in _RESERVED and key not in payload:
                payload[key] = value
        if record.exc_info:
            payload["exc_type"] = record.exc_info[0].__name__ if record.exc_info[0] else None
        return json.dumps(payload, default=str, ensure_ascii=False)


_configured = False

# Client libraries log full request bodies at DEBUG (the Anthropic SDK logs every request's JSON,
# which holds prompts and tool results). They stay at WARNING whatever LOG_LEVEL says.
QUIET_LOGGERS = ("anthropic", "httpx", "httpx2", "httpcore", "psycopg", "langgraph", "urllib3")


def configure_logging(level: str = "INFO") -> None:
    """Install one JSON handler on the `agent_api` logger tree. Safe to call more than once."""
    global _configured
    for name in QUIET_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)
    logger = logging.getLogger("agent_api")
    logger.setLevel(level.upper())
    if _configured:
        return
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    handler.addFilter(ContextFilter())
    logger.addHandler(handler)
    # The filter on the logger as well, so other handlers (pytest's caplog) see the fields.
    logger.addFilter(ContextFilter())
    _configured = True
