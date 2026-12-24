from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.core.dependencies import get_current_user
from app.database.session import get_db
from app.models.user import User, UserRole
from app.schemas.order import OrderListResponse, OrderSummaryResponse
from app.services.order_service import (
    get_order_for_user,
    list_orders_for_user,
    serialize_order,
)

router = APIRouter(prefix="/api/orders", tags=["Orders"])


@router.get("/me", response_model=OrderListResponse)
def list_my_orders(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Returns all orders belonging to the signed-in user so they can pick one when raising a ticket."""
    items = list_orders_for_user(db, current_user)
    return {"items": items, "total": len(items)}


@router.get("/{order_id}", response_model=OrderSummaryResponse)
def get_my_order(
    order_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    allow_staff = current_user.role in {UserRole.AGENT, UserRole.ADMIN}
    order = get_order_for_user(db, order_id, current_user, allow_staff=allow_staff)
    if order is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Order not found",
        )
    return serialize_order(db, order)
