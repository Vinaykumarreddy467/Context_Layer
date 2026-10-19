"""Logging setup shared by the MCP server, HTTP API, hooks and scripts.

Everything goes to stderr (stdout carries the MCP stdio protocol) and to a
rotating log file, so failures in hooks that clients run silently can still
be found afterwards.

Env:
  CONTEXT_LAYER_LOG_LEVEL   DEBUG | INFO | WARNING (default) | ERROR
  CONTEXT_LAYER_LOG_FILE    log file path (default <checkout>/data/logs/context-layer.log;
                            set to "-" to disable file logging)
  CONTEXT_LAYER_LOG_FORMAT  text (default) | json
"""

import json
import logging
import logging.handlers
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_LOG_FILE = ROOT / "data" / "logs" / "context-layer.log"
LOGGER_NAME = "context_layer"

_configured = False


class JsonFormatter(logging.Formatter):
    """One JSON object per line, with any `extra=` fields included."""

    _STANDARD = set(vars(logging.makeLogRecord({}))) | {"message", "asctime"}

    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "ts": self.formatTime(record, "%Y-%m-%dT%H:%M:%S%z"),
            "level": record.levelname,
            "logger": record.name,
            "component": getattr(record, "component", None),
            "msg": record.getMessage(),
        }
        payload.update({k: v for k, v in vars(record).items()
                        if k not in self._STANDARD and k != "component"})
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str)


class _ComponentFilter(logging.Filter):
    def __init__(self, component: str):
        super().__init__()
        self.component = component

    def filter(self, record: logging.LogRecord) -> bool:
        if not hasattr(record, "component"):
            record.component = self.component
        return True


def get_logger(name: str = "") -> logging.Logger:
    """A logger under the context_layer hierarchy, e.g. get_logger("server")."""
    return logging.getLogger(f"{LOGGER_NAME}.{name}" if name else LOGGER_NAME)


def configure_logging(component: str, *, level: str | None = None) -> logging.Logger:
    """Attach stderr + rotating-file handlers once per process; returns the component logger."""
    global _configured
    logger = get_logger()
    if _configured:
        return get_logger(component)
    _configured = True

    level_name = (level or os.environ.get("CONTEXT_LAYER_LOG_LEVEL", "WARNING")).upper()
    stderr_level = getattr(logging, level_name, logging.WARNING)
    # The file keeps INFO and up even when stderr is quieter.
    file_level = min(stderr_level, logging.INFO)
    logger.propagate = False

    if os.environ.get("CONTEXT_LAYER_LOG_FORMAT", "text").lower() == "json":
        formatter: logging.Formatter = JsonFormatter()
    else:
        formatter = logging.Formatter(
            "%(asctime)s %(levelname)s [%(component)s] %(name)s: %(message)s")
    component_filter = _ComponentFilter(component)

    stderr = logging.StreamHandler(sys.stderr)
    stderr.setLevel(stderr_level)
    stderr.setFormatter(formatter)
    stderr.addFilter(component_filter)
    logger.addHandler(stderr)
    logger.setLevel(stderr_level)

    log_file = os.environ.get("CONTEXT_LAYER_LOG_FILE", str(DEFAULT_LOG_FILE))
    if log_file and log_file != "-":
        try:
            Path(log_file).parent.mkdir(parents=True, exist_ok=True)
            file_handler = logging.handlers.RotatingFileHandler(
                log_file, maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8")
        except OSError as exc:
            logger.warning("file logging disabled: cannot open %s: %s", log_file, exc)
        else:
            file_handler.setLevel(file_level)
            file_handler.setFormatter(formatter)
            file_handler.addFilter(component_filter)
            logger.addHandler(file_handler)
            logger.setLevel(file_level)
    return get_logger(component)
