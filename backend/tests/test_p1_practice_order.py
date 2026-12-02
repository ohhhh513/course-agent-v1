import json
from unittest.mock import patch
from test_p0_practice_integrity import PracticeFixture
from app.models.graph import GraphNode, GraphLink
from app.models.question import Question


class PracticeOrderTests(PracticeFixture):
    def setUp(self):
        super().setUp()
        with self.sessions() as db:
            db.add_all([GraphNode(id=cid, graph_type="chapter", course_id="CA", name=name)
                        for cid, name in (("CH2", "乙章"), ("CH9", "第9章"), ("CH10", "第10章"))])
            db.add_all([GraphNode(id=kid, graph_type="knowledge", course_id="CA", chapter=chapter, name=kid)
                        for kid, chapter in (("KP10", "乙章"), ("KP2", "乙章"), ("KP9", "第9章"), ("KP20", "第10章"))])
            db.add(GraphLink(course_id="CA", graph_type="knowledge", source="KP10", target="KP2", relation="pre"))
            for qid, kid in (("Q2", "KP10"), ("Q1", "KP2"), ("OUTSIDE", "KP20")):
                db.get(Question, qid).kp_id = kid
            db.add(Question(q_id="Q10", course_id="CA", kp_id="KP10", stem="Q10", answer="A"))
            db.add(Question(q_id="Q9", course_id="CA", kp_id="KP9", kp_ids='["KP9","KP20"]', stem="Q9", answer="A"))
            db.commit()

    def start(self, **options):
        return self.client.post("/api/v1/practice/sessions", headers=self.headers,
                                json={"mode": "order", "count": 20, **options}).json()["data"]

    def test_curriculum_natural_id_prerequisite_order_and_snapshot_restore(self):
        expected = ["Q2", "Q10", "Q1", "Q9", "OUTSIDE"]
        for _ in range(2):
            result = self.start()
            self.assertEqual([q["qId"] for q in result["questions"]], expected)
        sid = result["sessionId"]
        fresh = self.client.get(f"/api/v1/practice/sessions/{sid}/questions", headers=self.headers).json()["data"]
        current = self.client.get("/api/v1/practice/sessions/current?mode=order", headers=self.headers).json()["data"]
        self.assertEqual([q["qId"] for q in fresh], expected)
        self.assertEqual([q["qId"] for q in current["questions"]], expected)

    def test_selected_kps_use_curriculum_order_and_other_modes_keep_sampler(self):
        result = self.start(kpIds=["KP20", "KP10", "KP2"])
        self.assertEqual([q["qId"] for q in result["questions"]], ["Q2", "Q10", "Q1", "Q9", "OUTSIDE"])
        with patch("random.sample", side_effect=lambda rows, count: list(reversed(rows))[:count]) as sample:
            self.start(mode="wrong", qIds=["Q1", "Q2"])
            self.assertEqual(sample.call_count, 1)
