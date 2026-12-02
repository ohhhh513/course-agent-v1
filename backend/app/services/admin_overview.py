"""管理员运行总览。只读现有表和索引，不返回学生个人错题。"""
from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import func
from sqlalchemy.orm import Session

from ..models.alert import Alert
from ..models.course import Course, Resource
from ..models.practice import AnswerRecord
from ..models.question import Question
from ..models.user import User
from ..models.user_course import UserCourse
from ..utils import fmt_dt

IDLE_DAYS = 14
LIST_CAP = 8


def _items(rows: list, cap: int = LIST_CAP) -> dict:
    ids = [row.get("userId") or row.get("courseId") for row in rows]
    return {"total": len(rows), "items": rows[:cap], "ids": ids}


def platform_overview(db: Session) -> dict:
    courses = db.query(Course).order_by(Course.course_id.asc()).all()
    names = {c.course_id: c.name or c.course_id for c in courses}

    published = dict(
        db.query(Question.course_id, func.count(Question.q_id))
        .filter(Question.status == "published")
        .group_by(Question.course_id)
        .all()
    )
    resources = dict(
        db.query(Resource.course_id, func.count(Resource.res_id))
        .group_by(Resource.course_id)
        .all()
    )
    students = dict(
        db.query(UserCourse.course_id, func.count(UserCourse.user_id))
        .filter(UserCourse.role_in_course == "student")
        .group_by(UserCourse.course_id)
        .all()
    )
    last_answer = dict(
        db.query(AnswerRecord.course_id, func.max(AnswerRecord.created_at))
        .group_by(AnswerRecord.course_id)
        .all()
    )
    reds = dict(
        db.query(Alert.course_id, func.count(Alert.alert_id))
        .filter(Alert.level == "red", Alert.status.notin_(("closed", "ignored")))
        .group_by(Alert.course_id)
        .all()
    )

    no_questions = [
        {"courseId": c.course_id, "name": names[c.course_id]}
        for c in courses if int(published.get(c.course_id) or 0) == 0
    ]
    no_resources = [
        {"courseId": c.course_id, "name": names[c.course_id]}
        for c in courses if int(resources.get(c.course_id) or 0) == 0
    ]
    cutoff = datetime.utcnow() - timedelta(days=IDLE_DAYS)
    idle = []
    for c in courses:
        student_count = int(students.get(c.course_id) or 0)
        if student_count <= 0:
            continue
        latest = last_answer.get(c.course_id)
        if latest and latest >= cutoff:
            continue
        idle.append({
            "courseId": c.course_id,
            "name": names[c.course_id],
            "studentCount": student_count,
            "lastAnswerAt": fmt_dt(latest) if latest else "",
        })
    alerts = [
        {"courseId": cid, "name": names.get(cid, cid), "count": int(count)}
        for cid, count in reds.items() if int(count) > 0 and cid in names
    ]
    alerts.sort(key=lambda row: (-row["count"], row["name"]))

    unbound_students = _unbound(db, "student")
    unbound_teachers = _teachers_without_course(db)

    return {
        "unboundStudents": _items(unbound_students),
        "unboundTeachers": _items(unbound_teachers),
        "coursesWithoutQuestions": _items(no_questions),
        "coursesWithoutResources": _items(no_resources),
        "idleCourses": _items(idle),
        "redAlerts": {
            "total": sum(row["count"] for row in alerts),
            "items": alerts[:LIST_CAP],
            "ids": [row["courseId"] for row in alerts],
        },
        "issues": _issues(),
        "idleDays": IDLE_DAYS,
    }


def _unbound(db: Session, role: str) -> list[dict]:
    bound = db.query(UserCourse.user_id).distinct().subquery()
    rows = db.query(User.user_id, User.username, User.name).filter(
        User.role == role,
        ~User.user_id.in_(db.query(bound.c.user_id)),
    ).order_by(User.user_id.asc()).all()
    return [{"userId": uid, "username": username, "name": name} for uid, username, name in rows]


def _teachers_without_course(db: Session) -> list[dict]:
    teaching = db.query(UserCourse.user_id).filter(UserCourse.role_in_course == "teacher").distinct().subquery()
    rows = db.query(User.user_id, User.username, User.name).filter(
        User.role == "teacher",
        ~User.user_id.in_(db.query(teaching.c.user_id)),
    ).order_by(User.user_id.asc()).all()
    return [{"userId": uid, "username": username, "name": name} for uid, username, name in rows]


def _issues() -> list[dict]:
    issues = []
    try:
        from app.agent_st.agent.tools.admin_ops import data_check, kb_status
        checked = data_check(None) or {}
        for item in checked.get("checks") or []:
            if item.get("ok"):
                continue
            issues.append({
                "name": item.get("name") or "数据体检",
                "detail": item.get("detail") or "需要核对",
            })
        kb = kb_status(None, "") or {}
        stale = int(kb.get("staleChunkCount") or 0)
        if stale:
            courses = "、".join(kb.get("needRebuildCourses") or [])
            detail = f"有 {stale} 条切片不是当前索引模型生成的。"
            if courses:
                detail += f"涉及课程 {courses}。"
            issues.append({"name": "知识库索引需要重建", "detail": detail})
    except Exception as exc:
        issues.append({"name": "运行体检未完成", "detail": str(exc)})
    return issues[:LIST_CAP]
