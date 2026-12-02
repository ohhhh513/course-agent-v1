import json
from fastapi import HTTPException
from test_p0_practice_integrity import PracticeFixture
from app.models.ai import ChatMessage, ChatSession
from app.models.agent_st import STQuestionDraft
from app.services.draft_revocation import revoke, can_revoke
from app.routers.ai import router as ai_router
from app.models.user import User


class DraftRevocationTests(PracticeFixture):
    def setUp(self):
        super().setUp()
        with self.sessions() as db:
            db.add(ChatSession(session_id="CHAT", user_id="STU", course_id="CA"))
            db.commit()
            db.add_all([STQuestionDraft(draft_id=did, course_id="CA", user_id="STU", status="draft")
                        for did in ("D1", "D2", "UNRELATED")])
            db.add(ChatMessage(session_id="CHAT", role="ai", content="original answer", tool_log=json.dumps([
                {"kind": "action", "tool": "save_question_batch", "status": "executed",
                 "result": {"draft_ids": ["D1", "D2"]}}])))
            db.commit()
            self.mid = db.query(ChatMessage).one().id

    def test_batch_revoke_is_atomic_idempotent_and_preserves_history(self):
        with self.sessions() as db:
            self.assertTrue(can_revoke(db, db.get(ChatMessage, self.mid), "STU", "CA"))
            result = revoke(db, self.mid, "STU", "CA")
            self.assertEqual(result["revoked"], ["D1", "D2"])
            self.assertIsNotNone(db.get(STQuestionDraft, "UNRELATED"))
            self.assertEqual(db.get(ChatMessage, self.mid).content, "original answer")
            self.assertTrue(revoke(db, self.mid, "STU", "CA")["idempotent"])

    def test_published_or_foreign_draft_blocks_entire_batch(self):
        for field, value in (("status", "published"), ("user_id", "OTHER")):
            with self.sessions() as db:
                draft = db.get(STQuestionDraft, "D2")
                draft.status, draft.user_id = "draft", "STU"
                setattr(draft, field, value)
                db.commit()
                with self.assertRaises(HTTPException) as error:
                    revoke(db, self.mid, "STU", "CA")
                self.assertEqual(error.exception.status_code, 409)
                self.assertIsNotNone(db.get(STQuestionDraft, "D1"))
                self.assertIsNotNone(db.get(STQuestionDraft, "D2"))

    def test_foreign_message_cannot_be_used_as_a_draft_delete_endpoint(self):
        with self.sessions() as db:
            with self.assertRaises(HTTPException) as error:
                revoke(db, self.mid, "OTHER", "CA")
            self.assertEqual(error.exception.status_code, 404)

    def test_route_denies_student_and_returns_owned_persistent_message_identity(self):
        self.app.include_router(ai_router)
        path = f"/api/v1/ai/messages/{self.mid}/revoke-drafts"
        self.assertEqual(self.client.post(path, headers=self.headers).status_code, 403)
        with self.sessions() as db:
            db.get(User, "STU").role = "teacher"
            db.commit()
        history = self.client.get("/api/v1/ai/sessions/CHAT/messages", headers=self.headers).json()["data"]
        self.assertEqual(history[0]["messageId"], self.mid)
        self.assertTrue(history[0]["canRevokeDrafts"])
        self.assertEqual(self.client.post(path, headers=self.headers).json()["code"], 0)
