"""起始草稿：同一件事按问法写成不同的话，不带次数和正确率。"""
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

from app.services.starter_suggestion import alert_phrase, phrase  # noqa: E402


def test_wrong_with_weaker_prereq_follows_habit():
    concept = phrase("wrong", "二叉树遍历", "concept", "树")
    drill = phrase("wrong", "二叉树遍历", "practice", "树")
    assert concept == "我在「二叉树遍历」上做错了，请把「树」的定义，以及它怎么影响「二叉树遍历」，一次讲清楚"
    assert drill == "我在「二叉树遍历」上做错了，先带我练「树」里同类的题"
    assert "正确率" not in concept and "习惯" not in concept
    assert not any(ch.isdigit() for ch in concept)


def test_wrong_without_prereq_and_unfinished_practice():
    assert phrase("wrong", "二叉树遍历", "concept") == "我刚做错了「二叉树遍历」，把定义、原因和易错步骤一次讲清楚"
    assert phrase("wrong", "二叉树遍历", "question_item") == "我刚做错了「二叉树遍历」，用一道同类题带我做一遍"
    assert phrase("practice", "二叉树遍历", "concept") == "我有一套「二叉树遍历」没做完，把剩下的步骤讲完"
    assert phrase("practice", "二叉树遍历", "practice") == "我想把「二叉树遍历」没做完的题继续练"


def test_alert_advice_follows_the_student_not_a_fixed_quiz_count():
    plain = alert_phrase("二叉树遍历", wrong_hits=11, all_wrong=True)
    concept = alert_phrase("二叉树遍历", "树", "concept")
    drill = alert_phrase("二叉树遍历", "树", "practice", wrong_hits=3, all_wrong=True)
    stalled = alert_phrase("二叉树遍历", "树", "practice", wrong_hits=11, all_wrong=True)
    assert plain["type"] == "explain" and "一次讲清楚" in plain["text"]
    assert "5 道" not in plain["text"] and "习惯" not in plain["text"]
    assert concept["type"] == "explain" and concept["kpName"] == "树"
    assert "前置「树」" in concept["text"]
    assert drill["type"] == "practice" and "先做前置「树」" in drill["text"]
    assert stalled["type"] == "explain" and "前置「树」" in stalled["text"]


def test_empty_name_is_not_a_suggestion():
    assert phrase("alert", "") == ""
    assert phrase("continue", "栈", "") == "我想继续弄清「栈」"
