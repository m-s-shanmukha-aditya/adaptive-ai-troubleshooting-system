import json
import logging
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

import app.main as main_module
import app.services.explain as explain_module
from app.services.blueprint_loader import load_blueprints


@pytest.fixture
def explanation_facts():
    blueprint = next(
        item for item in load_blueprints(eligible_only=True)
        if item.steps and item.diagnoses
    )
    diagnosis_id = next(iter(blueprint.diagnoses))
    solution = json.dumps({
        "schema_version": "1",
        "diagnosis": {
            "id": diagnosis_id,
            "summary": "",
            "status": "supported",
        },
        "evidence": [{"observation_id": "reported_fact", "interpretation": "The report says this."}],
        "recommended_actions": [],
        "resolution_claim": "unverified",
        "follow_up_questions": [],
    })
    good_result = {
        "why": "Your report suggests this cause, so these checks are likely to help narrow it down.",
        "plan": [{"step": blueprint.steps[0].step_number, "note": "This check relates to the report."}],
    }
    return blueprint, diagnosis_id, solution, good_result


def _post_explanation(payload, monkeypatch):
    monkeypatch.setenv("ENABLE_EXPLAIN", "1")
    monkeypatch.setenv("ENABLE_DEBUG_TRACE", "1")
    with TestClient(main_module.app) as client:
        return client.post("/troubleshoot/explain", json=payload)


@pytest.mark.parametrize(
    ("explain_flag", "debug_flag"),
    [(None, "1"), ("1", None)],
)
def test_explain_route_requires_both_flags(monkeypatch, explain_flag, debug_flag):
    if explain_flag is None:
        monkeypatch.delenv("ENABLE_EXPLAIN", raising=False)
    else:
        monkeypatch.setenv("ENABLE_EXPLAIN", explain_flag)
    if debug_flag is None:
        monkeypatch.delenv("ENABLE_DEBUG_TRACE", raising=False)
    else:
        monkeypatch.setenv("ENABLE_DEBUG_TRACE", debug_flag)

    with TestClient(main_module.app) as client:
        response = client.post(
            "/troubleshoot/explain",
            json={"issue": "Private report wording", "solution": "{}"},
        )
    assert response.status_code == 404


@pytest.mark.parametrize(
    ("solution", "blueprint_id", "reason"),
    [
        ("not JSON", None, "unparsable_candidate"),
        (
            json.dumps({
                "schema_version": "1",
                "diagnosis": {"id": "undetermined", "status": "uncertain"},
                "evidence": [],
                "recommended_actions": [],
                "resolution_claim": "unverified",
                "follow_up_questions": [],
            }),
            None,
            "undetermined",
        ),
        (
            json.dumps({
                "schema_version": "1",
                "diagnosis": {"id": "any_diagnosis", "status": "insufficient_evidence"},
                "evidence": [],
                "recommended_actions": [],
                "resolution_claim": "unverified",
                "follow_up_questions": [],
            }),
            None,
            "insufficient_evidence",
        ),
    ],
)
def test_explain_unavailable_for_invalid_candidate(
    monkeypatch, explanation_facts, solution, blueprint_id, reason
):
    _, _, _, _ = explanation_facts
    monkeypatch.setattr(explain_module, "LocalLLM", MagicMock())
    response = _post_explanation(
        {"issue": "A sufficiently long issue report", "solution": solution, "blueprint_id": blueprint_id},
        monkeypatch,
    )
    assert response.status_code == 200
    assert response.json() == {"available": False, "reason": reason}


def test_explain_unavailable_for_unknown_blueprint(monkeypatch, explanation_facts):
    _, _, solution, _ = explanation_facts
    llm = MagicMock()
    monkeypatch.setattr(explain_module, "LocalLLM", lambda: llm)
    response = _post_explanation(
        {
            "issue": "A sufficiently long issue report",
            "solution": solution,
            "blueprint_id": "unknown-blueprint",
        },
        monkeypatch,
    )
    assert response.status_code == 200
    assert response.json() == {"available": False, "reason": "blueprint_not_found"}
    llm.generate_json.assert_not_called()


def test_explain_success(monkeypatch, explanation_facts):
    blueprint, _, solution, result = explanation_facts
    llm = MagicMock()
    llm.generate_json.return_value = json.dumps(result)
    monkeypatch.setattr(explain_module, "LocalLLM", lambda: llm)
    response = _post_explanation(
        {
            "issue": "The PostgreSQL service is stopped",
            "solution": solution,
            "blueprint_id": blueprint.blueprint_id,
        },
        monkeypatch,
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["available"] is True
    assert payload["why"] == result["why"]
    assert payload["plan"] == result["plan"]
    assert payload["seconds"] >= 0
    assert payload["checks"] == "format and unsafe wording only"
    llm.generate_json.assert_called_once()


def test_explain_selects_blueprint_from_diagnosis_when_id_is_omitted(
    monkeypatch, explanation_facts
):
    _, _, solution, result = explanation_facts
    llm = MagicMock()
    llm.generate_json.return_value = json.dumps(result)
    monkeypatch.setattr(explain_module, "LocalLLM", lambda: llm)
    response = _post_explanation(
        {"issue": "A sufficiently long issue report", "solution": solution},
        monkeypatch,
    )
    assert response.status_code == 200
    assert response.json()["available"] is True


@pytest.mark.parametrize(
    ("bad_result", "expected_code"),
    [
        ({"why": "Likely relevant.", "plan": [{"step": 987654, "note": "Check this."}]}, "invalid_step"),
        (
            {"why": "Likely relevant.", "plan": [
                {"step": 1, "note": "First check."}, {"step": 1, "note": "Again."}
            ]},
            "duplicate_step",
        ),
        ({"why": "This is definitely fixed.", "plan": []}, "forbidden_claim"),
        ({"why": "See http in this report.", "plan": []}, "forbidden_format"),
        ({"why": "A value is 50%.", "plan": []}, "forbidden_format"),
    ],
)
def test_explain_rejects_bad_model_output(
    monkeypatch, explanation_facts, bad_result, expected_code
):
    blueprint, _, solution, _ = explanation_facts
    if bad_result.get("plan") and bad_result["plan"][0]["step"] == 1:
        bad_result["plan"] = [
            dict(item, step=blueprint.steps[0].step_number)
            for item in bad_result["plan"]
        ]
    llm = MagicMock()
    llm.generate_json.side_effect = [json.dumps(bad_result), json.dumps(bad_result)]
    monkeypatch.setattr(explain_module, "LocalLLM", lambda: llm)
    response = _post_explanation(
        {
            "issue": "Private report text should not appear in logs",
            "solution": solution,
            "blueprint_id": blueprint.blueprint_id,
        },
        monkeypatch,
    )
    assert response.status_code == 200
    assert response.json()["available"] is False
    assert response.json()["reason"] == "failed_checks"
    assert expected_code in response.json()["codes"]
    assert llm.generate_json.call_count == 2


def test_explain_repair_succeeds_once(monkeypatch, explanation_facts):
    blueprint, _, solution, result = explanation_facts
    llm = MagicMock()
    llm.generate_json.side_effect = [
        json.dumps({"why": "This is definitely wrong.", "plan": []}),
        json.dumps(result),
    ]
    monkeypatch.setattr(explain_module, "LocalLLM", lambda: llm)
    response = _post_explanation(
        {
            "issue": "A sufficiently long report",
            "solution": solution,
            "blueprint_id": blueprint.blueprint_id,
        },
        monkeypatch,
    )
    assert response.status_code == 200
    assert response.json()["available"] is True
    assert llm.generate_json.call_count == 2
    assert "forbidden_claim" in llm.generate_json.call_args_list[1].args[0]


def test_explain_logs_do_not_contain_report_text(monkeypatch, explanation_facts, caplog):
    blueprint, _, solution, _ = explanation_facts
    report = "PRIVATE report text that must not be logged"
    llm = MagicMock()
    llm.generate_json.side_effect = [
        json.dumps({"why": "Definitely unsafe.", "plan": []}),
        json.dumps({"why": "Definitely unsafe.", "plan": []}),
    ]
    monkeypatch.setattr(explain_module, "LocalLLM", lambda: llm)
    with caplog.at_level(logging.INFO, logger="app.services.explain"):
        response = _post_explanation(
            {"issue": report, "solution": solution, "blueprint_id": blueprint.blueprint_id},
            monkeypatch,
        )
    assert response.json()["reason"] == "failed_checks"
    assert report not in caplog.text


def test_explain_flag_does_not_change_main_responses(monkeypatch):
    issue = "A sufficiently long issue report"
    solution = '{"diagnosis":{"id":"undetermined"}}'
    fake = MagicMock()
    fake.troubleshoot.return_value = solution
    monkeypatch.setattr(main_module, "troubleshooter", fake)
    main_snapshots = []
    debug_snapshots = []

    for debug_flag, explain_flag in ((None, None), (None, "1"), ("1", None), ("1", "1")):
        if debug_flag is None:
            monkeypatch.delenv("ENABLE_DEBUG_TRACE", raising=False)
        else:
            monkeypatch.setenv("ENABLE_DEBUG_TRACE", debug_flag)
        if explain_flag is None:
            monkeypatch.delenv("ENABLE_EXPLAIN", raising=False)
        else:
            monkeypatch.setenv("ENABLE_EXPLAIN", explain_flag)
        with TestClient(main_module.app) as client:
            main_snapshots.append(client.post("/troubleshoot", json={"issue": issue}).content)
            if debug_flag == "1":
                debug_snapshots.append(
                    client.post("/troubleshoot/debug", json={"issue": issue}).content
                )

    assert main_snapshots[0] == main_snapshots[1] == main_snapshots[2] == main_snapshots[3]
    assert debug_snapshots[0] == debug_snapshots[1]
