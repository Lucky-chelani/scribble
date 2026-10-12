from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy.orm import Session

from app.models.call import Call, CallStatus
from app.repositories.call_repository import CallRepository
from app.repositories.ticket_repository import TicketRepository
from app.services.ticket_service import TicketNotFoundError


class CallNotFoundError(Exception):
    pass


class InvalidCallTransitionError(Exception):
    pass


class CallService:

    def __init__(self):
        self.calls = CallRepository()
        self.tickets = TicketRepository()

    def _require_ticket(self, db: Session, user_id: UUID, ticket_id: UUID):
        ticket = self.tickets.get_for_user(
            db, ticket_id=ticket_id, user_id=user_id
        )
        if ticket is None:
            raise TicketNotFoundError()
        return ticket

    def create_call(
        self, db: Session, user_id: UUID, ticket_id: UUID, transport: str
    ) -> Call:
        ticket = self._require_ticket(db, user_id, ticket_id)
        return self.calls.create(db, ticket_id=ticket.id, transport=transport)

    def list_calls(
        self, db: Session, user_id: UUID, ticket_id: UUID
    ) -> list[Call]:
        ticket = self._require_ticket(db, user_id, ticket_id)
        return self.calls.list_for_ticket(db, ticket_id=ticket.id)

    def get_call(self, db: Session, user_id: UUID, call_id: UUID) -> Call:
        call = self.calls.get_for_user(db, call_id=call_id, user_id=user_id)
        if call is None:
            raise CallNotFoundError()
        return call

    def start_call(self, db: Session, user_id: UUID, call_id: UUID) -> Call:
        call = self.get_call(db, user_id, call_id)
        changed = self.calls.transition(
            db,
            call=call,
            from_status=CallStatus.CREATED,
            to_status=CallStatus.IN_PROGRESS,
            started_at=datetime.now(timezone.utc),
        )
        if not changed:
            raise InvalidCallTransitionError()
        return call

    def end_call(self, db: Session, user_id: UUID, call_id: UUID) -> Call:
        call = self.get_call(db, user_id, call_id)
        changed = self.calls.transition(
            db,
            call=call,
            from_status=CallStatus.IN_PROGRESS,
            to_status=CallStatus.COMPLETED,
            ended_at=datetime.now(timezone.utc),
        )
        if not changed:
            raise InvalidCallTransitionError()
        return call