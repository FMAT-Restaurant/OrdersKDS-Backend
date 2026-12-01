"""Unit tests for Floor waiter reassignment consumer and repository queries (OBS-04)."""

from __future__ import annotations

from typing import cast
from unittest.mock import AsyncMock, Mock
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies.auth import AuthContext
from app.db.models import Order
from app.domain.errors import ForbiddenRoleError
from app.domain.order_status import OrderStatus
from app.domain.roles import Role
from app.messaging.consumers.base import EventConsumerDispatcher
from app.messaging.consumers.waiter_reassigned import handle_dining_session_waiter_reassigned
from app.messaging.events import DiningSessionWaiterReassignedMessage, EventName
from app.repositories.orders import OrderRepository
from app.services.orders import ensure_waiter_order_ownership


def _make_active_order(
    *,
    session_id: UUID | None,
    waiter_id: UUID | None = None,
    table_number: int = 12,
    status: OrderStatus = OrderStatus.IN_PREPARATION,
) -> Order:
    return Order(
        public_id=uuid4(),
        status=status,
        dining_session_id=session_id,
        table_number=table_number,
        is_takeaway=False,
        responsible_waiter_id=waiter_id,
        items=[],
    )


def _make_envelope_payload(
    *,
    event_id: UUID,
    session_id: UUID | None,
    new_waiter_id: UUID,
    previous_waiter_id: UUID | None = None,
    table_number: int = 12,
    reassigned_by: str | None = None,
) -> dict[str, object]:
    return {
        "eventId": str(event_id),
        "eventType": EventName.DINING_SESSION_WAITER_REASSIGNED,
        "timestamp": "2026-11-30T18:00:00Z",
        "correlationId": "corr-obs04-1",
        "data": {
            "sessionId": str(session_id) if session_id is not None else None,
            "mesaId": str(uuid4()),
            "tableNumber": table_number,
            "previousWaiterId": (
                str(previous_waiter_id) if previous_waiter_id is not None else None
            ),
            "newWaiterId": str(new_waiter_id),
            "reassignedBy": reassigned_by,
            "timestamp": "2026-11-30T18:00:00Z",
        },
    }


def _make_reassignment_uow(
    *,
    orders: list[Order] | None,
    already_processed: bool = False,
) -> tuple[Mock, Mock, Mock]:
    orders_repo = Mock()
    orders_repo.list_active_for_reassignment = AsyncMock(return_value=orders or [])
    processed = Mock()
    processed.exists = AsyncMock(return_value=already_processed)
    processed.add = Mock()

    uow = Mock()
    uow.orders = orders_repo
    uow.processed_events = processed
    uow.commit = AsyncMock()
    uow.__aenter__ = AsyncMock(return_value=uow)
    uow.__aexit__ = AsyncMock(return_value=None)
    return uow, orders_repo, processed


def test_waiter_reassigned_message_accepts_envelope_and_flat_payloads() -> None:
    session_id = uuid4()
    prev_waiter = uuid4()
    new_waiter = uuid4()
    actor = str(uuid4())
    event_id = uuid4()

    envelope = DiningSessionWaiterReassignedMessage.model_validate(
        _make_envelope_payload(
            event_id=event_id,
            session_id=session_id,
            previous_waiter_id=prev_waiter,
            new_waiter_id=new_waiter,
            reassigned_by=actor,
        )
    )
    assert envelope.event_id == event_id
    assert envelope.session_id == session_id
    assert envelope.table_number == 12
    assert envelope.previous_waiter_id == prev_waiter
    assert envelope.new_waiter_id == new_waiter
    assert envelope.reassigned_by == actor

    flat = DiningSessionWaiterReassignedMessage.model_validate(
        {
            "sessionId": None,
            "tableNumber": 5,
            "newWaiterId": str(new_waiter),
        }
    )
    assert flat.session_id is None
    assert flat.table_number == 5
    assert flat.new_waiter_id == new_waiter

    with pytest.raises(ValidationError):
        DiningSessionWaiterReassignedMessage.model_validate("invalid-payload")


@pytest.mark.asyncio
async def test_dispatcher_routes_floor_waiter_reassigned_event() -> None:
    session_id = uuid4()
    old_waiter = uuid4()
    new_waiter = uuid4()
    order = _make_active_order(session_id=session_id, waiter_id=old_waiter, table_number=8)
    uow, orders_repo, _ = _make_reassignment_uow(orders=[order])

    dispatcher = EventConsumerDispatcher(
        session_factory=Mock(),
        uow_factory=lambda _factory: uow,
    )
    payload = _make_envelope_payload(
        event_id=uuid4(),
        session_id=session_id,
        previous_waiter_id=old_waiter,
        new_waiter_id=new_waiter,
        table_number=8,
    )

    assert (
        await dispatcher.dispatch_raw(
            payload,
            queue_name="sala.dining_session.mesero_reasignado.queue",
        )
        is True
    )
    orders_repo.list_active_for_reassignment.assert_awaited_once_with(
        session_id=session_id,
        table_number=8,
    )
    assert order.responsible_waiter_id == new_waiter


@pytest.mark.asyncio
async def test_waiter_reassigned_updates_ownership_and_is_idempotent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ENFORCE_WAITER_OWNERSHIP", "true")
    old_waiter = uuid4()
    new_waiter = uuid4()
    session_id = uuid4()
    order = _make_active_order(session_id=session_id, waiter_id=old_waiter, table_number=12)

    old_auth = AuthContext(
        user_id=str(old_waiter),
        role=Role.WAITER,
        roles=frozenset({Role.WAITER}),
    )
    new_auth = AuthContext(
        user_id=str(new_waiter),
        role=Role.WAITER,
        roles=frozenset({Role.WAITER}),
    )

    with pytest.raises(ForbiddenRoleError):
        ensure_waiter_order_ownership(order, new_auth)

    message = DiningSessionWaiterReassignedMessage.model_validate(
        {
            "eventId": str(uuid4()),
            "sessionId": str(session_id),
            "tableNumber": 12,
            "previousWaiterId": str(old_waiter),
            "newWaiterId": str(new_waiter),
        }
    )
    uow, orders_repo, processed = _make_reassignment_uow(orders=[order])
    notifier = Mock()
    notifier.notify_order_changed = AsyncMock()

    assert await handle_dining_session_waiter_reassigned(message, uow, notifier=notifier) is True
    assert order.responsible_waiter_id == new_waiter
    ensure_waiter_order_ownership(order, new_auth)
    with pytest.raises(ForbiddenRoleError):
        ensure_waiter_order_ownership(order, old_auth)
    processed.add.assert_called_once_with(
        event_id=message.event_id,
        order_id=order.public_id,
        event_type=EventName.DINING_SESSION_WAITER_REASSIGNED,
    )
    uow.commit.assert_awaited_once()
    notifier.notify_order_changed.assert_awaited_once()

    # Duplicate delivery is ignored
    processed.exists = AsyncMock(return_value=True)
    assert await handle_dining_session_waiter_reassigned(message, uow, notifier=notifier) is False
    assert uow.commit.await_count == 1

    # No active orders returns False without commit
    orders_repo.list_active_for_reassignment = AsyncMock(return_value=[])
    assert await handle_dining_session_waiter_reassigned(message, uow, notifier=notifier) is False
    assert uow.commit.await_count == 1

    # Missing repositories guard
    bad_uow = Mock()
    bad_uow.orders = None
    bad_uow.processed_events = None
    bad_uow.__aenter__ = AsyncMock(return_value=bad_uow)
    bad_uow.__aexit__ = AsyncMock(return_value=None)
    with pytest.raises(RuntimeError, match="UnitOfWork repositories are not initialized"):
        await handle_dining_session_waiter_reassigned(message, bad_uow)


@pytest.mark.asyncio
async def test_order_repository_list_active_for_reassignment_filters_by_session_or_table() -> None:
    session_a = uuid4()
    active_a = _make_active_order(session_id=session_a, table_number=10)
    compiled_sqls: list[str] = []

    class _UniqueResult:
        def __init__(self, rows: list[Order]) -> None:
            self._rows = rows

        def all(self) -> list[Order]:
            return self._rows

    class _ScalarsResult:
        def __init__(self, rows: list[Order]) -> None:
            self._rows = rows

        def unique(self) -> _UniqueResult:
            return _UniqueResult(self._rows)

    class _CaptureSession:
        async def scalars(self, query: object) -> _ScalarsResult:
            compiled_sqls.append(str(query))
            return _ScalarsResult([active_a])

    repo = OrderRepository(cast(AsyncSession, _CaptureSession()))
    assert await repo.list_active_for_reassignment(session_id=None, table_number=None) == []
    assert compiled_sqls == []

    by_session = await repo.list_active_for_reassignment(
        session_id=session_a,
        table_number=10,
    )
    assert [order.public_id for order in by_session] == [active_a.public_id]
    assert "orders.dining_session_id =" in compiled_sqls[0]
    assert "orders.status NOT IN" in compiled_sqls[0]

    by_table = await repo.list_active_for_reassignment(session_id=None, table_number=10)
    assert [order.public_id for order in by_table] == [active_a.public_id]
    assert "orders.table_number =" in compiled_sqls[1]
    assert "orders.is_takeaway IS NOT true" in compiled_sqls[1]
