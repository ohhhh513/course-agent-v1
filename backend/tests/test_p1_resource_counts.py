"""Course-scoped resource counts, including multi-tag rebind/delete and transaction failures."""
import io
import json
from pathlib import Path
from unittest.mock import patch

from pypdf import PdfWriter
from sqlalchemy.orm import sessionmaker

from test_p0_practice_integrity import PracticeFixture
from app.middleware.auth import create_jwt
from app.models.course import Course, Resource
from app.models.graph import GraphNode, LearningPath
from app.models.user import User
from app.models.user_course import UserCourse
from app.routers.teacher import router
from app.services.learning_path import sync_res_count


class ResourceCountTests(PracticeFixture):
    def setUp(self):
        super().setUp()
        self.sessions = sessionmaker(bind=self.engine, autoflush=False)
        self.app.include_router(router)
        self.root = Path(self.work.name) / "resources"
        self.root.mkdir()
        with self.sessions() as db:
            db.add(Course(course_id="CB", name="other"))
            db.add(User(user_id="TEA", username="TEA", name="teacher", role="teacher", password="unused"))
            db.commit()
            db.add_all([UserCourse(user_id="TEA", course_id=cid, role_in_course="teacher") for cid in ("CA", "CB")])
            db.add_all([GraphNode(id=kp, course_id=cid, graph_type="knowledge", name=kp)
                        for kp, cid in (("KP1", "CA"), ("KP2", "CA"), ("KP3", "CA"), ("KPB", "CB"))])
            db.add_all([LearningPath(user_id="STU", course_id=cid, kp_id=kp, name=kp, step=i,
                                     res_count=1 if cid == "CB" else 0)
                        for i, (kp, cid) in enumerate((("KP1", "CA"), ("KP2", "CA"), ("KP3", "CA"), ("KPB", "CB")))])
            db.add(Resource(res_id="R9000", course_id="CB", title="other", type="doc", kp_id="KPB",
                            source="教师上传", url=""))
            db.commit()
        self.teacher = {**self.headers, "Authorization": "Bearer " + create_jwt("TEA", "teacher", "unused")}
        self.patches = [patch("app.media_utils.RESOURCES_DIR", self.root),
                        patch("app.routers.teacher.COVERS_DIR", Path(self.work.name) / "covers"),
                        patch("app.routers.teacher.generate_cover", return_value=""),
                        patch("app.routers.teacher._run_rag_ingest"),
                        patch("app.agent_st.rag.store.ChunkStore")]
        for item in self.patches:
            value = item.start()
        value.return_value.delete_source_prefix.return_value = 0

    def tearDown(self):
        for item in reversed(self.patches):
            item.stop()
        super().tearDown()

    def upload(self, tags=None, material=False):
        output = io.BytesIO()
        writer = PdfWriter()
        writer.add_blank_page(width=200, height=200)
        writer.write(output)
        return self.client.post("/api/v1/teacher/resources/upload", headers=self.teacher,
                                data={"resourceType": "doc", "kpIds": json.dumps(tags or ["KP1", "KP2"]),
                                      "forQuestion": "true" if material else "false"},
                                files={"file": ("fixture.pdf", output.getvalue(), "application/pdf")})

    def counts(self):
        with self.sessions() as db:
            return {row.kp_id: row.res_count for row in db.query(LearningPath).all()}

    def test_upload_rebind_and_delete_refresh_all_affected_tags_in_only_current_course(self):
        response = self.upload()
        self.assertEqual(response.json()["code"], 0, response.text)
        rid = response.json()["data"]["resId"]
        self.assertEqual(self.counts(), {"KP1": 1, "KP2": 1, "KP3": 0, "KPB": 1})
        updated = self.client.put(f"/api/v1/teacher/resources/{rid}", headers=self.teacher,
                                  json={"kpIds": ["KP2", "KP3"]})
        self.assertEqual(updated.json()["code"], 0, updated.text)
        self.assertEqual(self.counts(), {"KP1": 0, "KP2": 1, "KP3": 1, "KPB": 1})
        deleted = self.client.delete(f"/api/v1/teacher/resources/{rid}", headers=self.teacher)
        self.assertEqual(deleted.json()["code"], 0, deleted.text)
        self.assertEqual(self.counts(), {"KP1": 0, "KP2": 0, "KP3": 0, "KPB": 1})
        self.assertFalse((self.root / "CA" / rid / "fixture.pdf").exists())

    def test_material_is_excluded_and_foreign_course_tags_are_rejected(self):
        material = self.upload(material=True)
        self.assertEqual(material.json()["code"], 0, material.text)
        self.assertEqual(self.counts(), {"KP1": 0, "KP2": 0, "KP3": 0, "KPB": 1})
        self.assertEqual(self.upload(tags=["KPB"]).json()["code"], 400)
        rid = material.json()["data"]["resId"]
        response = self.client.put(f"/api/v1/teacher/resources/{rid}", headers=self.teacher,
                                   json={"kpIds": ["KPB"]})
        self.assertEqual(response.json()["code"], 400)

    def test_metadata_and_counts_roll_back_together_on_sync_failure(self):
        rid = self.upload().json()["data"]["resId"]
        with patch("app.services.learning_path.sync_res_count", side_effect=RuntimeError("injected sync failure")):
            with self.assertRaisesRegex(RuntimeError, "injected sync failure"):
                self.client.put(f"/api/v1/teacher/resources/{rid}", headers=self.teacher,
                                json={"kpIds": ["KP3"]})
        with self.sessions() as db:
            self.assertEqual(json.loads(db.get(Resource, rid).kp_ids), ["KP1", "KP2"])
        self.assertEqual(self.counts(), {"KP1": 1, "KP2": 1, "KP3": 0, "KPB": 1})

    def test_failed_upload_does_not_publish_files_or_database_record(self):
        with patch("app.services.learning_path.sync_res_count", side_effect=RuntimeError("injected sync failure")):
            with self.assertRaisesRegex(RuntimeError, "injected sync failure"):
                self.upload()
        with self.sessions() as db:
            self.assertEqual(db.query(Resource).filter(Resource.course_id == "CA").count(), 0)
        self.assertEqual(list(self.root.rglob("*.pdf")), [])

    def test_service_requires_course_and_flushes_pending_changes(self):
        with self.sessions() as db:
            with self.assertRaises(TypeError):
                sync_res_count(db)
            with self.assertRaises(ValueError):
                sync_res_count(db, "")
            db.add(Resource(res_id="RFLUSH", course_id="CA", title="pending", type="doc", kp_id="KP1"))
            self.assertEqual(sync_res_count(db, "CA", ["KP1"]), 1)
            db.commit()
        self.assertEqual(self.counts()["KP1"], 1)
