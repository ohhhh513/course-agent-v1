import sys
from types import SimpleNamespace
from unittest.mock import patch
from test_p0_practice_integrity import PracticeFixture
from app.services.runtime_health import readiness, dependency_report, agent_runtime


class RuntimeHealthTests(PracticeFixture):
    def test_readiness_distinguishes_scheduler_and_dependency_failures(self):
        with patch("app.services.runtime_health.dependency_report", return_value={"ok": True, "issues": []}), \
             patch.dict(sys.modules, {"app.services.daily_learning_analysis": SimpleNamespace(_scheduler=None)}):
            state = readiness(self.engine)
            self.assertTrue(state["database"]["ready"])
            self.assertFalse(state["ready"])
            self.assertFalse(state["scheduler"]["running"])
        with patch("app.services.runtime_health.dependency_report", return_value={"ok": True, "issues": []}), \
             patch.dict(sys.modules, {"app.services.daily_learning_analysis": SimpleNamespace(_scheduler=SimpleNamespace(running=True))}):
            self.assertTrue(readiness(self.engine)["ready"])

    def test_missing_or_wrong_versions_are_reported_without_paths_or_keys(self):
        with patch("app.services.runtime_health.importlib.metadata.version", return_value="0.0.0"):
            report = dependency_report()
        self.assertFalse(report["ok"])
        self.assertTrue(all(item["reason"] == "version" for item in report["issues"]))
        self.assertNotIn("JWT_SECRET", str(report))

    def test_sdk_request_reports_actual_fallback(self):
        config = SimpleNamespace(agent_runtime="sdk")
        with patch("app.agent_st.agent.config.get_settings", return_value=config), \
             patch("app.agent_st.agent.sdk_runner.available", return_value=False), \
             patch("app.agent_st.agent.llm.chat_available", return_value=True):
            report = agent_runtime()
        self.assertEqual(report["actual"], "legacy")
        self.assertTrue(report["fallback"])
