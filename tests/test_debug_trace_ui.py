import os
import json
import shutil
import subprocess
import threading
from pathlib import Path
from unittest.mock import MagicMock
from types import SimpleNamespace

from fastapi.testclient import TestClient

import app.main as main_module
from app.services.trace import TraceCollector
from app.models.blueprint import BlueprintStatus
from app.services import blueprint_loader
from app.services.blueprint_loader import load_blueprints
from app.models.experience import IssueContext
from app.services.troubleshooter import Troubleshooter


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
        report_chars=18,
        best_score=object(),
        best_blueprint_id="bad/id",
        email="person@example.com",
        unsafe={"key": "value"},
        safe_list=["ok", 3, True, object()],
    )
    event = trace.to_list()[0]
    assert "elapsed_ms" in event
    assert "step_ms" in event
    assert "issue_codes" in event
    assert "report" not in event
    assert event["report_chars"] == 18
    assert "best_score" not in event
    assert "best_blueprint_id" not in event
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
        assert 'id="thread"' in source
        assert "What to check, in order" in source
        assert "Questions that would help" in source
        assert "How this was produced" not in source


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


def test_blueprint_endpoint_requires_debug_flag(monkeypatch):
    monkeypatch.delenv("ENABLE_DEBUG_TRACE", raising=False)
    with TestClient(main_module.app) as client:
        response = client.get(
            "/troubleshoot/blueprint/afd7f1ad-9936-56fe-be55-58fbd41ec5f1"
        )
    assert response.status_code == 404


def test_blueprint_endpoint_returns_safe_eligible_blueprint(monkeypatch):
    monkeypatch.setenv("ENABLE_DEBUG_TRACE", "1")
    monkeypatch.delenv("ENABLE_PROVISIONAL_BLUEPRINTS", raising=False)
    with TestClient(main_module.app) as client:
        response = client.get(
            "/troubleshoot/blueprint/afd7f1ad-9936-56fe-be55-58fbd41ec5f1"
        )
        unknown = client.get("/troubleshoot/blueprint/not-a-blueprint")
        malformed = client.get("/troubleshoot/blueprint/bad%2Fid")

    assert response.status_code == 200
    payload = response.json()
    assert payload["title"] == "Spring Boot PostgreSQL Connection Failure"
    assert payload["status"] == "approved"
    assert set(payload) == {
        "title", "problem_summary", "status", "steps", "diagnoses", "actions"
    }
    assert set(payload["steps"][0]) == {
        "step_number", "instruction", "expected_result", "failure_action"
    }
    assert payload["diagnoses"]["postgres_service_stopped"] == "PostgreSQL service is reported stopped"
    assert payload["actions"]["verify_service_status"]
    assert not {"patterns", "provenance", "observation_rules"}.intersection(payload)
    assert unknown.status_code == 404
    assert malformed.status_code == 404


def test_blueprint_endpoint_obeys_provisional_eligibility(monkeypatch, tmp_path):
    base_blueprint = load_blueprints()[0]
    approved_dir = tmp_path / "approved"
    provisional_dir = tmp_path / "provisional"
    approved_dir.mkdir()
    provisional_dir.mkdir()
    monkeypatch.setattr(blueprint_loader, "BLUEPRINT_DIR", approved_dir)
    monkeypatch.setattr(blueprint_loader, "PROVISIONAL_BLUEPRINT_DIR", provisional_dir)
    monkeypatch.setenv("ENABLE_DEBUG_TRACE", "1")
    monkeypatch.delenv("ENABLE_PROVISIONAL_BLUEPRINTS", raising=False)

    provisional = base_blueprint.model_copy(update={
        "blueprint_id": "provisional-test",
        "status": BlueprintStatus.PROVISIONAL,
    })
    (provisional_dir / "provisional-test.json").write_text(
        json.dumps(provisional.model_dump(mode="json", exclude_none=True)),
        encoding="utf-8",
    )
    with TestClient(main_module.app) as client:
        disabled = client.get("/troubleshoot/blueprint/provisional-test")
        monkeypatch.setenv("ENABLE_PROVISIONAL_BLUEPRINTS", "1")
        enabled = client.get("/troubleshoot/blueprint/provisional-test")

    assert disabled.status_code == 404
    assert enabled.status_code == 200
    assert enabled.json()["status"] == "provisional"


def test_analyze_trace_contains_report_length_without_report_text(monkeypatch):
    text = "Private issue wording should not be traced."
    troubleshooter = object.__new__(Troubleshooter)
    troubleshooter.analyzer = type(
        "Analyzer",
        (),
        {"analyze": lambda _self, issue: IssueContext(
            issue=issue,
            follow_up_questions=["Which version is installed?"],
        )},
    )()
    trace = TraceCollector()

    troubleshooter.troubleshoot(text, trace=trace)

    event = trace.to_list()[0]
    assert event["stage"] == "analyze"
    assert event["report_chars"] == len(text)
    assert text not in str(event)


def test_retrieval_miss_trace_records_best_candidate_without_report_text(monkeypatch):
    import app.services.troubleshooter as troubleshooter_module

    text = "Private report text should not appear in the retrieval trace."
    blueprint = SimpleNamespace(blueprint_id="mock-blueprint")
    retriever = MagicMock()
    retriever.retrieve.return_value = [(blueprint, 0.42)]
    troubleshooter = object.__new__(Troubleshooter)
    troubleshooter.analyzer = SimpleNamespace(
        analyze=lambda issue: IssueContext(issue=issue)
    )
    troubleshooter._retriever_lock = threading.RLock()
    troubleshooter.retriever = retriever
    troubleshooter._learn_on_retrieval_miss = lambda *_args: "more detail requested"
    monkeypatch.setattr(troubleshooter_module, "load_blueprints", lambda **_kwargs: [])
    trace = TraceCollector()

    assert troubleshooter.troubleshoot(text, trace=trace) == "more detail requested"

    retrieve = next(event for event in trace.to_list() if event["stage"] == "retrieve")
    assert retrieve["status"] == "used"
    assert retrieve["hit"] is False
    assert retrieve["best_score"] == 0.42
    assert retrieve["best_blueprint_id"] == "mock-blueprint"
    assert text not in str(trace.to_list())


def _extract_page_function(source, name):
    start = source.index("    function " + name + "(")
    next_function = source.find("\n    function ", start + 1)
    return source[start:next_function]


def test_page_pure_functions_with_node():
    node = shutil.which("node")
    if node is None:
        import pytest
        pytest.skip("node is not on PATH")

    source = Path(__file__).parent.parent / "app" / "web" / "index.html"
    with open(source, encoding="utf-8") as page:
        page_source = page.read()
    functions = "\n".join(
        _extract_page_function(page_source, name)
        for name in (
            "buildIssue",
            "formatScore",
            "stripStepNumber",
            "mergePlan",
            "badgeForPath",
            "buildSections",
            "endedStageBeforeFinish",
            "describeOutcome",
        )
    )
    checks = r"""
const assert = require("assert");

const first = buildIssue({baseReport:"",qaPairs:[]}, "first report", false);
assert.strictEqual(first.issue, "first report");
assert.strictEqual(first.state.baseReport, "first report");
const example = buildIssue(first.state, "new example", false);
assert.strictEqual(example.issue, "new example");
assert(!example.issue.includes("first report"));
let followUp = buildIssue(
  {baseReport:"base report",qaPairs:[]},
  "Q: first question\nA: first answer",
  true
);
followUp = buildIssue(
  followUp.state,
  "Q: second question\nA: second answer",
  true
);
assert.strictEqual(
  followUp.issue,
  "base report\nQ: first question A: first answer\nQ: second question A: second answer"
);
assert.strictEqual(followUp.userText, "second answer");
assert.strictEqual(followUp.state.qaPairs.length, 2);

assert.strictEqual(stripStepNumber("1. Check the service."), "Check the service.");
assert.strictEqual(stripStepNumber("12) Check the service."), "Check the service.");
assert.strictEqual(stripStepNumber("No number."), "No number.");
const steps = [
  {step_number:1,instruction:"First"},
  {step_number:2,instruction:"Second"},
  {step_number:3,instruction:"Third"}
];
assert.deepStrictEqual(
  mergePlan(steps,[{step:3,note:"Third first"},{step:99,note:"Extra"},{step:3,note:"Duplicate"}]),
  [
    {step_number:3,instruction:"Third",note:"Third first"},
    {step_number:1,instruction:"First"},
    {step_number:2,instruction:"Second"}
  ]
);
assert.deepStrictEqual(
  mergePlan(steps,[{step:2,note:"Second first"}]),
  [
    {step_number:2,instruction:"Second",note:"Second first"},
    {step_number:1,instruction:"First"},
    {step_number:3,instruction:"Third"}
  ]
);
assert.strictEqual(badgeForPath("local"), "Local model, validated");
assert.strictEqual(badgeForPath("provisional_local"), "Provisional blueprint, unreviewed");
assert.strictEqual(badgeForPath("cloud_fallback"), "Cloud fallback, validated");
assert.strictEqual(badgeForPath("cloud_learning"), "Cloud answer, unverified");
assert.strictEqual(badgeForPath("early_exit"), "");
assert.strictEqual(badgeForPath("clarification"), "");
assert.deepStrictEqual(buildSections({}, {}), []);
assert.deepStrictEqual(
  buildSections({diagnosis:{id:"undetermined",status:"insufficient_evidence"},follow_up_questions:["What error?"]}, {}),
  ["explanation","questions"]
);
assert.strictEqual(endedStageBeforeFinish([
  {stage:"retrieve",status:"used"},
  {stage:"learn",status:"skipped"},
  {stage:"finish",status:"used"}
]), "retrieve");

function outcome(path, extra, titleLookup) {
  const trace = (extra || []).concat([{stage:"finish",path}]);
  return describeOutcome(trace, titleLookup || (() => ""));
}
let result = outcome("local", [
  {stage:"retrieve",score:0.91,threshold:0.6,best_blueprint_id:"pg-blueprint",hit:true},
  {stage:"repair",status:"used"},
  {stage:"validate",passed:true}
], id => id === "pg-blueprint" ? "PostgreSQL guide" : "");
assert.strictEqual(result.tone, "good");
assert(result.headline.includes('found "PostgreSQL guide"'));
assert(result.headline.includes("score 0.91 against threshold 0.60"));
assert(result.headline.includes("validation passed (1 repair(s))"));

result = outcome("provisional_local", [
  {stage:"retrieve",score:0.8,threshold:0.6,best_blueprint_id:"prov-blueprint"}
], () => "Provisional guide");
assert.strictEqual(result.tone, "good");
assert(result.headline.includes('unreviewed provisional blueprint "Provisional guide"'));

result = outcome("cloud_fallback", [
  {stage:"repair",status:"used"},
  {stage:"validate",passed:false}
]);
assert.strictEqual(result.tone, "good");
assert(result.headline.includes("escalation path passed validation"));
assert(!result.headline.includes("cloud model answered"));
assert(result.headline.includes("after 1 repair(s)"));

result = outcome("cloud_learning", [
  {stage:"retrieve",best_score:0.3,threshold:0.6,hit:false},
  {stage:"learn",saved:true,reason_code:"scheduled"}
]);
assert.strictEqual(result.tone, "info");
assert(result.headline.includes("best score 0.30 against 0.60"));
assert(result.headline.includes("saved as provisional"));

result = outcome("cloud_learning", [
  {stage:"retrieve",best_score:0.3,threshold:0.6,hit:false},
  {stage:"learn",saved:false,reason_code:"cloud_learning_disabled"}
]);
assert(result.headline.includes("was not saved"));
assert(result.headline.includes("cloud_learning_disabled"));

result = outcome("early_exit", [
  {stage:"retrieve",best_score:0.3,threshold:0.6,hit:false},
  {stage:"learn",saved:false,reason_code:"cloud_learning_disabled"}
]);
assert.strictEqual(result.tone, "warn");
assert(result.headline.includes("No blueprint in the vector index scored above 0.60 (best: 0.30)"));
assert(result.headline.includes("Cloud learning was not active."));
assert(!result.headline.includes("cloud model answered"));

result = outcome("early_exit", [
  {stage:"retrieve",best_score:0.3,threshold:0.6,hit:false},
  {stage:"learn",saved:false,reason_code:"cloud_error"}
]);
assert(result.headline.includes("Learning stopped: cloud_error."));

result = outcome("early_exit", [
  {stage:"retrieve",hit:true},
  {stage:"validate",passed:false,issue_codes:["bad_diagnosis","bad_action"]}
]);
assert(result.headline.includes("Stopped at validation"));
assert(result.headline.includes("bad_diagnosis, bad_action"));

result = outcome("clarification", [{stage:"analyze",clarification_asked:true}]);
assert.strictEqual(result.tone, "warn");
assert(result.headline.includes("Stopped at analysis"));
"""
    script = functions + "\n" + checks
    completed = subprocess.run(
        [node, "-e", script],
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
