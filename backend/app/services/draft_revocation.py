"""Revoke exactly the unpublished drafts referenced by an owned answer."""
import json
from fastapi import HTTPException
from app.models.ai import ChatMessage, ChatSession
from app.models.agent_st import STQuestionDraft


def draft_ids(message):
    ids = {message.draft_id} if message.draft_id else set()
    for entry in json.loads(message.tool_log or "[]"):
        if entry.get("kind") == "draft_refs":
            ids.update(entry.get("draft_ids") or [])
        if (entry.get("kind") == "action" and entry.get("status") == "executed" and
                entry.get("tool") in ("save_question_draft", "save_question_batch")) or (
                entry.get("kind") == "tool" and entry.get("ok") is True and
                entry.get("name") in ("save_question_draft", "save_question_batch")):
            result = entry.get("result") or {}
            if result.get("draft_id"):
                ids.add(result["draft_id"])
            ids.update(result.get("draft_ids") or [])
    return {str(value) for value in ids if value}


def can_revoke(db, message, user_id, course_id):
    ids = draft_ids(message)
    if not ids or any(item.get("kind") == "draft_revoke" for item in json.loads(message.tool_log or "[]")):
        return False
    rows = db.query(STQuestionDraft).filter(STQuestionDraft.draft_id.in_(ids)).all()
    return bool(rows) and all(row.user_id == user_id and row.course_id == course_id and
                             row.status in ("draft", "invalid") and
                             not json.loads(row.payload_json or "{}").get("_published_q_id") for row in rows)


def revoke(db, message_id, user_id, course_id):
    db.rollback()
    db.connection().exec_driver_sql("BEGIN IMMEDIATE")
    try:
        message = db.query(ChatMessage).join(ChatSession, ChatSession.session_id == ChatMessage.session_id).filter(
            ChatMessage.id == message_id, ChatSession.user_id == user_id,
            ChatSession.course_id == course_id, ChatMessage.role.in_(("ai", "assistant"))).first()
        if not message:
            raise HTTPException(404, "回答不存在或不属于本人当前课程")
        log = json.loads(message.tool_log or "[]")
        previous = next((item for item in log if item.get("kind") == "draft_revoke"), None)
        if previous:
            db.rollback()
            return {"revoked": previous["draft_ids"], "idempotent": True}
        ids = draft_ids(message)
        if not ids:
            raise HTTPException(409, "该回答没有可撤销的草稿")
        rows = db.query(STQuestionDraft).filter(STQuestionDraft.draft_id.in_(ids)).all()
        if any(row.user_id != user_id or row.course_id != course_id or row.status not in ("draft", "invalid") or
               json.loads(row.payload_json or "{}").get("_published_q_id") for row in rows):
            raise HTTPException(409, "包含已发布或不属于本人的草稿，整批未撤销")
        removed = sorted(row.draft_id for row in rows)
        for row in rows:
            db.delete(row)
        log.append({"kind": "draft_revoke", "draft_ids": removed, "status": "executed"})
        message.tool_log = json.dumps(log, ensure_ascii=False)
        db.commit()
        return {"revoked": removed, "idempotent": False}
    except BaseException:
        db.rollback()
        raise
