import uuid
from datetime import datetime, timezone

from sqlalchemy import DateTime, ForeignKey, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.database.session import Base


class CallStatus:
    CREATED = "created"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    ABANDONED = "abandoned"


class CallTransport:
    BROWSER = "browser"
    PHONE = "phone"


class ConversationStep:
    GREET_AND_NOTIFY = "greet_and_notify"
    VERIFY_CUSTOMER = "verify_customer"
    UNDERSTAND_ISSUE = "understand_issue"
    COLLECT_DETAILS = "collect_details"
    CHECK_BACKEND = "check_backend"
    GIVE_SOLUTION = "give_solution"
    CONFIRM_RESULT = "confirm_result"
    HAND_OVER = "hand_over"
    END_CALL = "end_call"


class Call(Base):
    __tablename__ = "calls"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True,
        default=uuid.uuid4,
    )

    ticket_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tickets.id"),
        nullable=False,
        index=True,
    )

    started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    ended_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    status: Mapped[str] = mapped_column(
        String(30),
        nullable=False,
        default=CallStatus.CREATED,
    )

    transport: Mapped[str] = mapped_column(
        String(30),
        nullable=False,
        default=CallTransport.BROWSER,
    )

    provider_call_id: Mapped[str | None] = mapped_column(
        String(255),
        nullable=True,
    )

    masked_number: Mapped[str | None] = mapped_column(
        String(50),
        nullable=True,
    )

    end_reason: Mapped[str | None] = mapped_column(
        String(100),
        nullable=True,
    )

    model_version: Mapped[str | None] = mapped_column(
        String(100),
        nullable=True,
    )

    prompt_version: Mapped[str | None] = mapped_column(
        String(100),
        nullable=True,
    )

    current_step: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
        default=ConversationStep.GREET_AND_NOTIFY,
        server_default=ConversationStep.GREET_AND_NOTIFY,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        server_default=func.now(),
        nullable=False,
    )