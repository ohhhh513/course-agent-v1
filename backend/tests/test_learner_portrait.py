"""提问习惯：问法归类与跨科目累计。不写数据库，也不保存原话。"""
import sys
from datetime import datetime, timedelta
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

from app.services.learner_portrait import (  # noqa: E402
    apply_ask,
    classify,
    empty_portrait,
    prompt_line,
    view_for,
)


def test_skill_and_tools_decide_intent():
    assert classify("wrong_review", [], "什么是栈", []) == "question_item"
    assert classify("practice", [], "去练习", []) == "practice"
    assert classify("", ["get_system_guide", "prepare_ui_action"], "怎么打开练习", []) is None
    assert classify("", ["get_question", "my_last_attempt"], "这道题为什么错", ["KP001"]) == "question_item"
    assert classify("", ["my_alerts"], "我有哪些预警", []) == "mastery"
    assert classify("", ["resolve_topic"], "栈和队列有什么区别", ["KP001", "KP002"]) == "compare"
    assert classify("", ["resolve_topic", "retrieve_chunks"], "二叉树遍历怎么做", ["KP003"]) == "procedure"
    assert classify("", ["resolve_topic", "retrieve_chunks"], "什么是栈", ["KP004"]) == "concept"


def test_followup_is_same_kp_within_30_minutes():
    start = datetime(2026, 11, 9, 8, 0, 0)
    portrait, followup = apply_ask(
        empty_portrait("stu"), user_id="stu", course_id="C1",
        intent="concept", kp_id="KP001", now=start,
    )
    assert followup is False
    assert portrait["asks"]["concept"] == 1
    portrait, followup = apply_ask(
        portrait, user_id="stu", course_id="C1",
        intent="concept", kp_id="KP001", now=start + timedelta(minutes=10),
    )
    assert followup is True
    assert portrait["followup"] == 1
    assert portrait["byCourse"]["C1"]["concept"] == 2
    portrait, followup = apply_ask(
        portrait, user_id="stu", course_id="C1",
        intent="procedure", kp_id="KP001", now=start + timedelta(minutes=50),
    )
    assert followup is False
    assert portrait["asks"]["procedure"] == 1


def test_other_course_habit_is_used_until_this_course_has_three():
    portrait = empty_portrait("stu")
    now = datetime(2026, 11, 9, 9, 0, 0)
    for _ in range(4):
        portrait, _ = apply_ask(
            portrait, user_id="stu", course_id="OTHER",
            intent="concept", kp_id="KP009", now=now,
        )
        now += timedelta(hours=1)
    view = view_for(portrait, "THIS")
    assert view["scope"] == "cross"
    assert view["habit"] == "问概念"
    line = prompt_line(view)
    assert "先给定义和原因" in line
    assert "不要先推练习" in line
    assert "知识点只用本课的" in line
    assert "不要向学生复述" in line
    assert not any(ch.isdigit() for ch in line)

    for _ in range(3):
        portrait, _ = apply_ask(
            portrait, user_id="stu", course_id="THIS",
            intent="procedure", kp_id="KP010", now=now,
        )
        now += timedelta(hours=1)
    local = view_for(portrait, "THIS")
    assert local["scope"] == "course"
    assert local["habit"] == "问做法"
    local_line = prompt_line(local)
    assert "先写必要步骤" in local_line
    assert not any(ch.isdigit() for ch in local_line)
    assert prompt_line(view_for(empty_portrait("stu"), "THIS")) == ""
