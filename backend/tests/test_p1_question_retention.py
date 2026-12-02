import json
from test_p0_exam_visibility import ExamVisibilityTests
from app.models.question import Question
from app.models.practice import AnswerRecord
from app.routers.teacher import question_router


class QuestionRetentionTests(ExamVisibilityTests):
    def setUp(self):
        super().setUp()
        self.app.include_router(question_router)

    def test_recycle_reads_preserve_expired_question_and_answers(self):
        with self.sessions() as db:
            q = db.get(Question, "Q1")
            q.status, q.source_ref_locator = "recycled", "2000-01-01T00:00:00"
            db.commit()
        data = self.client.get("/api/v1/question/recycle", headers=self.teacher).json()["data"]
        self.assertFalse(data["list"][0]["canPermanentlyDelete"])
        denied = self.client.delete("/api/v1/question/Q1/permanent", headers=self.teacher).json()
        self.assertEqual(denied["code"], 409)
        with self.sessions() as db:
            self.assertIsNotNone(db.get(Question, "Q1"))
            self.assertEqual(db.query(AnswerRecord).count(), 1)

    def test_snapshot_reference_blocks_delete_but_unreferenced_question_can_be_removed(self):
        for qid in ("Q2", "OUTSIDE"):
            self.assertEqual(self.client.delete(f"/api/v1/question/{qid}", headers=self.teacher).json()["code"], 0)
        self.assertEqual(self.client.delete("/api/v1/question/Q2/permanent", headers=self.teacher).json()["code"], 409)
        self.assertEqual(self.client.delete("/api/v1/question/OUTSIDE/permanent", headers=self.teacher).json()["code"], 0)
        self.assertEqual(self.submit(qId="Q2").json()["code"], 0)

    def test_running_exam_can_finish_after_question_recycled(self):
        attempt = self.start_exam()
        self.client.delete("/api/v1/question/Q1", headers=self.teacher)
        self.finish_exam(attempt)
