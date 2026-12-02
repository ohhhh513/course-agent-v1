from __future__ import annotations

import json
import time
import uuid
from datetime import datetime

from app.agent_st.rag.bank import existing_q_ids
from app.agent_st.rag.validate import validate_question
from app.utils import fmt_dt


class AgentStore:
    """原型 AgentStore 的正式版适配器。

    会话/消息写入正式系统的 chat_sessions / chat_messages（复用 D2 决策，
    前端历史会话 UI 零改动）；出题草稿写入 st_question_drafts（按 user_id
    归属个人 + 按 course_id 归属课程，绝不写入 questions 正式题库）。
    不再使用独立 agent.db。

    草稿**只落库**，不再写本地 JSON 副本（原 sidecar 的落盘路径与库解耦，
    测试时会把临时库的草稿泄漏到真实工作区、留下孤儿文件，已整体移除）。

    course_id 是本 store 的隔离边界：会话与草稿都要带上它，
    否则多课程下会串数据、且按课程过滤的列表查询看不到自己刚写的数据。
    """

    def __init__(self, user_id: str = "", course_id: str = ""):
        from .. import persistence

        self.persistence = persistence
        self.user_id = user_id or ""
        self.course_id = course_id or ""

    # ------------------------------------------------------------------
    # 会话（chat_sessions / chat_messages）
    # ------------------------------------------------------------------
    def ensure_session(self, session_id: str | None, flow_id: str) -> str:
        db = self.persistence.SessionLocal()
        try:
            ChatSession = self.persistence.ChatSession
            sid = session_id
            if sid:
                row = db.query(ChatSession).filter(ChatSession.session_id == sid).first()
                if row:
                    # 属主校验：他人会话一律另开新会话，避免跨用户串写
                    if self.user_id and row.user_id and row.user_id != self.user_id:
                        sid = None
                    # 课程校验：跨课程复用会话等于把两门课的对话串在一起
                    elif self.course_id and row.course_id and row.course_id != self.course_id:
                        sid = None
                    else:
                        return sid
            sid = sid or f"CH{uuid.uuid4().hex[:10].upper()}"
            db.add(ChatSession(
                session_id=sid, user_id=self.user_id or None,
                course_id=self.course_id or None,
                title="", flow_id=flow_id, rounds=0,
            ))
            db.commit()
            return sid
        finally:
            db.close()

    def add_message(self, session_id: str, role: str, content: str, tool_log: list | None = None) -> int:
        """随消息落库的 JSON 元数据，不存文件字节。附件项保存随机 ID、名称、MIME 和大小，供历史预览与重新编辑恢复。"""
        db = self.persistence.SessionLocal()
        try:
            ChatSession, ChatMessage = self.persistence.ChatSession, self.persistence.ChatMessage
            # 原型角色 user/assistant → 正式 me/ai
            formal_role = {"user": "me", "assistant": "ai"}.get(role, role)
            message = ChatMessage(
                session_id=session_id,
                role=formal_role,
                content=content,
                time_str=time.strftime("%H:%M"),
                tool_log=json.dumps(tool_log, ensure_ascii=False) if tool_log else "[]",
            )
            db.add(message)
            session = db.query(ChatSession).filter(ChatSession.session_id == session_id).first()
            if session:
                if formal_role == "me" and not session.title:
                    session.title = (content or "新会话")[:50]
                session.rounds = (session.rounds or 0) + (1 if formal_role == "ai" else 0)
            db.flush()
            message_id = message.id
            db.commit()
            return message_id
        finally:
            db.close()

    def history(self, session_id: str, limit: int = 12) -> list[dict]:
        db = self.persistence.SessionLocal()
        try:
            ChatMessage = self.persistence.ChatMessage
            rows = (
                db.query(ChatMessage)
                .filter(
                    ChatMessage.session_id == session_id,
                    ChatMessage.role.in_(["me", "ai"]),
                )
                .order_by(ChatMessage.id.desc())
                .limit(limit)
                .all()
            )
            rows = list(reversed(rows))
            # 正式 me/ai → 原型 user/assistant
            return [{"role": {"me": "user", "ai": "assistant"}.get(r.role, r.role),
                     "content": r.content} for r in rows]
        finally:
            db.close()

    # ------------------------------------------------------------------
    # 出题草稿（st_question_drafts，按 user_id + course_id 隔离）
    # ------------------------------------------------------------------
    def save_draft(self, payload: dict, batch_id: str = "") -> dict:
        check = validate_question(
            payload, course_id=self.course_id, used_q_ids=self.reserved_q_ids()
        )
        draft_id = f"QD{uuid.uuid4().hex[:10].upper()}"
        status = "draft" if check["ok"] else "invalid"
        db = self.persistence.SessionLocal()
        try:
            STQuestionDraft = self.persistence.STQuestionDraft
            db.add(STQuestionDraft(
                draft_id=draft_id,
                user_id=self.user_id or None,
                course_id=self.course_id or None,
                batch_id=batch_id,
                payload_json=json.dumps(payload, ensure_ascii=False),
                status=status,
                errors_json=json.dumps(check["errors"], ensure_ascii=False),
            ))
            db.commit()
        finally:
            db.close()
        return {"draft_id": draft_id, "status": status, "errors": check["errors"],
                "q_id": payload.get("q_id")}

    def save_drafts(self, payloads: list[dict], batch_id: str = "") -> list[dict]:
        """一次事务保存同一批已通过校验的题目草稿。"""
        from app.agent_st.rag.bank import next_ai_q_id
        STQuestionDraft = self.persistence.STQuestionDraft

        reserved = self.reserved_q_ids()
        rows = []
        saved = []
        for source in payloads:
            payload = dict(source)
            q_id = next_ai_q_id(self.course_id, reserved=reserved)
            reserved.add(q_id)
            payload["q_id"] = q_id
            check = validate_question(
                payload,
                course_id=self.course_id,
                used_q_ids=reserved - {q_id},
            )
            if not check["ok"]:
                raise ValueError("批量保存前再次校验失败：" + "；".join(check["errors"]))
            draft_id = f"QD{uuid.uuid4().hex[:10].upper()}"
            status = "draft"
            rows.append(STQuestionDraft(
                draft_id=draft_id,
                user_id=self.user_id or None,
                course_id=self.course_id or None,
                batch_id=batch_id,
                payload_json=json.dumps(payload, ensure_ascii=False),
                status=status,
                errors_json=json.dumps(check["errors"], ensure_ascii=False),
            ))
            saved.append({
                "draft_id": draft_id,
                "status": status,
                "errors": check["errors"],
                "q_id": q_id,
                "payload": payload,
            })

        db = self.persistence.SessionLocal()
        try:
            db.add_all(rows)
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()
        return saved

    def list_drafts(
        self, limit: int = 50, user_id: str | None = None, course_id: str | None = None
    ) -> list[dict]:
        db = self.persistence.SessionLocal()
        try:
            STQuestionDraft = self.persistence.STQuestionDraft
            q = db.query(STQuestionDraft)
            if user_id:
                q = q.filter(STQuestionDraft.user_id == user_id)
            if course_id:
                q = q.filter(STQuestionDraft.course_id == course_id)
            rows = q.order_by(STQuestionDraft.created_at.desc()).limit(limit).all()
            out = []
            for row in rows:
                payload = json.loads(row.payload_json or "{}")
                out.append({
                    "draft_id": row.draft_id,
                    "status": row.status,
                    "created_at": fmt_dt(row.created_at, "%Y-%m-%d %H:%M:%S"),
                    "errors": json.loads(row.errors_json or "[]"),
                    "q_id": payload.get("q_id"),
                    "chapter_id": payload.get("chapter_id"),
                    "kp_id": payload.get("kp_id"),
                    "question": payload.get("question"),
                    "payload": payload,
                })
            return out
        finally:
            db.close()

    def draft_q_ids(self) -> set[str]:
        """本课程已有草稿占用的题号集合（防止同一课程内重复分配 AI 号）"""
        if not self.course_id:
            return set()
        db = self.persistence.SessionLocal()
        try:
            STQuestionDraft = self.persistence.STQuestionDraft
            rows = (
                db.query(STQuestionDraft.payload_json)
                .filter(STQuestionDraft.course_id == self.course_id)
                .all()
            )
        finally:
            db.close()
        ids: set[str] = set()
        for (payload_json,) in rows:
            try:
                qid = str(json.loads(payload_json or "{}").get("q_id") or "").strip()
            except json.JSONDecodeError:
                continue
            if qid:
                ids.add(qid)
        return ids

    def reserved_q_ids(self) -> set[str]:
        """本课程已被占用的题号 = 正式题库已发布题号 ∪ 本课程草稿题号。"""
        if not self.course_id:
            return set()
        return existing_q_ids(self.course_id) | self.draft_q_ids()

    def set_last_tool_log(self, session_id: str, tool_log: list, draft_id: str = "", message_id: int | None = None) -> None:
        """运行层指定 message_id 精确回填；省略时保留旧调用的最后消息语义。"""
        db = self.persistence.SessionLocal()
        try:
            ChatMessage = self.persistence.ChatMessage
            row = (
                db.query(ChatMessage)
                .join(self.persistence.ChatSession, ChatMessage.session_id == self.persistence.ChatSession.session_id)
                .filter(ChatMessage.session_id == session_id, ChatMessage.role == "ai",
                        self.persistence.ChatSession.user_id == self.user_id,
                        self.persistence.ChatSession.course_id == (self.course_id or None),
                        *([ChatMessage.id == message_id] if message_id is not None else []))
                .order_by(ChatMessage.id.desc())
                .first()
            )
            if row:
                row.tool_log = json.dumps(tool_log, ensure_ascii=False)
                if draft_id:
                    row.draft_id = draft_id
                db.commit()
        finally:
            db.close()

    # ------------------------------------------------------------------
    # 待批准动作（P2c）：落在 chat_messages.tool_log 里，不建表
    # ------------------------------------------------------------------
    @staticmethod
    def _actions_of(tool_log_text: str) -> list[dict]:
        """从 tool_log JSON 里挑出动作条目（kind == "action"）。"""
        try:
            items = json.loads(tool_log_text or "[]")
        except json.JSONDecodeError:
            return []
        if not isinstance(items, list):
            return []
        return [x for x in items if isinstance(x, dict) and x.get("kind") == "action"]

    def find_action(self, user_id: str, course_id: str, action_id: str) -> tuple[int, dict] | None:
        """在「当前用户 + 当前作用域」的会话里找这个待批准动作。

        作用域口径：`course_id` 非空 = 该课程下的会话；**空串 = 平台级会话**
        （`course_id IS NULL`，管理员治理会话走这条，见 /admin/agent/actions/*）。

        返回 `(chat_message.id, action)`，找不到返回 None。
        **归属校验就靠这个查询**：别人的 action_id 在当前用户/作用域内根本查不到，
        因此既不泄露它是否存在，也不需要额外判断属主。
        """
        action_id = (action_id or "").strip()
        if not action_id or not user_id:
            return None
        db = self.persistence.SessionLocal()
        try:
            ChatMessage, ChatSession = self.persistence.ChatMessage, self.persistence.ChatSession
            scope = (ChatSession.course_id == course_id) if course_id else ChatSession.course_id.is_(None)
            rows = (
                db.query(ChatMessage)
                .join(ChatSession, ChatMessage.session_id == ChatSession.session_id)
                .filter(
                    ChatSession.user_id == user_id,
                    scope,
                    ChatMessage.tool_log.like(f"%{action_id}%"),
                )
                .all()
            )
            for row in rows:
                for item in self._actions_of(row.tool_log):
                    if item.get("action_id") == action_id:
                        return row.id, item
            return None
        finally:
            db.close()

    def set_action_status(self, message_id: int, action_id: str, status: str,
                          result: dict | None = None) -> dict | None:
        """改写某条消息 tool_log 里这个动作的状态（可顺带写入执行结果）。"""
        db = self.persistence.SessionLocal()
        try:
            ChatMessage = self.persistence.ChatMessage
            row = db.query(ChatMessage).filter(ChatMessage.id == message_id).first()
            if row is None:
                return None
            try:
                items = json.loads(row.tool_log or "[]")
            except json.JSONDecodeError:
                items = []
            if not isinstance(items, list):
                items = []
            hit = None
            for item in items:
                if (isinstance(item, dict) and item.get("kind") == "action"
                        and item.get("action_id") == action_id):
                    item["status"] = status
                    if result is not None:
                        item["result"] = result
                    item["updated_at"] = fmt_dt(datetime.utcnow(), "%Y-%m-%d %H:%M:%S")
                    hit = item
            if hit is None:
                return None
            row.tool_log = json.dumps(items, ensure_ascii=False)
            db.commit()
            return hit
        finally:
            db.close()
