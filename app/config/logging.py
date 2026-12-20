import json
import logging
from datetime import UTC, datetime


class EventFormatter(logging.Formatter):
    def format(self, record):
        return json.dumps(
            {
                "timestamp": datetime.now(UTC).isoformat(),
                "level": record.levelname,
                "event": record.getMessage(),
                **getattr(record, "fields", {}),
            },
            ensure_ascii=False,
        )


def configure_events():
    logger = logging.getLogger("studio.events")
    if logger.handlers:
        return
    handler = logging.StreamHandler()
    handler.setFormatter(EventFormatter())
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False


def event(name: str, **fields):
    # Callers pass only fixed operation/status metadata; no user content or credentials.
    logging.getLogger("studio.events").info(name, extra={"fields": fields})
