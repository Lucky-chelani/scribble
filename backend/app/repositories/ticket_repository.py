from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.ticket import Ticket, TicketStatus
from app.models.ticket_event import TicketEvent


class TicketRepository:

    def _next_ticket_number(self, db: Session) -> str:
        year = datetime.now(timezone.utc).year
        prefix = f"TKT-{year}-"
        count = db.scalar(
            select(func.count())
            .select_from(Ticket)
            .where(Ticket.ticket_number.like(f"{prefix}%"))
        ) or 0
        seq = count + 1
        candidate = f"{prefix}{seq:05d}"
        while db.scalar(select(Ticket.id).where(Ticket.ticket_number == candidate)) is not None:
            seq += 1
            candidate = f"{prefix}{seq:05d}"
        return candidate

    def create(
        self,
        db: Session,
        *,
        user_id: UUID,
        original_query: str,
        category: str | None,
        order_id: str | None = None,
    ) -> Ticket:
        ticket_number = self._next_ticket_number(db)
        ticket = Ticket(
            ticket_number=ticket_number,
            user_id=user_id,
            original_query=original_query,
            category=category,
            order_id=order_id.strip().upper() if order_id else None,
            status=TicketStatus.OPEN,
        )
        db.add(ticket)
        db.flush()
        db.add(
            TicketEvent(
                ticket_id=ticket.id,
                actor_id=user_id,
                actor_type="customer",
                event_type="created",
                from_status=None,
                to_status=TicketStatus.OPEN,
                note="Ticket created by authenticated customer",
            )
        )
        db.commit()
        db.refresh(ticket)
        return ticket

    def create_guest(
        self,
        db: Session,
        *,
        original_query: str,
        category: str | None,
        guest_name: str | None,
        guest_email: str | None,
        guest_phone: str | None,
        link_key_hash: str,
        link_expires_at: datetime,
        consent_at: datetime,
        consent_version: str,
        order_id: str | None = None,
    ) -> Ticket:
        ticket_number = self._next_ticket_number(db)
        ticket = Ticket(
            ticket_number=ticket_number,
            user_id=None,
            original_query=original_query,
            category=category,
            order_id=order_id.strip().upper() if order_id else None,
            guest_name=guest_name,
            guest_email=guest_email,
            guest_phone=guest_phone,
            link_key_hash=link_key_hash,
            link_expires_at=link_expires_at,
            consent_at=consent_at,
            consent_version=consent_version,
            status=TicketStatus.OPEN,
        )
        db.add(ticket)
        db.flush()
        db.add(
            TicketEvent(
                ticket_id=ticket.id,
                actor_id=None,
                actor_type="guest",
                event_type="created",
                from_status=None,
                to_status=TicketStatus.OPEN,
                note="Ticket created via public website",
            )
        )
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

    def get_by_id(self, db: Session, ticket_id: UUID) -> Ticket | None:
        return db.get(Ticket, ticket_id)

    def get_by_ticket_number(
        self, db: Session, ticket_number: str
    ) -> Ticket | None:
        stmt = select(Ticket).where(
            Ticket.ticket_number == ticket_number.strip().upper()
        )
        return db.scalar(stmt)