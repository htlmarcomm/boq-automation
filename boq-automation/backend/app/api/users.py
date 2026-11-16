"""Administrator-managed accounts and project assignments.

Accounts exist only because an administrator created them (optionally restricted to the
company's email domains through ALLOWED_EMAIL_DOMAINS). There is no public sign-up.
"""
import re

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.auth import user_out
from app.api.deps import boq_for, current_user, require
from app.core.config import get_settings
from app.core.permissions import PERMISSIONS, ROLES, has_permission, role_permissions
from app.core.security import hash_password, password_problem
from app.database.session import get_db
from app.models.tables import ProjectMember, User, now
from app.services import auth as sessions

router = APIRouter(prefix="/api", tags=["users"])

USERNAME = re.compile(r"^[A-Za-z0-9._-]{3,60}$")
EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class UserCreate(BaseModel):
    username: str = Field(min_length=3, max_length=60)
    full_name: str = Field(min_length=1, max_length=160)
    email: str = Field(min_length=3, max_length=254)
    role: str
    password: str = Field(min_length=1, max_length=256)  # temporary; changed at first sign-in


class UserUpdate(BaseModel):
    full_name: str | None = Field(None, min_length=1, max_length=160)
    email: str | None = Field(None, min_length=3, max_length=254)
    role: str | None = None
    status: str | None = None  # active | disabled


class PasswordReset(BaseModel):
    password: str = Field(min_length=1, max_length=256)


class MemberIn(BaseModel):
    user_id: int


def _email(value: str, db: Session, except_id: int | None = None) -> str:
    email = value.strip().lower()
    if not EMAIL.match(email):
        raise HTTPException(422, "Enter a valid email address")
    domains = get_settings().allowed_domains
    if domains and email.rsplit("@", 1)[1] not in domains:
        raise HTTPException(422, f"Only company email addresses are allowed ({', '.join('@' + d for d in domains)})")
    clash = db.scalar(select(User).where(func.lower(User.email) == email))
    if clash is not None and clash.id != except_id:
        raise HTTPException(409, "Another account already uses this email")
    return email


def _role(value: str) -> str:
    if value not in ROLES:
        raise HTTPException(422, f"Unknown role '{value}'. Choose one of: {', '.join(ROLES)}")
    return value


def _active_admins(db: Session) -> list[User]:
    return [u for u in db.scalars(select(User).where(User.status == "active")).all()
            if u.password_hash and has_permission(u.role, "users:manage")]


# ---- roles ----
@router.get("/roles")
def roles(_: User = Depends(current_user)):
    table = role_permissions()
    return {"roles": [{"id": r, "label": spec["label"], "permissions": sorted(table[r])} for r, spec in ROLES.items()],
            "permissions": PERMISSIONS}


# ---- users (administrators) ----
@router.get("/users")
def list_users(db: Session = Depends(get_db), _: User = Depends(require("users:manage"))):
    rows = db.scalars(select(User).where(User.password_hash.is_not(None)).order_by(User.full_name, User.name)).all()
    return [user_out(u) for u in rows]


@router.post("/users", status_code=201)
def create_user(body: UserCreate, db: Session = Depends(get_db), admin: User = Depends(require("users:manage"))):
    username = body.username.strip()
    if not USERNAME.match(username):
        raise HTTPException(422, "Username may use letters, numbers, dot, dash and underscore (3 to 60 characters)")
    if db.scalar(select(User).where(func.lower(User.name) == username.lower())) is not None:
        raise HTTPException(409, "This username is taken")
    email = _email(body.email, db)
    problem = password_problem(body.password, username, email)
    if problem:
        raise HTTPException(422, problem)
    user = User(name=username, full_name=body.full_name.strip(), email=email, role=_role(body.role),
                password_hash=hash_password(body.password), status="active", must_change_password=True,
                created_by=admin.id, password_changed_at=now(), updated_at=now())
    db.add(user)
    db.commit()
    return user_out(user)


@router.patch("/users/{uid}")
def update_user(uid: int, body: UserUpdate, db: Session = Depends(get_db),
                admin: User = Depends(require("users:manage"))):
    user = db.get(User, uid)
    if user is None or not user.password_hash:
        raise HTTPException(404, "User not found")
    if body.full_name is not None:
        user.full_name = body.full_name.strip()
    if body.email is not None:
        user.email = _email(body.email, db, except_id=user.id)
    losing_admin = False
    if body.role is not None and body.role != user.role:
        _role(body.role)
        losing_admin = has_permission(user.role, "users:manage") and not has_permission(body.role, "users:manage")
    if body.status is not None:
        if body.status not in ("active", "disabled"):
            raise HTTPException(422, "Status must be active or disabled")
        losing_admin = losing_admin or (body.status == "disabled" and has_permission(user.role, "users:manage"))
    if losing_admin:
        if user.id == admin.id:
            raise HTTPException(409, "You cannot remove your own administrator access")
        if len(_active_admins(db)) <= 1:
            raise HTTPException(409, "At least one active administrator must remain")
    if body.role is not None:
        user.role = body.role
    if body.status is not None and body.status != user.status:
        user.status = body.status
        if body.status == "disabled":
            sessions.revoke_all(db, user.id, "account_disabled")
    user.updated_at = now()
    db.commit()
    return user_out(user)


@router.post("/users/{uid}/reset-password")
def reset_password(uid: int, body: PasswordReset, db: Session = Depends(get_db),
                   _: User = Depends(require("users:manage"))):
    user = db.get(User, uid)
    if user is None or not user.password_hash:
        raise HTTPException(404, "User not found")
    problem = password_problem(body.password, user.name, user.email or "")
    if problem:
        raise HTTPException(422, problem)
    user.password_hash = hash_password(body.password)
    user.must_change_password = True
    user.password_changed_at = user.updated_at = now()
    sessions.revoke_all(db, user.id, "password_reset")
    db.commit()
    return user_out(user)


@router.post("/users/{uid}/revoke-sessions")
def revoke_sessions(uid: int, db: Session = Depends(get_db), _: User = Depends(require("users:manage"))):
    user = db.get(User, uid)
    if user is None:
        raise HTTPException(404, "User not found")
    count = sessions.revoke_all(db, user.id, "revoked_by_admin")
    db.commit()
    return {"sessions_ended": count}


# ---- project assignments ----
@router.get("/users/directory")
def directory(db: Session = Depends(get_db), _: User = Depends(require("projects:assign"))):
    """Who can be assigned to a project: active accounts, name and role only."""
    rows = db.scalars(select(User).where(User.status == "active", User.password_hash.is_not(None))
                      .order_by(User.full_name, User.name)).all()
    return [{"id": u.id, "full_name": u.full_name or u.name, "username": u.name, "role": u.role} for u in rows]


@router.get("/projects/{uid}/members")
def members(uid: int, db: Session = Depends(get_db), user: User = Depends(current_user)):
    boq = boq_for(db, user, uid)
    owner = db.get(User, boq.uploaded_by) if boq.uploaded_by else None
    rows = db.execute(select(ProjectMember, User).join(User, User.id == ProjectMember.user_id)
                      .where(ProjectMember.boq_upload_id == boq.id).order_by(User.full_name)).all()
    return {"owner": None if owner is None else {"id": owner.id, "full_name": owner.full_name or owner.name},
            "members": [{"user_id": u.id, "full_name": u.full_name or u.name, "username": u.name, "role": u.role,
                         "added_at": m.created_at} for m, u in rows]}


@router.post("/projects/{uid}/members", status_code=201)
def add_member(uid: int, body: MemberIn, db: Session = Depends(get_db), user: User = Depends(require("projects:assign"))):
    boq = boq_for(db, user, uid)
    target = db.get(User, body.user_id)
    if target is None or not target.is_active:
        raise HTTPException(404, "User not found")
    exists = db.scalar(select(ProjectMember).where(ProjectMember.boq_upload_id == boq.id,
                                                   ProjectMember.user_id == target.id))
    if exists is None and target.id != boq.uploaded_by:
        db.add(ProjectMember(boq_upload_id=boq.id, user_id=target.id, added_by=user.id))
        db.commit()
    return {"ok": True}


@router.delete("/projects/{uid}/members/{member_id}")
def remove_member(uid: int, member_id: int, db: Session = Depends(get_db),
                  user: User = Depends(require("projects:assign"))):
    boq = boq_for(db, user, uid)
    row = db.scalar(select(ProjectMember).where(ProjectMember.boq_upload_id == boq.id,
                                                ProjectMember.user_id == member_id))
    if row is None:
        raise HTTPException(404, "This person is not assigned to the project")
    db.delete(row)
    db.commit()
    return {"ok": True}
