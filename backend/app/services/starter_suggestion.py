"""新对话输入框里的一句灰色草稿。

只根据已经发生的学习行为选一件事，再用提问习惯决定写法。
不返回次数、正确率，也不把习惯说出来。
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta

from sqlalchemy.orm import Session

from ..models.ai import ChatMessage, ChatSession
from ..models.alert import Alert
from ..models.course import Resource, ResourceProgress
from ..models.graph import GraphNode, KpDetail
from ..models.practice import AnswerRecord, PracticeSession
from .learner_portrait import load_portrait, view_for

logger = logging.getLogger(__name__)

_EXPLAIN = {"concept", "procedure", "mastery"}
_DRILL = {"question_item", "practice"}
_REPEAT_MISS = 6


def fitted_habit(habit: str, followup: int = 0, wrong_hits: int = 0, all_wrong: bool = False) -> str:
    """问法决定建议形式。连续做错很多时，不再把继续刷题当作第一步。"""
    habit = habit or ""
    if habit in _EXPLAIN or habit in ("compare", "resource"):
        if followup >= 3 and habit in _EXPLAIN:
            return "concept"
        return habit
    if all_wrong and wrong_hits >= _REPEAT_MISS:
        return "concept"
    return habit


def alert_phrase(
    name: str, prereq: str = "", habit: str = "", wrong_hits: int = 0,
    all_wrong: bool = False, followup: int = 0,
) -> dict:
    """预警卡片上的一句建议。问法和这次的对错一起决定写法，不写固定题量。"""
    name = (name or "").strip()
    prereq = (prereq or "").strip()
    if not name:
        return {"type": "practice", "text": "", "kpName": ""}
    habit = fitted_habit(habit, followup, wrong_hits, all_wrong)
    target = prereq or name
    if habit in _EXPLAIN or habit == "compare":
        if prereq and habit == "procedure":
            text = f"「{name}」先别刷题。先把前置「{prereq}」的做法一步步写清楚。"
        elif prereq and habit == "compare":
            text = f"「{name}」先别刷题。先比较前置「{prereq}」和「{name}」差在哪里。"
        elif prereq and habit == "mastery":
            text = f"「{name}」先别刷题。先说明前置「{prereq}」为什么会影响它。"
        elif prereq:
            text = f"「{name}」先别刷题。先把前置「{prereq}」的定义，以及它怎么影响「{name}」，一次讲清楚。"
        elif habit == "procedure":
            text = f"先把「{name}」的做法按步骤写清楚，再做题。"
        elif habit == "compare":
            text = f"先说说「{name}」和相近概念差在哪里，再做题。"
        elif habit == "mastery":
            text = f"先说明「{name}」最近错在哪一类，再做题。"
        else:
            text = f"先把「{name}」的定义、原因和易错步骤一次讲清楚，再做题。"
        return {"type": "explain", "text": text, "kpName": target}
    if habit == "resource":
        if prereq:
            text = f"「{name}」先别刷题。先看前置「{prereq}」的材料，再回来做「{name}」。"
        else:
            text = f"先看「{name}」的材料，把刚做错的地方对上，再做题。"
        return {"type": "resource", "text": text, "kpName": target}
    if prereq:
        text = f"「{name}」先别在这里刷题。先做前置「{prereq}」里同类的题。"
    elif all_wrong and wrong_hits > 0:
        text = f"「{name}」最近 {wrong_hits} 道都没做对，先订正刚做错的几道，不必凑固定题量。"
    else:
        text = f"先订正「{name}」里最近做错的题，不必凑固定题量。"
    return {"type": "practice", "text": text, "kpName": target}


def alert_advice(db, user_id: str, course_id: str, kp_id: str, kp_name: str, accuracy: dict | None = None) -> dict:
    """结合这名学生的前置差距和提问习惯，给出这条预警的建议。"""
    from .learner_portrait import load_portrait, view_for
    from .scoring import quiz_accuracy_by_kp

    view = view_for(load_portrait(db, user_id), course_id)
    habit = str(view.get("habitId") or "")
    followup = int(view.get("followup") or 0)
    if accuracy is None:
        accuracy = quiz_accuracy_by_kp(db, user_id, course_id=course_id)
    prereq_id = _blocking_prereq(db, course_id, kp_id, accuracy)
    prereq_name = _name(db, course_id, prereq_id)
    hit = accuracy.get(kp_id)
    wrong_hits = int(hit[1]) if hit else 0
    all_wrong = bool(hit) and float(hit[0]) == 0
    advice = alert_phrase(kp_name, prereq_name, habit, wrong_hits, all_wrong, followup)
    advice["kpId"] = prereq_id or kp_id
    if not advice.get("kpName"):
        advice["kpName"] = prereq_name or kp_name
    return advice


def phrase(kind: str, name: str, habit: str = "", prereq: str = "") -> str:
    """把一件具体的事写成学生可以直接发出去的话。"""
    name = (name or "").strip()
    prereq = (prereq or "").strip()
    if not name:
        return ""
    habit = habit if habit in _EXPLAIN or habit in _DRILL or habit in ("compare", "resource") else ""
    if kind == "continue":
        return _continue(name, habit)
    if kind == "practice":
        return _practice(name, habit)
    if kind == "wrong":
        return _wrong(name, prereq, habit)
    if kind == "resource":
        return _resource(name, habit)
    if kind == "alert":
        return _alert(name, habit)
    return ""


def _continue(name: str, habit: str) -> str:
    if habit in _EXPLAIN:
        return f"请接着把「{name}」的定义、原因和步骤一次讲清楚"
    if habit == "compare":
        return f"请接着说说「{name}」和相近概念差在哪里"
    if habit in _DRILL:
        return f"我想继续练「{name}」，从我还没做对的地方开始"
    if habit == "resource":
        return f"我想继续看「{name}」该用的材料，并确认关键步骤"
    return f"我想继续弄清「{name}」"


def _practice(name: str, habit: str) -> str:
    if habit in _EXPLAIN:
        return f"我有一套「{name}」没做完，把剩下的步骤讲完"
    if habit == "compare":
        return f"我有一套「{name}」没做完，先说说它和相近概念差在哪里"
    if habit in _DRILL:
        return f"我想把「{name}」没做完的题继续练"
    if habit == "resource":
        return f"我有一套「{name}」没做完，先告诉我该看哪段材料再做剩下的题"
    return f"我想把没做完的「{name}」继续下去"


def _wrong(name: str, prereq: str, habit: str) -> str:
    if prereq:
        if habit == "concept":
            return f"我在「{name}」上做错了，请把「{prereq}」的定义，以及它怎么影响「{name}」，一次讲清楚"
        if habit == "procedure":
            return f"我在「{name}」上做错了，请把「{prereq}」的做法一步步写出来"
        if habit == "compare":
            return f"我在「{name}」上做错了，请比较「{prereq}」和「{name}」差在哪里"
        if habit in _DRILL:
            return f"我在「{name}」上做错了，先带我练「{prereq}」里同类的题"
        if habit == "resource":
            return f"我在「{name}」上做错了，先告诉我「{prereq}」该看哪份材料"
        if habit == "mastery":
            return f"我在「{name}」上做错了，先说明「{prereq}」为什么会影响「{name}」"
        return f"我在「{name}」上做错了，先处理「{prereq}」"
    if habit == "concept":
        return f"我刚做错了「{name}」，把定义、原因和易错步骤一次讲清楚"
    if habit == "procedure":
        return f"我刚做错了「{name}」，把做法按步骤写出来"
    if habit == "compare":
        return f"我刚做错了「{name}」，说说它和相近概念差在哪里"
    if habit in _DRILL:
        return f"我刚做错了「{name}」，用一道同类题带我做一遍"
    if habit == "resource":
        return f"我刚做错了「{name}」，告诉我该看哪份材料"
    if habit == "mastery":
        return f"我刚做错了「{name}」，说明这题错在哪"
    return f"我刚做错了「{name}」，帮我看看错在哪"


def _resource(name: str, habit: str) -> str:
    if habit in _EXPLAIN:
        return f"「{name}」的材料我看过了，请把定义和关键步骤讲清楚，我再确认会不会做"
    if habit == "compare":
        return f"「{name}」的材料我看过了，说说它和相近概念差在哪里，我再确认会不会做"
    if habit in _DRILL:
        return f"「{name}」的材料我看过了，带我做一道题确认会不会"
    if habit == "resource":
        return f"「{name}」我看了材料但还没做题，告诉我接下来该看哪一段再动手"
    return f"「{name}」的材料我看过了，但还没做题，帮我确认会不会做"


def _alert(name: str, habit: str) -> str:
    if habit in ("concept", "procedure"):
        return f"请把「{name}」的定义、原因和步骤一次讲清楚"
    if habit == "compare":
        return f"请说说「{name}」和相近概念差在哪里"
    if habit in _DRILL:
        return f"我想练「{name}」，先从容易错的题讲起"
    if habit == "resource":
        return f"我想看「{name}」该用的材料，并知道先看哪一段"
    if habit == "mastery":
        return f"请说明「{name}」现在卡在哪里"
    return f"我想弄清「{name}」"


def suggestion_text(db: Session, user_id: str, course_id: str) -> str:
    try:
        view = view_for(load_portrait(db, user_id), course_id)
        situation = (
            _open_topic(db, user_id, course_id)
            or _unfinished_practice(db, user_id, course_id)
            or _recent_wrong(db, user_id, course_id)
            or _resource_gap(db, user_id, course_id)
            or _open_alert(db, user_id, course_id)
        )
        if not situation:
            return ""
        wrong_hits, all_wrong = _kp_result(db, user_id, course_id, str(situation.get("kpId") or ""))
        habit = fitted_habit(
            str(view.get("habitId") or ""), int(view.get("followup") or 0), wrong_hits, all_wrong,
        )
        return phrase(situation["kind"], situation.get("name") or "", habit, situation.get("prereq") or "")
    except Exception:
        logger.warning("起始建议生成失败", exc_info=True)
        return ""


def _kp_result(db: Session, user_id: str, course_id: str, kp_id: str) -> tuple[int, bool]:
    if not kp_id:
        return 0, False
    from .scoring import quiz_accuracy_by_kp

    hit = quiz_accuracy_by_kp(db, user_id, course_id=course_id).get(kp_id)
    if not hit:
        return 0, False
    return int(hit[1]), float(hit[0]) == 0


def _name(db: Session, course_id: str, kp_id: str) -> str:
    if not kp_id:
        return ""
    row = db.query(GraphNode.name).filter(
        GraphNode.id == kp_id,
        GraphNode.course_id == course_id,
        GraphNode.graph_type == "knowledge",
    ).first()
    return (row[0] if row and row[0] else "").strip()


def _correct_after(db: Session, user_id: str, course_id: str, kp_id: str, moment) -> bool:
    if moment is None:
        return False
    row = db.query(AnswerRecord.id).filter(
        AnswerRecord.user_id == user_id,
        AnswerRecord.course_id == course_id,
        AnswerRecord.kp_id == kp_id,
        AnswerRecord.is_correct == 1,
        AnswerRecord.created_at > moment,
    ).first()
    return row is not None


def _open_topic(db: Session, user_id: str, course_id: str) -> dict | None:
    rows = (
        db.query(ChatMessage.tool_log, ChatMessage.created_at)
        .join(ChatSession, ChatSession.session_id == ChatMessage.session_id)
        .filter(
            ChatSession.user_id == user_id,
            ChatSession.course_id == course_id,
            ChatSession.flow_id == "explain",
            ChatMessage.role == "ai",
        )
        .order_by(ChatMessage.id.desc())
        .limit(12)
        .all()
    )
    for raw, created_at in rows:
        kp_id = _kp_from_log(course_id, raw)
        name = _name(db, course_id, kp_id)
        if not name:
            continue
        if _correct_after(db, user_id, course_id, kp_id, created_at):
            return None
        return {"kind": "continue", "name": name}
    return None


def _kp_from_log(course_id: str, raw: str) -> str:
    try:
        logged = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return ""
    if not isinstance(logged, list):
        return ""
    from app.agent_st.rag.topic import resolve_topic

    for item in logged:
        if not isinstance(item, dict) or item.get("name") != "resolve_topic":
            continue
        if item.get("kind") not in (None, "tool"):
            continue
        args = item.get("args") or {}
        try:
            located = resolve_topic(
                course_id=course_id,
                text=str(args.get("text") or ""),
                kp_id=str(args.get("kp_id") or "") or None,
                q_id=str(args.get("q_id") or "") or None,
            ) or {}
        except Exception:
            logger.warning("起始建议定位上次话题失败", exc_info=True)
            return ""
        if located.get("uncertain") and not located.get("kp_id"):
            continue
        kp_id = str(located.get("kp_id") or "").strip()
        if kp_id:
            return kp_id
    return ""


def _unfinished_practice(db: Session, user_id: str, course_id: str) -> dict | None:
    cutoff = datetime.utcnow() - timedelta(days=1)
    session = (
        db.query(PracticeSession)
        .filter(
            PracticeSession.user_id == user_id,
            PracticeSession.course_id == course_id,
            PracticeSession.status == "running",
            PracticeSession.created_at < cutoff,
        )
        .order_by(PracticeSession.created_at.desc())
        .first()
    )
    if session is None:
        return None
    answer = (
        db.query(AnswerRecord.kp_id)
        .filter(AnswerRecord.session_id == session.session_id, AnswerRecord.kp_id != "")
        .order_by(AnswerRecord.id.desc())
        .first()
    )
    if answer is None:
        return None
    name = _name(db, course_id, answer[0])
    return {"kind": "practice", "name": name} if name else None


def _recent_wrong(db: Session, user_id: str, course_id: str) -> dict | None:
    from .scoring import quiz_accuracy_by_kp

    row = (
        db.query(AnswerRecord)
        .filter(
            AnswerRecord.user_id == user_id,
            AnswerRecord.course_id == course_id,
            AnswerRecord.is_correct == 0,
            AnswerRecord.kp_id != "",
        )
        .order_by(AnswerRecord.created_at.desc(), AnswerRecord.id.desc())
        .first()
    )
    if row is None or _correct_after(db, user_id, course_id, row.kp_id, row.created_at):
        return None
    name = _name(db, course_id, row.kp_id)
    if not name:
        return None
    prereq_id = _weaker_prereq(db, user_id, course_id, row.kp_id, quiz_accuracy_by_kp(db, user_id, course_id=course_id))
    return {"kind": "wrong", "name": name, "prereq": _name(db, course_id, prereq_id), "kpId": row.kp_id}


def _blocking_prereq(db: Session, course_id: str, kp_id: str, accuracy: dict) -> str:
    """预警建议用：直接前置里同样没达标的，取得分最低的一个。"""
    detail = db.query(KpDetail).filter(
        KpDetail.kp_id == kp_id,
        KpDetail.course_id == course_id,
    ).first()
    if detail is None:
        return ""
    try:
        pres = json.loads(detail.pre_kp or "[]")
    except (TypeError, ValueError):
        return ""
    blocking: list[tuple[float, str]] = []
    for item in pres:
        pid = str(item).strip()
        hit = accuracy.get(pid)
        if not hit:
            continue
        rate, hits = hit
        if hits < 2 or rate >= 60:
            continue
        blocking.append((rate, pid))
    if not blocking:
        return ""
    blocking.sort()
    return blocking[0][1]


def _weaker_prereq(db: Session, user_id: str, course_id: str, kp_id: str, accuracy: dict) -> str:
    detail = db.query(KpDetail).filter(
        KpDetail.kp_id == kp_id,
        KpDetail.course_id == course_id,
    ).first()
    if detail is None:
        return ""
    try:
        pres = json.loads(detail.pre_kp or "[]")
    except (TypeError, ValueError):
        return ""
    current = accuracy.get(kp_id)
    current_rate = current[0] if current else None
    weaker: list[tuple[float, str]] = []
    for item in pres:
        pid = str(item).strip()
        hit = accuracy.get(pid)
        if not hit:
            continue
        rate, hits = hit
        if hits < 2 or rate >= 60:
            continue
        if current_rate is not None and rate >= current_rate:
            continue
        weaker.append((rate, pid))
    if not weaker:
        return ""
    weaker.sort()
    return weaker[0][1]


def _resource_gap(db: Session, user_id: str, course_id: str) -> dict | None:
    from .scoring import quiz_accuracy_by_kp

    accuracy = quiz_accuracy_by_kp(db, user_id, course_id=course_id)
    rows = (
        db.query(Resource.kp_id, ResourceProgress.updated_at)
        .join(ResourceProgress, ResourceProgress.res_id == Resource.res_id)
        .filter(
            Resource.course_id == course_id,
            ResourceProgress.user_id == user_id,
            ResourceProgress.progress >= 80,
            Resource.kp_id != "",
            Resource.type != "quiz",
        )
        .order_by(ResourceProgress.updated_at.desc())
        .limit(8)
        .all()
    )
    for kp_id, _updated in rows:
        if accuracy.get(kp_id):
            continue
        name = _name(db, course_id, kp_id)
        if name:
            return {"kind": "resource", "name": name}
    return None


def _open_alert(db: Session, user_id: str, course_id: str) -> dict | None:
    row = (
        db.query(Alert.kp_name, Alert.kp_id, Alert.level)
        .filter(
            Alert.user_id == user_id,
            Alert.course_id == course_id,
            Alert.level.in_(("red", "yellow")),
            Alert.status.notin_(("closed", "ignored")),
        )
        .order_by((Alert.level == "red").desc(), Alert.created_at.desc())
        .first()
    )
    if row is None:
        return None
    name = (row[0] or "").strip() or _name(db, course_id, row[1])
    return {"kind": "alert", "name": name, "kpId": row[1] or ""} if name else None
