"""One database transaction for approval state and all nested agent writes."""
from contextvars import ContextVar
import logging

from fastapi import HTTPException

_transaction = ContextVar("agent_action_transaction", default=None)
log = logging.getLogger(__name__)


def scoped_session(factory):
    state = _transaction.get()
    if state is None:
        return factory()
    connection, callbacks = state
    session = factory(bind=connection, join_transaction_mode="create_savepoint")
    session.info["after_outer_commit"] = callbacks
    return session


def after_commit(db, callback):
    callbacks = db.info.get("after_outer_commit")
    if callbacks is None:
        return callback()
    callbacks.append(callback)
    return {"status": "pending"}


def resolve_action(*, engine, user_id, role, course_id, action_id, approve=True):
    from app.agent_st.agent.context import ToolContext
    from app.agent_st.agent.registry import TOOLS, execute, tool_ok
    from app.agent_st.agent.store import AgentStore

    callbacks = []
    with engine.connect() as conn:
        # SQLite's write reservation serializes competing approvals across processes.
        if conn.dialect.name == "sqlite":
            conn.exec_driver_sql("BEGIN IMMEDIATE")
        else:
            raise RuntimeError("当前审批事务仅配置了 SQLite；更换数据库需配置行锁")
        token = _transaction.set((conn, callbacks))
        try:
            store = AgentStore(user_id=user_id, course_id=course_id)
            hit = store.find_action(user_id, course_id, action_id)
            if not hit:
                raise HTTPException(403, "该动作不存在，或不属于你的当前作用域")
            message_id, action = hit
            status = str(action.get("status") or "pending")
            wanted = "executed" if approve else "rejected"
            if status == wanted:
                response = {"actionId": action_id, "status": status, "idempotent": True,
                            "result": action.get("result") or {}}
            elif status != "pending":
                raise HTTPException(409, "该动作已处理或状态不可执行，请刷新查看结果")
            elif not approve:
                if store.set_action_status(message_id, action_id, "rejected") is None:
                    raise RuntimeError("审批日志更新失败")
                response = {"actionId": action_id, "status": "rejected", "idempotent": False}
            else:
                tool = str(action.get("tool") or "")
                spec = TOOLS.get(tool)
                if spec is None:
                    raise HTTPException(400, "该动作引用的工具已不存在")
                store.set_action_status(message_id, action_id, "executing")
                ctx = ToolContext(store=store, user_id=user_id,
                                  flow_id=spec.flows[0] if spec.flows else "generate_items",
                                  extra={"courseId": course_id, "role": role})
                ctx.turn["approval_replay"] = True
                result = execute(tool, dict(action.get("args") or {}), ctx)
                if not tool_ok(result):
                    reason = (result.get("error") or "；".join(result.get("errors") or [])) if isinstance(result, dict) else ""
                    raise HTTPException(400, "执行失败：" + (reason or "未完成，已回滚，可重试"))
                if store.set_action_status(message_id, action_id, "executed", result=result) is None:
                    raise RuntimeError("审批日志更新失败")
                response = {"actionId": action_id, "status": "executed", "idempotent": False,
                            "tool": tool, "result": result, "message": "已执行，结果已保存"}
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            _transaction.reset(token)
    for callback in callbacks:
        try:
            callback()
        except Exception:
            log.exception("Approval committed; deferred asset cleanup failed")
    return response
