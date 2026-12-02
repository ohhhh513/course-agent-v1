"""Exam isolation across practice, tools and RAG; uses synthetic DB/files only."""
import json
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from test_p0_practice_integrity import PracticeFixture
from app.agent_st.agent.context import ToolContext
from app.agent_st.agent.tools import bank, analytics, rag, topic
from app.agent_st.rag.retrieve import retrieve_chunks
from app.agent_st.rag.schema import ChunkRecord
from app.agent_st.rag.store import ChunkStore
from app.models.graph import GraphNode
from app.models.intervention import TeacherClassDashboard
from app.models.practice import AnswerRecord
from app.models.question import Question
from app.models.user import User
from app.models.user_course import UserCourse
from app.middleware.auth import create_jwt
from app.routers.student_exams import router as student_exams
from app.routers.teacher_exams import router as teacher_exams
from app.services.exam_visibility import protected_question_ids, can_read_figure


class ExamVisibilityTests(PracticeFixture):
    def setUp(self):
        super().setUp()
        self.app.include_router(student_exams)
        self.app.include_router(teacher_exams)
        self.context = ToolContext(store=None, flow_id="explain", user_id="STU",
                                   extra={"courseId": "CA", "role": "student"})
        self.teacher = {**self.headers, "Authorization": "Bearer " + create_jwt("TEA", "teacher", "unused")}
        with self.sessions() as db:
            db.add(User(user_id="TEA", username="TEA", name="teacher", role="teacher", password="unused"))
            db.add(UserCourse(user_id="TEA", course_id="CA", role_in_course="teacher"))
            db.add(GraphNode(id="KP001", course_id="CA", graph_type="knowledge", name="synthetic"))
            db.get(Question, "Q1").kp_id = "KP001"
            db.get(Question, "Q1").options = '[{"key":"A","text":"yes","right":true},{"key":"B","text":"no","right":false}]'
            db.get(Question, "Q1").figure_json = '{"imageUrl":"/resources/question-figures/CA/abcdef.png"}'
            db.add(TeacherClassDashboard(data_type="exam_paper", data_key="EP1",
                                         data_json=json.dumps(self.paper("EP1", ["Q1"]))))
            db.add(AnswerRecord(session_id="PS", user_id="STU", course_id="CA", q_id="Q1",
                                 my_answer="B", correct_answer="A", is_correct=0))
            db.commit()
        self.persistence_patch = patch("app.agent_st.persistence.SessionLocal", self.sessions)
        self.persistence_patch.start()

    def tearDown(self):
        self.persistence_patch.stop()
        super().tearDown()

    def paper(self, paper_id, qids):
        return {"paperId": paper_id, "userId": "TEA", "courseId": "CA", "title": paper_id,
                "status": "published", "revision": 1, "totalScore": 100, "scoreMode": "auto",
                "items": [{"id": qid, "sourceQId": qid, "score": 100 / len(qids),
                           "question": {"type": "single", "stem": "exam " + qid,
                                        "difficulty": 3, "chapterId": "", "kpIds": ["KP001"],
                                        "options": [{"key": "A", "text": "yes", "right": True},
                                                    {"key": "B", "text": "no", "right": False}],
                                        "answer": "A", "analysis": "secret solution",
                                        "figureJson": {"imageUrl": "/resources/question-figures/CA/abcdef.png"}}}
                          for qid in qids]}

    def protected(self, user="STU", role="student"):
        with self.sessions() as db:
            return protected_question_ids(db, user, "CA", role)

    def start_exam(self):
        response = self.client.post("/api/v1/practice/exams/EP1/attempts", headers=self.headers)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["data"]

    def finish_exam(self, attempt):
        aid = attempt["attemptId"]
        self.assertEqual(self.client.put(f"/api/v1/practice/exams/attempts/{aid}/answers",
                         headers=self.headers, json={"itemId": "Q1", "answer": "A"}).json()["code"], 0)
        result = self.client.post(f"/api/v1/practice/exams/attempts/{aid}/finish", headers=self.headers)
        self.assertEqual(result.status_code, 200, result.text)
        return result.json()["data"]

    def test_pending_question_is_not_in_practice_pool_snapshot_or_wrong_book(self):
        self.assertEqual(self.protected(), {"Q1"})
        self.assertEqual(self.submit().json()["code"], 403)
        current = self.client.get("/api/v1/practice/sessions/current", headers=self.headers).json()["data"]
        self.assertEqual([item["qId"] for item in current["questions"]], ["Q2"])
        questions = self.client.get("/api/v1/practice/sessions/PS/questions", headers=self.headers).json()["data"]
        self.assertEqual([item["qId"] for item in questions], ["Q2"])
        wrong = self.client.get("/api/v1/practice/wrong-book", headers=self.headers).json()["data"]
        self.assertEqual(wrong["total"], 0)
        self.assertEqual(self.client.get("/api/v1/practice/wrong-book/Q1/detail", headers=self.headers).json()["code"], 404)
        pool = self.client.get("/api/v1/practice/kp-pool", headers=self.headers).json()["data"]
        self.assertEqual(pool["total"], 2)
        fresh = self.client.post("/api/v1/practice/sessions", headers=self.headers,
                                json={"mode": "order", "qIds": ["Q1", "Q2"]}).json()["data"]
        self.assertEqual([item["qId"] for item in fresh["questions"]], ["Q2"])

    def test_teacher_publishing_new_question_immediately_protects_it(self):
        item = self.paper("unused", ["Q1"])["items"][0]
        item["sourceQId"] = ""
        response = self.client.post("/api/v1/teacher/exams", headers=self.teacher,
                                   json={"title": "new paper", "publish": True, "items": [item]})
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()["data"]
        qid = data["items"][0]["sourceQId"]
        self.assertTrue(qid.startswith("EX"))
        self.assertIn(qid, self.protected())
        self.assertIn("error", bank.get_question(self.context, qid, include_answer=True))
        fresh = self.client.post("/api/v1/practice/sessions", headers=self.headers,
                                json={"mode": "order", "qIds": [qid]}).json()["data"]
        self.assertEqual(fresh["total"], 0)

    def test_exam_uses_dedicated_routes_without_answer_flags(self):
        attempt = self.start_exam()
        question = attempt["questions"][0]
        self.assertNotIn("answer", question)
        self.assertTrue(all(set(option) == {"key", "text"} for option in question["options"]))
        self.assertEqual(self.client.get("/api/v1/practice/sessions/current?mode=exam", headers=self.headers).status_code, 422)
        sid = attempt["sessionId"]
        self.assertEqual(self.client.get(f"/api/v1/practice/sessions/{sid}/questions", headers=self.headers).json()["code"], 403)
        self.assertEqual(self.submit(sessionId=sid).json()["code"], 403)
        self.assertEqual(self.client.post(f"/api/v1/practice/sessions/{sid}/finish", headers=self.headers).json()["code"], 403)
        self.assertEqual(self.protected(), {"Q1"})
        result = self.finish_exam(attempt)
        self.assertEqual(result["score"], 100)
        self.assertEqual(self.protected(), set())
        self.assertEqual(self.protected("OTHER"), {"Q1"})
        fresh = self.client.post("/api/v1/practice/sessions", headers=self.headers,
                                json={"mode": "order", "qIds": ["Q1"]}).json()["data"]
        self.assertTrue(all(set(option) == {"key", "text"} for option in fresh["questions"][0]["options"]))

    def test_shared_question_stays_protected_and_running_snapshot_survives_edit(self):
        attempt = self.start_exam()
        with self.sessions() as db:
            row = db.query(TeacherClassDashboard).filter_by(data_type="exam_paper", data_key="EP1").one()
            row.data_json = json.dumps(self.paper("EP1", ["Q2"]))
            db.commit()
        self.assertEqual(self.protected(), {"Q1", "Q2"})
        with self.sessions() as db:
            db.add(TeacherClassDashboard(data_type="exam_paper", data_key="EP2",
                                         data_json=json.dumps(self.paper("EP2", ["Q1"]))))
            db.commit()
        self.finish_exam(attempt)
        self.assertEqual(self.protected(), {"Q1"})

    def test_question_tools_refuse_pending_exam_but_teacher_can_read(self):
        self.assertIn("error", bank.get_question(self.context, "Q1", include_answer=True))
        self.assertNotIn("question", self.context.turn)
        self.assertIn("error", analytics.my_last_attempt(self.context, "Q1"))
        self.assertEqual(bank.get_question(self.context, "Q2", include_answer=True)["answer"], "A")
        self.context.extra["role"] = "teacher"
        self.context.user_id = "TEA"
        self.assertEqual(bank.get_question(self.context, "Q1", include_answer=True)["answer"], "A")
        self.assertEqual(self.protected("TEA", "teacher"), set())
        response = self.client.get("/api/v1/teacher/exams/EP1", headers=self.teacher)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["data"]["items"][0]["question"]["answer"], "A")

    def test_rag_filters_before_ranking_and_rechecks_accumulated_hits(self):
        store = ChunkStore(Path(self.work.name) / "rag.sqlite")
        store.upsert_many([ChunkRecord(chunk_id=cid, text="shared term", source_type=kind,
                                        source_id="fixture", course_id="CA", q_id=qid)
                           for cid, kind, qid in (("secret", "question_analysis", "Q1"),
                                                   ("legacy", "question_stem", ""),
                                                   ("public", "textbook", ""))])
        with patch("app.agent_st.rag.retrieve.embed_texts", return_value=[[1.0]]):
            hits = retrieve_chunks("shared term", course_id="CA", store=store,
                                   top_k=1, exclude_q_ids=self.protected())
            self.assertEqual([hit["chunk_id"] for hit in hits], ["public"])
            self.assertEqual(len(retrieve_chunks("shared term", course_id="CA", store=store)), 3)
        secret = {"chunk_id": "old", "score": 1.0, "q_id": "Q1", "source_type": "question_analysis"}
        self.context.turn.update(retrieval_scope=("CA", None, ()), retrieval_hits=[secret])
        with patch.object(rag, "retrieve_impl", return_value=[]) as retrieval:
            result = rag.retrieve_chunks(self.context, "term")
            self.assertEqual(result["hits"], [])
            self.assertEqual(retrieval.call_args.kwargs["exclude_q_ids"], {"Q1"})
        with patch.object(topic, "resolve_topic_impl", return_value={}) as resolver:
            topic.resolve_topic(self.context, q_id="Q1")
            self.assertEqual(resolver.call_args.kwargs["exclude_q_ids"], {"Q1"})

    def test_question_image_requires_exam_start_and_preserves_display_after_start(self):
        url = "/resources/question-figures/CA/abcdef.png"
        with self.sessions() as db:
            self.assertFalse(can_read_figure(db, db.get(User, "STU"), "CA", url))
            self.assertTrue(can_read_figure(db, db.get(User, "TEA"), "CA", url))
        self.start_exam()
        with self.sessions() as db:
            self.assertTrue(can_read_figure(db, db.get(User, "STU"), "CA", url))
