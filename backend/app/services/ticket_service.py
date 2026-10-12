from uuid import UUID

from sqlalchemy.orm import Session

from app.models.ticket import Ticket
from app.repositories.ticket_repository import TicketRepository


class TicketNotFoundError(Exception):
    pass


class TicketService:

    def __init__(self):
        self.repo = TicketRepository()

    def create_ticket(
        self,
        db: Session,
        user_id: UUID,
        original_query: str,
        category: str | None,
    ) -> Ticket:
        query = original_query.strip()
        if not query:
            raise ValueError("Query cannot be empty")

        clean_category = category.strip().lower() if category else None

        return self.repo.create(
            db,
            user_id=user_id,
            original_query=query,
            category=clean_category or None,
        )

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