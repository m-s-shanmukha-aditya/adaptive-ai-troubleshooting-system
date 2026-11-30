import re
import time


_SAFE_STRING = re.compile(r"^[A-Za-z0-9_.:\- ]{0,80}$")
_FORBIDDEN_KEYS = (
    "report",
    "candidate",
    "model_output",
    "output_text",
    "api_key",
    "apikey",
    "key",
    "email",
    "secret",
    "token",
    "credential",
)


class TraceCollector:
    def __init__(self) -> None:
        self._started = time.perf_counter()
        self._last_event_at = self._started
        self._events: list[dict] = []

    @staticmethod
    def _sanitize(value):
        if isinstance(value, bool):
            return value
        if isinstance(value, int):
            return value
        if isinstance(value, float):
            return value
        if isinstance(value, str):
            return value if _SAFE_STRING.fullmatch(value) else None
        if isinstance(value, list):
            sanitized = []
            for item in value[:20]:
                if isinstance(item, bool) or isinstance(item, int) or isinstance(item, float):
                    sanitized.append(item)
                elif isinstance(item, str) and _SAFE_STRING.fullmatch(item):
                    sanitized.append(item)
            return sanitized
        return None

    def add(self, stage: str, status: str, **fields) -> None:
        event_at = time.perf_counter()
        event = {
            "stage": stage,
            "status": status,
            "elapsed_ms": round((event_at - self._started) * 1000, 3),
            "step_ms": round((event_at - self._last_event_at) * 1000, 3),
        }
        self._last_event_at = event_at
        for key, value in fields.items():
            if not _SAFE_STRING.fullmatch(key):
                continue
            lowered = key.lower()
            if key not in {"report_chars", "step_ms", "best_score", "best_blueprint_id"} and any(
                forbidden in lowered for forbidden in _FORBIDDEN_KEYS
            ):
                continue
            sanitized = self._sanitize(value)
            if sanitized is not None:
                event[key] = sanitized
        self._events.append(event)

    def to_list(self) -> list[dict]:
        return [dict(event) for event in self._events]
