import json
from pathlib import Path
from unittest.mock import patch
from test_p0_practice_integrity import PracticeFixture
from app.models.question import Question
from app.models.course import Resource
from app.models.intervention import TeacherClassDashboard as Entry
from app.services.rag_sync import install, job_key, run_job, current_records, revision
from app.agent_st.rag.ingest import ingest_question_bank
from app.agent_st.rag.store import ChunkStore


class RagSyncTests(PracticeFixture):
    def setUp(self):
        super().setUp()
        self.store = ChunkStore(Path(self.work.name) / "rag.db")
        self.patches = [patch("app.agent_st.persistence.SessionLocal", self.sessions),
                        patch("app.services.rag_sync._executor.submit"),
                        patch("app.agent_st.rag.ingest.embed_texts", side_effect=lambda xs: [[1., 0.] for _ in xs]),
                        patch("app.agent_st.rag.structure.list_kps", return_value=[])]
        for p in self.patches:
            p.start()
        install(self.sessions)

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        super().tearDown()

    def test_changes_commit_outbox_and_old_chunks_stop_matching_immediately(self):
        ingest_question_bank("CA", self.store)
        records = self.store.load_filtered(course_id="CA")
        self.assertEqual(len(current_records(records, "CA")), 6)
        with self.sessions() as db:
            db.get(Question, "Q1").analysis = "new analysis"
            db.get(Question, "Q2").status = "recycled"
            db.commit()
        self.assertEqual(len(current_records(records, "CA")), 2)
        with self.sessions() as db:
            state = json.loads(db.query(Entry).filter(Entry.data_type == "rag_sync").one().data_json)
            self.assertEqual(state["status"], "pending")
        ingest_question_bank("CA", self.store)
        self.assertEqual(len(current_records(self.store.load_filtered(course_id="CA"), "CA")), 4)

    def test_empty_bank_clears_old_chunks_and_rollback_does_not_queue(self):
        ingest_question_bank("CA", self.store)
        with self.sessions() as db:
            for q in db.query(Question).all():
                q.status = "archived"
            db.commit()
        self.assertEqual(ingest_question_bank("CA", self.store)["chunks"], 0)
        self.assertEqual(self.store.count("CA"), 0)
        with self.sessions() as db:
            before = db.query(Entry).one().data_json
            db.get(Question, "Q1").status = "published"
            db.flush()
            db.rollback()
        with self.sessions() as db:
            self.assertEqual(db.query(Entry).one().data_json, before)

    def test_failure_is_durable_and_retry_updates_same_generation(self):
        with self.sessions() as db:
            db.get(Question, "Q1").analysis = "changed"
            db.commit()
        key = job_key("CA", "bank")
        with patch("app.agent_st.rag.ingest.ingest_question_bank", side_effect=RuntimeError("synthetic")):
            run_job(self.sessions, key, store=self.store)
        with self.sessions() as db:
            self.assertEqual(json.loads(db.query(Entry).one().data_json)["status"], "failed")
        with patch("app.agent_st.rag.ingest.ingest_question_bank", return_value={"ok": True, "chunks": 6}):
            run_job(self.sessions, key, store=self.store)
        with self.sessions() as db:
            self.assertEqual(json.loads(db.query(Entry).one().data_json)["status"], "done")

    def test_late_embedding_cannot_publish_an_outdated_generation(self):
        ingest_question_bank("CA", self.store)
        original = [record.text for record in self.store.load_filtered(course_id="CA")]
        def changed_while_embedding(texts):
            with self.sessions() as db:
                db.get(Question, "Q1").analysis = "concurrent update"
                db.commit()
            return [[1., 0.] for _ in texts]
        with patch("app.agent_st.rag.ingest.embed_texts", side_effect=changed_while_embedding):
            with self.assertRaisesRegex(ValueError, "索引期间发生变化"):
                ingest_question_bank("CA", self.store)
        self.assertEqual([record.text for record in self.store.load_filtered(course_id="CA")], original)

    def test_resource_update_material_visibility_and_deletion_sync(self):
        path = Path(self.work.name) / "fixture.md"
        path.write_text("synthetic teaching material", encoding="utf-8")
        with self.sessions() as db:
            db.add(Resource(res_id="R1", course_id="CA", title="title", type="doc", url="/resources/fixture.md"))
            db.commit()
        key = job_key("CA", "R1")
        with patch("app.agent_st.rag.store.ChunkStore", return_value=self.store), \
             patch("app.media_utils.url_to_path", side_effect=lambda url: path if url else None):
            run_job(self.sessions, key, store=self.store)
            original = self.store.load_filtered(course_id="CA")
            self.assertTrue(current_records(original, "CA"))
            with self.sessions() as db:
                row = db.get(Resource, "R1")
                row.title, row.source = "changed", "出题素材"
                db.commit()
            self.assertFalse(current_records(original, "CA"))
            run_job(self.sessions, key, store=self.store)
            new = self.store.load_filtered(course_id="CA")
            self.assertFalse(current_records(new, "CA"))
            self.assertTrue(current_records(new, "CA", role="teacher"))
            with self.sessions() as db:
                db.delete(db.get(Resource, "R1"))
                db.commit()
            self.assertFalse(current_records(new, "CA", role="teacher"))
            run_job(self.sessions, key, store=self.store)
            self.assertEqual(self.store.count("CA"), 0)
