"""Create the first administrator account (or reset an administrator's password).

    cd backend
    python scripts/create_admin.py --username admin --email admin@company.com --name "Admin Name"

The password is asked for interactively and never echoed or stored in plain text. After that,
administrators create every other account from the Users page; there is no public sign-up.
"""
import argparse
import getpass
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import func, select  # noqa: E402

from app.core.security import hash_password, password_problem  # noqa: E402
from app.database.session import SessionLocal, ensure_schema  # noqa: E402
from app.models.tables import User, now  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--username", required=True)
    ap.add_argument("--email", required=True)
    ap.add_argument("--name", required=True, help="Full name shown in the application")
    args = ap.parse_args()

    ensure_schema()
    password = getpass.getpass("Password: ")
    if getpass.getpass("Repeat password: ") != password:
        print("Passwords do not match.", file=sys.stderr)
        return 1
    problem = password_problem(password, args.username, args.email)
    if problem:
        print(problem, file=sys.stderr)
        return 1
    email = args.email.strip().lower()
    with SessionLocal() as db:
        user = db.scalar(select(User).where(func.lower(User.name) == args.username.lower()))
        if user is None:
            user = db.scalar(select(User).where(func.lower(User.email) == email))
        if user is None:
            user = User(name=args.username, created_at=now())
            db.add(user)
            action = "Created"
        else:
            action = "Updated"
        user.full_name, user.email, user.role, user.status = args.name, email, "admin", "active"
        user.password_hash = hash_password(password)
        user.must_change_password = False
        user.password_changed_at = user.updated_at = now()
        db.commit()
        print(f"{action} administrator '{user.name}' (id {user.id}).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
