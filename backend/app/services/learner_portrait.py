"""跨科目提问习惯。

只累计问法次数，不保存学生原话。同一类问法满 3 次后，才用来决定讲解形式。
记录放在 teacher_class_data 已有的 JSON 列里，data_type 为 learner_ask_portrait。
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta

from sqlalchemy.orm import Session

from ..models.intervention import TeacherClassDashboard

logger = logging.getLogger(__name__)

DATA_TYPE = "learner_ask_portrait"
MIN_EVIDENCE = 3
FOLLOWUP_WINDOW = timedelta(minutes=30)

INTENTS = (
    "concept",
    "procedure",
    "compare",
    "question_item",
    "mastery",
    "practice",
    "resource",
)

LABELS = {
    "concept": "问概念",
    "procedure": "问做法",
    "compare": "问比较",
    "question_item": "问一道题",
    "mastery": "问学情",
    "practice": "直接要练",
    "resource": "直接要资料",
}

FORMS = {
    "concept": "先给定义和原因，再给一个短例子。",
    "procedure": "先写必要步骤。",
    "compare": "先说差别。",
    "question_item": "能对上题目或学生自己的作答时，先对着这道题讲，概念只留一句。",
    "practice": "知识只留一句，然后给练习入口。",
    "resource": "知识只留一句，然后给资料入口。",
    "mastery": "先回答这一轮问的学情；这一轮是在问知识时，仍先答知识本身。",
}

NEXT = {
    "concept": "若需要下一步，把例子或原因补全，不要先推练习。",
    "procedure": "若需要下一步，把必要步骤补全。",
    "compare": "若需要下一步，把差别说完。",
    "question_item": "若需要下一步，给练习入口。",
    "practice": "若需要下一步，给练习入口。",
    "resource": "若需要下一步，给资料入口。",
    "mastery": "若需要下一步，先把学情说清；这一轮是在问知识时不要改去报学情。",
}

_FOLLOWUP_FORM = "第一次就把必要步骤和一个短例子说完整。"
_FOLLOWUP_NEXT = "若需要下一步，把例子或步骤补全，不要先推练习。"

_SKILL_INTENT = {
    "wrong_review": "question_item",
    "mastery": "mastery",
    "practice": "practice",
    "resource": "resource",
}
_GUIDE_TOOLS = {"get_system_guide", "prepare_ui_action", "offer_choices", "suggest_action"}
_COMPARE_MARKERS = ("区别", "对比", "不同", "相同点", "比较")
_PROCEDURE_MARKERS = ("怎么做", "如何实现", "步骤", "过程", "怎么实现")
_CONCEPT_MARKERS = ("是什么", "什么是", "为什么", "含义", "定义")


def tool_names(tool_log) -> list[str]:
    names = []
    for item in tool_log or []:
        if not isinstance(item, dict):
            continue
        if item.get("kind") not in (None, "tool"):
            continue
        name = str(item.get("name") or "").strip()
        if name:
            names.append(name)
    return names


def classify(skill_id: str, names: list[str], message: str, kp_ids: list[str]) -> str | None:
    """把一轮提问归成问法。系统操作和无法判断的轮次返回 None。"""
    skill = str(skill_id or "").strip()
    if skill in _SKILL_INTENT:
        return _SKILL_INTENT[skill]
    used = set(names or [])
    if "my_last_attempt" in used or "get_question" in used:
        return "question_item"
    if used & {"my_alerts", "explain_metric", "weak_ranking"}:
        return "mastery"
    if used and used <= _GUIDE_TOOLS:
        return None
    text = str(message or "")
    ids = [str(item).strip() for item in (kp_ids or []) if str(item).strip()]
    if len(ids) > 1 or any(marker in text for marker in _COMPARE_MARKERS):
        return "compare"
    if any(marker in text for marker in _PROCEDURE_MARKERS):
        return "procedure"
    if "resolve_topic" in used or "retrieve_chunks" in used or any(marker in text for marker in _CONCEPT_MARKERS):
        return "concept"
    return None


def empty_portrait(user_id: str) -> dict:
    return {
        "version": 1,
        "userId": user_id,
        "asks": {key: 0 for key in INTENTS},
        "followup": 0,
        "byCourse": {},
        "lastAsk": {},
        "updatedAt": "",
    }


def _bucket() -> dict:
    data = {key: 0 for key in INTENTS}
    data["followup"] = 0
    return data


def apply_ask(
    portrait: dict,
    *,
    user_id: str,
    course_id: str,
    intent: str,
    kp_id: str,
    now: datetime,
) -> tuple[dict, bool]:
    """累加一次问法。30 分钟内再次问到同一个知识点时，另计一次「会追问」。"""
    data = empty_portrait(user_id)
    if isinstance(portrait, dict):
        data["asks"].update({key: int(portrait.get("asks", {}).get(key) or 0) for key in INTENTS})
        data["followup"] = int(portrait.get("followup") or 0)
        data["byCourse"] = {
            str(cid): dict(bucket) for cid, bucket in (portrait.get("byCourse") or {}).items()
            if isinstance(bucket, dict)
        }
        data["lastAsk"] = {
            str(cid): dict(item) for cid, item in (portrait.get("lastAsk") or {}).items()
            if isinstance(item, dict)
        }
    if intent not in INTENTS:
        return data, False
    data["asks"][intent] = int(data["asks"].get(intent) or 0) + 1
    course = data["byCourse"].setdefault(course_id, _bucket())
    for key in INTENTS:
        course.setdefault(key, 0)
    course.setdefault("followup", 0)
    course[intent] = int(course.get(intent) or 0) + 1

    followup = False
    last = data["lastAsk"].get(course_id) or {}
    if kp_id and last.get("kpId") == kp_id and last.get("at"):
        try:
            previous = datetime.fromisoformat(str(last["at"]))
            followup = timedelta(0) <= now - previous <= FOLLOWUP_WINDOW
        except ValueError:
            followup = False
    if followup:
        data["followup"] = int(data["followup"] or 0) + 1
        course["followup"] = int(course.get("followup") or 0) + 1
    if kp_id:
        data["lastAsk"][course_id] = {"kpId": kp_id, "at": now.isoformat(timespec="seconds")}
    data["updatedAt"] = now.isoformat(timespec="seconds")
    return data, followup


def _counts(bucket: dict | None) -> dict[str, int]:
    source = bucket or {}
    return {key: int(source.get(key) or 0) for key in INTENTS}


def _peak(counts: dict[str, int]) -> tuple[str, int]:
    best = INTENTS[0]
    for key in INTENTS:
        if counts.get(key, 0) > counts.get(best, 0):
            best = key
    return best, counts.get(best, 0)


def _items(counts: dict[str, int], followup: int) -> list[dict]:
    rows = [
        {"id": key, "label": LABELS[key], "count": counts[key]}
        for key in INTENTS if counts.get(key, 0) > 0
    ]
    rows.sort(key=lambda row: (-row["count"], INTENTS.index(row["id"])))
    if followup > 0:
        rows.append({"id": "followup", "label": "会追问", "count": followup})
    return rows


def view_for(portrait: dict | None, course_id: str) -> dict:
    """给提示词用的内部摘要。不写给学生看，也不含原话。"""
    data = portrait if isinstance(portrait, dict) else empty_portrait("")
    course_counts = _counts((data.get("byCourse") or {}).get(course_id))
    cross_counts = _counts(data.get("asks"))
    course_follow = int(((data.get("byCourse") or {}).get(course_id) or {}).get("followup") or 0)
    cross_follow = int(data.get("followup") or 0)
    course_peak, course_n = _peak(course_counts)
    cross_peak, cross_n = _peak(cross_counts)
    course_ready = course_n >= MIN_EVIDENCE
    cross_ready = cross_n >= MIN_EVIDENCE

    if course_ready:
        scope, peak, peak_n = "course", course_peak, course_n
        shown, shown_follow = course_counts, course_follow
        lead = f"在这门课里，你更常{LABELS[peak]}。"
    elif cross_ready:
        scope, peak, peak_n = "cross", cross_peak, cross_n
        shown, shown_follow = cross_counts, cross_follow
        lead = f"这门课还看不出稳定问法。按其他课程里的提问，你更常{LABELS[peak]}。"
    elif any(course_counts.values()):
        scope, peak, peak_n = "none", "", 0
        shown, shown_follow = course_counts, course_follow
        lead = "还看不出稳定的提问习惯。下面是这门课已经记下的次数。"
    elif any(cross_counts.values()):
        scope, peak, peak_n = "none", "", 0
        shown, shown_follow = cross_counts, cross_follow
        lead = "这门课还没有提问记录。下面是其他课程已经记下的次数。"
    else:
        scope, peak, peak_n = "none", "", 0
        shown, shown_follow = course_counts, 0
        lead = "还没有记下提问习惯。问过概念、题目或练习之后，这里会按问法累计；同一类满 3 次后，助手才按这个习惯调整讲解形式。"

    return {
        "scope": scope,
        "lead": lead,
        "usesOtherCourses": scope == "cross" or (scope == "none" and not any(course_counts.values()) and any(cross_counts.values())),
        "habit": LABELS.get(peak, ""),
        "habitId": peak if scope in ("course", "cross") else "",
        "habitCount": peak_n,
        "form": FORMS.get(peak, ""),
        "next": NEXT.get(peak, ""),
        "followup": shown_follow if scope != "none" or any(shown.values()) or shown_follow else 0,
        "items": _items(shown, shown_follow if any(shown.values()) or shown_follow else 0),
    }


def prompt_line(view: dict) -> str:
    """证据足够时才写入系统提示。只含讲解形式和下一步，不含次数。"""
    if not view or view.get("scope") not in ("course", "cross"):
        return ""
    form = str(view.get("form") or "")
    nxt = str(view.get("next") or "")
    if int(view.get("followup") or 0) >= MIN_EVIDENCE:
        form = f"{form}{_FOLLOWUP_FORM}"
        nxt = _FOLLOWUP_NEXT
    return (
        "内部偏好，只用于这一轮的写法，不要向学生复述："
        "先回答这一轮真正问的事。"
        f"讲解：{form}"
        f"下一步：{nxt}只有本来就要给建议时才给一个入口，要点了才走。"
        "知识点只用本课的。回答里不要出现偏好、习惯、次数或统计。"
    )


def _loads(raw: str | None) -> dict:
    try:
        value = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _row(db: Session, user_id: str):
    return db.query(TeacherClassDashboard).filter(
        TeacherClassDashboard.data_type == DATA_TYPE,
        TeacherClassDashboard.class_id.is_(None),
        TeacherClassDashboard.data_key == user_id,
    ).order_by(TeacherClassDashboard.id.desc()).first()


def load_portrait(db: Session, user_id: str) -> dict:
    row = _row(db, user_id)
    data = _loads(row.data_json) if row else {}
    if data.get("userId") != user_id:
        return empty_portrait(user_id)
    return data


def portrait_view(db: Session, user_id: str, course_id: str) -> dict:
    return view_for(load_portrait(db, user_id), course_id)


def prompt_hint(user_id: str, course_id: str) -> str:
    if not user_id or not course_id:
        return ""
    from ..database import SessionLocal

    db = SessionLocal()
    try:
        return prompt_line(portrait_view(db, user_id, course_id))
    except Exception:
        logger.warning("读取提问习惯失败", exc_info=True)
        return ""
    finally:
        db.close()


def remember_turn(ctx) -> None:
    """学生讲解轮结束时累计问法。失败不影响回答。"""
    try:
        _remember(ctx)
    except Exception:
        logger.warning("提问习惯未写入", exc_info=True)


def _remember(ctx) -> None:
    extra = getattr(ctx, "extra", None) or {}
    if str(extra.get("role") or "") != "student":
        return
    if str(getattr(ctx, "flow_id", "") or "") != "explain":
        return
    if extra.get("_skillTrial"):
        return
    turn = getattr(ctx, "turn", None) or {}
    if turn.get("out_of_scope"):
        return
    topic = turn.get("topic") or {}
    kp_ids = [str(item) for item in (topic.get("kp_ids") or []) if str(item).strip()]
    kp_id = str(topic.get("kp_id") or (kp_ids[0] if kp_ids else "")).strip()
    intent = classify(
        str(extra.get("skillId") or ""),
        tool_names(getattr(ctx, "tool_log", None)),
        str(extra.get("message") or ""),
        kp_ids,
    )
    if not intent:
        return
    user_id = str(getattr(ctx, "user_id", "") or "").strip()
    course_id = str(extra.get("courseId") or "").strip()
    if not user_id or not course_id:
        return
    from ..database import SessionLocal

    db = SessionLocal()
    try:
        row = _row(db, user_id)
        current = _loads(row.data_json) if row else empty_portrait(user_id)
        if current.get("userId") not in ("", user_id):
            current = empty_portrait(user_id)
        updated, followup = apply_ask(
            current,
            user_id=user_id,
            course_id=course_id,
            intent=intent,
            kp_id=kp_id,
            now=datetime.utcnow(),
        )
        payload = json.dumps(updated, ensure_ascii=False)
        if row is None:
            db.add(TeacherClassDashboard(
                class_id=None,
                data_type=DATA_TYPE,
                data_key=user_id,
                data_json=payload,
            ))
        else:
            row.data_json = payload
            row.updated_at = datetime.utcnow()
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
    log = getattr(ctx, "tool_log", None)
    if isinstance(log, list):
        log.append({"kind": "ask_intent", "intent": intent, "followup": followup})
