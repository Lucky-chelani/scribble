from uuid import UUID

from sqlalchemy.orm import Session

from app.models.ticket import Ticket
from app.repositories.ticket_repository import TicketRepository
from app.services.telephony_service import TelephonyService


class TicketNotFoundError(Exception):
    pass


class TicketService:

    def __init__(self):
        self.repo = TicketRepository()
        self.telephony = TelephonyService()

    def create_ticket(
        self,
        db: Session,
        user_id: UUID,
        original_query: str,
        category: str | None,
        *,
        order_id: str | None = None,
        phone: str | None = None,
        user_phone: str | None = None,
        auto_call: bool = True,
    ) -> Ticket:
        query = original_query.strip()
        if not query:
            raise ValueError("Query cannot be empty")

        clean_category = category.strip().lower() if category else None

        ticket = self.repo.create(
            db,
            user_id=user_id,
            original_query=query,
            category=clean_category or None,
            order_id=order_id,
        )

        target_phone = phone or user_phone
        if auto_call and target_phone:
            outbound = self.telephony.auto_trigger_outbound_call(
                db,
                ticket=ticket,
                phone_number=target_phone,
                actor_id=user_id,
                actor_type="customer",
            )
            ticket.auto_call = outbound  # type: ignore[attr-defined]
        else:
            ticket.auto_call = None  # type: ignore[attr-defined]

        return ticket

    def list_tickets(
        self, db: Session, user_id: UUID, limit: int, offset: int
    ) -> list[Ticket]:
        return self.repo.list_for_user(
            db, user_id=user_id, limit=limit, offset=offset
        )

    def get_ticket(self, db: Session, ticket_id: UUID, user_id: UUID) -> Ticket:
        ticket = self.repo.get_for_user(db, ticket_id=ticket_id, user_id=user_id)
        if ticket is None:
            raise TicketNotFoundError()
        return ticket