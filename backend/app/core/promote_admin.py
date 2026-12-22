"""CLI helper to promote/update a user's role without writing SQL by hand.

Usage:
    python -m app.core.promote_admin user@example.com admin
    python -m app.core.promote_admin staff@example.com agent
"""
import sys

from sqlalchemy import select

from app.database.session import SessionLocal
from app.models.user import User, UserRole

VALID_ROLES = {UserRole.CUSTOMER, UserRole.AGENT, UserRole.ADMIN}


def main() -> int:
    if len(sys.argv) < 2:
        print("Usage: python -m app.core.promote_admin <email> [admin|agent|customer]")
        return 1

    email = sys.argv[1].strip().lower()
    role = (sys.argv[2].strip().lower() if len(sys.argv) >= 3 else UserRole.ADMIN)
    if role not in VALID_ROLES:
        print(f"Invalid role '{role}'. Must be one of: {', '.join(sorted(VALID_ROLES))}")
        return 1

    db = SessionLocal()
    try:
        user = db.scalar(select(User).where(User.email == email))
        if user is None:
            print(f"No user found with email '{email}'. Sign up first, then run this command.")
            return 1
        old_role = user.role
        user.role = role
        db.commit()
        print(f"Updated {user.email}: {old_role} -> {role}")
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
