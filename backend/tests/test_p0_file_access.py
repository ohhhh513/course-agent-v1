"""File access boundaries on a synthetic database and synthetic filesystem only."""
import tempfile
import unittest
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database import Base, get_db
from app.models import ai, agent_st, alert, checkin, course, graph, intervention, practice, question, tag, user, user_course  # noqa: F401
from app.models.course import Course, Resource
from app.models.user import User
from app.models.user_course import UserCourse
from app.middleware.auth import create_jwt, hash_password, RESOURCE_SESSION_COOKIE
from app.routers.auth import router as auth_router
from app.routers.course import router as course_router
from app.routers.files import mount_frontend, PUBLIC_PAGES


class FileAccessTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.work = tempfile.TemporaryDirectory(prefix="p0-files-")
        cls.root = Path(cls.work.name)
        (cls.root / "assets/js").mkdir(parents=True)
        (cls.root / "assets/js/app.js").write_text("/* public */", encoding="utf-8")
        for page in PUBLIC_PAGES:
            (cls.root / page).write_text("<h1>frontend</h1>", encoding="utf-8")
        for relative in ("backend/app/.env", "backend/app/data/course_agent.db", ".git/HEAD",
                         "resources/CA/R1/book.pdf", "resources/CA/R2/material.pdf",
                         "resources/CA/R3/slides.pptx", "resources/CA/R3/slides.pptx.preview.pdf",
                         "resources/covers/R2.jpg", "resources/CA/unregistered.pdf"):
            path = cls.root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"0123456789")
        cls.engine = create_engine("sqlite:///" + (cls.root / "fixture.sqlite").as_posix(),
                                   connect_args={"check_same_thread": False})
        Base.metadata.create_all(cls.engine)
        cls.sessions = sessionmaker(bind=cls.engine)
        with cls.sessions() as db:
            db.add_all([Course(course_id="CA", name="A"), Course(course_id="CB", name="B")])
            password = hash_password("fixture123")
            cls.password_hash = password
            db.add_all([User(user_id=uid, username=uid, name=uid, password=password, role=role)
                        for uid, role in (("FILE_STU", "student"), ("FILE_OTHER", "student"),
                                          ("FILE_TEACHER", "teacher"))])
            db.commit()
            db.add_all([UserCourse(user_id=uid, course_id=cid, role_in_course=role)
                        for uid, cid, role in (("FILE_STU", "CA", "student"),
                                               ("FILE_OTHER", "CB", "student"),
                                               ("FILE_TEACHER", "CA", "teacher"))])
            db.add_all([Resource(res_id=rid, course_id="CA", title=rid, type=kind,
                                 url="/resources/CA/" + rid + "/" + filename, source=source)
                        for rid, filename, source, kind in (
                            ("R1", "book.pdf", "教师上传", "doc"),
                            ("R2", "material.pdf", "出题素材", "doc"),
                            ("R3", "slides.pptx", "教师上传", "ppt"))])
            db.commit()
        cls.app = FastAPI()
        cls.app.include_router(auth_router)
        cls.app.include_router(course_router)
        mount_frontend(cls.app, cls.root)

        def fixture_db():
            with cls.sessions() as db:
                yield db
        cls.app.dependency_overrides[get_db] = fixture_db

    @classmethod
    def tearDownClass(cls):
        cls.engine.dispose()
        cls.work.cleanup()

    def setUp(self):
        self.client = TestClient(self.app)
        self.student = {"Authorization": "Bearer " + create_jwt("FILE_STU", "student", self.password_hash)}
        self.teacher = {"Authorization": "Bearer " + create_jwt("FILE_TEACHER", "teacher", self.password_hash)}
        self.other = {"Authorization": "Bearer " + create_jwt("FILE_OTHER", "student", self.password_hash)}

    def tearDown(self):
        self.client.close()

    def test_only_public_frontend_files_are_exposed(self):
        for path in ("/", "/student.html", "/teacher.html", "/admin.html", "/assets/js/app.js"):
            self.assertEqual(self.client.get(path).status_code, 200, path)
        for path in ("/backend/app/.env", "/backend/app/data/course_agent.db", "/.git/HEAD",
                     "/AGENTS.md", "/fixture.sqlite", "/rewrite/happy.html"):
            self.assertEqual(self.client.head(path).status_code, 404, path)

    def test_course_media_requires_login_and_membership(self):
        path = "/resources/CA/R1/book.pdf"
        self.assertEqual(self.client.get(path).status_code, 401)
        self.assertEqual(self.client.get(path, headers=self.other).status_code, 403)
        response = self.client.get(path, headers=self.student)
        self.assertEqual(response.content, b"0123456789")
        self.assertEqual(response.headers["cache-control"], "private, no-store")
        self.assertEqual(self.client.get("/assets" + path, headers=self.other).status_code, 403)
        self.assertEqual(self.client.get("/assets" + path, headers=self.student).status_code, 200)

    def test_material_and_its_cover_are_teacher_only(self):
        for path in ("/resources/CA/R2/material.pdf", "/resources/covers/R2.jpg"):
            self.assertEqual(self.client.get(path, headers=self.student).status_code, 403)
            self.assertEqual(self.client.get(path, headers=self.teacher).status_code, 200)
        self.assertEqual(self.client.get("/resources/CA/unregistered.pdf", headers=self.student).status_code, 404)

    def test_media_range_head_and_presentation_preview(self):
        path = "/resources/CA/R1/book.pdf"
        response = self.client.get(path, headers={**self.student, "Range": "bytes=2-5"})
        self.assertEqual(response.status_code, 206)
        self.assertEqual(response.content, b"2345")
        self.assertEqual(response.headers["content-range"], "bytes 2-5/10")
        self.assertEqual(self.client.head(path, headers=self.student).headers["content-length"], "10")
        self.assertEqual(self.client.get(path, headers={**self.student, "Range": "bytes=20-"}).status_code, 416)
        self.assertEqual(self.client.get("/resources/CA/R3/slides.pptx.preview.pdf", headers=self.student).status_code, 200)
        for path in ("/resources/%2e%2e/backend/app/.env", "/resources/CA%5cR1%5cbook.pdf"):
            self.assertEqual(self.client.get(path, headers=self.student).status_code, 404)

    def test_login_refresh_and_logout_manage_resource_cookie_only(self):
        login = self.client.post("/api/v1/auth/login", json={"username": "FILE_STU", "password": "fixture123"})
        self.assertEqual(login.json()["code"], 0)
        self.assertIn("HttpOnly", login.headers["set-cookie"])
        self.assertIn(RESOURCE_SESSION_COOKIE, self.client.cookies)
        self.assertEqual(self.client.get("/resources/CA/R1/book.pdf").status_code, 200)
        # The cookie grants no authentication to the business API.
        self.assertEqual(self.client.get("/api/v1/auth/profile").status_code, 401)
        self.client.post("/api/v1/auth/logout")
        self.assertNotIn(RESOURCE_SESSION_COOKIE, self.client.cookies)
        self.assertEqual(self.client.get("/resources/CA/R1/book.pdf").status_code, 401)
        self.assertEqual(self.client.get("/api/v1/course/my", headers=self.student).status_code, 200)
        self.assertEqual(self.client.get("/resources/CA/R1/book.pdf").status_code, 200)


if __name__ == "__main__":
    unittest.main()
