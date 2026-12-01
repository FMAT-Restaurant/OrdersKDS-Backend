"""Consumer for Floor waiter reassignment events (OBS-04).

Satisfies: RNF-02, OBS-04
"""

from __future__ import annotations

import logging

from app.db.models import Order
from app.messaging.events import DiningSessionWaiterReassignedMessage, EventName
from app.messaging.notifications import OrderNotifier, notify_order_changed
from app.repositories.unit_of_work import UnitOfWork

logger = logging.getLogger(__name__)


async def handle_dining_session_waiter_reassigned(
    message: DiningSessionWaiterReassignedMessage,
    uow: UnitOfWork,
    notifier: OrderNotifier | None = None,
) -> bool:
    """Update responsible_waiter_id on active orders when Floor reassigns a table waiter."""
    updated_orders: list[Order] = []
    async with uow:
        if uow.orders is None or uow.processed_events is None:
            raise RuntimeError("UnitOfWork repositories are not initialized")

        orders = await uow.orders.list_active_for_reassignment(
            session_id=message.session_id,
            table_number=message.table_number,
        )
        if not orders:
            logger.info(
                "No active orders found for waiter reassignment session=%s table=%s",
                message.session_id,
                message.table_number,
            )
            return False

        for order in orders:
            if await uow.processed_events.exists(message.event_id, order.public_id):
                continue
            order.responsible_waiter_id = message.new_waiter_id
            uow.processed_events.add(
                event_id=message.event_id,
                order_id=order.public_id,
                event_type=EventName.DINING_SESSION_WAITER_REASSIGNED,
            )
            updated_orders.append(order)

        if not updated_orders:
            return False

        await uow.commit()

    for order in updated_orders:
        await notify_order_changed(order, notifier=notifier)

    return True
