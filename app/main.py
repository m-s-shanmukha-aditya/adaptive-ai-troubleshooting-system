
from fastapi import BackgroundTasks, FastAPI, HTTPException
from fastapi.responses import HTMLResponse
import logging
import os
from pathlib import Path
import re
from pydantic import BaseModel, Field

from app.services.blueprint_loader import load_blueprints
from app.services.explain import explain_solution
from app.services.troubleshooter import Troubleshooter
from app.services.trace import TraceCollector

logging.basicConfig(level=logging.INFO)

app = FastAPI(
    title="Adaptive Troubleshooter",
    description="An AI-powered technical troubleshooting system.",
    version="0.1.0",
)

troubleshooter = Troubleshooter()


class TroubleshootRequest(BaseModel):
    issue: str = Field(
        min_length=5,
        description="The technical issue reported by the user.",
    )


class TroubleshootResponse(BaseModel):
    issue: str
    solution: str


class ExplainRequest(BaseModel):
    issue: str = Field(min_length=5)
    solution: str
    blueprint_id: str | None = None


@app.get("/health")
def health_check():
    return {"status": "healthy"}


@app.post("/troubleshoot", response_model=TroubleshootResponse)
def troubleshoot(
    request: TroubleshootRequest,
    background_tasks: BackgroundTasks,
):
    try:
        solution = troubleshooter.troubleshoot(
            request.issue,
            background_tasks=background_tasks,
        )

        return TroubleshootResponse(
            issue=request.issue,
            solution=solution,
        )

    except Exception as exc:
        raise HTTPException(
            status_code=500,
            detail=f"Troubleshooting failed: {str(exc)}",
        )


@app.get("/ui", response_class=HTMLResponse)
def ui():
    page = Path(__file__).resolve().parent / "web" / "index.html"
    return HTMLResponse(content=page.read_text(encoding="utf-8"))


@app.post("/troubleshoot/debug")
def troubleshoot_debug(
    request: TroubleshootRequest,
    background_tasks: BackgroundTasks,
):
    if os.getenv("ENABLE_DEBUG_TRACE") != "1":
        raise HTTPException(status_code=404, detail="Debug trace is disabled")
    try:
        trace = TraceCollector()
        solution = troubleshooter.troubleshoot(
            request.issue,
            background_tasks=background_tasks,
            trace=trace,
        )
        return {
            "issue": request.issue,
            "solution": solution,
            "trace": trace.to_list(),
        }
    except Exception as exc:
        raise HTTPException(
            status_code=500,
            detail=f"Troubleshooting failed: {str(exc)}",
        )


@app.get("/troubleshoot/blueprint/{blueprint_id}")
def troubleshoot_blueprint(blueprint_id: str):
    if os.getenv("ENABLE_DEBUG_TRACE") != "1":
        raise HTTPException(status_code=404, detail="Debug trace is disabled")
    if re.fullmatch(r"[A-Za-z0-9_-]{3,80}", blueprint_id) is None:
        raise HTTPException(status_code=404, detail="Blueprint not found")

    blueprint = next(
        (
            item for item in load_blueprints(eligible_only=True)
            if item.blueprint_id == blueprint_id
        ),
        None,
    )
    if blueprint is None:
        raise HTTPException(status_code=404, detail="Blueprint not found")

    return {
        "title": blueprint.title,
        "problem_summary": blueprint.problem_summary,
        "status": blueprint.status.value,
        "steps": [
            {
                "step_number": step.step_number,
                "instruction": step.instruction,
                "expected_result": step.expected_result,
                "failure_action": step.failure_action,
            }
            for step in blueprint.steps
        ],
        "diagnoses": {
            diagnosis_id: definition.get("meaning") or definition.get("summary") or ""
            for diagnosis_id, definition in blueprint.diagnoses.items()
            if isinstance(definition, dict)
        },
        "actions": {
            action_id: definition.get("meaning") or ""
            for action_id, definition in blueprint.actions.items()
            if isinstance(definition, dict)
        },
    }


@app.post("/troubleshoot/explain")
def troubleshoot_explain(request: ExplainRequest):
    if os.getenv("ENABLE_EXPLAIN") != "1" or os.getenv("ENABLE_DEBUG_TRACE") != "1":
        raise HTTPException(status_code=404, detail="Explanation is disabled")
    return explain_solution(
        request.issue,
        request.solution,
        request.blueprint_id,
    )
