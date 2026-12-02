"""Transactional index outbox in the existing JSON container; no schema changes.

The main database is authoritative. Index jobs may be retried after a crash and
retrieval checks a content revision even while an older job is still running.
"""
import hashlib
import json
import logging
import uuid
from concurrent.futures import ThreadPoolExecutor

from sqlalchemy import event
from app.models.question import Question
from app.models.course import Resource
from app.models.intervention import TeacherClassDashboard as Entry

log = logging.getLogger(__name__)
_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="rag-sync")


def revision(row):
    fields = ("stem", "options", "answer", "analysis", "chapter_id", "chapter", "kp_id", "kp_ids", "status") if isinstance(row, Question) else (
        "url", "title", "chapter_id", "kp_id", "kp_ids", "category", "source", "type")
    data = [getattr(row, key, None) for key in fields]
    return hashlib.sha256(json.dumps(data, ensure_ascii=False).encode()).hexdigest()


def job_key(course_id, source):
    return hashlib.sha256((course_id + "\0" + source).encode()).hexdigest()


def mark(db, course_id, source):
    key = job_key(course_id, source)
    row = next((r for r in db.new if isinstance(r, Entry) and r.data_type == "rag_sync" and r.data_key == key), None)
    row = row or db.query(Entry).filter(Entry.data_type == "rag_sync", Entry.data_key == key).first()
    if row is None:
        row = Entry(data_type="rag_sync", data_key=key)
        db.add(row)
    row.data_json = json.dumps({"courseId": course_id, "source": source, "generation": uuid.uuid4().hex,
                                "status": "pending", "message": "业务已保存，索引待更新"}, ensure_ascii=False)
    db.info.setdefault("rag_jobs", set()).add(key)


def install(factory):
    """Install on the application's session factory, including agent writes."""
    if getattr(factory, "_rag_sync_installed", False):
        return
    factory._rag_sync_installed = True

    @event.listens_for(factory, "before_flush")
    def changed(db, *_):
        sources = {(r.course_id, "bank" if isinstance(r, Question) else r.res_id)
                   for r in list(db.new) + list(db.dirty) + list(db.deleted)
                   if isinstance(r, (Question, Resource)) and r.course_id}
        for course, source in sources:
            mark(db, course, source)

    @event.listens_for(factory, "after_commit")
    def committed(db):
        keys = db.info.pop("rag_jobs", set())
        # Approval transactions defer all external effects to the outer commit.
        callbacks = db.info.get("after_outer_commit")
        for key in keys:
            callback = lambda key=key: _executor.submit(run_job, factory, key)
            if callbacks is not None:
                callbacks.append(callback)
            else:
                callback()

    @event.listens_for(factory, "after_rollback")
    def rolled_back(db):
        db.info.pop("rag_jobs", None)


def run_job(factory, key, store=None):
    from app.agent_st.rag.store import ChunkStore
    from app.agent_st.rag.ingest import ingest_question_bank, ingest_path
    from app.media_utils import url_to_path, presentation_preview_url
    with factory() as db:
        row = db.query(Entry).filter(Entry.data_type == "rag_sync", Entry.data_key == key).first()
        if not row:
            return
        state = json.loads(row.data_json)
    course, source = state["courseId"], state["source"]
    try:
        if source == "bank":
            result = ingest_question_bank(course, store=store)
        else:
            with factory() as db:
                resource = db.query(Resource).filter(Resource.res_id == source, Resource.course_id == course).first()
                if resource:
                    source_revision = revision(resource)
                    url, chapter, kps = resource.url, resource.chapter_id, json.loads(resource.kp_ids or "[]")
                    if resource.kp_id and resource.kp_id not in kps:
                        kps.insert(0, resource.kp_id)
                else:
                    url = None
            if url is None:
                result = {"ok": True, "chunks": 0}
                (store or ChunkStore()).delete_source_prefix(source + "/", course_id=course)
            else:
                path = url_to_path(presentation_preview_url(url))
                if not path or not path.is_file():
                    path = url_to_path(url)
                if not path or not path.is_file():
                    raise ValueError("资源文件不可用")
                from app.agent_st.rag.parsers import get_parser
                try:
                    get_parser(path)
                    supported = True
                except ValueError:
                    supported = False
                if not supported:
                    result = {"ok": True, "status": "skipped", "chunks": 0}
                    (store or ChunkStore()).delete_source_prefix(source + "/", course_id=course)
                else:
                    result = ingest_path(path, course_id=course, store=store, source_key=source + "/" + path.name,
                                         chapter_id=chapter or "", kp_ids=kps, source_revision=source_revision)
        if not result.get("ok"):
            raise ValueError(result.get("error") or "索引失败")
        status, message = result.get("status", "done"), "索引已更新"
    except Exception as exc:
        log.exception("RAG sync failed for course %s", course)
        status, message, result = "failed", "索引更新失败（" + type(exc).__name__ + "），可重试", {}
    with factory() as db:
        row = db.query(Entry).filter(Entry.data_type == "rag_sync", Entry.data_key == key).first()
        if row and json.loads(row.data_json).get("generation") == state["generation"]:
            state.update(status=status, message=message, chunks=result.get("chunks", 0))
            row.data_json = json.dumps(state, ensure_ascii=False)
            db.commit()


def current_records(records, course_id, role="student"):
    from app.agent_st import persistence
    with persistence.SessionLocal() as db:
        questions = {q.q_id: q for q in db.query(Question).filter(Question.course_id == course_id,
                                                               Question.status == "published").all()}
        resources = {r.res_id: r for r in db.query(Resource).filter(Resource.course_id == course_id).all()}
        valid = []
        for rec in records:
            if rec.source_type in ("question_stem", "question_analysis"):
                row = questions.get(rec.q_id)
            else:
                source = rec.source_id.split("/", 1)[0]
                row = resources.get(source)
                # Explicit file ingestion has no managed resource row.
                if not source.startswith("R") and rec.extra.get("unmanaged") is True:
                    valid.append(rec)
                    continue
                if row and role not in ("teacher", "admin"):
                    from app.services.catalog_helpers import is_gen_material, is_share
                    if is_gen_material(row) or is_share(row):
                        continue
            if row and rec.extra.get("revision") == revision(row):
                valid.append(rec)
        return valid
