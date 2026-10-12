from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.ticket import Ticket, TicketStatus


class TicketRepository:

    def create(
        self,
        db: Session,
        *,
        user_id: UUID,
        original_query: str,
        category: str | None,
    ) -> Ticket:
        ticket = Ticket(
            user_id=user_id,
            original_query=original_query,
            category=category,
            status=TicketStatus.OPEN,
        )
        db.add(ticket)
        db.commit()
        db.refresh(ticket)
        return ticket

    def list_for_user(
        self, db: Session, *, user_id: UUID, limit: int, offset: int
    ) -> list[Ticket]:
        stmt = (
            select(Ticket)
            .where(Ticket.user_id == user_id)
            .order_by(Ticket.created_at.desc(), Ticket.id.desc())
            .limit(limit)
            .offset(offset)
        )
        return list(db.scalars(stmt).all())

    def get_for_user(
        self, db: Session, *, ticket_id: UUID, user_id: UUID
    ) -> Ticket | None:
        stmt = select(Ticket).where(
            Ticket.id == ticket_id, Ticket.user_id == user_id
        )
        return db.scalar(stmt)