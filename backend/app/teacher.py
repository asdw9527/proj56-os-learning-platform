import json
from collections import Counter
from datetime import datetime, timezone
from secrets import compare_digest
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response
from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from .config import settings
from .database import Submission, get_db
from .problems import PROBLEMS


def require_teacher(
    response: Response,
    token: Annotated[str | None, Header(alias="X-Teacher-Token")] = None,
) -> None:
    response.headers["Cache-Control"] = "no-store"
    error_headers = {"Cache-Control": "no-store"}
    expected = settings.teacher_token
    if not expected.strip():
        raise HTTPException(503, "教师入口尚未启用。", headers=error_headers)
    if token is None or not compare_digest(token.encode("utf-8"), expected.encode("utf-8")):
        raise HTTPException(403, "教师口令不正确。", headers=error_headers)


router = APIRouter(prefix="/api/teacher", dependencies=[Depends(require_teacher)])


def _created_at(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.isoformat()


def _problem_title(problem_id: str) -> str:
    problem = PROBLEMS.get(problem_id)
    return problem.title if problem else problem_id


@router.get("/stats")
def stats(db: Session = Depends(get_db)):
    rows = db.execute(
        select(
            Submission.problem_id,
            Submission.status,
            func.count(),
            func.sum(case((Submission.passed.is_(True), 1), else_=0)),
        ).group_by(Submission.problem_id, Submission.status)
    )
    labs = {
        problem.id: {
            "problem_id": problem.id,
            "title": problem.title,
            "total": 0,
            "passed": 0,
        }
        for problem in PROBLEMS.values()
    }
    statuses: Counter[str] = Counter()
    for problem_id, status, total, passed in rows:
        lab = labs.setdefault(problem_id, {
            "problem_id": problem_id,
            "title": _problem_title(problem_id),
            "total": 0,
            "passed": 0,
        })
        lab["total"] += total
        lab["passed"] += passed
        statuses[status] += total

    issues: Counter[str] = Counter()
    tag_rows = db.scalars(
        select(Submission.diagnostic_tags_json)
        .where(Submission.passed.is_not(True))
        .execution_options(yield_per=250)
    )
    for tags_json in tag_rows:
        issues.update(set(json.loads(tags_json or "[]")))

    return {
        "labs": list(labs.values()),
        "statuses": dict(statuses.most_common()),
        "issues": [
            {"id": issue, "count": count} for issue, count in issues.most_common(20)
        ],
    }


@router.get("/submissions")
def submissions(
    db: Session = Depends(get_db),
    problem_id: Annotated[str | None, Query(max_length=64)] = None,
    student_id: Annotated[str | None, Query(max_length=64)] = None,
    status: Annotated[str | None, Query(max_length=32, pattern=r"^[A-Z_]+$")] = None,
    issue: Annotated[str | None, Query(max_length=64, pattern=r"^[A-Z0-9_]+$")] = None,
    limit: Annotated[int, Query(ge=1, le=50)] = 12,
    offset: Annotated[int, Query(ge=0, le=1_000_000)] = 0,
):
    filters = []
    if problem_id is not None:
        filters.append(Submission.problem_id == problem_id)
    if student_id is not None:
        filters.append(Submission.student_id == student_id)
    if status is not None:
        filters.append(Submission.status == status)
    if issue is not None:
        filters.extend([
            Submission.passed.is_not(True),
            Submission.diagnostic_tags_json.contains(f'"{issue}"', autoescape=True),
        ])

    total = db.scalar(select(func.count()).select_from(Submission).where(*filters))
    rows = db.execute(
        select(
            Submission.id,
            Submission.student_id,
            Submission.problem_id,
            Submission.status,
            Submission.diagnostic_tags_json,
            Submission.created_at,
        )
        .where(*filters)
        .order_by(Submission.id.desc())
        .offset(offset)
        .limit(limit)
    )
    return {
        "total": total,
        "offset": offset,
        "limit": limit,
        "items": [
            {
                "submission_id": row.id,
                "student_id": row.student_id,
                "problem_id": row.problem_id,
                "problem_title": _problem_title(row.problem_id),
                "status": row.status,
                "diagnostic_tags": json.loads(row.diagnostic_tags_json or "[]"),
                "created_at": _created_at(row.created_at),
            }
            for row in rows
        ],
    }


@router.get("/submissions/{submission_id}")
def submission_detail(submission_id: int, db: Session = Depends(get_db)):
    row = db.execute(
        select(
            Submission.id,
            Submission.student_id,
            Submission.problem_id,
            Submission.status,
            Submission.passed,
            Submission.stdout,
            Submission.stderr,
            Submission.compile_output,
            Submission.source_code,
            Submission.trace_summary_json,
            Submission.ai_feedback_json,
            Submission.exit_code,
            Submission.timed_out,
            Submission.created_at,
        ).where(Submission.id == submission_id)
    ).one_or_none()
    if row is None:
        raise HTTPException(404, "提交记录不存在。", headers={"Cache-Control": "no-store"})
    return {
        "submission_id": row.id,
        "student_id": row.student_id,
        "problem_id": row.problem_id,
        "problem_title": _problem_title(row.problem_id),
        "status": row.status,
        "passed": row.passed,
        "stdout": row.stdout,
        "stderr": row.stderr,
        "compile_output": row.compile_output,
        "source_code": row.source_code,
        "trace_summary": json.loads(row.trace_summary_json or "{}"),
        "ai_feedback": json.loads(row.ai_feedback_json or "{}"),
        "exit_code": row.exit_code,
        "timed_out": row.timed_out,
        "created_at": _created_at(row.created_at),
    }
