from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.user import User, UserRole


class UserRepository:

    def get_by_email(self, db: Session, email: str) -> User | None:
        return db.scalar(select(User).where(User.email == email))

    def get_by_id(self, db: Session, user_id: UUID) -> User | None:
        return db.get(User, user_id)

    def create(
        self,
        db: Session,
        email: str,
        password_hash: str,
        *,
        name: str | None = None,
        phone: str | None = None,
        role: str = UserRole.CUSTOMER,
    ) -> User:
        user = User(
            email=email,
            password_hash=password_hash,
            name=name.strip() if name else None,
            phone=phone.strip() if phone else None,
            role=role,
        )
        db.add(user)
        db.commit()
        db.refresh(user)
        return user