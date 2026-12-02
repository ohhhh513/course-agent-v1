"""All legacy intervention methods are closed before their handlers can read/write."""
from test_p0_practice_integrity import PracticeFixture

from app.middleware.auth import create_jwt
from app.models.intervention import Intervention, InterventionTemplate
from app.models.user import User
from app.models.user_course import UserCourse
from app.routers.intervention import intervention_router, report_router, student_report_router


class InterventionClosedTests(PracticeFixture):
    def setUp(self):
        super().setUp()
        for router in (intervention_router, report_router, student_report_router):
            self.app.include_router(router)
        with self.sessions() as db:
            for uid, role in (("TEA", "teacher"), ("ADMIN", "admin")):
                db.add(User(user_id=uid, username=uid, name=uid, role=role, password="unused"))
                db.add(UserCourse(user_id=uid, course_id="CA", role_in_course=role))
            db.add(Intervention(iv_id="EXISTING", title="must stay pending", status="pending"))
            db.commit()

    def test_every_registered_intervention_method_is_closed_and_has_no_side_effects(self):
        bodies = {"/templates": {"name": "must not be saved"}, "/{iv_id}/confirm": {"steps": ["x"]}}
        for route in intervention_router.routes:
            path = route.path.replace("{iv_id}", "EXISTING")
            for method in route.methods:
                if method in ("HEAD", "OPTIONS"):
                    continue
                for uid, role, expected in (("TEA", "teacher", 410), ("ADMIN", "admin", 410),
                                             ("STU", "student", 403), (None, None, 401)):
                    headers = {"X-Course-Id": "CA"}
                    if uid:
                        headers["Authorization"] = "Bearer " + create_jwt(uid, role, "unused")
                    suffix = route.path.removeprefix("/api/v1/intervention")
                    response = self.client.request(method, path, headers=headers,
                                                   json=bodies.get(suffix, {}))
                    self.assertEqual(response.status_code, expected, (method, path, role, response.text))
                    if expected == 410:
                        self.assertIn("暂未开放", response.json()["detail"])
        with self.sessions() as db:
            self.assertEqual(db.query(Intervention).count(), 1)
            self.assertEqual(db.get(Intervention, "EXISTING").status, "pending")
            self.assertEqual(db.query(InterventionTemplate).count(), 0)

    def test_reports_remain_available(self):
        teacher = {**self.headers, "Authorization": "Bearer " + create_jwt("TEA", "teacher", "unused")}
        for path, headers in (("/api/v1/report/list", teacher),
                              ("/api/v1/student/reports/list", self.headers)):
            response = self.client.get(path, headers=headers)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()["code"], 0)
