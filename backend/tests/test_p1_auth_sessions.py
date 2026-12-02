"""Password changes and logout invalidate actual API/media authentication on synthetic data."""
import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient
from jose import jwt
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.config import settings
from app.database import Base, get_db
from app.models import ai, agent_st, alert, checkin, course, graph, intervention, practice, question, tag, user, user_course  # noqa: F401
from app.middleware.auth import create_jwt, decode_jwt, hash_password, RESOURCE_SESSION_COOKIE
from app.models.course import Course, Resource
from app.models.intervention import TeacherClassDashboard
from app.models.user import User
from app.models.user_course import UserCourse
from app.routers.auth import router as auth_router
from app.routers.admin import router as admin_router
from app.routers.files import mount_frontend
from app.services.auth_sessions import REVOCATION_TYPE


class AuthSessionTests(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.TemporaryDirectory(prefix="p1-auth-")
        root = Path(self.work.name)
        (root / "assets").mkdir()
        (root / "index.html").write_text("public", encoding="utf-8")
        (root / "resources/CA/R1").mkdir(parents=True)
        (root / "resources/CA/R1/file.pdf").write_bytes(b"fixture")
        self.engine = create_engine("sqlite:///" + (root / "db.sqlite").as_posix(),
                                    connect_args={"check_same_thread": False})
        Base.metadata.create_all(self.engine)
        self.sessions = sessionmaker(bind=self.engine)
        self.password_hash = hash_password("old-pass-123")
        with self.sessions() as db:
            db.add(Course(course_id="CA", name="fixture"))
            db.add_all([User(user_id=uid, username=uid, name=uid, role=role, password=self.password_hash)
                        for uid, role in (("STU", "student"), ("TEA", "teacher"), ("ADM", "admin"))])
            db.commit()
            db.add_all([UserCourse(user_id=uid, course_id="CA", role_in_course=role)
                        for uid, role in (("STU", "student"), ("TEA", "teacher"))])
            db.add(Resource(res_id="R1", course_id="CA", title="fixture", type="doc",
                            source="教师上传", url="/resources/CA/R1/file.pdf"))
            db.commit()
        app = FastAPI()
        app.include_router(auth_router)
        app.include_router(admin_router)
        mount_frontend(app, root)
        def fixture_db():
            with self.sessions() as db:
                yield db
        app.dependency_overrides[get_db] = fixture_db
        self.app = app
        self.client = TestClient(app)

    def tearDown(self):
        self.client.close()
        self.engine.dispose()
        self.work.cleanup()

    def login(self, uid="STU", password="old-pass-123"):
        response = self.client.post("/api/v1/auth/login", json={"username": uid, "password": password})
        self.assertEqual(response.json()["code"], 0, response.text)
        return response.json()["data"]["token"]

    def profile(self, token):
        return self.client.get("/api/v1/auth/profile", headers={"Authorization": "Bearer " + token})

    def test_password_change_invalidates_all_old_tokens_and_media_cookie(self):
        first, second = self.login(), self.login()
        self.assertNotEqual(decode_jwt(first)["jti"], decode_jwt(second)["jti"])
        self.assertEqual(self.client.get("/resources/CA/R1/file.pdf").status_code, 200)
        response = self.client.post("/api/v1/auth/change-password", headers={"Authorization": "Bearer " + first},
                                   json={"currentPassword": "old-pass-123", "password": "new-pass-123"})
        self.assertTrue(response.json()["data"]["reauthenticate"])
        self.assertEqual(self.profile(first).status_code, 401)
        self.assertEqual(self.profile(second).status_code, 401)
        self.assertEqual(self.client.get("/resources/CA/R1/file.pdf").status_code, 401)
        fresh = self.login(password="new-pass-123")
        self.assertEqual(self.profile(fresh).status_code, 200)

    def test_logout_revokes_only_current_token_even_if_copied_to_another_client(self):
        first, other = self.login(), self.login()
        response = self.client.post("/api/v1/auth/logout", headers={"Authorization": "Bearer " + first})
        self.assertEqual(response.json()["code"], 0)
        self.assertNotIn(RESOURCE_SESSION_COOKIE, self.client.cookies)
        self.assertEqual(self.profile(first).status_code, 401)
        with TestClient(self.app) as copy:
            copy.cookies.set(RESOURCE_SESSION_COOKIE, first)
            self.assertEqual(copy.get("/resources/CA/R1/file.pdf").status_code, 401)
        self.assertEqual(self.profile(other).status_code, 200)
        with self.sessions() as db:
            rows = db.query(TeacherClassDashboard).filter_by(data_type=REVOCATION_TYPE).all()
            self.assertEqual(len(rows), 1)
            self.assertNotIn(first, rows[0].data_json)
            self.assertNotIn(self.password_hash, rows[0].data_json)

    def test_admin_reset_invalidates_existing_student_token(self):
        student = self.login()
        admin = self.login("ADM")
        response = self.client.put("/api/v1/admin/users/STU", headers={"Authorization": "Bearer " + admin},
                                   json={"password": "reset-pass-123"})
        self.assertEqual(response.json()["code"], 0, response.text)
        self.assertEqual(self.profile(student).status_code, 401)
        self.assertEqual(self.profile(admin).status_code, 200)
        self.assertEqual(self.profile(self.login(password="reset-pass-123")).status_code, 200)

    def test_deleted_account_and_legacy_expired_or_wrong_version_tokens_are_rejected(self):
        token = self.login()
        payload = decode_jwt(token)
        for change in ({"pv": "0" * 64}, {"jti": ""}, {"exp": datetime.now(timezone.utc) - timedelta(seconds=1)}):
            altered = jwt.encode({**payload, **change}, settings.JWT_SECRET, algorithm=settings.JWT_ALGORITHM)
            self.assertEqual(self.profile(altered).status_code, 401)
        legacy = jwt.encode({"sub": "STU", "role": "student", "exp": payload["exp"]},
                            settings.JWT_SECRET, algorithm=settings.JWT_ALGORITHM)
        self.assertEqual(self.profile(legacy).status_code, 401)
        admin = self.login("ADM")
        removed = self.client.delete("/api/v1/admin/users/STU", headers={"Authorization": "Bearer " + admin})
        self.assertEqual(removed.json()["code"], 0, removed.text)
        self.assertEqual(self.profile(token).status_code, 401)

    def test_concurrent_and_anonymous_logout_are_safe(self):
        token = self.login()
        def logout(_):
            with TestClient(self.app) as client:
                return client.post("/api/v1/auth/logout", headers={"Authorization": "Bearer " + token}).json()["code"]
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(list(pool.map(logout, (0, 1))), [0, 0])
        self.assertEqual(self.profile(token).status_code, 401)
        self.client.cookies.clear()
        self.assertEqual(self.client.post("/api/v1/auth/logout").json()["code"], 0)

    def test_teacher_normal_login_stays_available_and_revoke_records_expire(self):
        token = self.login("TEA")
        self.assertEqual(self.profile(token).status_code, 200)
        with self.sessions() as db:
            db.add(TeacherClassDashboard(class_id=None, data_type=REVOCATION_TYPE, data_key="old",
                                         data_json=json.dumps({"userId": "TEA", "expiresAt": 1})))
            db.commit()
        self.client.post("/api/v1/auth/logout", headers={"Authorization": "Bearer " + token})
        with self.sessions() as db:
            self.assertFalse(db.query(TeacherClassDashboard).filter_by(data_key="old").first())


if __name__ == "__main__":
    unittest.main()
