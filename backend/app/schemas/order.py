from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

ShippingStatusLiteral = Literal[
    "not_shipped",
    "order_placed",
    "packed",
    "processing",
    "shipped",
    "in_transit",
    "out_for_delivery",
    "delivered",
    "cancelled",
    "returned",
]


class OrderSummaryResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    order_id: str
    transaction_id: str | None = None
    user_id: UUID | None = None
    customer_name: str | None = None
    customer_email: str | None = None
    customer_phone: str | None = None
    amount: float
    currency: str = "INR"
    order_state: str
    items_summary: str | None = None
    description: str | None = None
    payment_status: str | None = None
    payment_method: str | None = None
    refund_eta: str | None = None
    shipping_status: str = "processing"
    tracking_number: str | None = None
    courier_name: str | None = None
    estimated_delivery: str | None = None
    shipping_address_masked: str | None = None
    linked_tickets_count: int | None = None
    created_at: datetime
    updated_at: datetime


class OrderListResponse(BaseModel):
    items: list[OrderSummaryResponse]
    total: int


class AdminOrderUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    order_state: Literal[
        "not_created", "confirmed", "processing", "shipped", "delivered", "cancelled"
    ] | None = None
    shipping_status: ShippingStatusLiteral | None = None
    tracking_number: str | None = Field(default=None, max_length=80)
    courier_name: str | None = Field(default=None, max_length=80)
    estimated_delivery: str | None = Field(default=None, max_length=50)
    shipping_address_masked: str | None = Field(default=None, max_length=255)
    items_summary: str | None = Field(default=None, max_length=2000)
    description: str | None = Field(default=None, max_length=4000)
    payment_status: Literal["paid", "failed", "pending", "refunded"] | None = None
    refund_eta: str | None = Field(default=None, max_length=100)


class SeedOrdersResponse(BaseModel):
    users_processed: int
    orders_created: int
    payments_created: int
    message: str
