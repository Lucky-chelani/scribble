"""Idempotent PostgreSQL & SQLAlchemy schema synchronization helper."""
from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine

import app.models  # noqa: F401
from app.database.session import Base, engine


POSTGRES_ALTER_STATEMENTS = [
    # 1. users: add role
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS role VARCHAR(30) NOT NULL DEFAULT 'customer'",
    # 2. tickets: add ticket_number, guest fields, link_key_hash, consent, assigned_to, make user_id nullable
    "ALTER TABLE tickets ALTER COLUMN user_id DROP NOT NULL",
    "ALTER TABLE tickets ADD COLUMN IF NOT EXISTS ticket_number VARCHAR(32)",
    "UPDATE tickets SET ticket_number = 'TKT-2026-' || SUBSTRING(REPLACE(id::text, '-', ''), 1, 8) WHERE ticket_number IS NULL",
    "ALTER TABLE tickets ALTER COLUMN ticket_number SET NOT NULL",
    "CREATE UNIQUE INDEX IF NOT EXISTS ix_tickets_ticket_number ON tickets (ticket_number)",
    "ALTER TABLE tickets ADD COLUMN IF NOT EXISTS guest_name VARCHAR(255)",
    "ALTER TABLE tickets ADD COLUMN IF NOT EXISTS guest_email VARCHAR(255)",
    "ALTER TABLE tickets ADD COLUMN IF NOT EXISTS guest_phone VARCHAR(30)",
    "ALTER TABLE tickets ADD COLUMN IF NOT EXISTS link_key_hash VARCHAR(255)",
    "CREATE UNIQUE INDEX IF NOT EXISTS ix_tickets_link_key_hash ON tickets (link_key_hash)",
    "ALTER TABLE tickets ADD COLUMN IF NOT EXISTS link_expires_at TIMESTAMPTZ",
    "ALTER TABLE tickets ADD COLUMN IF NOT EXISTS consent_at TIMESTAMPTZ",
    "ALTER TABLE tickets ADD COLUMN IF NOT EXISTS consent_version VARCHAR(50)",
    "ALTER TABLE tickets ADD COLUMN IF NOT EXISTS assigned_to UUID REFERENCES users(id)",
    "CREATE INDEX IF NOT EXISTS ix_tickets_assigned_to ON tickets (assigned_to)",
    # 3. calls: add provider_call_id, masked_number, end_reason, model_version, prompt_version, current_step
    "ALTER TABLE calls ADD COLUMN IF NOT EXISTS provider_call_id VARCHAR(255)",
    "ALTER TABLE calls ADD COLUMN IF NOT EXISTS masked_number VARCHAR(50)",
    "ALTER TABLE calls ADD COLUMN IF NOT EXISTS end_reason VARCHAR(100)",
    "ALTER TABLE calls ADD COLUMN IF NOT EXISTS model_version VARCHAR(100)",
    "ALTER TABLE calls ADD COLUMN IF NOT EXISTS prompt_version VARCHAR(100)",
    "ALTER TABLE calls ADD COLUMN IF NOT EXISTS current_step VARCHAR(50) NOT NULL DEFAULT 'greet_and_notify'",
    # 4. recordings: add delete_after
    "ALTER TABLE recordings ADD COLUMN IF NOT EXISTS delete_after TIMESTAMPTZ",
    # 5. tickets: link optional order_id
    "ALTER TABLE tickets ADD COLUMN IF NOT EXISTS order_id VARCHAR(64)",
    "CREATE INDEX IF NOT EXISTS ix_tickets_order_id ON tickets (order_id)",
    # 6. orders: rich product description & shipping tracking fields
    "ALTER TABLE orders ADD COLUMN IF NOT EXISTS description TEXT",
    "ALTER TABLE orders ADD COLUMN IF NOT EXISTS shipping_status VARCHAR(40) NOT NULL DEFAULT 'processing'",
    "ALTER TABLE orders ADD COLUMN IF NOT EXISTS tracking_number VARCHAR(80)",
    "ALTER TABLE orders ADD COLUMN IF NOT EXISTS courier_name VARCHAR(80)",
    "ALTER TABLE orders ADD COLUMN IF NOT EXISTS estimated_delivery VARCHAR(50)",
    "ALTER TABLE orders ADD COLUMN IF NOT EXISTS shipping_address_masked VARCHAR(255)",
]


def sync_schema_on_connection(conn: Connection) -> None:
    Base.metadata.create_all(bind=conn)
    if conn.dialect.name == "postgresql":
        for stmt in POSTGRES_ALTER_STATEMENTS:
            conn.execute(text(stmt))


def sync_database_schema(target_engine: Engine | None = None) -> None:
    eng = target_engine or engine
    with eng.begin() as conn:
        sync_schema_on_connection(conn)


if __name__ == "__main__":
    sync_database_schema()
    print("Database schema synced successfully.")
