"""Public frontend entry points and authenticated, course-scoped media reads."""
from __future__ import annotations

import mimetypes
import re
from email.utils import formatdate
from pathlib import Path, PurePosixPath

from fastapi import Depends, HTTPException, Request
from fastapi.responses import FileResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import or_
from sqlalchemy.orm import Session

from ..database import get_db
from ..middleware.auth import get_resource_user
from ..models.course import Resource
from ..models.user_course import UserCourse
from ..services.catalog_helpers import is_gen_material
from ..services.exam_visibility import can_read_figure

PUBLIC_PAGES = frozenset({
    "index.html", "home.html", "forgot.html", "student.html", "teacher.html", "admin.html",
})
_FIGURE = re.compile(r"question-figures/([A-Za-z0-9]+)/[a-fA-F0-9]+\.(?:png|jpe?g|gif|webp)", re.I)
_WEB_FIGURE = re.compile(r"web-question-pdfs/[a-f0-9]{64}/(?:page-\d+|question-\d+-\d+)\.png")
_RANGE = re.compile(r"bytes=(\d*)-(\d*)", re.I)


def _relative_path(value: str) -> str:
    if not value or "\\" in value or "\x00" in value or ":" in value:
        raise HTTPException(404, "文件不存在")
    parts = value.split("/")
    if any(not part or part.startswith(".") for part in parts):
        raise HTTPException(404, "文件不存在")
    return PurePosixPath(*parts).as_posix()


def _require_member(db: Session, user, course_id: str) -> None:
    member = db.query(UserCourse.id).filter(
        UserCourse.user_id == user.user_id, UserCourse.course_id == course_id,
    ).first()
    if not member:
        raise HTTPException(403, "无权读取该课程文件")


def _authorize(db: Session, user, relative: str) -> None:
    if relative == "covers/default.jpg":
        return
    figure = _FIGURE.fullmatch(relative)
    if figure:
        _require_member(db, user, figure.group(1))
        if not can_read_figure(db, user, figure.group(1), "/resources/" + relative):
            raise HTTPException(403, "请先从试卷测验入口打开该题")
        return
    if _WEB_FIGURE.fullmatch(relative):
        if user.role != "teacher":
            raise HTTPException(403, "仅教师可以读取联网题目图片")
        return

    if relative.startswith("covers/"):
        cover = re.fullmatch(r"covers/([A-Za-z0-9_-]+)\.jpg", relative)
        row = db.query(Resource).filter(Resource.res_id == cover.group(1)).first() if cover else None
    else:
        original = relative.removesuffix(".preview.pdf")
        row = db.query(Resource).filter(or_(
            Resource.url == "/resources/" + original,
            Resource.url == "/assets/resources/" + original,
        )).first()
        if relative.endswith(".preview.pdf") and (
            row is None or not original.lower().endswith((".ppt", ".pptx"))
        ):
            row = None
    if not row:
        raise HTTPException(404, "文件不存在或未登记")
    _require_member(db, user, row.course_id)
    if is_gen_material(row) and user.role != "teacher":
        raise HTTPException(403, "出题素材不向学生开放")


def _iter_file(path: Path, start: int, length: int):
    with path.open("rb") as stream:
        stream.seek(start)
        while length > 0:
            chunk = stream.read(min(512 * 1024, length))
            if not chunk:
                break
            length -= len(chunk)
            yield chunk


def _file_response(path: Path, request: Request):
    stat = path.stat()
    size = stat.st_size
    headers = {
        "Accept-Ranges": "bytes",
        "Content-Type": mimetypes.guess_type(str(path))[0] or "application/octet-stream",
        "Last-Modified": formatdate(stat.st_mtime, usegmt=True),
        "Cache-Control": "private, no-store",
        "Vary": "Cookie, Authorization",
        "X-Content-Type-Options": "nosniff",
    }
    if request.method == "HEAD":
        return Response(headers={**headers, "Content-Length": str(size)})
    raw_range = request.headers.get("range", "")
    if raw_range:
        match = _RANGE.fullmatch(raw_range.strip()) if len(raw_range) <= 128 else None
        if not match or not any(match.groups()):
            return Response(status_code=416, headers={**headers, "Content-Range": f"bytes */{size}"})
        first, last = match.groups()
        if first:
            start = int(first)
            end = min(int(last), size - 1) if last else size - 1
        else:
            start, end = max(0, size - int(last)), size - 1
        if not size or start >= size or end < start:
            return Response(status_code=416, headers={**headers, "Content-Range": f"bytes */{size}"})
        headers.update({"Content-Range": f"bytes {start}-{end}/{size}",
                        "Content-Length": str(end - start + 1)})
        return StreamingResponse(_iter_file(path, start, end - start + 1), status_code=206, headers=headers)
    return StreamingResponse(_iter_file(path, 0, size), headers={**headers, "Content-Length": str(size)})


def mount_frontend(application, directory: Path) -> None:
    root = Path(directory).resolve()
    media_root = (root / "resources").resolve()

    def resource_file(file_path: str, request: Request, db: Session = Depends(get_db),
                      user=Depends(get_resource_user)):
        relative = _relative_path(file_path)
        path = (media_root / relative).resolve()
        if not path.is_relative_to(media_root) or not path.is_file():
            raise HTTPException(404, "文件不存在")
        _authorize(db, user, relative)
        return _file_response(path, request)

    # Register the historical media alias before the assets mount; neither prefix is public.
    for prefix in ("/resources", "/assets/resources"):
        application.add_api_route(prefix + "/{file_path:path}", resource_file,
                                  methods=["GET", "HEAD"], include_in_schema=False)
    application.mount("/assets", StaticFiles(directory=root / "assets"), name="assets")

    @application.api_route("/", methods=["GET", "HEAD"], include_in_schema=False)
    def index():
        return FileResponse(root / "index.html", headers={"Cache-Control": "no-store"})

    @application.api_route("/{page_name}", methods=["GET", "HEAD"], include_in_schema=False)
    def frontend_page(page_name: str):
        if page_name not in PUBLIC_PAGES:
            raise HTTPException(404, "Not Found")
        return FileResponse(root / page_name, headers={"Cache-Control": "no-store"})
