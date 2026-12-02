"""Protect existing learning evidence before an explicit permanent deletion."""
import json

from app.models.practice import AnswerRecord, PracticeSession
from app.models.intervention import TeacherClassDashboard


def reference_reasons(db, question):
    reasons = []
    if db.query(AnswerRecord.id).filter(AnswerRecord.q_id == question.q_id).first():
        reasons.append("已有学生作答记录")
    for (raw,) in db.query(PracticeSession.questions_snapshot).filter(
            PracticeSession.course_id == question.course_id).all():
        if any(item.get("qId") == question.q_id for item in json.loads(raw or "[]")
               if isinstance(item, dict)):
            reasons.append("已有练习会话引用")
            break
    for (raw,) in db.query(TeacherClassDashboard.data_json).filter(
            TeacherClassDashboard.data_type.in_(("exam_paper", "exam_attempt"))).all():
        data = json.loads(raw or "{}")
        if data.get("courseId") == question.course_id and any(
                item.get("sourceQId") == question.q_id for item in data.get("items", [])
                if isinstance(item, dict)):
            reasons.append("已有试卷或考试记录引用")
            break
    return reasons
