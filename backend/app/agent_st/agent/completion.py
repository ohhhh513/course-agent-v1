"""Final UI claims must be backed by a real action in this turn."""
import re


def completion_notice(text, ctx):
    claim_pattern = r"(?:点击?|点选|点一下).{0,24}(?:按钮|卡片)|(?:点击?|点选|点一下).{0,8}(?:下方|下面|以下)|(?:下方|下面).{0,16}(?:按钮|确认卡)"
    claims_button = re.search(claim_pattern, text or "")
    has_action = bool(ctx.turn.get("actions") or ctx.turn.get("pending_actions") or any(
        entry.get("kind") == "ui_action" and entry.get("plan") for entry in ctx.tool_log))
    if not claims_button or has_action:
        return ""
    role = (ctx.extra or {}).get("role")
    # Only a unique, existing, object-free page may be supplied as a suggestion.
    # This never executes navigation or a business action.
    from .ui_actions import action_catalogue
    from .registry import execute, tool_ok
    sentences = [sentence for sentence in re.split(r"[。！？\n]", text) if re.search(claim_pattern, sentence)]
    candidates = [spec for spec in action_catalogue().values() if spec["role"] == role
                  and spec["id"].startswith(str(role) + ".page.") and not spec.get("entity")
                  and not spec.get("execute") and not spec.get("fields") and
                  any(spec["title"] in sentence for sentence in sentences)]
    if len(candidates) == 1:
        spec = candidates[0]
        args = {"kind": "navigate", "label": "去" + spec["title"], "view": spec["view"]}
        result = execute("suggest_action", args, ctx)
        ctx.tool_log.append({"kind": "tool", "name": "suggest_action", "args": args,
                             "ok": tool_ok(result)})
        if tool_ok(result):
            return ""
    entry = {"student": "左侧导航中的课程图谱、学习资源、智能练习、我的学情或预警与提醒",
             "teacher": "左侧导航中的对应教学管理页面",
             "admin": "左侧导航中的账号管理或课程管理"}.get(role, "页面导航")
    return f"\n\n界面提示更正：本轮没有生成可点击的按钮，前文按钮提示无效。请通过{entry}手动进入；页面尚未跳转。"
