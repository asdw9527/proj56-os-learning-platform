from __future__ import annotations

import asyncio
import json
import logging
from contextlib import asynccontextmanager
from time import monotonic
from dataclasses import asdict
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from .admission import Admission
from .diagnostics import enrich_trace
from .ai_tutor import generate_ai_feedback, rule_based_feedback
from .config import settings
from .database import SessionLocal, Submission, get_db, init_db
from .evidence import grading_evidence, hint_evidence, timeline_with_evidence
from .grading import GradingCheck, grade_submission
from .problems import PROBLEMS
from .sandbox_runner import SandboxRunner
from .strace_parser import parse_strace_log
from .teacher import router as teacher_router

logger = logging.getLogger(__name__)
WEB_DIR = Path(__file__).with_name("web")
EXAMPLES_DIR = WEB_DIR.parent / "examples"
EXAMPLES = {
    "thread_mutex_sync": [("thread_race", "共享计数未加锁样例")],
    "mem_safe_alloc": [("mem_bounds_failure", "数组越界样例"), ("mem_overflow", "整数溢出样例"),
                       ("mem_leak", "内存泄漏样例")],
    "ipc_pipe_comm": [("pipe_writer_open", "写端未关闭样例")],
    "thread_lock_order": [("deadlock_opposite_lock_order", "相反锁序样例")],
    "mmap_shared_memory": [("shared_private", "私有映射样例")],
}


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    state = app.state
    state.runner = await asyncio.to_thread(SandboxRunner)
    state.admission = Admission()
    state.jobs = set()
    state.slots = asyncio.Semaphore(settings.sandbox_max_concurrency)
    state.probe_lock = asyncio.Lock()
    state.probe_until = 0.0
    state.reprobe = None
    try:
        await asyncio.to_thread(state.runner.clean_orphans)
        await check_sandbox(state)
        yield
    finally:
        if state.jobs:
            await asyncio.gather(*state.jobs, return_exceptions=True)
        if state.reprobe is not None:
            await state.reprobe
        state.runner.client.close()


app = FastAPI(title="Proj56 - 云原生与 AI 协同操作系统在线学习平台", version="0.2.0", lifespan=lifespan)
app.mount("/assets", StaticFiles(directory=WEB_DIR), name="assets")
app.include_router(teacher_router)


class SubmitRequest(BaseModel):
    student_id: str = Field(default="anonymous", max_length=64)
    problem_id: str
    source_code: str = Field(..., min_length=1, max_length=32000)


@app.get("/health")
def health(db: Session = Depends(get_db)):
    try:
        db.execute(text("SELECT 1"))
    except SQLAlchemyError as exc:
        raise HTTPException(503, "数据库尚未就绪") from exc
    return {"status": "ok", "sandbox_image": settings.sandbox_image}


async def check_sandbox(state) -> None:
    async with state.probe_lock:
        if state.probe_until > monotonic():
            return
        async with state.slots:
            probe, = await asyncio.to_thread(
                state.runner.run_cases, '#include <stdio.h>\nint main(void) { puts("ready"); }', [""]
            )
        trace = parse_strace_log(probe.raw_strace)
        if probe.status != "OK" or probe.stdout.strip() != "ready" or not trace.main_pid:
            raise HTTPException(503, "沙箱编译、执行或轨迹自检失败。")
        state.probe_until = monotonic() + 60


async def reprobe_after_error(state) -> None:
    try:
        await check_sandbox(state)
    except Exception:
        logger.warning("沙箱异常后的就绪自检失败", exc_info=True)


@app.get("/ready")
async def ready(request: Request, db_health: dict = Depends(health)):
    await check_sandbox(request.app.state)
    return {**db_health, "sandbox": "verified"}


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
            "demo_examples": [
                {"id": name, "title": title, "source_code": (EXAMPLES_DIR / f"{name}.c").read_text(encoding="utf-8")}
                for name, title in EXAMPLES.get(p.id, [])
            ],
            "cases": [{"id": case.id, "title": case.title} for case in p.cases],
        }
        for p in PROBLEMS.values()
    ]


def evaluate(req: SubmitRequest, runner: SandboxRunner, on_case) -> tuple[Submission, dict, dict]:
    problem = PROBLEMS[req.problem_id]
    cases = problem.cases or (None,)
    inputs = [case.stdin_data if case else problem.stdin_data for case in cases]
    race_case = next((i for i, case in enumerate(cases)
                      if problem.id == "thread_mutex_sync" and case.id == "single"), None)
    results = runner.run_cases(req.source_code, inputs, check_memory=problem.id == "mem_safe_alloc",
                               race_case=race_case, on_case=on_case)
    runs = []
    for case, result in zip(cases, results):
        trace = parse_strace_log(
            result.raw_strace, timed_out=result.timed_out, exit_code=result.exit_code
        )
        if result.trace_truncated:
            trace.process_lifecycle["tracked"] = False
            if problem.id not in {"thread_mutex_sync", "thread_lock_order"}:
                trace.events.clear()
        diagnostic = enrich_trace(trace, result, problem.id)
        status, checks = grade_submission(problem, result.status, result.stdout, trace, case=case,
                                          heap_api_evidence=result.heap_api_evidence)
        if result.race_check:
            outcomes = {"clean": "passed", "race": "failed", "lock_error": "failed", "unavailable": "unavailable"}
            checks.append(GradingCheck("race_check", "Helgrind 复核数据竞争和锁使用",
                                       outcomes[result.race_check]))
            if result.race_check in {"race", "lock_error"}:
                status = "FAILED"
            elif result.race_check == "unavailable" and status == "PASSED":
                status = "TRACE_ERROR"
        check_links = grading_evidence(trace, checks)
        hint_links = hint_evidence(trace, checks)
        evidence = trace.to_dict()
        evidence["grading_checks"] = [
            {**asdict(check), "evidence_ids": check_links.get(check.id, [])}
            for check in checks
        ]
        evidence["timeline"] = timeline_with_evidence(trace, check_links, hint_links)
        evidence["diagnostic"] = diagnostic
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

    # A failed sandbox needs a reprobe even when an earlier case had wrong output.
    primary_run = (
        next((run for run in runs if run[3]["status"] == "SANDBOX_ERROR"), None)
        or next((run for run in runs if run[0].race_check in {"race", "lock_error"}), None)
        or next((run for run in runs if run[3]["status"] != "PASSED"), runs[0])
    )
    sandbox_res, trace_summary, grading_checks, primary, primary_case, hint_links = primary_run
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

    diagnostic = trace_data["diagnostic"]
    fallback = rule_based_feedback(problem, passed, final_status, trace_summary, grading_checks,
                                   diagnostic=diagnostic)
    fallback["evidence_ids"] = hint_links

    pending = bool(settings.llm_api_key) and final_status not in {"PASSED", "SANDBOX_ERROR", "TRACE_ERROR"}
    if not pending:
        skipped = final_status in {"PASSED", "SANDBOX_ERROR", "TRACE_ERROR"}
        fallback["ai_status"] = "skipped" if skipped else "fallback"
        fallback["ai_fallback_reason"] = "not_requested" if skipped else "missing_config"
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
    model_args = {}
    if pending:
        linked_ids = {event_id for ids in hint_links.values() for event_id in ids}
        model_args = dict(
            problem=problem, status=final_status, case_id=primary["id"], case_title=primary["title"],
            expected_stdout=primary_case.expected_stdout if primary_case else problem.expected_stdout,
            grading_checks=grading_checks, fallback=fallback, diagnostic=diagnostic,
            evidence_events=[event for event in trace_data["timeline"] if event["id"] in linked_ids],
        )
    data = {
        "problem_id": problem.id, "status": final_status, "passed": passed,
        "exit_code": sandbox_res.exit_code, "timed_out": sandbox_res.timed_out,
        "compile_output": sandbox_res.compile_output, "stdout": sandbox_res.stdout,
        "stderr": sandbox_res.stderr, "trace_summary": trace_data, "ai_feedback": fallback,
    }
    return record, data, model_args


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


async def run_job(state, req: SubmitRequest, events: asyncio.Queue) -> None:
    loop = asyncio.get_running_loop()
    total = len(PROBLEMS[req.problem_id].cases) or 1

    def on_case(index: int) -> None:
        loop.call_soon_threadsafe(events.put_nowait, {
            "type": "progress", "stage": "running", "case_index": index, "case_total": total,
        })

    try:
        events.put_nowait({"type": "progress", "stage": "queued"})
        async with state.slots:
            events.put_nowait({"type": "progress", "stage": "compiling"})
            record, data, model_args = await asyncio.to_thread(evaluate, req, state.runner, on_case)
        if data["status"] == "SANDBOX_ERROR":
            state.probe_until = 0.0
            if state.reprobe is None or state.reprobe.done():
                state.reprobe = asyncio.create_task(reprobe_after_error(state))
        data["submission_id"] = await asyncio.to_thread(store_submission, record)
        events.put_nowait({"type": "result", "data": data, "feedback_pending": bool(model_args)})
        if model_args:
            try:
                feedback = await generate_ai_feedback(**model_args)
                await asyncio.to_thread(update_submission_feedback, data["submission_id"], feedback)
            except Exception:
                logger.exception("追加教学提示失败，保留已保存的规则提示")
                feedback = {**data["ai_feedback"], "ai_status": "fallback",
                            "ai_fallback_reason": "feedback_unavailable"}
            events.put_nowait({"type": "feedback", "ai_feedback": feedback})
    except Exception:
        logger.exception("评测任务失败")
        events.put_nowait({"type": "error", "detail": "评测服务异常，请联系教师检查后台记录。"})
    finally:
        state.admission.release()
        events.put_nowait(None)


def start_job(request: Request, req: SubmitRequest) -> asyncio.Queue:
    if req.problem_id not in PROBLEMS:
        raise HTTPException(404, "未找到实验题目。")
    if "\x00" in req.source_code or "\x00" in req.student_id:
        raise HTTPException(422, "请使用有效的文本编码。")
    state = request.app.state
    req.student_id = req.student_id.strip() or "anonymous"
    state.admission.accept(request.client.host if request.client else "local", req.student_id)
    # The producer owns the admission slot until the containers are gone, even
    # when a browser disconnects. Each job sends at most one progress event per case.
    events = asyncio.Queue()
    job = asyncio.create_task(run_job(state, req, events))
    state.jobs.add(job)
    job.add_done_callback(state.jobs.discard)
    return events


@app.post("/api/submissions/stream")
async def stream_submission(request: Request, req: SubmitRequest):
    events = start_job(request, req)

    async def lines():
        while (event := await events.get()) is not None:
            yield json.dumps(event, ensure_ascii=False) + "\n"

    return StreamingResponse(lines(), media_type="application/x-ndjson",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


@app.post("/api/submissions")
async def create_submission(request: Request, req: SubmitRequest):
    """Non-streaming clients receive a single JSON document with final feedback."""
    events = start_job(request, req)
    result = None
    while (event := await events.get()) is not None:
        if event["type"] == "result":
            result = event["data"]
        elif event["type"] == "feedback":
            result["ai_feedback"] = event["ai_feedback"]
        elif event["type"] == "error" and result is None:
            raise HTTPException(503, event["detail"])
    return result


@app.get("/", include_in_schema=False)
def demo_ui():
    return FileResponse(WEB_DIR / "index.html")
