
from fastapi import BackgroundTasks, FastAPI, HTTPException
from fastapi.responses import HTMLResponse
import logging
import os
from pathlib import Path
from pydantic import BaseModel, Field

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
