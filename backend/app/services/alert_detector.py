"""统一的预警检测服务。

按真实学习数据生成 / 刷新 / 删除 Alert：
正确率 = 该知识点下「每道题最近一次作答」的对错（按题去重，避免重复作答 / 补救练习拉偏）：
- 学生达到预警条件 → 生成 Alert（level / type / class_id / trigger / detail_json，status=open）；
- 条件恢复（掌握率回到达标线以上）→ 直接删除对应的自动预警记录；
- 教师确认只表示已复核，系统仍按最新学习数据刷新红黄等级并自动解除；
- 教师忽略的告警固定按 green / ignored 处理，不再被检测服务重新激活。

分级（掌握率，达标线 60%）：
  - mastery < 50  → red   / mastery_low（预警）
  - 50 ≤ mastery < 60 → yellow / mastery_low（需关注）
  - mastery ≥ 60 → 正常（不生成告警；若有有效预警则删除）

「已学」门槛：该知识点至少作答过 ENGAGE_MIN 道【不同】题，避免对未开始/证据不足的知识点误报。
"""
import json
import uuid

from sqlalchemy import func
from sqlalchemy.orm import Session

from ..models.alert import Alert
from ..models.user import User, ClassInfo
from ..models.course import Course, Resource  # noqa: F401  确保 courses 表已注册
from ..models.graph import GraphNode
from ..models.practice import AnswerRecord

# 课程归属不再写死：早期这里固定用演示课 "C2026DS001"，真实库里没有该课程，
# 建预警时外键约束直接失败（异常被调用方吞掉，表现为预警表永远为空）。
# 现在按被预警知识点自己的 GraphNode.course_id 写入。
ALERT_TYPE = "mastery_low"
RED_BELOW = 50       # 掌握率 < 50 → 预警
YELLOW_BELOW = 60    # 50~60 → 需关注
ENGAGE_MIN = 2       # 至少作答过 2 道【不同】题才计入（按题去重后）

# 触发规则文案：由上面的阈值常量拼出来，避免改了阈值却漏改文案
# （历史 mock 数据里正文阈值与规则号互相打架，就是手写两份导致的）
TRIGGER = (
    f"知识点作答正确率 < {RED_BELOW}% 触发预警"
    f"（{RED_BELOW}%–{YELLOW_BELOW}% 为需关注，≥{YELLOW_BELOW}% 达标）；"
    f"按题去重取最近一次作答，至少作答 {ENGAGE_MIN} 道不同题才计入"
)


def _class_id_map(db: Session) -> dict:
    return {c.name: c.class_id for c in db.query(ClassInfo).all()}


def _level_of(mastery: float):
    if mastery < RED_BELOW:
        return "red"
    if mastery < YELLOW_BELOW:
        return "yellow"
    return None


def _suggestions(db: Session, user_id: str, course_id: str, kp_id: str, kp_name: str, accuracy: dict | None = None) -> str:
    """按这名学生的前置差距和提问习惯写一条建议，不再固定成 5 道题。"""
    from .starter_suggestion import alert_advice

    advice = alert_advice(db, user_id, course_id, kp_id, kp_name, accuracy)
    if not advice.get("text"):
        advice = {
            "type": "practice",
            "text": f"先订正「{kp_name}」里最近做错的题。",
            "kpId": kp_id,
            "kpName": kp_name,
        }
    return json.dumps([advice], ensure_ascii=False)


def detect_alerts(db: Session, users=None) -> dict:
    """为给定学生（默认全体学生）检测并同步告警。返回 {created, updated, deleted}。"""
    if users is None:
        users = db.query(User).filter(User.role == "student").all()
    cmap = _class_id_map(db)
    created = updated = deleted = 0

    # 清理旧逻辑遗留的自动解除记录；恢复后的预警不再保留在列表中。
    for closed_row in db.query(Alert).filter(Alert.status == "closed").all():
        db.delete(closed_row)
        deleted += 1

    # 兼容合并前已经存在的“ignored 但仍为 red/yellow”历史记录。
    # ignored 的统一业务含义是教师判定正常，因此先归一为绿色。
    for ignored_row in db.query(Alert).filter(
        Alert.status == "ignored", Alert.level != "green",
    ).all():
        ignored_row.level = "green"
        ignored_row.suggestions_json = "[]"
        updated += 1

    for u in users:
        # 该生每个知识点的「答题正确率」——统一口径（services/scoring：按题去重取最近一次）
        from .scoring import quiz_accuracy_by_kp
        full_acc = quiz_accuracy_by_kp(db, u.user_id)
        acc_map = {kp: acc for kp, (acc, n) in full_acc.items() if n >= ENGAGE_MIN}
        if not acc_map:
            continue

        kp_rows = db.query(GraphNode.id, GraphNode.name, GraphNode.course_id).filter(
            GraphNode.graph_type == "knowledge", GraphNode.id.in_(list(acc_map.keys())),
        ).all()
        kp_names = {i: n for i, n, _c in kp_rows}
        kp_course = {i: c for i, _n, c in kp_rows}
        existing = {a.kp_id: a for a in db.query(Alert).filter(
            Alert.user_id == u.user_id, Alert.type == ALERT_TYPE,
        ).all()}

        for kp, mastery in acc_map.items():
            name = kp_names.get(kp, kp)
            level = _level_of(mastery)
            row = existing.get(kp)

            if level:
                title = f"「{name}」掌握率偏低"
                desc = f"当前作答正确率 {mastery:.0f}%，低于课程达标线 {YELLOW_BELOW}%。"
                detail = json.dumps(
                    {"current": mastery, "threshold": YELLOW_BELOW, "redBelow": RED_BELOW},
                    ensure_ascii=False,
                )
                # 课程归属取自知识点本身（GraphNode.course_id）。
                # ⚠️ 历史上这里写死演示课 "C2026DS001"，而真实库里没有这门课，
                # 建预警会直接外键失败（异常被上层吞掉 → 学生端/教师端预警永远是空的）。
                kp_course_id = kp_course.get(kp)
                if not kp_course_id:
                    continue
                sugs = _suggestions(db, u.user_id, kp_course_id, kp, name, full_acc)
                if row is None:
                    db.add(Alert(
                        alert_id="AL" + uuid.uuid4().hex[:10], course_id=kp_course_id,
                        user_id=u.user_id, class_id=cmap.get(u.class_name) or None,
                        level=level, type=ALERT_TYPE, title=title, desc=desc,
                        trigger=TRIGGER, kp_id=kp, kp_name=name,
                        detail_json=detail, suggestions_json=sugs, status="open",
                    ))
                    created += 1
                elif row.status in ("open", "read", "reviewed"):
                    row.level, row.title, row.desc, row.trigger, row.detail_json, row.suggestions_json = level, title, desc, TRIGGER, detail, sugs
                    updated += 1
                # ignored → 教师已判定无需处理，保持 green / ignored，不重新激活
            else:
                # 恢复：直接删除自动预警；确认过或已读的记录也一并移除。
                # ignored 是教师主动处理的历史记录，继续保留。
                if row is not None and row.status != "ignored":
                    db.delete(row)
                    deleted += 1

    db.commit()
    return {"created": created, "updated": updated, "deleted": deleted}
