"""Consumers for domain events consumed by Orders & KDS."""

from __future__ import annotations

from app.messaging.consumers.base import (
    DLQRouter,
    EventConsumerDispatcher,
    InMemoryDLQRouter,
)
from app.messaging.consumers.catalog import CatalogConsumer
from app.messaging.consumers.dining_session import handle_dining_session_created
from app.messaging.consumers.payment_completed import handle_payment_completed
from app.messaging.consumers.redo_rejected import handle_redo_rejected
from app.messaging.consumers.reservation_expired import handle_reservation_expired
from app.messaging.consumers.stock_insufficient import handle_stock_insufficient
from app.messaging.consumers.stock_reserved import handle_stock_reserved
from app.messaging.consumers.waiter_reassigned import handle_dining_session_waiter_reassigned

__all__ = [
    "CatalogConsumer",
    "DLQRouter",
    "EventConsumerDispatcher",
    "InMemoryDLQRouter",
    "handle_dining_session_created",
    "handle_dining_session_waiter_reassigned",
    "handle_payment_completed",
    "handle_redo_rejected",
    "handle_reservation_expired",
    "handle_stock_insufficient",
    "handle_stock_reserved",
]
