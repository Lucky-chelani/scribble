from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.models.order import OrderRecord
from app.models.payment import PaymentRecord
from app.models.ticket import Ticket
from app.models.user import User


def get_payment_for_order(db: Session, order: OrderRecord) -> PaymentRecord | None:
    if order.transaction_id:
        pay = db.scalar(
            select(PaymentRecord).where(
                PaymentRecord.transaction_id == order.transaction_id
            )
        )
        if pay is not None:
            return pay
    return db.scalar(
        select(PaymentRecord).where(PaymentRecord.order_id == order.order_id)
    )


def get_order_for_ticket(db: Session, ticket: Ticket) -> OrderRecord | None:
    if not ticket.order_id:
        return None
    return db.scalar(
        select(OrderRecord).where(OrderRecord.order_id == ticket.order_id.strip().upper())
    )


def serialize_order(
    db: Session,
    order: OrderRecord,
    *,
    include_ticket_count: bool = False,
) -> dict[str, Any]:
    pay = get_payment_for_order(db, order)
    customer_name = None
    if order.user_id:
        u = db.get(User, order.user_id)
        if u:
            customer_name = u.name or u.email.split("@")[0]

    linked_count = None
    if include_ticket_count:
        linked_count = (
            db.scalar(
                select(func.count())
                .select_from(Ticket)
                .where(Ticket.order_id == order.order_id)
            )
            or 0
        )

    return {
        "id": order.id,
        "order_id": order.order_id,
        "transaction_id": order.transaction_id or (pay.transaction_id if pay else None),
        "user_id": order.user_id,
        "customer_name": customer_name,
        "customer_email": order.customer_email,
        "customer_phone": order.customer_phone,
        "amount": float(order.amount),
        "currency": pay.currency if pay else "INR",
        "order_state": order.order_state,
        "items_summary": order.items_summary,
        "description": order.description,
        "payment_status": pay.status if pay else None,
        "payment_method": pay.payment_method if pay else None,
        "refund_eta": pay.refund_eta if pay else None,
        "shipping_status": order.shipping_status or "processing",
        "tracking_number": order.tracking_number,
        "courier_name": order.courier_name,
        "estimated_delivery": order.estimated_delivery,
        "shipping_address_masked": order.shipping_address_masked,
        "linked_tickets_count": linked_count,
        "created_at": order.created_at,
        "updated_at": order.updated_at,
    }


def list_orders_for_user(db: Session, user: User) -> list[dict[str, Any]]:
    conds = [OrderRecord.user_id == user.id]
    if user.email:
        conds.append(func.lower(OrderRecord.customer_email) == user.email.lower())
    orders = list(
        db.scalars(
            select(OrderRecord)
            .where(or_(*conds))
            .order_by(OrderRecord.created_at.desc(), OrderRecord.id.desc())
        ).all()
    )
    return [serialize_order(db, o) for o in orders]


def get_order_for_user(
    db: Session, order_id: str, user: User, *, allow_staff: bool = False
) -> OrderRecord | None:
    clean_id = order_id.strip().upper()
    order = db.scalar(select(OrderRecord).where(OrderRecord.order_id == clean_id))
    if order is None:
        return None
    if allow_staff:
        return order
    if order.user_id == user.id:
        return order
    if order.customer_email and user.email and order.customer_email.lower() == user.email.lower():
        return order
    return None


def enrich_ticket_dict(db: Session, ticket: Ticket, *, auto_call: Any = None) -> dict[str, Any]:
    order = get_order_for_ticket(db, ticket)
    assigned_name = None
    assigned_email = None
    if ticket.assigned_to:
        staff = db.get(User, ticket.assigned_to)
        if staff:
            assigned_name = staff.name or staff.email.split("@")[0]
            assigned_email = staff.email

    return {
        "id": ticket.id,
        "ticket_number": ticket.ticket_number,
        "user_id": ticket.user_id,
        "assigned_to": ticket.assigned_to,
        "assigned_to_name": assigned_name,
        "assigned_to_email": assigned_email,
        "order_id": ticket.order_id,
        "order": serialize_order(db, order) if order else None,
        "original_query": ticket.original_query,
        "category": ticket.category,
        "status": ticket.status,
        "auto_call": auto_call if auto_call is not None else getattr(ticket, "auto_call", None),
        "created_at": ticket.created_at,
        "updated_at": ticket.updated_at,
    }


def _demo_templates_for_user(short_code: str) -> list[dict[str, Any]]:
    now = datetime.now(timezone.utc)
    return [
        {
            "order_id": f"ORD-{short_code}-101",
            "transaction_id": f"TXN-{short_code}-101",
            "amount": Decimal("1499.00"),
            "payment_status": "paid",
            "payment_method": "upi",
            "refund_eta": None,
            "order_state": "shipped",
            "shipping_status": "in_transit",
            "courier_name": "Delhivery",
            "tracking_number": f"DLV-{short_code}881",
            "estimated_delivery": (now + timedelta(days=2)).date().isoformat(),
            "shipping_address_masked": "Jaipur, RJ 302001",
            "items_summary": "Wireless Bluetooth Neckband Pro (x1)",
            "description": (
                "Wireless Bluetooth Neckband Pro with Active Noise Cancellation, "
                "40-hour battery life, fast USB-C charging, Midnight Black."
            ),
        },
        {
            "order_id": f"ORD-{short_code}-102",
            "transaction_id": f"TXN-{short_code}-102",
            "amount": Decimal("2199.00"),
            "payment_status": "paid",
            "payment_method": "card",
            "refund_eta": None,
            "order_state": "delivered",
            "shipping_status": "delivered",
            "courier_name": "BlueDart",
            "tracking_number": f"BD-{short_code}442",
            "estimated_delivery": (now - timedelta(days=1)).date().isoformat(),
            "shipping_address_masked": "Jaipur, RJ 302001",
            "items_summary": "Smart Fitness Band Neo (x1)",
            "description": (
                "Smart Fitness Band Neo featuring AMOLED display, heart-rate & SpO2 "
                "tracking, IP68 water resistance, Obsidian Black strap."
            ),
        },
        {
            "order_id": f"ORD-{short_code}-103",
            "transaction_id": f"TXN-{short_code}-103",
            "amount": Decimal("1299.00"),
            "payment_status": "failed",
            "payment_method": "upi",
            "refund_eta": "3-5 business days",
            "order_state": "not_created",
            "shipping_status": "not_shipped",
            "courier_name": None,
            "tracking_number": None,
            "estimated_delivery": None,
            "shipping_address_masked": "Jaipur, RJ 302001",
            "items_summary": "USB-C 65W Fast GaN Charger (x1)",
            "description": (
                "Compact 65W dual-port GaN wall charger supporting PD 3.0 fast "
                "charging for phones and laptops. Order was not confirmed because the UPI payment failed."
            ),
        },
    ]


def seed_orders_for_existing_users(db: Session) -> dict[str, Any]:
    """Idempotently creates realistic sample orders & payments for every existing user."""
    users = list(db.scalars(select(User).order_by(User.created_at.asc())).all())
    orders_created = 0
    payments_created = 0

    for user in users:
        short_code = str(user.id).replace("-", "")[:4].upper()
        for tpl in _demo_templates_for_user(short_code):
            existing_pay = db.scalar(
                select(PaymentRecord).where(
                    PaymentRecord.transaction_id == tpl["transaction_id"]
                )
            )
            if existing_pay is None:
                db.add(
                    PaymentRecord(
                        transaction_id=tpl["transaction_id"],
                        user_id=user.id,
                        customer_email=user.email,
                        customer_phone=user.phone,
                        amount=tpl["amount"],
                        currency="INR",
                        status=tpl["payment_status"],
                        payment_method=tpl["payment_method"],
                        order_id=tpl["order_id"],
                        refund_eta=tpl["refund_eta"],
                    )
                )
                payments_created += 1

            existing_ord = db.scalar(
                select(OrderRecord).where(OrderRecord.order_id == tpl["order_id"])
            )
            if existing_ord is None:
                db.add(
                    OrderRecord(
                        order_id=tpl["order_id"],
                        transaction_id=tpl["transaction_id"],
                        user_id=user.id,
                        customer_email=user.email,
                        customer_phone=user.phone,
                        amount=tpl["amount"],
                        order_state=tpl["order_state"],
                        items_summary=tpl["items_summary"],
                        description=tpl["description"],
                        shipping_status=tpl["shipping_status"],
                        tracking_number=tpl["tracking_number"],
                        courier_name=tpl["courier_name"],
                        estimated_delivery=tpl["estimated_delivery"],
                        shipping_address_masked=tpl["shipping_address_masked"],
                    )
                )
                orders_created += 1

    db.commit()
    return {
        "users_processed": len(users),
        "orders_created": orders_created,
        "payments_created": payments_created,
        "message": (
            f"Seeded {orders_created} orders and {payments_created} payments across "
            f"{len(users)} users (existing records skipped safely)."
        ),
    }
