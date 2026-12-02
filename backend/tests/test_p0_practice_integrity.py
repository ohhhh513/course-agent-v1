"""Practice state, snapshot membership and concurrent retry tests on synthetic data."""
import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database import Base, get_db
from app.models import ai, agent_st, alert, checkin, course, graph, intervention, practice, question, tag, user, user_course  # noqa: F401
from app.models.course import Course
from app.models.user import User
from app.models.user_course import UserCourse
from app.models.practice import PracticeSession, AnswerRecord
from app.models.question import Question
from app.middleware.auth import create_jwt
from app.routers.practice import router


class PracticeFixture(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.TemporaryDirectory(prefix="p0-practice-")
        self.engine = create_engine("sqlite:///" + (Path(self.work.name) / "fixture.sqlite").as_posix(),
                                    connect_args={"check_same_thread": False, "timeout": 20})
        Base.metadata.create_all(self.engine)
        self.sessions = sessionmaker(bind=self.engine)
        with self.sessions() as db:
            db.add(Course(course_id="CA", name="A"))
            db.add_all([User(user_id=uid, username=uid, name=uid, role="student", password="unused")
                        for uid in ("STU", "OTHER")])
            db.commit()
            db.add_all([UserCourse(user_id=uid, course_id="CA", role_in_course="student")
                        for uid in ("STU", "OTHER")])
            db.add_all([Question(q_id=qid, course_id="CA", stem=qid, answer="A", type="single",
                                 options='[{"key":"A","text":"yes"},{"key":"B","text":"no"}]',
                                 analysis="explanation", difficulty=3, score=5)
                        for qid in ("Q1", "Q2", "OUTSIDE")])
            db.add(PracticeSession(session_id="PS", user_id="STU", course_id="CA", mode="order",
                                   status="running", total=2,
                                   questions_snapshot=json.dumps([{"qId": "Q1"}, {"qId": "Q2"}])))
            db.commit()
        self.app = FastAPI()
        self.app.include_router(router)

        def fixture_db():
            with self.sessions() as db:
                yield db
        self.app.dependency_overrides[get_db] = fixture_db
        self.headers = {"Authorization": "Bearer " + create_jwt("STU", "student", "unused"), "X-Course-Id": "CA"}
        self.client = TestClient(self.app)
        self.alert_patch = patch("app.services.alert_detector.detect_alerts")
        self.alerts = self.alert_patch.start()

    def tearDown(self):
        self.alert_patch.stop()
        self.client.close()
        self.engine.dispose()
        self.work.cleanup()

    def submit(self, **values):
        return self.client.post("/api/v1/practice/answers", headers=self.headers,
                                json={"sessionId": "PS", "qId": "Q1", "answer": "A", **values})

    def finish(self):
        return self.client.post("/api/v1/practice/sessions/PS/finish", headers=self.headers).json()


class PracticeIntegrityTests(PracticeFixture):
    def test_blank_and_multi_answers_keep_normal_feedback_and_retry_behavior(self):
        from app.services.blank_questions import pack_blank
        packed = pack_blank("队列遵循____原则", "先进先出|FIFO")
        with self.sessions() as db:
            q = db.get(Question, "Q1")
            q.type, q.stem, q.answer = "blank", "队列遵循____原则", packed["stored_answer"]
            q.options = json.dumps(packed["options"], ensure_ascii=False)
            db.get(Question, "Q2").type = "multi"
            db.get(Question, "Q2").answer = "AB"
            db.commit()
        first = self.submit(answer='["FIFO"]').json()["data"]
        self.assertTrue(first["correct"])
        self.assertTrue(first["blankResults"][0]["correct"])
        self.assertEqual(self.submit(answer='["FIFO"]').json()["code"], 0)
        self.assertTrue(self.submit(qId="Q2", answer="AB").json()["data"]["correct"])
        self.assertEqual(self.finish()["data"]["accuracy"], 100.0)

    def test_retry_is_idempotent_and_different_answer_is_rejected(self):
        first = self.submit().json()
        self.assertEqual(first["code"], 0)
        self.assertEqual(self.submit(durationSeconds=999).json()["data"], first["data"])
        self.assertEqual(self.submit(answer="B").json()["code"], 409)
        with self.sessions() as db:
            self.assertEqual(db.query(AnswerRecord).count(), 1)
            self.assertEqual(db.get(PracticeSession, "PS").correct, 1)
        self.assertEqual(self.alerts.call_count, 1)
        report = self.finish()["data"]
        self.assertEqual((report["correct"], report["accuracy"]), (1, 50.0))
        self.assertEqual(self.submit().json()["code"], 0)
        self.assertEqual(self.submit(qId="Q2").json()["code"], 409)
        self.assertEqual(self.finish()["data"]["accuracy"], 50.0)

    def test_snapshot_owner_and_state_are_enforced(self):
        self.assertEqual(self.submit(qId="OUTSIDE").json()["code"], 400)
        other = {**self.headers, "Authorization": "Bearer " + create_jwt("OTHER", "student", "unused")}
        self.assertEqual(self.client.post("/api/v1/practice/answers", headers=other,
                         json={"sessionId": "PS", "qId": "Q1", "answer": "A"}).json()["code"], 403)
        with self.sessions() as db:
            db.get(PracticeSession, "PS").status = "abandoned"
            db.commit()
        self.assertEqual(self.submit().json()["code"], 409)
        self.assertEqual(self.finish()["code"], 409)
        with self.sessions() as db:
            db.get(PracticeSession, "PS").status = "running"
            db.get(PracticeSession, "PS").mode = "exam"
            db.commit()
        self.assertEqual(self.submit().json()["code"], 403)
        self.assertEqual(self.finish()["code"], 403)

    def test_input_validation(self):
        self.assertEqual(self.submit(durationSeconds=-1).status_code, 422)
        self.assertEqual(self.submit(answer="x" * 10001).status_code, 422)
        for body in ({"mode": "exam"}, {"mode": "order", "count": -1}, {"difficulty": 0}):
            self.assertEqual(self.client.post("/api/v1/practice/sessions", headers=self.headers,
                                              json=body).status_code, 422)

    def test_concurrent_duplicate_has_one_record_and_one_score(self):
        def send(_):
            with TestClient(self.app) as client:
                return client.post("/api/v1/practice/answers", headers=self.headers,
                                   json={"sessionId": "PS", "qId": "Q1", "answer": "A"}).json()["code"]
        with ThreadPoolExecutor(max_workers=8) as pool:
            self.assertEqual(list(pool.map(send, range(8))), [0] * 8)
        with self.sessions() as db:
            self.assertEqual(db.query(AnswerRecord).count(), 1)
            self.assertEqual(db.get(PracticeSession, "PS").correct, 1)
        self.assertEqual(self.finish()["data"]["accuracy"], 50.0)

    def test_finish_and_submit_are_serialized(self):
        def finish_or_submit(finish):
            with TestClient(self.app) as client:
                if finish:
                    return client.post("/api/v1/practice/sessions/PS/finish", headers=self.headers).json()
                return client.post("/api/v1/practice/answers", headers=self.headers,
                                   json={"sessionId": "PS", "qId": "Q1", "answer": "A"}).json()
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(finish_or_submit, (True, False)))
        self.assertEqual(results[0]["code"], 0)
        self.assertIn(results[1]["code"], (0, 409))
        with self.sessions() as db:
            ps = db.get(PracticeSession, "PS")
            count = db.query(AnswerRecord).count()
            self.assertEqual(ps.status, "finished")
            self.assertEqual(ps.correct, count)
            self.assertEqual(ps.accuracy, count / 2 * 100)

    def test_legacy_duplicates_do_not_inflate_report(self):
        with self.sessions() as db:
            for qid in ("Q1", "Q1", "OUTSIDE"):
                db.add(AnswerRecord(session_id="PS", user_id="STU", course_id="CA", q_id=qid,
                                     my_answer="A", correct_answer="A", is_correct=1, duration_seconds=10))
            db.commit()
        report = self.finish()["data"]
        self.assertEqual((report["correct"], report["accuracy"], report["durationSeconds"]), (1, 50.0, 10))
        with self.sessions() as db:
            self.assertEqual(db.query(AnswerRecord).count(), 3)


if __name__ == "__main__":
    unittest.main()
