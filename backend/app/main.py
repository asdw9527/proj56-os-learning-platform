from __future__ import annotations

import asyncio
import json
from collections import Counter
from dataclasses import asdict
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from .ai_tutor import generate_ai_feedback, rule_based_feedback
from .config import settings
from .database import SessionLocal, Submission, get_db, init_db
from .evidence import grading_evidence, hint_evidence, timeline_with_evidence
from .grading import grade_submission
from .problems import PROBLEMS
from .sandbox_runner import run_in_sandbox
from .strace_parser import parse_strace_log
from .teacher import require_teacher, router as teacher_router

app = FastAPI(
    title="Proj56 - 云原生与 AI 协同操作系统在线学习平台",
    version="0.1.0",
)
WEB_DIR = Path(__file__).with_name("web")
app.mount("/assets", StaticFiles(directory=WEB_DIR), name="assets")
app.include_router(teacher_router)

# 控制容器并发调度上限，防止单机资源打满
sandbox_semaphore = asyncio.Semaphore(settings.sandbox_max_concurrency)


@app.on_event("startup")
def on_startup() -> None:
    init_db()


class SubmitRequest(BaseModel):
    student_id: str = Field(default="stu_001", max_length=64)
    problem_id: str
    source_code: str = Field(..., min_length=1, max_length=32000)


@app.get("/health")
def health(db: Session = Depends(get_db)):
    try:
        db.execute(text("SELECT 1"))
    except SQLAlchemyError as exc:
        raise HTTPException(503, "数据库尚未就绪") from exc
    return {"status": "ok", "sandbox_image": settings.sandbox_image}


@app.get("/api/problems")
def list_problems():
    return [
        {
            "id": p.id,
            "title": p.title,
            "category": p.category,
            "description": p.description,
            "expected_stdout": p.expected_stdout,
            "starter_code": p.starter_code,
            "objectives": p.objectives,
            "requirements": p.requirements,
            "checkpoints": p.checkpoints,
            "assessment_scope": p.assessment_scope,
            "cases": [{"id": case.id, "title": case.title} for case in p.cases],
        }
        for p in PROBLEMS.values()
    ]


@app.post("/api/submissions")
async def create_submission(req: SubmitRequest):
    problem = PROBLEMS.get(req.problem_id)
    if not problem:
        raise HTTPException(status_code=404, detail=f"未找到实验题目: {req.problem_id}")

    runs = []
    for case in problem.cases or (None,):
        async with sandbox_semaphore:
            result = await asyncio.to_thread(
                run_in_sandbox,
                req.source_code,
                case.stdin_data if case else problem.stdin_data,
                settings.sandbox_timeout_sec,
                check_memory=problem.id == "mem_safe_alloc",
            )
        trace = parse_strace_log(
            result.raw_strace, timed_out=result.timed_out, exit_code=result.exit_code
        )
        if result.trace_truncated:
            trace.process_lifecycle["tracked"] = False
            trace.events.clear()
        status, checks = grade_submission(problem, result.status, result.stdout, trace, case=case)
        check_links = grading_evidence(trace, checks)
        hint_links = hint_evidence(trace, checks)
        evidence = trace.to_dict()
        evidence["grading_checks"] = [
            {**asdict(check), "evidence_ids": check_links.get(check.id, [])}
            for check in checks
        ]
        evidence["timeline"] = timeline_with_evidence(trace, check_links, hint_links)
        evidence["truncated"] = result.trace_truncated
        case_result = {
            "id": case.id if case else "basic",
            "title": case.title if case else "基础用例",
            "status": status,
            "stdout": result.stdout,
            "stderr": result.stderr,
            "compile_output": result.compile_output,
            "exit_code": result.exit_code,
            "trace_summary": evidence,
        }
        runs.append((result, trace, checks, case_result, case, hint_links))
        if result.status in {"COMPILE_ERROR", "SANDBOX_ERROR"}:
            break

    sandbox_res, trace_summary, grading_checks, primary, primary_case, hint_links = next(
        (run for run in runs if run[3]["status"] != "PASSED"), runs[0]
    )
    final_status = primary["status"]
    passed = final_status == "PASSED"
    trace_data = {
        **primary["trace_summary"],
        "primary_case": primary["id"],
        "case_results": [run[3] for run in runs],
        "case_total": len(problem.cases) or 1,
    }
    diagnostic_tags = sorted(
        {tag for _, trace, _, _, _, _ in runs for tag in trace.diagnostic_tags} |
        {check.id.upper() + "_FAILED" for _, _, checks, _, _, _ in runs
         for check in checks if check.outcome == "failed"}
    )

    fallback = rule_based_feedback(problem, passed, final_status, trace_summary, grading_checks)
    fallback["evidence_ids"] = hint_links

    record = Submission(
        student_id=req.student_id,
        problem_id=req.problem_id,
        source_code=req.source_code,
        status=final_status,
        passed=passed,
        compile_output=sandbox_res.compile_output,
        stdout=sandbox_res.stdout,
        stderr=sandbox_res.stderr,
        exit_code=sandbox_res.exit_code,
        timed_out=sandbox_res.timed_out,
        diagnostic_tags_json=json.dumps(diagnostic_tags, ensure_ascii=False),
        trace_summary_json=json.dumps(trace_data, ensure_ascii=False),
        ai_feedback_json=json.dumps(fallback, ensure_ascii=False),
    )
    submission_id = await asyncio.to_thread(store_submission, record)
    linked_ids = {event_id for ids in hint_links.values() for event_id in ids}
    ai_feedback = await generate_ai_feedback(
        problem=problem,
        status=final_status,
        case_id=primary["id"],
        case_title=primary["title"],
        expected_stdout=primary_case.expected_stdout if primary_case else problem.expected_stdout,
        grading_checks=grading_checks,
        fallback=fallback,
        evidence_events=[event for event in trace_data["timeline"] if event["id"] in linked_ids],
    )
    if ai_feedback is not fallback:
        await asyncio.to_thread(update_submission_feedback, submission_id, ai_feedback)

    return {
        "submission_id": submission_id,
        "problem_id": problem.id,
        "status": final_status,
        "passed": passed,
        "exit_code": sandbox_res.exit_code,
        "timed_out": sandbox_res.timed_out,
        "compile_output": sandbox_res.compile_output,
        "stdout": sandbox_res.stdout,
        "stderr": sandbox_res.stderr,
        "trace_summary": trace_data,
        "ai_feedback": ai_feedback,
    }


def store_submission(record: Submission) -> int:
    with SessionLocal() as db:
        db.add(record)
        db.flush()
        submission_id = record.id
        db.commit()
        return submission_id


def update_submission_feedback(submission_id: int, feedback: dict) -> None:
    with SessionLocal() as db:
        record = db.get(Submission, submission_id)
        if record is not None:
            record.ai_feedback_json = json.dumps(feedback, ensure_ascii=False)
            db.commit()


@app.get("/api/submissions/{submission_id}", dependencies=[Depends(require_teacher)])
def get_submission(submission_id: int, db: Session = Depends(get_db)):
    record = db.query(Submission).filter(Submission.id == submission_id).first()
    if not record:
        raise HTTPException(status_code=404, detail="提交记录不存在")
    return {
        "submission_id": record.id,
        "student_id": record.student_id,
        "problem_id": record.problem_id,
        "status": record.status,
        "passed": record.passed,
        "stdout": record.stdout,
        "stderr": record.stderr,
        "trace_summary": json.loads(record.trace_summary_json),
        "ai_feedback": json.loads(record.ai_feedback_json),
        "created_at": record.created_at.isoformat() if record.created_at else None,
    }


@app.get("/api/stats/errors", dependencies=[Depends(require_teacher)])
def get_error_stats(db: Session = Depends(get_db)):
    rows = db.execute(select(Submission.status, Submission.passed, Submission.diagnostic_tags_json)
                      .execution_options(yield_per=250))
    total = passed_cnt = 0
    tag_counter: Counter[str] = Counter()
    status_counter: Counter[str] = Counter()
    for r in rows:
        total += 1
        passed_cnt += int(bool(r.passed))
        status_counter[r.status] += 1
        for tag in json.loads(r.diagnostic_tags_json or "[]"):
            tag_counter[tag] += 1
    return {
        "total_submissions": total,
        "passed_submissions": passed_cnt,
        "pass_rate": round(passed_cnt / total, 4) if total else 0.0,
        "status_distribution": dict(status_counter),
        "top_diagnostic_tags": dict(tag_counter.most_common(10)),
    }


@app.get("/", include_in_schema=False)
def demo_ui():
    return FileResponse(WEB_DIR / "index.html")
