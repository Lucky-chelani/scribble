from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.models.call import Call
from app.models.ticket import Ticket


class CallRepository:

    def create(self, db: Session, *, ticket_id: UUID, transport: str) -> Call:
        call = Call(ticket_id=ticket_id, transport=transport)
        db.add(call)
        db.commit()
        db.refresh(call)
        return call

    def get_for_user(
        self, db: Session, *, call_id: UUID, user_id: UUID
    ) -> Call | None:
        stmt = (
            select(Call)
            .join(Ticket, Ticket.id == Call.ticket_id)
            .where(Call.id == call_id, Ticket.user_id == user_id)
        )
        return db.scalar(stmt)

    def list_for_ticket(self, db: Session, *, ticket_id: UUID) -> list[Call]:
        stmt = (
            select(Call)
            .where(Call.ticket_id == ticket_id)
            .order_by(Call.created_at.desc(), Call.id.desc())
        )
        return list(db.scalars(stmt).all())

    def transition(
        self,
        db: Session,
        *,
        call: Call,
        from_status: str,
        to_status: str,
        **values,
    ) -> bool:
        """Status badlo sirf tab jab abhi bhi from_status mein ho (ek hi atomic UPDATE)."""
        result = db.execute(
            update(Call)
            .where(Call.id == call.id, Call.status == from_status)
            .values(status=to_status, **values)
        )
        db.commit()
        if result.rowcount == 0:
            return False
        db.refresh(call)
        return True