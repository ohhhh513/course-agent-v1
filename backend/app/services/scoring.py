"""学生学情指标（统一口径）。

quiz_accuracy_by_kp：每个知识点的「答题正确率」—— 按题去重，每道题只取最近一次作答。

一道题可能挂多个知识点（`questions.kp_id` 是主 KP，`questions.kp_ids` 是完整标签列表），
做错这道题意味着**它对所有挂载的知识点都负一份责任**，所以正确率按权重累加：

    主 KP 权重 = 1.0；其它标签 KP 权重 = SECONDARY_KP_WEIGHT（默认 0.3）
    正确率(KP) = Σ(权重 × 该题最近一次是否答对) / Σ(权重)

而"做过几道题"（返回值第二个元素，供预警门槛 ENGAGE_MIN 判定）**包含次要命中**：
一道题只要挂了这个知识点（主或次），就为该点计 1 道题 —— 这样"顺带考到的子知识点"
既会拉低它的正确率，也能让它进入预警判定，不会出现"薄弱点看得见、预警判不到"的口径分裂。
（权重只影响正确率数值大小：主命中证据更重，次要命中证据更轻。）

传 secondary_weight=0.0 只把**正确率**退回"只算主 KP"的旧口径（便于对账/回退）；
「不同题数」与权重无关（它记录的是"这道题考到了该点"这一事实），始终包含次要命中。
返回 {kp_id: (加权正确率%, 含次要命中的不同题数)}。掌握率 / 预警 / 靶向薄弱点都基于它。
"""
import json
from collections import defaultdict

from sqlalchemy import func
from sqlalchemy.orm import Session

from ..models.practice import AnswerRecord

# 次要知识点权重（主 KP 固定 1.0）：一道题挂在别的知识点标签上时，对该点正确率的贡献。
# 0.3 = 影响温和：既承认"这道题确实考到了这个子知识点"，又不让次要命中盖过主命中的证据。
SECONDARY_KP_WEIGHT = 0.3


def latest_answer_records(db: Session, *, course_id: str | None = None,
                          user_ids: list[str] | None = None, q_ids: list[str] | None = None,
                          since=None, before=None) -> list:
    """One latest record per student/question within the explicitly requested scope."""
    filters = []
    if course_id:
        filters.append(AnswerRecord.course_id == course_id)
    if user_ids is not None:
        filters.append(AnswerRecord.user_id.in_(user_ids))
    if q_ids is not None:
        filters.append(AnswerRecord.q_id.in_(q_ids))
    if since is not None:
        filters.append(AnswerRecord.created_at >= since)
    if before is not None:
        filters.append(AnswerRecord.created_at < before)
    latest = db.query(func.max(AnswerRecord.id).label("last_id")).filter(*filters).group_by(
        AnswerRecord.user_id, AnswerRecord.q_id).subquery()
    return db.query(AnswerRecord).join(latest, AnswerRecord.id == latest.c.last_id).all()


def question_answer_stats(db: Session, course_id: str, q_ids: list[str]) -> dict:
    groups = defaultdict(list)
    for row in latest_answer_records(db, course_id=course_id, q_ids=q_ids):
        groups[row.q_id].append(row)
    return {qid: {"answered": len(rows), "correct": sum(bool(row.is_correct) for row in rows),
                  "accuracy": round(sum(bool(row.is_correct) for row in rows) / len(rows) * 100, 1),
                  "avgSeconds": round(sum(max(0, row.duration_seconds or 0) for row in rows) / len(rows), 1)}
            for qid, rows in groups.items()}


def class_accuracy(db: Session, course_id: str, user_ids: list[str], q_ids: list[str] | None = None) -> dict:
    groups = defaultdict(list)
    for row in latest_answer_records(db, course_id=course_id, user_ids=user_ids, q_ids=q_ids):
        groups[row.user_id].append(row)
    rates = [sum(bool(row.is_correct) for row in rows) / len(rows) * 100 for rows in groups.values()]
    return {"accuracy": round(sum(rates) / len(rates), 1) if rates else None,
            "answeredStudents": len(rates),
            "basis": "当前课程每题最近一次；先算每名有作答学生的正确率，再取学生均值"}


def _kp_tags(raw) -> list[str]:
    """questions.kp_ids（JSON 数组字符串）→ 标签列表。"""
    try:
        data = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return []
    if not isinstance(data, list):
        return []
    return [str(x).strip() for x in data if str(x or "").strip()]


def _weighted_records(db: Session, user_id: str, course_id: str | None = None) -> list[tuple]:
    """每题「最近一次作答」的加权归属记录 —— 正确率与逐题拆解共用的唯一取数入口。

    返回 [(q_id, primary_kp, related_kps, is_correct, created_at)]：
      - 按 q_id 去重、只取最近一次（题目归属后来被改过时也不会重复计数）；
      - primary_kp = 题目当前主 KP（题目已删除时退回答题记录里的 kp_id）；
      - related_kps = [主 KP] + kp_ids 里的其它标签（去重，主 KP 在前）。
    """
    from ..models.question import Question

    rows = [(row.q_id, row.kp_id, row.is_correct, row.created_at) for row in latest_answer_records(
        db, course_id=course_id, user_ids=[user_id])]
    if not rows:
        return []

    qids = [r[0] for r in rows if r[0]]
    primary_map: dict[str, str] = {}
    tags_map: dict[str, list[str]] = {}
    if qids:
        question_query = db.query(Question.q_id, Question.kp_id, Question.kp_ids).filter(
            Question.q_id.in_(qids),
        )
        if course_id:
            question_query = question_query.filter(Question.course_id == course_id)
        for qid, kp_id, kp_ids in question_query.all():
            primary_map[qid] = (kp_id or "").strip()
            tags_map[qid] = _kp_tags(kp_ids)

    out: list[tuple] = []
    for qid, rec_kp, ok, created in rows:
        primary = primary_map.get(qid) or (rec_kp or "").strip()
        if not primary:
            continue
        related = [primary]
        for tag in tags_map.get(qid, []):
            if tag and tag != primary and tag not in related:
                related.append(tag)
        out.append((qid, primary, related, bool(ok), created))
    return out


def score_weighted_records(records, secondary_weight: float = SECONDARY_KP_WEIGHT) -> dict:
    """Shared reduction for current snapshots and explicitly named historical periods."""
    num, den = defaultdict(float), defaultdict(float)
    hits, correct_hits = defaultdict(int), defaultdict(int)
    for _qid, primary, related, correct, _created in records:
        for kp in dict.fromkeys(related):
            weight = 1.0 if kp == primary else float(secondary_weight)
            hits[kp] += 1
            correct_hits[kp] += int(bool(correct))
            if weight > 0:
                den[kp] += weight
                num[kp] += weight * int(bool(correct))
    return {kp: {"rate": round(num[kp] / den[kp] * 100, 1) if den[kp] else None,
                 "hits": count, "correct": correct_hits[kp],
                 "weightedCorrect": num[kp], "weightedTotal": den[kp]}
            for kp, count in hits.items()}


def quiz_stats_by_kp(db: Session, user_id: str, course_id: str | None = None,
                     secondary_weight: float = SECONDARY_KP_WEIGHT) -> dict:
    return score_weighted_records(_weighted_records(db, user_id, course_id), secondary_weight)


def quiz_accuracy_by_kp(
    db: Session,
    user_id: str,
    secondary_weight: float = SECONDARY_KP_WEIGHT,
    course_id: str | None = None,
) -> dict:
    """每知识点：(加权答题正确率%, 含次要命中的不同题数)。按题去重、取最近一次作答。"""
    stats = quiz_stats_by_kp(db, user_id, course_id, secondary_weight)
    return {kp: (value["rate"], value["hits"]) for kp, value in stats.items() if value["rate"] is not None}


def overall_accuracy(db: Session, user_id: str, course_id: str | None = None) -> dict:
    """某学生的整体练习正确率 —— 与逐知识点口径同源（按题去重、每题只取最近一次）。

    返回 {answered, correct, accuracy, basis}；没有作答记录时 accuracy 为 None，
    由调用方决定怎么展示，**不要在这里兜底成 0**（0 与「没做过」是两回事）。
    """
    records = latest_answer_records(db, course_id=course_id, user_ids=[user_id])
    if not records:
        return {"answered": 0, "correct": 0, "accuracy": None,
                "basis": "按题去重，每道题只取最近一次作答"}
    correct = sum(bool(row.is_correct) for row in records)
    return {
        "answered": len(records),
        "correct": correct,
        "accuracy": round(correct / len(records) * 100, 1),
        "basis": "按题去重，每道题只取最近一次作答",
    }


def kp_accuracy_detail(
    db: Session,
    user_id: str,
    kp_id: str,
    secondary_weight: float = SECONDARY_KP_WEIGHT,
    course_id: str | None = None,
) -> dict:
    """某知识点正确率的**逐题拆解**（与 quiz_accuracy_by_kp 严格同源）。

    供「为什么这个点正确率是 X%」这类问题使用：把参与计算的每道题、
    它对该点的权重（主命中 1.0 / 标签命中 0.3）、最近一次对错、贡献都列出来。
    """
    items: list[dict] = []
    num = den = 0.0
    for qid, primary, related, ok, created in _weighted_records(db, user_id, course_id):
        if kp_id not in related:
            continue
        w = 1.0 if primary == kp_id else float(secondary_weight)
        den += w
        if ok:
            num += w
        items.append({
            "qId": qid,
            "primaryKpId": primary,
            "hitByPrimary": primary == kp_id,
            "weight": w,
            "isCorrect": ok,
            "contribution": w if ok else 0.0,
            "answeredAt": created.isoformat(sep=" ", timespec="seconds") if created else "",
        })
    items.sort(key=lambda x: (x["isCorrect"], x["qId"]))      # 错题在前，便于讲解
    return {
        "kpId": kp_id,
        "rate": round(num / den * 100, 1) if den else None,
        "weightedCorrect": round(num, 2),
        "weightedTotal": round(den, 2),
        "hits": len(items),
        "items": items,
    }
