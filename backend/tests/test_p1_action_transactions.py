import json
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
from fastapi import HTTPException
from test_p0_practice_integrity import PracticeFixture
from app.models.ai import ChatSession, ChatMessage
from app.models.user import User
from app.agent_st import persistence
from app.agent_st.agent import runtime  # registers real tools
from app.services.action_transactions import resolve_action


class ActionTransactionTests(PracticeFixture):
    def setUp(self):
        super().setUp()
        self.factory = patch("app.agent_st.persistence._SessionFactory", self.sessions)
        self.factory.start()
        with self.sessions() as db:
            db.add(ChatSession(session_id="CHAT", user_id="STU", course_id=None))
            db.commit()
            db.add(ChatMessage(session_id="CHAT", role="ai", tool_log=json.dumps([{
                "kind": "action", "action_id": "ACT", "status": "pending", "tool": "import_accounts",
                "args": {"role": "student", "accounts": [{"username": "synthetic_new", "name": "测试",
                                                          "password": "test-secret-123"}]}}])))
            db.commit()

    def tearDown(self):
        self.factory.stop()
        super().tearDown()

    def resolve(self, approve=True, **kwargs):
        return resolve_action(engine=self.engine, user_id=kwargs.get("user_id", "STU"), role="admin",
                              course_id="", action_id="ACT", approve=approve)

    def state(self):
        with self.sessions() as db:
            return json.loads(db.query(ChatMessage).one().tool_log)[0]

    def test_two_approvals_create_one_account_and_retry_returns_full_result(self):
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: self.resolve(), range(2)))
        self.assertEqual(sorted(r["idempotent"] for r in results), [False, True])
        self.assertEqual(results[0]["result"], results[1]["result"])
        self.assertEqual(self.state()["status"], "executed")
        with self.sessions() as db:
            self.assertEqual(db.query(User).filter(User.username == "synthetic_new").count(), 1)

    def test_execute_failure_after_nested_commit_rolls_back_business_and_state(self):
        def fail(*_):
            with persistence.SessionLocal() as db:
                db.add(User(user_id="PARTIAL", username="partial", name="partial", role="student", password="unused"))
                db.commit()
            raise RuntimeError("failure before outer commit")
        with patch("app.agent_st.agent.registry.execute", side_effect=fail):
            with self.assertRaises(RuntimeError):
                self.resolve()
        self.assertEqual(self.state()["status"], "pending")
        with self.sessions() as db:
            self.assertIsNone(db.get(User, "PARTIAL"))
        self.assertFalse(self.resolve()["idempotent"])
        self.assertTrue(self.resolve()["idempotent"])

    def test_approve_reject_race_and_foreign_scope(self):
        def resolve(approve):
            try:
                return self.resolve(approve)["status"]
            except HTTPException as exc:
                return exc.status_code
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(resolve, [True, False]))
        self.assertIn(409, results)
        self.assertIn(self.state()["status"], ("executed", "rejected"))
        with self.assertRaises(HTTPException) as denied:
            self.resolve(user_id="OTHER")
        self.assertEqual(denied.exception.status_code, 403)
