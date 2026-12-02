"""
学生端接口：/student/*
所有数据从事务表（learning_paths, answer_records, practice_sessions, alerts）动态计算，
不读取任何预置 JSON 快照。每个用户看到的都是自己的真实学习数据。
"""
import json
from datetime import date, datetime, timedelta, timezone
from collections import defaultdict
from fastapi import APIRouter, Depends, Query, HTTPException
from sqlalchemy import func
from sqlalchemy.orm import Session
from ..database import get_db
from ..models.course import Resource, ResourceProgress, ResourceStudyLog
from ..models.alert import Alert, Message
from ..models.user import User, ClassInfo
from ..models.graph import GraphNode, LearningPath
from ..models.practice import AnswerRecord, PracticeSession
from ..models.checkin import StudyCheckin
from ..middleware.auth import get_current_user
from ..dependencies import get_current_course_id
from ..schemas.common import ok, fail, list_response
from ..utils import loads, fmt_dt

router = APIRouter(prefix="/api/v1/student", tags=["学生端"])

# 东八区（中国），无夏令时；数据库存的是 UTC，展示前统一转成本地时间
_CN_TZ = timezone(timedelta(hours=8))

# 学期打卡热力图的锚点：第 1 周从学期开学那一周的周一算起（列 = 周，行 = 周一…周日），
# 与「成长轨迹」用同一口径；想改学期长度只改这里。
SEMESTER_START = date(2026, 8, 31)   # 2026 秋季学期第 1 周周一
SEMESTER_WEEKS = 18                  # 学期周数


def _to_local(dt: datetime | None) -> datetime | None:
    """把库中 naive UTC 时间转成东八区 naive 本地时间。"""
    if not dt:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(_CN_TZ).replace(tzinfo=None)


def _duration_to_seconds(s: str) -> int:
    """'22:10' / '01:02:30' → 秒数；无法解析返回 0"""
    if not s:
        return 0
    try:
        parts = [int(x) for x in str(s).split(":")]
    except ValueError:
        return 0
    if not parts:
        return 0
    parts = parts[::-1]
    mult = [1, 60, 3600]
    return sum(parts[i] * mult[i] for i in range(min(len(parts), 3)))


def _fmt_clock(seconds: int) -> str:
    """秒 → 3:05 / 1:02:30（用于展示「观看至 12:30」）"""
    s = max(0, int(seconds or 0))
    h, m, sec = s // 3600, (s % 3600) // 60, s % 60
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m}:{sec:02d}"


def _local_day_utc_range(day: date) -> tuple:
    """本地（东八区）某天的 [00:00, 次日 00:00) 对应的库内 UTC naive 区间。

    库里 created_at / finished_at 由 datetime.utcnow() 写入（UTC naive），而「今天」是
    用户本地日历日，直接拿本地零点去比较会整体偏移 8 小时（凌晨与早上的记录会算错天）。
    """
    start = datetime.combine(day, datetime.min.time()).replace(tzinfo=_CN_TZ)
    end = start + timedelta(days=1)
    return (
        start.astimezone(timezone.utc).replace(tzinfo=None),
        end.astimezone(timezone.utc).replace(tzinfo=None),
    )


def _today_study_seconds(db: Session, uid: str, today: date, course_id: str) -> dict:
    """当天累计学习时长（秒）= 当天练习用时 + 当天视频（资源）学习时长。

    - 练习：当天开始或结束的会话。已结束取 duration_seconds；进行中的会话按「已作答
      题目的用时」估算，避免把页面挂机时长也算成学习时长。
    - 资源：resource_study_log 记录的当日累计观看秒数（视频播放时按前进秒数累加，
      拖动回退不计），由 /student/resources/{id}/progress 写入。
    - 课程隔离（2026-09-24）：练习会话按当前课程过滤 —— 学生同时在多门课时，
      原实现会把别课的练习时长也算进「今日累计学习时长」。
      注：resource_study_log 表没有课程维度（不改表结构），其口径仍是「该生当天」。
    """
    day_start, day_end = _local_day_utc_range(today)
    touched_at = func.coalesce(PracticeSession.finished_at, PracticeSession.created_at)
    sessions = db.query(PracticeSession).filter(
        PracticeSession.user_id == uid,
        PracticeSession.course_id == course_id,      # 课程隔离
        touched_at >= day_start,
        touched_at < day_end,
    ).all()

    practice_seconds = 0
    for p in sessions:
        # 优先用会话真实练习用时；未写回（历史会话）时按该会话已作答题目用时汇总，
        # 避免把「页面挂机 / 中间停顿」的墙钟时长算成学习时长。
        dur = int(p.duration_seconds or 0)
        if dur <= 0 and p.session_id:
            dur = int(db.query(
                func.coalesce(func.sum(AnswerRecord.duration_seconds), 0)
            ).filter(AnswerRecord.session_id == p.session_id).scalar() or 0)
        practice_seconds += max(0, dur)

    resource_seconds = int(db.query(
        func.coalesce(func.sum(ResourceStudyLog.watch_seconds), 0)
    ).filter(
        ResourceStudyLog.user_id == uid,
        ResourceStudyLog.day == today.isoformat(),
    ).scalar() or 0)

    practice_seconds = max(0, practice_seconds)
    resource_seconds = max(0, resource_seconds)
    return {
        "todaySeconds": practice_seconds + resource_seconds,
        "todayMinutes": (practice_seconds + resource_seconds) // 60,
        "practiceSeconds": practice_seconds,
        "resourceSeconds": resource_seconds,
    }


def _resolve_class_id(db: Session, user: User) -> str:
    """无班级时返回空串，避免回退演示班 CL2301"""
    if user.class_name:
        row = db.query(ClassInfo.class_id).filter(ClassInfo.name == user.class_name).first()
        if row:
            return row[0]
    return ""


# =============================================================================
# 学生驾驶舱 — 全动态计算
# =============================================================================

@router.get("/dashboard")
def student_dashboard(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    course_id: str = Depends(get_current_course_id),
):
    """学习驾驶舱 — 所有指标从用户的 transaction 表动态计算"""
    uid = user.user_id
    today = date.today()

    # 统一预警检测：刷新该生告警（达标→生成/刷新；恢复→关闭；教师忽略后保持正常）
    try:
        from ..services.alert_detector import detect_alerts
        detect_alerts(db, [user])
    except Exception as e:
        db.rollback()   # 检测失败必须回滚，否则会话毒化导致后续全部查询 500
        print(f"[alert-detect] 跳过（{e}）")

    # 综合掌握率（答题正确率 ∪ 资源完成率）→ 资源中心展示用
    from ..routers.graph import _mastery_for_user
    from ..services.scoring import quiz_accuracy_by_kp
    from ..services.alert_detector import ENGAGE_MIN    # 与预警共用同一门槛（≥2 道不同题）
    mastery_map = _mastery_for_user(uid, db, course_id)
    acc_by_kp = quiz_accuracy_by_kp(db, uid, course_id=course_id)

    # --- learning_path（用户专属）---
    lp_rows = db.query(LearningPath).filter(
        LearningPath.user_id == uid,
        LearningPath.course_id == course_id,   # 课程隔离：只统计当前课程
    ).order_by(LearningPath.step).all()
    lp_total = len(lp_rows)
    lp_done = [r for r in lp_rows if r.status == "done"]
    lp_doing = [r for r in lp_rows if r.status == "doing"]
    lp_warn = [r for r in lp_rows if r.status == "warn"]
    lp_todo = [r for r in lp_rows if r.status == "todo"]
    course_progress = round(len(lp_done) / lp_total * 100, 1) if lp_total else 0

    # 当前学习节点：doing 里的第一个，或 mastery 最高的 todo
    current_node = None
    if lp_doing:
        n = lp_doing[0]
        current_node = {"kpId": n.kp_id, "name": n.name}
    elif lp_rows:
        # 进度最高的那个
        best = max(lp_rows, key=lambda r: r.progress or 0)
        current_node = {"kpId": best.kp_id, "name": best.name}
    else:
        # 无学习记录时，默认推荐课程第一个知识点，避免前端空指针
        first = db.query(GraphNode).filter(
            GraphNode.graph_type == "knowledge",
            GraphNode.course_id == course_id,
        ).order_by(GraphNode.id).first()
        if first:
            current_node = {"kpId": first.id, "name": first.name}
        else:
            current_node = {"kpId": "", "name": "暂无"}

    # 知识点掌握率：全部知识点的平均综合掌握率（答题正确率 ∪ 资源完成率）
    mastery_rate = round(sum(mastery_map.get(r.kp_id, 0) for r in lp_rows) / lp_total, 1) if lp_total else 0

    # --- 今日学习时长：累计当天学习时长（练习用时 + 视频观看时长，按本地日历日统计）---
    today_study = _today_study_seconds(db, uid, today, course_id)
    today_seconds = today_study["todaySeconds"]
    today_minutes = today_study["todayMinutes"]

    # --- streakDays：answer_records 日期去重后算连续天数（从今天往前数）---
    ans_dates = db.query(func.date(AnswerRecord.created_at)).filter(
        AnswerRecord.user_id == uid,
    ).distinct().all()
    ans_date_set = {datetime.strptime(d[0], "%Y-%m-%d").date() for d in ans_dates if d[0]}

    # 合并「登录打卡」日期：登录即计为学习日，与答题记录共同决定连续/累计天数
    checkin_dates = db.query(StudyCheckin.day).filter(StudyCheckin.user_id == uid).all()
    checkin_set = {d[0] for d in checkin_dates if d[0]}
    study_date_set = ans_date_set | checkin_set

    streak_days = 0
    cur = today
    while cur in study_date_set:
        streak_days += 1
        cur -= timedelta(days=1)

    # maxStreakDays：从所有 date 找最长连续
    max_streak = _calc_max_streak(study_date_set)

    # totalStudyDays：所有有记录的日期数
    total_study_days = len(study_date_set)

    # --- weakPoints：mastery < 60 的 learning_path + trend(本周 vs 上周) ---
    # 先算本周/上周 answer_records 中每 kp 的正确数和总数
    week_start = today - timedelta(days=today.weekday())   # 本周一
    last_week_start = week_start - timedelta(days=7)       # 上周一
    last_week_end = week_start                             # 上周日(不含)

    cur_week_rows = db.query(
        AnswerRecord.kp_id, func.count(AnswerRecord.id), func.sum(AnswerRecord.is_correct)
    ).filter(
        AnswerRecord.user_id == uid,
        func.date(AnswerRecord.created_at) >= week_start,
    ).group_by(AnswerRecord.kp_id).all()
    cur_week_stats = {row[0]: (row[1], row[2] or 0) for row in cur_week_rows}

    last_week_rows = db.query(
        AnswerRecord.kp_id, func.count(AnswerRecord.id), func.sum(AnswerRecord.is_correct)
    ).filter(
        AnswerRecord.user_id == uid,
        func.date(AnswerRecord.created_at) >= last_week_start,
        func.date(AnswerRecord.created_at) < last_week_end,
    ).group_by(AnswerRecord.kp_id).all()
    last_week_stats = {row[0]: (row[1], row[2] or 0) for row in last_week_rows}

    def _trend_pp(kp_id):
        c = cur_week_stats.get(kp_id)
        l = last_week_stats.get(kp_id)
        if c and l and c[0] > 0 and l[0] > 0:
            cur_pct = c[1] / c[0] * 100
            last_pct = l[1] / l[0] * 100
            return round(cur_pct - last_pct)
        return 0

    weak_points = []
    for r in lp_rows:
        q = acc_by_kp.get(r.kp_id)
        # 薄弱点（= 靶向练习的候选）判定与**预警同一门槛**（2026-09-24 统一）：
        #   ① 该知识点上做过至少 ENGAGE_MIN 道不同题（题做太少不算证据，避免"1 道题定生死"）
        #   ② 加权答题正确率 < 60（靶向盯的是做题，不看资源进度）
        if q and q[1] >= ENGAGE_MIN and q[0] < 60:
            level = "danger" if q[0] < 40 else "warn"
            weak_points.append({
                "kpId": r.kp_id, "name": r.name,
                "accuracyRate": round(q[0]),
                "masteryRate": round(mastery_map.get(r.kp_id, 0)),
                "chapter": r.chapter,
                "errorCount": db.query(AnswerRecord).filter(
                    AnswerRecord.user_id == uid, AnswerRecord.kp_id == r.kp_id,
                    AnswerRecord.is_correct == 0,
                ).count(),
                "level": level,
                "trend": _trend_pp(r.kp_id),
            })
    weak_points.sort(key=lambda x: x["accuracyRate"])
    weak_points = weak_points[:5]

    # --- alerts 相关：系统当前有效的红/黄预警才算需要关注 ---
    # 教师“确认”不会改变预警等级；“忽略”与无有效预警均按正常处理。
    active_alerts = db.query(Alert).filter(
        Alert.user_id == uid,
        Alert.course_id == course_id,          # 课程隔离：只看当前课程的预警
        Alert.level.in_(("red", "yellow")),
        Alert.status.notin_(("closed", "ignored")),
    ).all()
    active_red = [a for a in active_alerts if a.level == "red"]
    active_yellow = [a for a in active_alerts if a.level == "yellow"]
    need_attention = len(active_alerts)

    # --- todos：doing 的 kp + 最紧急的 alert ---
    todos = []
    for n in lp_doing[:2]:
        todos.append({
            "id": f"TD_LP_{n.kp_id}", "type": "recommend", "level": "brand",
            "title": f"继续学习：{n.name}", "desc": f"当前进度 {n.progress or 0:.0f}%",
            # target 必须是前端已注册的视图名：resource = 学习资源中心（进去后按 kpName 定位知识点）
            "action": "继续学习", "target": "resource",
            "kpId": n.kp_id, "kpName": n.name,
        })
    for a in active_alerts[:2]:
        lv = "danger" if a.level == "red" else "warn"
        todos.append({
            "id": f"TD_ALERT_{a.alert_id}", "type": "alert", "level": lv,
            "title": a.title[:30], "desc": a.desc[:40] if a.desc else "",
            "action": "去处理", "target": "alerts",
        })

    # 进行中的练习「存档」→ 待办「继续挑战」（同一模式最多一条）。
    # 个人练习仍要有作答进度；教师布置的补练还没开始也要出现。
    _mode_cn = {"weak": "薄弱点强化", "order": "顺序练习", "random": "随机练习", "wrong": "错题重练"}
    _ps_todos, _seen_modes = [], set()
    # 存档续做（「继续挑战」待办）：必须限定当前课程 —— 原实现只按 user_id +
    # status=running 取，学生切课后仍会看到上一门课留下的未完成练习。（2026-09-24 修）
    for ps in db.query(PracticeSession).filter(
        PracticeSession.user_id == uid,
        PracticeSession.course_id == course_id,      # 课程隔离
        PracticeSession.status == "running",
    ).order_by(PracticeSession.created_at.desc()).all():
        if ps.mode in _seen_modes:
            continue
        _seen_modes.add(ps.mode)
        answered = db.query(func.count(AnswerRecord.id)).filter(
            AnswerRecord.session_id == ps.session_id).scalar() or 0
        try:
            snapshot = json.loads(ps.questions_snapshot or "[]")
        except (TypeError, json.JSONDecodeError):
            snapshot = []
        assigned = any(isinstance(item, dict) and item.get("kind") == "pack" for item in snapshot)
        if (assigned or answered > 0) and answered < (ps.total or 0):
            title = "教师布置的补练" if assigned and answered == 0 else f"继续练习：{_mode_cn.get(ps.mode, ps.mode)}"
            todo_desc = (f"共 {ps.total} 题，还没开始" if answered == 0
                         else f"已完成 {answered}/{ps.total} 题，点击继续挑战")
            _ps_todos.append({
                "id": f"TD_PS_{ps.session_id}", "type": "practice", "level": "brand",
                "title": title,
                "desc": todo_desc,
                "action": "继续挑战", "target": "practice", "sessionId": ps.session_id,
                "mode": ps.mode,
            })
    todos = _ps_todos + todos

    if not todos:
        node_name = current_node.get("name") if current_node else "课程学习"
        todos.append({
            "id": "TD_START", "type": "recommend", "level": "brand",
            "title": f"开始学习：{node_name}",
            "desc": "你还没有学习记录，点击前往课程图谱开始第一节",
            "action": "去学习", "target": "graph",
        })

    # --- recentActivities：练习会话 + 资源学习（视频/课件/文献）合并，按时间倒序 ---
    # mode 用中文，时间取完成时间（未完成取创建时间）
    MODE_CN = {"weak": "薄弱点强化", "order": "顺序练习", "random": "随机练习", "wrong": "错题重练"}
    recent = []
    ps_rows = (
        db.query(PracticeSession)
        .filter(PracticeSession.user_id == uid, PracticeSession.course_id == course_id)  # 课程隔离
        .order_by(func.coalesce(PracticeSession.finished_at, PracticeSession.created_at).desc())
        .limit(50)
        .all()
    )
    for ps in ps_rows:
        ts = ps.finished_at or ps.created_at
        dur = ps.duration_seconds or 0
        if not dur and ps.finished_at and ps.created_at:
            dur = int((ps.finished_at - ps.created_at).total_seconds())
        mins = dur // 60 if dur else 0
        acc = ps.accuracy if ps.accuracy else (round(ps.correct / ps.total * 100) if ps.total else 0)
        recent.append({
            "id": f"A_PS_{ps.session_id}", "type": "practice",
            "title": MODE_CN.get(ps.mode, f"{ps.mode}练习"),
            "meta": f"{ps.correct}/{ps.total} 正确" + (f" · {mins}分钟" if mins else ""),
            "time": _fmt_time(ts),
            "time_sort": ts,
            "level": "ok" if acc >= 70 else "warn",
        })

    # 资源学习记录：视频观看、课件/文献学习（此前只统计练习，导致看了视频动态里看不到）
    RES_VERB = {"video": "观看课程视频", "ppt": "学习课堂课件", "doc": "阅读课程文献"}
    res_rows = (
        db.query(ResourceProgress, Resource)
        .join(Resource, Resource.res_id == ResourceProgress.res_id)
        .filter(
            ResourceProgress.user_id == uid,
            Resource.course_id == course_id,       # 课程隔离：只展示当前课程的资源学习记录
        )
        .all()
    )
    # 同一资源若有多行（历史并发写入）只保留数据最优的一行，避免同一条视频刷出两条动态
    from ..services.resource_progress import progress_map as _progress_map
    _best = _progress_map(db, uid, [r.res_id for _p, r in res_rows])
    from ..services.catalog_helpers import is_gen_material
    for r in sorted({r.res_id: r for _p, r in res_rows}.values(), key=lambda x: x.res_id):
        if is_gen_material(r):
            continue
        p = _best.get(r.res_id)
        if p is None or not p.updated_at:
            continue
        prog = int(p.progress or 0)
        pos = int(p.position or 0)
        extra = ""
        if r.type == "video" and pos:
            extra = f" · 观看至 {_fmt_clock(pos)}"
        elif r.type in ("ppt", "doc") and pos:
            extra = f" · 已读 {pos} 页"
        recent.append({
            "id": f"A_RES_{r.res_id}", "type": "resource",
            "title": f"{RES_VERB.get(r.type, '学习资源')}：{r.title}",
            "meta": ("已完成 100%" if prog >= 100 else f"进度 {prog}%") + extra,
            "time": _fmt_time(p.updated_at),
            "time_sort": p.updated_at,
            "level": "ok" if prog >= 100 else "warn",
        })

    recent.sort(key=lambda x: x.get("time_sort") or datetime.min, reverse=True)
    recent = recent[:50]

    # --- streakHistoryStart + streakHistory：学期内的「周 × 日」热力图 ---
    # 起点固定为学期第 1 周周一（不再从今天倒推 52 周），列 = 周、行 = 周一…周日，
    # 覆盖到学期末；若学期已结束则延伸到今天所在周，保证当前打卡不会被切掉。
    # 每天有答题记录则为 1 否则 0。
    WEEKS = max(SEMESTER_WEEKS, (today - SEMESTER_START).days // 7 + 1)
    DAYS = WEEKS * 7
    streak_start = SEMESTER_START
    # 构建日期→值的集合（streak 用 answer_records，练习活跃用 practice_sessions 也行，这里统一用 answer_records）
    streak_history = []
    for i in range(DAYS):
        d = streak_start + timedelta(days=i)
        streak_history.append(1 if d in study_date_set else 0)
    today_index = (today - streak_start).days   # 今天在网格中的下标；不在区间内时越界（前端按越界处理）

    # --- suggestedQuestions：从薄弱点自动生成 AI 推荐问题 ---
    suggested_questions = []
    for wp in weak_points[:4]:
        suggested_questions.append(f"请帮我讲解「{wp['name']}」，我在这个知识点上掌握率较低")
    if not suggested_questions:
        suggested_questions = ["请帮我梳理数据结构课程的知识体系", "如何高效准备期末考试？", "推荐一些经典的算法练习"]

    # --- 能力目标达成度：达标知识点数（完成率>=60%）/ 总知识点数 ---
    goal_achieve_rate = round(
        sum(1 for r in lp_rows if mastery_map.get(r.kp_id, 0) >= 60) / lp_total * 100, 1
    ) if lp_total else 0

    # 用户名：取 user.name 或 user.username 的 "下午好，XXX" 形式
    display_name = user.name or user.username or "同学"

    return ok({
        "userName": display_name,
        "overview": {
            "courseProgress": course_progress,
            "currentNode": current_node,
            "streakDays": streak_days,
            "currentStreak": streak_days,
            "maxStreak": max_streak,
            "totalDays": total_study_days,
            "todayStudyMinutes": today_minutes,
            "todayStudySeconds": today_seconds,
            "todayPracticeSeconds": today_study["practiceSeconds"],
            "todayResourceSeconds": today_study["resourceSeconds"],
            "needAttention": need_attention,
            "status": "danger" if active_red else ("warn" if active_yellow else "ok"),
            "streakHistoryStart": streak_start.strftime("%Y-%m-%d"),
            "streakHistory": streak_history,
            "streakWeeks": WEEKS,
            "streakTodayIndex": today_index,
            "semesterLabel": f"{streak_start.year}-{streak_start.year + 1}",
        },
        "coreMetrics": {
            "completionRate": course_progress,
            "masteryRate": mastery_rate,
            "goalAchieveRate": round(goal_achieve_rate, 1),
            "totalKpCount": lp_total,
        "masteredKpCount": sum(1 for r in lp_rows if mastery_map.get(r.kp_id, 0) >= 60),
            "completedKpCount": len(lp_done),
            "updatedAt": datetime.now().strftime("%Y-%m-%d %H:%M"),
        },
        "todos": todos,
        "weakPoints": weak_points,
        "needAttention": need_attention,
        "recentActivities": recent,
        "suggestedQuestions": suggested_questions,
    })


@router.get("/study-duration")
def study_duration(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    course_id: str = Depends(get_current_course_id),
):
    """当天累计学习时长（练习用时 + 视频观看时长）。

    驾驶舱「今日累计学习时长」的轻量刷新接口：只读 practice_sessions /
    answer_records / resource_study_log 三张真实业务表，不做任何估算或造数。
    """
    return ok(_today_study_seconds(db, user.user_id, date.today(), course_id))


def _calc_max_streak(date_set: set) -> int:
    if not date_set:
        return 0
    sorted_dates = sorted(date_set)
    max_s = cur_s = 1
    for i in range(1, len(sorted_dates)):
        if (sorted_dates[i] - sorted_dates[i-1]).days == 1:
            cur_s += 1
            max_s = max(max_s, cur_s)
        else:
            cur_s = 1
    return max_s


def _fmt_time(dt: datetime) -> str:
    if not dt:
        return ""
    local = _to_local(dt)
    now = datetime.now(_CN_TZ).replace(tzinfo=None)
    today = now.date()
    d = local.date()
    if d == today:
        return f"今天 {local.strftime('%H:%M')}"
    elif d == today - timedelta(days=1):
        return f"昨天 {local.strftime('%H:%M')}"
    elif (today - d).days < 7:
        return f"{(today - d).days} 天前"
    else:
        return local.strftime("%m-%d %H:%M")


# =============================================================================
# 资源中心
# =============================================================================

@router.get("/resources")
def student_resources(
    type: str = Query("all"),
    kpId: str = Query(None),
    category: str = Query(None),
    keyword: str = Query(None),
    page: int = Query(1),
    size: int = Query(20),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    course_id: str = Depends(get_current_course_id),
):
    # 课程隔离：只返回当前课程下的资源（X-Course-Id 头，缺省回退默认课程）
    from ..services.catalog_helpers import student_visible_source, not_share_type
    q = db.query(Resource).filter(
        Resource.course_id == course_id,
        student_visible_source(Resource.source),
        not_share_type(Resource.type),
    )
    if type and type != "all":
        q = q.filter(Resource.type == type)
    if category:
        q = q.filter(Resource.category == category)
    if keyword:
        like = f"%{keyword}%"
        q = q.filter(Resource.title.like(like) | Resource.kp.like(like) | Resource.source.like(like))
    all_items = q.all()
    # 知识点过滤放在「取回列表后」做，且与学习路径的资源计数同源：
    # 主 kp_id 和 kp_ids 多标签都算命中。此前用 SQL 只匹配 Resource.kp_id == kpId，
    # 会把「主挂载在别的知识点、但 kp_ids 里带上本知识点」的资源凭空丢掉
    # （典型现象：左侧标 6 个资源、点进去只有 4 张卡片）。
    if kpId:
        from ..services.catalog_helpers import filter_resources_by_kp
        all_items = filter_resources_by_kp(all_items, kpId)
    total = len(all_items)
    start = (page - 1) * size
    end = start + size
    page_items = all_items[start:end]

    # 用户真实学习进度（视频秒 / 文档页 → 百分比）
    # 用 progress_map：同一资源若存在重复行（历史并发写入）只取数据最优的一行，
    # 否则这里「最后一行覆盖前面」会把 10% 显示成 0%。
    from ..services.resource_progress import progress_map as _progress_map
    prog_map = _progress_map(db, user.user_id, [r.res_id for r in page_items])

    from ..services.catalog_helpers import resource_kp_ids, resolve_kp_labels, kp_name_map
    name_map = kp_name_map(db, course_id)

    items = [
        {
            "resId": r.res_id, "type": r.type, "title": r.title,
            "chapterId": getattr(r, "chapter_id", "") or "",
            "chapter": getattr(r, "chapter", "") or "",
            "kpId": r.kp_id, "kp": r.kp, "category": r.category,
            "kpIds": resource_kp_ids(r),
            "tags": resolve_kp_labels(db, resource_kp_ids(r), name_map),
            "source": r.source, "views": r.views,
            "progress": prog_map[r.res_id].progress if r.res_id in prog_map else 0,
            "position": prog_map[r.res_id].position if r.res_id in prog_map else 0,
            "duration": r.duration, "pages": r.pages, "count": r.count,
            "url": r.url or "",
        }
        for r in page_items
    ]
    return ok(list_response(items, total))


@router.get("/resources/{res_id}/progress")
def get_resource_progress(res_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user), course_id: str = Depends(get_current_course_id)):
    """获取某个资源的真实学习进度（视频：秒；文档：页码/百分比）"""
    from ..services.resource_progress import progress_map as _progress_map
    p = _progress_map(db, user.user_id, [res_id]).get(res_id)
    from ..services.catalog_helpers import is_gen_material
    r = db.query(Resource).filter(Resource.res_id == res_id, Resource.course_id == course_id).first()
    if not r or is_gen_material(r):
        return fail("资源不存在", 404)
    dur_sec = _duration_to_seconds(r.duration) if r.duration else 0
    total_pages = r.pages or 0
    if p:
        # 百分比兜底：若 progress 为 0 但 position 有值，则用 position 估算
        progress = p.progress
        if not progress and dur_sec and r.type == "video":
            progress = min(100, int(round(p.position / dur_sec * 100))) if dur_sec else 0
        if not progress and total_pages and r.type in ("ppt", "doc"):
            progress = min(100, int(round(p.position / total_pages * 100))) if total_pages else 0
        return ok({
            "resId": res_id, "type": r.type,
            "progress": progress, "position": p.position,
            "durationSec": dur_sec, "totalPages": total_pages,
        })
    return ok({
        "resId": res_id, "type": r.type,
        "progress": 0, "position": 0,
        "durationSec": dur_sec, "totalPages": total_pages,
    })


@router.post("/resources/{res_id}/progress")
def save_resource_progress(
    res_id: str,
    body: dict,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    course_id: str = Depends(get_current_course_id),
):
    """保存学习进度：body = {progress: 0~100, position: 秒/页码, watchedDelta?: 秒}

    watchedDelta 仅供视频使用：本次上报周期内**真正播放**的秒数（由前端按播放
    时间轴累加，缓冲/拖动不计），服务端据此累计当日观看时长；缺省时退回位置增量。
    """
    from ..services.catalog_helpers import is_gen_material
    r = db.query(Resource).filter(Resource.res_id == res_id, Resource.course_id == course_id).first()
    if not r or is_gen_material(r):
        return fail("资源不存在", 404)
    progress = int(body.get("progress", 0) or 0)
    position = int(body.get("position", 0) or 0)
    progress = max(0, min(100, progress))
    position = max(0, position)

    # 视频：用秒计算百分比更准
    if r.type == "video" and not progress:
        dur_sec = _duration_to_seconds(r.duration) if r.duration else 0
        if dur_sec:
            progress = min(100, int(round(position / dur_sec * 100)))
    # 文档：用页码计算百分比
    if r.type in ("ppt", "doc") and not progress and r.pages:
        progress = min(100, int(round(position / r.pages * 100)))

    # 取该资源的进度行：若有重复行（历史并发写入）先合并成一行，避免后续读到 0 那行
    from ..services.resource_progress import consolidate as _consolidate
    p = _consolidate(db, user.user_id, res_id)
    prev_progress = p.progress if p else 0
    prev_position = p.position if p else 0
    if not p:
        p = ResourceProgress(user_id=user.user_id, res_id=res_id)
        db.add(p)
    # 进度/位置不回退：已达到的更高进度（尤其已 100%）始终保留，
    # 重复观看、回拖进度条或中途暂停都不会把已完成资源重置为未完成。
    p.progress = max(prev_progress or 0, progress)
    p.position = max(prev_position or 0, position)
    p.updated_at = datetime.utcnow()

    # 视频：把本次「真实播放的秒数」累计进今日观看时长（后退/拖动/缓冲都不计）
    # 优先用前端累计的 watchedDelta（只在真正播放时按时间轴增量累加）；
    # 老客户端没传时退回「位置增量」，并做单次上限保护，避免拖动进度条虚增学习时长。
    if r.type == "video":
        if body.get("watchedDelta") is not None:
            try:
                delta = int(body.get("watchedDelta") or 0)
            except (TypeError, ValueError):
                delta = 0
            delta = max(0, min(delta, 600))
        else:
            delta = max(0, min(position - prev_position, 300))
        _add_watch_seconds(db, user.user_id, date.today(), delta)

    # 同步刷新该资源所属知识点在学习路径中的掌握率与状态
    # 先 flush，确保上方写入的 ResourceProgress 对掌握率计算可见（避免读到旧值）
    db.flush()
    if r.kp_id:
        _sync_lp_from_resource_progress(db, user.user_id, r.kp_id, course_id)

    db.commit()
    return ok({"resId": res_id, "progress": progress, "position": position})


def _sync_lp_from_resource_progress(db: Session, user_id: str, kp_id: str, course_id: str):
    """根据用户在某知识点下所有资源的真实进度，刷新 learning_paths 的 mastery/status。

    当学生看视频/文档后，左侧学习路径和学情矩阵应同步变化，而不是一直显示“未开始”。
    注意：展示状态以习题掌握率为主，资源进度仅作为“正在学习”的兜底判断。
    """
    from ..routers.graph import (
        _mastery_for_user,
        _quiz_mastery_for_user,
        _status_from_quiz_mastery,
    )

    # 计算该知识点当前学习完成率（资源进度）与习题掌握率（答题记录）
    mastery_map = _mastery_for_user(user_id, db, course_id)
    quiz_map = _quiz_mastery_for_user(user_id, db, course_id)
    has_quiz = set(quiz_map.keys())
    mastery = mastery_map.get(kp_id, 0)
    quiz = quiz_map.get(kp_id, 0)
    status = _status_from_quiz_mastery(quiz, mastery, kp_id in has_quiz)

    lp = db.query(LearningPath).filter(
        LearningPath.user_id == user_id,
        LearningPath.kp_id == kp_id,
    ).first()
    if lp:
        lp.mastery = mastery
        lp.progress = mastery
        lp.status = status
        return

    # 知识点尚无 LP 记录时，自动创建一条（字段构造与 _ensure_learning_path 共用同一份）
    node = db.query(GraphNode).filter(
        GraphNode.id == kp_id, GraphNode.graph_type == "knowledge"
    ).first()
    if not node:
        return
    from ..services.learning_path import make_row
    max_step = db.query(func.max(LearningPath.step)).filter(
        LearningPath.user_id == user_id,
        LearningPath.course_id == node.course_id,
    ).scalar() or 0
    # 资源数与 /graph/path 保持同一口径：主 kp_id + kp_ids 多标签都计入，
    # 否则这里建出来的行 res_count 只统计主绑定，章节资源数会对不上。
    from ..services.learning_path import resource_count_map
    res_count = resource_count_map(db, node.course_id or "C2026DS001").get(kp_id, 0)
    db.add(make_row(
        user_id=user_id,
        course_id=node.course_id or "C2026DS001",
        step=max_step + 1,
        node=node,
        res_count=res_count,
        state=(mastery, status),
    ))


def _add_watch_seconds(db: Session, uid: str, day: date, delta: int):
    """把 delta 秒累计到 user 当日 resource_study_log（不存在则新建）

    该表有 (user_id, day) 唯一约束，天然不会出现重复行。
    """
    if delta <= 0:
        return
    row = db.query(ResourceStudyLog).filter(
        ResourceStudyLog.user_id == uid,
        ResourceStudyLog.day == day.isoformat(),
    ).first()
    if not row:
        row = ResourceStudyLog(user_id=uid, day=day.isoformat(), watch_seconds=0)
        db.add(row)
        db.flush()
    row.watch_seconds += delta


@router.post("/resources/{res_id}/view")
def resource_view(res_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user), course_id: str = Depends(get_current_course_id)):
    """记录一次资源查看，返回最新观看次数"""
    from ..services.catalog_helpers import is_gen_material
    r = db.query(Resource).filter(Resource.res_id == res_id, Resource.course_id == course_id).first()
    if not r or is_gen_material(r):
        return fail("资源不存在", 404)
    r.views = (r.views or 0) + 1
    db.commit()
    return ok({"resId": r.res_id, "views": r.views})


@router.get("/resource-stats")
def resource_stats(db: Session = Depends(get_db), user: User = Depends(get_current_user), course_id: str = Depends(get_current_course_id)):
    """学习资源进度统计 — 从 ResourceProgress 聚合（仅统计当前课程）"""
    uid = user.user_id
    from ..services.catalog_helpers import student_visible_source, not_share_type
    resources = db.query(Resource).filter(
        Resource.course_id == course_id,
        student_visible_source(Resource.source),
        not_share_type(Resource.type),
    ).all()
    res_map = {r.res_id: r for r in resources}
    # 同一资源多行时只取最优行，避免「开始数/完成数/平均进度」被重复行失真
    from ..services.resource_progress import progress_map as _progress_map
    progress_map = _progress_map(db, uid, [r.res_id for r in resources])
    progress_rows = list(progress_map.values())

    total = len(resources)
    started = 0
    completed = 0
    total_progress = 0
    watch_seconds = 0
    read_pages = 0

    for r in resources:
        p = progress_map.get(r.res_id)
        prog = p.progress if p else 0
        total_progress += prog
        if prog > 0:
            started += 1
        if prog >= 100:
            completed += 1
        pos = p.position if p else 0
        if r.type == "video":
            watch_seconds += pos
        elif r.type in ("doc", "ppt"):
            read_pages += pos

    recent = []
    studied = [p for p in progress_rows if p.progress > 0]
    studied.sort(key=lambda x: x.updated_at or datetime.min, reverse=True)
    for p in studied[:5]:
        r = res_map.get(p.res_id)
        if not r:
            continue
        recent.append({
            "resId": r.res_id,
            "title": r.title,
            "type": r.type,
            "progress": p.progress,
            "position": p.position,
            "updatedAt": p.updated_at.isoformat() if p.updated_at else None,
        })

    return ok({
        "total": total,
        "started": started,
        "completed": completed,
        "avgProgress": round(total_progress / total, 1) if total else 0.0,
        "watchMinutes": round(watch_seconds / 60, 1),
        "readPages": read_pages,
        "recent": recent,
    })


# =============================================================================
# 掌握矩阵 — 从真实 GraphNode + 用户专属 learning_paths 动态计算
# 注意：章节与知识点完全由 GraphNode 派生，不再使用硬编码列表，
#       避免与知识图谱/学习路径章节结构漂移导致学情缺章、漏知识点。
# =============================================================================


@router.get("/mastery/matrix")
def mastery_matrix(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    course_id: str = Depends(get_current_course_id),
):
    """知识点掌握矩阵 — 从用户专属 learning_paths 动态计算（按当前课程隔离）

    课程隔离（2026-09-24）：原实现只按 user_id 过滤，且 GraphNode 完全不过滤课程，
    导致多课程学生的矩阵把两门课的章节/知识点/答题记录全混在一起 —— 表现就是
    「切到哪门课，我的学情矩阵都一样」。现全部按 X-Course-Id 收敛。
    """
    uid = user.user_id
    lp_map = {lp.kp_id: lp for lp in db.query(LearningPath).filter(
        LearningPath.user_id == uid, LearningPath.course_id == course_id).all()}
    gn_map = {gn.id: gn for gn in db.query(GraphNode).filter(
        GraphNode.graph_type == "knowledge", GraphNode.course_id == course_id).all()}
    from ..services.scoring import quiz_stats_by_kp
    quiz_stats = quiz_stats_by_kp(db, uid, course_id)

    # 按真实 GraphNode 章节动态分组（章节顺序按数字排序，与知识图谱/学习路径一致）
    def _ch_num(ch):
        digits = "".join(filter(str.isdigit, ch or ""))
        return int(digits) if digits else 999

    by_chapter = {}
    for gn in gn_map.values():
        by_chapter.setdefault(gn.chapter, []).append(gn)
    for ch in by_chapter:
        by_chapter[ch].sort(key=lambda g: g.id)

    # 实时掌握率（答题正确率 + 资源进度），直接由权威数据源计算，
    # 不依赖可能滞后的 learning_paths.mastery，保证学情矩阵与资源进度永远同步。
    from ..routers.graph import _mastery_for_user, _mastery_from_records
    mastery_map = _mastery_for_user(uid, db, course_id)
    quiz_mastery_map = _mastery_from_records(uid, db, course_id)

    result = []
    for chapter_name in sorted(by_chapter, key=_ch_num):
        items = []
        for gn in by_chapter[chapter_name]:
            kp_id = gn.id
            lp = lp_map.get(kp_id)
            m = mastery_map.get(kp_id, 0)
            qm = quiz_mastery_map.get(kp_id)
            comp = 100 if m >= 80 else round(m)
            if m >= 85:
                level = "excellent"
            elif m >= 70:
                level = "good"
            elif m >= 50:
                level = "fair"
            elif m > 0:
                level = "weak"
            else:
                level = "none"
            items.append({
                "kpId": kp_id, "name": (lp.name if lp else None) or gn.name,
                "completion": comp, "mastery": round(m),
                "quizMastery": qm,
                "level": level,
                "questions": quiz_stats.get(kp_id, {}).get("hits", 0),
                "correct": quiz_stats.get(kp_id, {}).get("correct", 0),
                "accuracyBasis": "当前课程每题最近一次作答；主知识点权重1，次要标签0.3；无作答为未知",
                "isKey": gn.is_key or False,
            })
        chapter_completion = round(sum(i["completion"] for i in items) / len(items), 1) if items else 0
        chapter_mastery = round(sum(i["mastery"] for i in items) / len(items), 1) if items else 0
        quiz_values = [i["quizMastery"] for i in items if i["quizMastery"] is not None]
        chapter_quiz_mastery = round(sum(quiz_values) / len(quiz_values), 1) if quiz_values else None
        result.append({
            "chapter": chapter_name,
            "completionRate": chapter_completion,
            "masteryRate": chapter_mastery,
            "quizMasteryRate": chapter_quiz_mastery,
            "items": items,
        })
    return ok(result)


# =============================================================================
# 能力雷达图 — 从 goal 图谱 + learning_paths 动态计算
# =============================================================================

# goal → 维度映射
_GOAL_DIMENSIONS = {
    "G1": ("线性结构运用", ["KP11", "KP12", "KP13", "KP14", "KP21", "KP22", "KP23", "KP24"]),
    "G2": ("树形结构构建", ["KP31", "KP32", "KP33", "KP34", "KP44"]),
    "G3": ("图结构与算法", ["KP41", "KP42", "KP43", "KP51", "KP52", "KP53"]),
    "G4": ("复杂度分析", ["KP01", "KP02"]),
    "G5": ("算法设计与实现", ["KP01", "KP13", "KP24", "KP32", "KP43", "KP51", "KP52"]),
    "G6": ("工程问题建模", ["KP52", "KP44", "KP21"]),
}


@router.get("/ability/radar")
def ability_radar(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """能力目标达成度 — 从 learning_paths 动态计算 6 个维度"""
    uid = user.user_id
    lp_map = {lp.kp_id: lp for lp in db.query(LearningPath).filter(LearningPath.user_id == uid).all()}

    dim_names = [name for name, _ in _GOAL_DIMENSIONS.values()]
    my_data = []
    for dim_name, kp_ids in _GOAL_DIMENSIONS.values():
        scores = [lp_map[kp].mastery for kp in kp_ids if kp in lp_map and lp_map[kp].mastery and lp_map[kp].mastery > 0]
        my_data.append(round(sum(scores) / len(scores), 1) if scores else 0)

    # 班级平均：按真实同学 learning_paths 掌握率逐维度聚合（无数据则为 0，而非伪造）
    stu = db.query(User).filter(User.user_id == uid).first()
    class_name = stu.class_name if stu else None
    class_ids = [c.user_id for c in db.query(User).filter(
        User.role == "student", User.class_name == class_name).all()] if class_name else []
    class_lps = db.query(LearningPath).filter(LearningPath.user_id.in_(class_ids)).all() if class_ids else []
    class_avg_data = []
    for dim_name, kp_ids in _GOAL_DIMENSIONS.values():
        all_scores = [lp.mastery for lp in class_lps
                      if lp.kp_id in kp_ids and lp.mastery and lp.mastery > 0]
        class_avg_data.append(round(sum(all_scores) / len(all_scores), 1) if all_scores else 0)

    return ok({
        "categories": dim_names,
        "indicators": [
            {"name": n, "max": 100} for n in dim_names
        ],
        "series": [
            {"name": "我的达成度", "data": my_data},
            {"name": "班级平均", "data": class_avg_data},
            {"name": "目标基线", "data": [80, 80, 80, 80, 75, 75]},
        ],
    })


# 成长轨迹横轴最多保留的练习日。多于此时只取首尾和均匀间隔的日期，不把没练习的日期画进去。
_GROWTH_MAX_POINTS = 8


def _thin_dated_points(points: list, limit: int) -> list:
    """points 为按日期升序的 (date, value)。点数不超过 limit，且始终保留首尾。"""
    count = len(points)
    if count <= limit or limit < 2:
        return points[-limit:] if limit < 2 else points
    chosen = {round(i * (count - 1) / (limit - 1)) for i in range(limit)}
    return [points[i] for i in sorted(chosen)]


def _mastery_on_practice_days(records) -> list:
    """每个有作答的本地日期算一个掌握率：截至当天，每道题只保留最近一次，答对题数 / 做过的题数。

    没练习的日期不产生点，避免曲线被 0 拉断。
    """
    by_day = defaultdict(list)
    for record in records:
        local = _to_local(record.created_at)
        if not local or not record.q_id:
            continue
        by_day[local.date()].append(record)
    latest = {}
    points = []
    for day in sorted(by_day):
        for record in sorted(by_day[day], key=lambda item: item.created_at or datetime.min):
            latest[record.q_id] = 1 if record.is_correct else 0
        if not latest:
            continue
        mastery = round(sum(latest.values()) / len(latest) * 100, 1)
        points.append((day, mastery))
    return _thin_dated_points(points, _GROWTH_MAX_POINTS)


@router.get("/growth")
def growth(
    dimension: str = Query("week"),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    course_id: str = Depends(get_current_course_id),
):
    """成长轨迹 — 只画有练习的日期，掌握率取截至该日的最近一次作答正确率。"""
    records = db.query(AnswerRecord).filter(
        AnswerRecord.user_id == user.user_id,
        AnswerRecord.course_id == course_id,
        AnswerRecord.created_at.isnot(None),
    ).all()
    points = _mastery_on_practice_days(records)
    return ok({
        "dimension": dimension,
        "xAxis": [day.strftime("%m/%d") for day, _mastery in points],
        "series": [
            {"name": "掌握率", "data": [mastery for _day, mastery in points], "color": "#22c55e"},
        ],
        "milestones": [],
    })


# =============================================================================
# 班级对比 — 全班级 learning_paths 排名
# =============================================================================

@router.get("/compare")
def compare(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    course_id: str = Depends(get_current_course_id),
):
    """与课程内同学对比 — 动态排名（按当前课程隔离）

    课程隔离（2026-09-24）：原实现用 users.class_name 找「同班」，但班级维已废弃
    （新建账号的 class_name 多为空 → 命中所有空班级学生，两门课的人混在一起）。
    现改为与教师端 _course_students 同源的口径：当前课程的成员（user_courses）。
    """
    uid = user.user_id

    # 当前课程内的学生（与 teacher._course_students 同源）
    from ..models.user_course import UserCourse
    student_uids = [u for (u,) in db.query(UserCourse.user_id).filter(
        UserCourse.course_id == course_id,
        UserCourse.role_in_course == "student",
    ).all()]

    # 为每个学生算两个核心指标
    my_lp = db.query(LearningPath).filter(
        LearningPath.user_id == uid, LearningPath.course_id == course_id).all()
    my_done = sum(1 for r in my_lp if r.status == "done")
    my_mastery = round(sum(r.mastery or 0 for r in my_lp if r.mastery and r.mastery > 0) /
                       max(len([r for r in my_lp if r.mastery and r.mastery > 0]), 1), 1)

    all_stats = []
    for suid in student_uids:
        lps = db.query(LearningPath).filter(
            LearningPath.user_id == suid, LearningPath.course_id == course_id).all()
        done = sum(1 for r in lps if r.status == "done")
        actives = [r for r in lps if r.mastery and r.mastery > 0]
        avg_m = round(sum(r.mastery for r in actives) / len(actives), 1) if actives else 0
        all_stats.append((suid, done, avg_m))

    all_stats.sort(key=lambda x: x[1], reverse=True)
    my_rank = next((i+1 for i, s in enumerate(all_stats) if s[0] == uid), len(all_stats))

    # 班级平均
    class_avg_completion = round(sum(s[1] for s in all_stats) / len(all_stats), 1) if all_stats else 0
    class_avg_mastery = round(sum(s[2] for s in all_stats) / len(all_stats), 1) if all_stats else 0
    class_best_completion = max((s[1] for s in all_stats), default=0)
    class_best_mastery = max((s[2] for s in all_stats), default=0)

    return ok({
        "myRank": my_rank,
        "totalStudents": len(all_stats),
        "percentile": round((1 - my_rank / max(len(all_stats), 1)) * 100, 0),
        "items": [
            {"metric": "完成的知识点数", "mine": my_done, "classAvg": class_avg_completion,
             "classBest": class_best_completion, "diff": round(my_done - class_avg_completion, 1)},
            {"metric": "平均掌握率", "mine": my_mastery, "classAvg": class_avg_mastery,
             "classBest": class_best_mastery, "diff": round(my_mastery - class_avg_mastery, 1)},
        ],
    })


# =============================================================================
# 预警（已有）
# =============================================================================

@router.get("/alerts")
def student_alerts(
    level: str = Query("all"),
    status: str = Query("all"),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    course_id: str = Depends(get_current_course_id),
):
    """我的预警（按当前课程隔离）

    课程隔离（2026-09-24）：原实现只按 user_id 过滤，多课程学生会看到其它课程的
    预警（预警本身自带 course_id，取自被预警知识点所属课程）。
    """
    try:
        from ..services.alert_detector import detect_alerts
        detect_alerts(db, [user])
    except Exception as exc:
        db.rollback()
        print(f"[alert-detect] 打开预警列表时刷新跳过（{exc}）")
    base_q = db.query(Alert).filter(
        Alert.user_id == user.user_id,
        Alert.course_id == course_id,
    )
    stats = {
        "red": base_q.filter(Alert.level == "red").count(),
        "yellow": base_q.filter(Alert.level == "yellow").count(),
        "green": base_q.filter(Alert.level == "green").count(),
    }
    open_stats = {
        "red": base_q.filter(Alert.level == "red", Alert.status == "open").count(),
        "yellow": base_q.filter(Alert.level == "yellow", Alert.status == "open").count(),
    }
    q = base_q
    if level and level != "all":
        q = q.filter(Alert.level == level)
    if status and status != "all":
        q = q.filter(Alert.status == status)
    rows = q.order_by(Alert.created_at.desc()).all()

    def alert_to_dict(a: Alert) -> dict:
        return {
            "alertId": a.alert_id, "level": a.level, "type": a.type,
            "title": a.title, "desc": a.desc, "trigger": a.trigger,
            "kpId": a.kp_id, "kp": a.kp_name,
            "detail": loads(a.detail_json) or {},
            "suggestions": loads(a.suggestions_json) or [],
            "createdAt": fmt_dt(a.created_at),
            "status": a.status,
        }

    data = list_response([alert_to_dict(a) for a in rows], len(rows))
    data["stats"] = stats
    data["openStats"] = open_stats
    return ok(data)


@router.put("/alerts/{alert_id}/read")
def read_alert(
    alert_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    alert = db.query(Alert).filter(Alert.alert_id == alert_id).first()
    if not alert:
        return fail("预警不存在", 404)
    # 越权校验：只能标记本人预警为已读
    if alert.user_id != user.user_id:
        return fail("无权操作该预警", 403)
    alert.status = "read"
    db.commit()
    return ok({"alertId": alert_id, "read": True})


# =============================================================================
# 教师私信
# =============================================================================

@router.get("/starter-suggestion")
def starter_suggestion(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    course_id: str = Depends(get_current_course_id),
):
    """新对话输入框的一句草稿。没有近期行为时 text 为空。"""
    if user.role != "student":
        raise HTTPException(status_code=403, detail="只有学生可以获取学习建议")
    from ..services.starter_suggestion import suggestion_text
    return ok({"text": suggestion_text(db, user.user_id, course_id)})


@router.get("/messages")
def student_messages(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    rows = db.query(Message).filter(Message.user_id == user.user_id).order_by(Message.created_at.desc()).all()
    items = [
        {
            "msgId": m.msg_id, "from": m.from_user, "fromName": m.from_name,
            "title": m.title, "content": m.content,
            "time": fmt_dt(m.created_at),
            "read": bool(m.read),
        }
        for m in rows
    ]
    return ok(list_response(items, len(items)))


@router.put("/messages/{msg_id}/read")
def read_message(
    msg_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """标记一条私信/通知为已读"""
    m = db.query(Message).filter(Message.msg_id == msg_id, Message.user_id == user.user_id).first()
    if not m:
        raise HTTPException(status_code=404, detail="消息不存在")
    m.read = 1
    db.commit()
    return ok({"msgId": msg_id, "read": True})


@router.get("/shares")
def list_shares(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    course_id: str = Depends(get_current_course_id),
):
    """学生驾驶舱前沿分享：优先今日全部发布，并附带今天之前的历史分享。"""
    from ..services.frontier_share import list_for_student
    return ok(list_for_student(db, course_id, user.user_id))


@router.post("/shares/{share_id}/read")
def read_share(
    share_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    course_id: str = Depends(get_current_course_id),
):
    """记录学生打开一篇前沿分享。"""
    from ..services.frontier_share import mark_read
    try:
        return ok(mark_read(db, course_id, user.user_id, share_id))
    except LookupError as exc:
        return fail(str(exc), 404)
