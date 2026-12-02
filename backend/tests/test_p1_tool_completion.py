import asyncio
import unittest
from unittest.mock import patch
from app.agent_st.agent.context import ToolContext
from app.agent_st.agent.runtime import _run_tool
from app.agent_st.agent.sdk_runner import _make_invoker
from app.agent_st.agent.completion import completion_notice


class ToolCompletionTests(unittest.TestCase):
    def context(self):
        return ToolContext(store=None, flow_id="explain", user_id="STU", extra={"role": "student"})

    def test_legacy_and_sdk_status_match_persisted_result(self):
        for result in ({"ok": False, "error": "failed"}, {"pending": True}, {"needsChoice": True}, {"ok": True}):
            ctx = self.context()
            with patch("app.agent_st.agent.runtime.execute", return_value=result):
                events, _ = _run_tool("fixture", {}, ctx)
            self.assertEqual(events[-1]["ok"], ctx.tool_log[-1]["ok"])
            sdk_events, ctx = [], self.context()
            with patch("app.agent_st.agent.sdk_runner.execute", return_value=result):
                asyncio.run(_make_invoker("fixture", ctx, sdk_events.append)(None, "{}"))
            self.assertEqual(sdk_events[-1]["ok"], ctx.tool_log[-1]["ok"])
            self.assertEqual(events[-1]["ok"], result.get("ok") is True)

    def test_fake_button_claim_has_honest_manual_entry_and_real_actions_keep_buttons(self):
        ctx = self.context()
        self.assertIn("没有生成可点击", completion_notice("点击下方的按钮查看预警", ctx))
        self.assertEqual(completion_notice("请从左侧预警与提醒查看", ctx), "")
        ctx.turn["actions"] = [{"kind": "navigate", "view": "alerts"}]
        self.assertEqual(completion_notice("点击下方按钮", ctx), "")

    def test_known_page_gets_a_real_click_only_suggestion(self):
        ctx = self.context()
        notice = completion_notice("点下面的「去预警与提醒」可以查看完整清单。", ctx)
        self.assertEqual(notice, "")
        self.assertEqual(ctx.turn["actions"], [{"kind": "navigate", "label": "去预警与提醒", "view": "alerts"}])
        self.assertEqual(ctx.tool_log[-1]["ok"], True)
