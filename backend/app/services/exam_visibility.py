"""Student question visibility, derived from existing paper/attempt JSON records."""
from __future__ import annotations

import json

from sqlalchemy import func

from app.models.intervention import TeacherClassDashboard


def _data(row) -> dict:
    value = json.loads(row.data_json or "{}")
    return value if isinstance(value, dict) else {}


def protected_question_ids(db, user_id: str, course_id: str, role: str = "student") -> set[str]:
    """Match the exam API's one-finished-attempt-per-paper policy; never cache per student.

    Running snapshots stay protected even when the published paper has since changed.
    A shared question stays protected until all referencing papers have been completed.
    """
    if role in ("teacher", "admin") or not course_id:
        return set()
    rows = db.query(TeacherClassDashboard).filter(
        TeacherClassDashboard.data_type.in_(("exam_paper", "exam_attempt")),
        func.json_extract(TeacherClassDashboard.data_json, "$.courseId") == course_id,
    ).all()
    papers, attempts = [], []
    for row in rows:
        data = _data(row)
        if row.data_type == "exam_paper" and data.get("status") == "published":
            papers.append(data)
        elif row.data_type == "exam_attempt" and data.get("userId") == user_id:
            attempts.append(data)
    completed = {item.get("paperId") for item in attempts if item.get("status") == "finished"}
    protected = set()
    sources = [paper for paper in papers if paper.get("paperId") not in completed]
    sources += [attempt for attempt in attempts if attempt.get("status") == "running"]
    for source in sources:
        for item in source.get("items") or []:
            qid = item.get("sourceQId") if isinstance(item, dict) else None
            if qid:
                protected.add(str(qid))
    return protected


def for_user(db, user, course_id: str) -> set[str]:
    return protected_question_ids(db, user.user_id, course_id, user.role)


def for_tool_context(ctx) -> set[str]:
    # Identity/role come from the authenticated server context, never model arguments.
    from app.agent_st import persistence
    with persistence.SessionLocal() as db:
        return protected_question_ids(db, ctx.user_id, (ctx.extra or {}).get("courseId") or "",
                                      (ctx.extra or {}).get("role") or "student")


def is_protected_hit(hit: dict, protected: set[str]) -> bool:
    qid = str(hit.get("q_id") or (hit.get("extra") or {}).get("q_id") or "")
    if qid:
        return qid in protected
    # Old bank chunks without provenance cannot be shown while any exam is protected.
    return bool(protected) and hit.get("source_type") in ("question_stem", "question_analysis")


def can_read_figure(db, user, course_id: str, url: str) -> bool:
    """An exam image may be displayed by the dedicated running attempt, not before it."""
    from app.models.question import Question
    protected = for_user(db, user, course_id)
    if not protected:
        return True
    protected_images = set()
    for row in db.query(Question).filter(Question.course_id == course_id,
                                         Question.q_id.in_(protected)).all():
        figure = json.loads(row.figure_json or "{}")
        if isinstance(figure, dict):
            protected_images.add(figure.get("imageUrl") or figure.get("image_url"))
    if url not in protected_images:
        return True
    rows = db.query(TeacherClassDashboard).filter(
        TeacherClassDashboard.data_type == "exam_attempt",
        func.json_extract(TeacherClassDashboard.data_json, "$.courseId") == course_id,
        func.json_extract(TeacherClassDashboard.data_json, "$.userId") == user.user_id,
        func.json_extract(TeacherClassDashboard.data_json, "$.status") == "running",
    ).all()
    for row in rows:
        for item in _data(row).get("items") or []:
            figure = (item.get("question") or {}).get("figureJson") or {}
            if (figure.get("imageUrl") or figure.get("image_url")) == url:
                return True
    return False
