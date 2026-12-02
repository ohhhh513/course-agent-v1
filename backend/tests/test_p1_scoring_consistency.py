"""The same synthetic answers must yield the same rates across HTTP, tools and reports."""
import json
from unittest.mock import patch

from test_p0_practice_integrity import PracticeFixture
from app.agent_st.agent.context import ToolContext
from app.agent_st.agent.tools import analytics, teacher_analytics
from app.middleware.auth import create_jwt
from app.models.course import Course
from app.models.graph import GraphNode, LearningPath
from app.models.practice import AnswerRecord, PracticeSession
from app.models.question import Question
from app.models.user import User
from app.models.user_course import UserCourse
from app.routers.graph import router as graph_router, _mastery_from_records
from app.routers.student import router as student_router
from app.routers.teacher import router as teacher_router, analysis_router, question_router
from app.services.scoring import quiz_accuracy_by_kp, quiz_stats_by_kp, overall_accuracy, kp_accuracy_detail
from app.services.report_facts import collect_report_facts, ReportScope


class ScoringConsistencyTests(PracticeFixture):
    def setUp(self):
        super().setUp()
        for router in (graph_router, student_router, teacher_router, analysis_router, question_router):
            self.app.include_router(router)
        with self.sessions() as db:
            db.add(Course(course_id="CB", name="other course"))
            db.add(User(user_id="TEA", username="TEA", name="teacher", role="teacher", password="unused"))
            db.add_all([UserCourse(user_id="TEA", course_id="CA", role_in_course="teacher"),
                        UserCourse(user_id="STU", course_id="CB", role_in_course="student")])
            db.add_all([GraphNode(id=kp, course_id=cid, graph_type="knowledge", name=kp, chapter="第1章")
                        for kp, cid in (("KP1", "CA"), ("KP2", "CA"), ("KP0", "CA"), ("KPB", "CB"))])
            for qid, kp, tags in (("Q1", "KP1", ["KP2"]), ("Q2", "KP2", ["KP1"]), ("OUTSIDE", "KP0", [])):
                question = db.get(Question, qid)
                question.kp_id, question.kp_ids = kp, json.dumps(tags)
            db.add(Question(q_id="QB", course_id="CB", kp_id="KPB", stem="other course", answer="A"))
            db.add(PracticeSession(session_id="PSB", user_id="STU", course_id="CB", mode="order"))
            for uid in ("STU", "OTHER"):
                for i, kp in enumerate(("KP1", "KP2", "KP0")):
                    db.add(LearningPath(user_id=uid, course_id="CA", kp_id=kp, name=kp, chapter="第1章", step=i))
            db.add(LearningPath(user_id="STU", course_id="CB", kp_id="KPB", name="KPB", step=0))
            db.commit()
            for qid, kp, cid, correct, sid in (("Q1", "KP1", "CA", 0, "PS"),
                                               ("Q1", "KP1", "CA", 1, "PS"),
                                               ("Q2", "KP2", "CA", 0, "PS"),
                                               ("QB", "KPB", "CB", 1, "PSB")):
                db.add(AnswerRecord(session_id=sid, user_id="STU", course_id=cid, q_id=qid,
                                     kp_id=kp, is_correct=correct, duration_seconds=10))
                db.flush()
            db.commit()
        self.teacher = {**self.headers, "Authorization": "Bearer " + create_jwt("TEA", "teacher", "unused")}
        self.context = ToolContext(store=None, flow_id="explain", user_id="STU",
                                   extra={"role": "student", "courseId": "CA"})
        self.persistence_patch = patch("app.agent_st.persistence.SessionLocal", self.sessions)
        self.persistence_patch.start()

    def tearDown(self):
        self.persistence_patch.stop()
        super().tearDown()

    def data(self, path, headers=None):
        response = self.client.get("/api/v1" + path, headers=headers or self.headers)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["code"], 0, response.text)
        return response.json()["data"]

    def test_scoring_graph_matrix_and_tools_agree_on_latest_and_secondary_kps(self):
        with self.sessions() as db:
            expected = quiz_accuracy_by_kp(db, "STU", course_id="CA")
            self.assertEqual(expected, {"KP1": (76.9, 2), "KP2": (23.1, 2)})
            self.assertEqual(_mastery_from_records("STU", db, "CA"), {"KP1": 76.9, "KP2": 23.1})
            self.assertEqual(overall_accuracy(db, "STU", "CA")["accuracy"], 50.0)
            self.assertIsNone(overall_accuracy(db, "OTHER", "CA")["accuracy"])
            self.assertEqual(kp_accuracy_detail(db, "STU", "KP2", course_id="CA")["rate"], 23.1)
        graph = self.data("/graph?type=knowledge")
        rates = {node["id"]: node["quizMastery"] for node in graph["nodes"]}
        self.assertEqual(rates, {"KP1": 76.9, "KP2": 23.1, "KP0": None})
        matrix = self.data("/student/mastery/matrix")
        items = {item["kpId"]: item for chapter in matrix for item in chapter["items"]}
        self.assertEqual(items["KP1"]["quizMastery"], 76.9)
        self.assertEqual((items["KP2"]["correct"], items["KP2"]["questions"]), (1, 2))
        self.assertIsNone(items["KP0"]["quizMastery"])
        self.assertEqual(analytics.breakdown(self.context, "KP1")["rate"], 76.9)
        detail = self.data("/graph/kp/KP1")
        self.assertEqual((detail["quizAccuracy"], detail["quizSampleCount"]), (76.9, 2))
        self.assertEqual(detail["classQuizAccuracy"], 76.9)

    def test_teacher_dashboard_heatmap_profile_and_bank_use_same_scoped_records(self):
        dashboard = self.data("/teacher/dashboard", self.teacher)
        rates = {row["kpId"]: row["mastery"] for row in dashboard["kpRanking"]}
        self.assertEqual(rates, {"KP1": 76.9, "KP2": 23.1})
        students = self.data("/teacher/students", self.teacher)["list"]
        self.assertEqual(next(row for row in students if row["userId"] == "STU")["correctRate"], 50.0)
        self.assertIsNone(next(row for row in students if row["userId"] == "OTHER")["correctRate"])
        profile = self.data("/teacher/students/STU/profile", self.teacher)
        self.assertEqual(profile["metrics"]["accuracy"], 50.0)
        heatmap = self.data("/teacher/heatmap?type=mastery", self.teacher)
        self.assertIn(76.9, [value for row in heatmap["data"] for value in row])
        bank = self.data("/question/bank", self.teacher)
        self.assertEqual(next(row for row in bank["list"] if row["qId"] == "Q1")["correctRate"], 100.0)

    def test_teacher_tools_count_each_question_once_and_exclude_other_course(self):
        context = ToolContext(store=None, flow_id="explain", user_id="TEA",
                              extra={"role": "teacher", "courseId": "CA"})
        overview = teacher_analytics.class_overview(context)
        self.assertEqual((overview["avgQuizAccuracy"], overview["studentsWithRecords"]), (50.0, 1))
        profile = teacher_analytics.student_profile(context, "STU")
        self.assertEqual((profile["overallAccuracy"], profile["answeredQuestions"]), (50.0, 2))

    def test_report_current_and_period_rates_use_the_shared_weighted_reducer(self):
        with self.sessions() as db:
            teacher = db.get(User, "TEA")
            report = collect_report_facts(db, teacher, ReportScope("CA"))
        text = json.dumps(report, ensure_ascii=False)
        self.assertIn("76.9", text)
        self.assertIn("23.1", text)
        self.assertNotIn("other course", text)
