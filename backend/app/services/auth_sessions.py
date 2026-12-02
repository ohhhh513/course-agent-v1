"""JWT password versions and current-token revocation using an existing JSON table."""
from __future__ import annotations

import hashlib
import hmac
import json
import re
from datetime import datetime, timezone

from sqlalchemy import func

from app.config import settings
from app.models.intervention import TeacherClassDashboard
from app.models.user import User

REVOCATION_TYPE = "auth_revoked_token"


def password_version(user_id: str, password_hash: str) -> str:
    return hmac.new(settings.JWT_SECRET.encode("utf-8"),
                    (str(user_id) + "\0" + str(password_hash)).encode("utf-8"),
                    hashlib.sha256).hexdigest()


def token_user(db, payload: dict | None):
    """Old-format tokens require re-login; DB password changes invalidate all old sessions."""
    if (not payload or not isinstance(payload.get("sub"), str)
            or not isinstance(payload.get("exp"), (int, float))):
        return None
    jti, version = payload.get("jti"), payload.get("pv")
    if (not isinstance(jti, str) or not re.fullmatch(r"[a-f0-9]{32}", jti)
            or not isinstance(version, str) or not re.fullmatch(r"[a-f0-9]{64}", version)):
        return None
    user = db.query(User).filter(User.user_id == payload["sub"]).first()
    if user is None or not hmac.compare_digest(version, password_version(user.user_id, user.password)):
        return None
    revoked = db.query(TeacherClassDashboard.id).filter(
        TeacherClassDashboard.data_type == REVOCATION_TYPE,
        TeacherClassDashboard.data_key == jti,
        TeacherClassDashboard.class_id.is_(None),
    ).first()
    return None if revoked else user


def revoke_current_token(db, payload: dict) -> None:
    """The caller validates the signed token first; no raw token or password is stored."""
    now = int(datetime.now(timezone.utc).timestamp())
    db.query(TeacherClassDashboard).filter(
        TeacherClassDashboard.data_type == REVOCATION_TYPE,
        func.json_extract(TeacherClassDashboard.data_json, "$.expiresAt") <= now,
    ).delete(synchronize_session=False)
    existing = db.query(TeacherClassDashboard.id).filter(
        TeacherClassDashboard.data_type == REVOCATION_TYPE,
        TeacherClassDashboard.data_key == payload["jti"],
        TeacherClassDashboard.class_id.is_(None),
    ).first()
    if existing is None:
        db.add(TeacherClassDashboard(
            class_id=None, data_type=REVOCATION_TYPE, data_key=payload["jti"],
            data_json=json.dumps({"userId": payload["sub"], "expiresAt": int(payload["exp"])})
        ))
    db.commit()
