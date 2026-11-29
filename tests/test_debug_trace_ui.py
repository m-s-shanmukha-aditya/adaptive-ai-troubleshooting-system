import os
from unittest.mock import MagicMock

from fastapi.testclient import TestClient

import app.main as main_module
from app.services.trace import TraceCollector


TEST_ENV = {
    "HF_HUB_OFFLINE": "1",
    "TRANSFORMERS_OFFLINE": "1",
    "OPENROUTER_API_KEY": "",
    "PYTHON_DOTENV_DISABLED": "1",
}


def test_trace_collector_sanitises_fields():
    trace = TraceCollector()
    trace.add(
        "validate",
        "failed",
        issue_codes=["unknown_diagnosis_id", "unsafe_api_key=value"],
        report="secret report text",
        email="person@example.com",
        unsafe={"key": "value"},
        safe_list=["ok", 3, True, object()],
    )
    event = trace.to_list()[0]
    assert "elapsed_ms" in event
    assert "issue_codes" in event
    assert "report" not in event
    assert "email" not in event
    assert "unsafe" not in event
    assert event["safe_list"] == ["ok", 3, True]


def test_debug_endpoint_is_off_and_ui_is_offline(monkeypatch):
    monkeypatch.delenv("ENABLE_DEBUG_TRACE", raising=False)
    monkeypatch.delenv("ENABLE_CLOUD_LEARNING", raising=False)
    monkeypatch.delenv("ENABLE_PROVISIONAL_BLUEPRINTS", raising=False)
    monkeypatch.delenv("ENABLE_RULE_OBSERVATIONS", raising=False)
    fake = MagicMock()
    fake.troubleshoot.return_value = "unchanged solution"
    monkeypatch.setattr(main_module, "troubleshooter", fake)

    with TestClient(main_module.app) as client:
        debug = client.post("/troubleshoot/debug", json={"issue": "PostgreSQL service is stopped"})
        assert debug.status_code == 404
        ui = client.get("/ui")
        assert ui.status_code == 200
        assert ui.headers["content-type"].startswith("text/html")
        source = ui.text
        assert "http://" not in source
        assert "https://" not in source
        assert "innerHTML" not in source


def test_debug_endpoint_returns_response_and_trace(monkeypatch):
    monkeypatch.setenv("ENABLE_DEBUG_TRACE", "1")
    fake = MagicMock()
    fake.troubleshoot.return_value = "unchanged solution"
    monkeypatch.setattr(main_module, "troubleshooter", fake)

    with TestClient(main_module.app) as client:
        response = client.post(
            "/troubleshoot/debug",
            json={"issue": "PostgreSQL service is stopped"},
        )
    assert response.status_code == 200
    assert response.json()["issue"] == "PostgreSQL service is stopped"
    assert response.json()["solution"] == "unchanged solution"
    assert response.json()["trace"] == []
