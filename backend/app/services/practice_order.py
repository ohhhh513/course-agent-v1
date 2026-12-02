"""Stable curriculum order using existing chapter/KP nodes and prerequisite links."""
import re
from app.models.graph import GraphNode, GraphLink
from app.services.catalog_helpers import question_kp_ids


def natural(value):
    return tuple((0, int(part)) if part.isdigit() else (1, part.casefold())
                 for part in re.split(r"(\d+)", value or ""))


def curriculum_order(db, course_id, questions, selected_kps=None):
    nodes = db.query(GraphNode).filter(GraphNode.course_id == course_id,
                                      GraphNode.graph_type.in_(("chapter", "knowledge"))).all()
    chapters = sorted((n for n in nodes if n.graph_type == "chapter"), key=lambda n: natural(n.id))
    chapter_rank = {value: i for i, n in enumerate(chapters) for value in (n.id, n.name)}
    def chapter_key(value):
        return (0, chapter_rank[value], ()) if value in chapter_rank else (1, 0, natural(value))
    knowledge = sorted((n for n in nodes if n.graph_type == "knowledge"),
                       key=lambda n: (chapter_key(n.chapter), natural(n.id)))
    links = db.query(GraphLink).filter(GraphLink.course_id == course_id,
                                      GraphLink.graph_type == "knowledge", GraphLink.relation == "pre").all()
    # Apply prerequisite order within each chapter; cycles retain deterministic order.
    ordered = []
    for chapter in dict.fromkeys(n.chapter for n in knowledge):
        remaining = {n.id for n in knowledge if n.chapter == chapter}
        while remaining:
            ready = [kid for kid in remaining if not any(
                link.target == kid and link.source in remaining for link in links)]
            kid = min(ready or remaining, key=natural)
            ordered.append(kid)
            remaining.remove(kid)
    rank = {kid: i for i, kid in enumerate(ordered)}
    def question_key(question):
        kps = [kid for kid in question_kp_ids(question) if kid in rank]
        kp_rank = min((rank[kid] for kid in kps), default=len(rank))
        return (kp_rank, chapter_key(question.chapter_id or question.chapter), natural(question.q_id))
    return sorted(questions, key=question_key)
