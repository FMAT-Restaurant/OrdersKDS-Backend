"""Unit tests for Order confirmation endpoint.

Covers POST /orders/{orderId}/confirm.
Satisfies: RF-10, RF-19, RF-33, RF-34, OP-05, RNF-03, UT-BE-11, CT-16
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from app.core.error_codes import ErrorCode
from app.db.models import Order, OrderItem, Outbox, Shift
from app.domain.order_status import OrderStatus
from app.domain.shift import ShiftStatus
from app.messaging.events import OrderCreatedEvent
from tests.unit.api.conftest import FakeAsyncSession

pytestmark = [
    pytest.mark.unit,
    pytest.mark.requirement("RF-10", "RF-19", "RF-33", "RF-34", "OP-05", "RNF-03"),
]


def test_confirm_order_stages_deterministic_event_and_records_actor(
    client: TestClient,
    auth_headers: Callable[[str], dict[str, str]],
    test_db: dict[UUID, Order],
    fake_session: FakeAsyncSession,
) -> None:
    """Stage ordenes.orden.creada event and record confirmed_at / confirmed_by."""
    order = Order(
        public_id=uuid4(),
        table_number=3,
        status=OrderStatus.CREATED,
        items=[
            OrderItem(
                public_id=uuid4(),
                dish_id="dish-1",
                name="Dish",
                quantity=2,
                unit_price=Decimal("12.50"),
            )
        ],
    )
    test_db[order.public_id] = order

    response = client.post(
        f"/orders/{order.public_id}/confirm",
        headers=auth_headers("waiter"),
    )

    assert response.status_code == 200
    assert response.json()["status"] == OrderStatus.CREATED
    assert response.json()["awaitingStockConfirmation"] is True
    assert order.confirmed_at is not None
    assert order.confirmed_by is not None
    assert fake_session.committed
    assert len(fake_session.outbox_rows) == 1
    outbox = fake_session.outbox_rows[0]
    assert outbox.event_type == "ordenes.orden.creada"
    assert outbox.payload["orderId"] == str(order.public_id)
    assert outbox.payload["items"] == [
        {"offerId": "dish-1", "plateId": "dish-1", "sourceId": "dish-1", "quantity": 2}
    ]


def test_confirm_order_rejects_items_without_inventory_identifier(
    client: TestClient,
    auth_headers: Callable[[str], dict[str, str]],
    test_db: dict[UUID, Order],
    fake_session: FakeAsyncSession,
) -> None:
    """Reject confirmation when items lack dish_id (offerId)."""
    order = Order(
        public_id=uuid4(),
        status=OrderStatus.CREATED,
        items=[
            OrderItem(
                public_id=uuid4(),
                dish_id=None,
                name="Dish",
                quantity=1,
                unit_price=Decimal("12.50"),
            )
        ],
    )
    test_db[order.public_id] = order

    response = client.post(
        f"/orders/{order.public_id}/confirm",
        headers=auth_headers("waiter"),
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == ErrorCode.VALIDATION_ERROR
    assert order.confirmed_at is None
    assert order.confirmed_by is None
    assert fake_session.outbox_rows == []
    assert not fake_session.committed


def test_confirm_order_is_idempotent_for_awaiting_stock_order(
    client: TestClient,
    auth_headers: Callable[[str], dict[str, str]],
    test_db: dict[UUID, Order],
    fake_session: FakeAsyncSession,
) -> None:
    """Subsequent confirm calls on awaiting stock order do not duplicate events."""
    confirmed_at = datetime.now(UTC)
    order = Order(
        public_id=uuid4(),
        table_number=3,
        status=OrderStatus.CREATED,
        confirmed_at=confirmed_at,
        confirmed_by=uuid4(),
    )
    test_db[order.public_id] = order

    first = client.post(
        f"/orders/{order.public_id}/confirm",
        headers=auth_headers("waiter"),
    )
    second = client.post(
        f"/orders/{order.public_id}/confirm",
        headers=auth_headers("waiter"),
    )

    assert first.status_code == 200
    assert second.status_code == 200
    assert order.confirmed_at == confirmed_at
    assert len(fake_session.outbox_rows) == 0


@pytest.mark.parametrize(
    "status",
    [
        OrderStatus.IN_PREPARATION,
        OrderStatus.DELIVERED,
        OrderStatus.WASTED,
        OrderStatus.PAID,
    ],
)
def test_confirm_order_returns_current_state_without_republishing(
    client: TestClient,
    auth_headers: Callable[[str], dict[str, str]],
    test_db: dict[UUID, Order],
    fake_session: FakeAsyncSession,
    status: OrderStatus,
) -> None:
    """Confirm on non-draft active orders returns current state without republishing."""
    order = Order(public_id=uuid4(), status=status)
    test_db[order.public_id] = order

    response = client.post(
        f"/orders/{order.public_id}/confirm",
        headers=auth_headers("waiter"),
    )

    assert response.status_code == 200
    assert response.json()["status"] == status
    assert len(fake_session.outbox_rows) == 0


@pytest.mark.parametrize(
    "status",
    [
        OrderStatus.CANCELLED,
        OrderStatus.REJECTED,
        OrderStatus.VOIDED,
    ],
)
def test_confirm_order_rejects_terminal_state_without_publishing(
    client: TestClient,
    auth_headers: Callable[[str], dict[str, str]],
    test_db: dict[UUID, Order],
    fake_session: FakeAsyncSession,
    status: OrderStatus,
) -> None:
    """Confirm on terminal states returns 409 INVALID_STATE_TRANSITION."""
    order = Order(public_id=uuid4(), status=status)
    test_db[order.public_id] = order

    response = client.post(
        f"/orders/{order.public_id}/confirm",
        headers=auth_headers("waiter"),
    )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == ErrorCode.INVALID_STATE_TRANSITION
    assert len(fake_session.outbox_rows) == 0


def test_confirm_order_not_found_returns_404(
    client: TestClient,
    auth_headers: Callable[[str], dict[str, str]],
) -> None:
    """Return 404 ORDER_NOT_FOUND when confirming a non-existent order."""
    missing_id = uuid4()
    response = client.post(
        f"/orders/{missing_id}/confirm",
        headers=auth_headers("waiter"),
    )

    assert response.status_code == 404
    assert response.json()["error"]["code"] == ErrorCode.ORDER_NOT_FOUND


def test_confirm_order_role_matrix(
    client: TestClient,
    auth_headers: Callable[[str], dict[str, str]],
    test_db: dict[UUID, Order],
) -> None:
    """Role matrix for POST /orders/{orderId}/confirm (RNF-03)."""
    order = Order(
        public_id=uuid4(),
        status=OrderStatus.CREATED,
        items=[
            OrderItem(
                public_id=uuid4(),
                dish_id="dish-role-matrix",
                name="Platillo Matriz",
                quantity=1,
                unit_price=Decimal("50.00"),
            )
        ],
    )
    test_db[order.public_id] = order

    assert (
        client.post(
            f"/orders/{order.public_id}/confirm",
            headers=auth_headers("waiter"),
        ).status_code
        == 200
    )

    assert (
        client.post(
            f"/orders/{order.public_id}/confirm",
            headers=auth_headers("admin"),
        ).status_code
        == 200
    )

    resp_kitchen = client.post(
        f"/orders/{order.public_id}/confirm",
        headers=auth_headers("kitchen"),
    )
    assert resp_kitchen.status_code == 403
    assert resp_kitchen.json()["error"]["code"] == ErrorCode.FORBIDDEN_ROLE

    resp_chef = client.post(
        f"/orders/{order.public_id}/confirm",
        headers=auth_headers("chef"),
    )
    assert resp_chef.status_code == 403
    assert resp_chef.json()["error"]["code"] == ErrorCode.FORBIDDEN_ROLE

    resp_unauth = client.post(f"/orders/{order.public_id}/confirm")
    assert resp_unauth.status_code == 401
    assert resp_unauth.json()["error"]["code"] == ErrorCode.UNAUTHENTICATED


def test_reconfirm_reopened_order_generates_distinct_event_id(
    client: TestClient,
    auth_headers: Callable[[str], dict[str, str]],
    test_db: dict[UUID, Order],
    fake_session: FakeAsyncSession,
) -> None:
    """Re-confirming a reopened order (version > 1) stages a new event with distinct eventId."""
    order = Order(
        public_id=uuid4(),
        table_number=5,
        status=OrderStatus.CREATED,
        version=1,
    )
    item = OrderItem(
        public_id=uuid4(),
        dish_id="dish-101",
        name="Guacamole",
        quantity=2,
        unit_price=Decimal("50.00"),
    )
    order.items.append(item)
    test_db[order.public_id] = order

    # First confirmation (attempt 1)
    resp1 = client.post(
        f"/orders/{order.public_id}/confirm",
        headers=auth_headers("waiter"),
    )
    assert resp1.status_code == 200
    assert len(fake_session.outbox_rows) == 1
    event_1 = fake_session.outbox_rows[0]
    payload_1 = (
        event_1.payload if isinstance(event_1.payload, dict) else json.loads(event_1.payload)
    )
    event_id_1 = payload_1["eventId"]

    # Order gets rejected, version increments and order reopens
    order.mark_rejected(details={"reason": "Parcial"})
    order.reopen_as_draft()
    order.version = 2
    order.items[0].quantity = 1  # Waiter lowers quantity from 2 to 1

    # Second confirmation (attempt 2)
    resp2 = client.post(
        f"/orders/{order.public_id}/confirm",
        headers=auth_headers("waiter"),
    )
    assert resp2.status_code == 200
    assert len(fake_session.outbox_rows) == 2
    event_2 = fake_session.outbox_rows[1]
    payload_2 = (
        event_2.payload if isinstance(event_2.payload, dict) else json.loads(event_2.payload)
    )
    event_id_2 = payload_2["eventId"]

    assert event_id_1 != event_id_2
    assert payload_2["items"] == [
        {"offerId": "dish-101", "plateId": "dish-101", "sourceId": "dish-101", "quantity": 1}
    ]


def test_confirm_order_rejected_with_409_when_shift_is_closed(
    client: TestClient,
    auth_headers: Callable[[str], dict[str, str]],
    test_db: dict[UUID, Order],
    fake_session: FakeAsyncSession,
) -> None:
    """Draft CREATED order cannot be confirmed after the operational shift closes."""
    fake_session.add(
        Shift(
            public_id=uuid4(),
            shift_number=1,
            status=ShiftStatus.CLOSED,
            last_order_folio=2,
        )
    )
    order = Order(
        public_id=uuid4(),
        table_number=7,
        status=OrderStatus.CREATED,
        version=1,
    )
    order.items.append(
        OrderItem(
            public_id=uuid4(),
            dish_id="dish-101",
            name="Guacamole",
            quantity=1,
            unit_price=Decimal("50.00"),
        )
    )
    test_db[order.public_id] = order

    response = client.post(
        f"/orders/{order.public_id}/confirm",
        headers=auth_headers("waiter"),
    )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == ErrorCode.SHIFT_CLOSED
    assert order.confirmed_at is None
    assert order.confirmed_by is None
    assert fake_session.outbox_rows == []
    assert fake_session.committed is False


def test_confirm_order_succeeds_when_shift_is_open(
    client: TestClient,
    auth_headers: Callable[[str], dict[str, str]],
    test_db: dict[UUID, Order],
    fake_session: FakeAsyncSession,
) -> None:
    """Confirming a draft order succeeds and stages outbox event while a shift is OPEN."""
    fake_session.add(
        Shift(
            public_id=uuid4(),
            shift_number=2,
            status=ShiftStatus.OPEN,
            last_order_folio=0,
        )
    )
    order = Order(
        public_id=uuid4(),
        table_number=8,
        status=OrderStatus.CREATED,
        version=1,
    )
    order.items.append(
        OrderItem(
            public_id=uuid4(),
            dish_id="dish-102",
            name="Hamburguesa",
            quantity=1,
            unit_price=Decimal("120.00"),
        )
    )
    test_db[order.public_id] = order

    response = client.post(
        f"/orders/{order.public_id}/confirm",
        headers=auth_headers("waiter"),
    )

    assert response.status_code == 200
    assert order.confirmed_at is not None
    assert len(fake_session.outbox_rows) == 1
    assert fake_session.committed is True


def test_confirm_order_already_awaiting_stock_stays_idempotent_after_shift_close(
    client: TestClient,
    auth_headers: Callable[[str], dict[str, str]],
    test_db: dict[UUID, Order],
    fake_session: FakeAsyncSession,
) -> None:
    """Already-confirmed orders awaiting stock remain idempotent even if shift closes later."""
    fake_session.add(
        Shift(
            public_id=uuid4(),
            shift_number=1,
            status=ShiftStatus.CLOSED,
            last_order_folio=1,
        )
    )
    confirmed_at = datetime.now(UTC)
    order = Order(
        public_id=uuid4(),
        table_number=2,
        status=OrderStatus.CREATED,
        confirmed_at=confirmed_at,
        confirmed_by=uuid4(),
    )
    test_db[order.public_id] = order

    response = client.post(
        f"/orders/{order.public_id}/confirm",
        headers=auth_headers("waiter"),
    )

    assert response.status_code == 200
    assert order.confirmed_at == confirmed_at
    assert fake_session.outbox_rows == []


def test_list_orders_under_api_v1_orders_prefix_returns_200_and_detail_still_resolves(
    client: TestClient,
    auth_headers: Callable[[str], dict[str, str]],
    test_db: dict[UUID, Order],
) -> None:
    """Kong /api/v1/orders prefix resolves list_orders cleanly alongside UUID detail paths."""
    order = Order(
        public_id=uuid4(),
        table_number=6,
        status=OrderStatus.CREATED,
        version=1,
    )
    test_db[order.public_id] = order

    list_resp = client.get("/api/v1/orders/orders", headers=auth_headers("waiter"))
    assert list_resp.status_code == 200
    listed_ids = [item["orderId"] for item in list_resp.json()]
    assert str(order.public_id) in listed_ids

    detail_resp = client.get(f"/api/v1/orders/{order.public_id}", headers=auth_headers("waiter"))
    assert detail_resp.status_code == 200
    assert detail_resp.json()["orderId"] == str(order.public_id)

    gateway_detail_resp = client.get(
        f"/api/v1/orders/orders/{order.public_id}",
        headers=auth_headers("waiter"),
    )
    assert gateway_detail_resp.status_code == 200
    assert gateway_detail_resp.json()["orderId"] == str(order.public_id)


def test_confirm_expired_order_reopens_and_stages_fresh_outbox_event(
    client: TestClient,
    auth_headers: Callable[[str], dict[str, str]],
    test_db: dict[UUID, Order],
    fake_session: FakeAsyncSession,
) -> None:
    """Confirming an EXPIRED order reopens it to CREATED and stages a fresh eventId."""
    order = Order(
        public_id=uuid4(),
        table_number=11,
        status=OrderStatus.EXPIRED,
        version=2,
        confirmed_at=None,
        confirmed_by=None,
    )
    order.items.append(
        OrderItem(
            public_id=uuid4(),
            dish_id="dish-101",
            name="Guacamole",
            quantity=1,
            unit_price=Decimal("50.00"),
        )
    )
    test_db[order.public_id] = order

    response = client.post(
        f"/orders/{order.public_id}/confirm",
        headers=auth_headers("waiter"),
    )

    assert response.status_code == 200
    assert response.json()["status"] == OrderStatus.CREATED
    assert order.confirmed_at is not None
    assert len(fake_session.outbox_rows) == 1
    initial_event_id = OrderCreatedEvent.for_order(order.public_id).event_id
    assert fake_session.outbox_rows[0].event_id != initial_event_id


def test_confirm_expired_order_v1_uses_reopen_attempt_key_and_avoids_outbox_collisions(
    client: TestClient,
    auth_headers: Callable[[str], dict[str, str]],
    test_db: dict[UUID, Order],
    fake_session: FakeAsyncSession,
) -> None:
    """EXPIRED v1 orders start at reopen:1 and advance suffixes if outbox rows already exist."""
    reopen_order = Order(
        public_id=uuid4(),
        table_number=14,
        status=OrderStatus.EXPIRED,
        version=1,
        confirmed_at=None,
        confirmed_by=None,
    )
    reopen_order.items.append(
        OrderItem(
            public_id=uuid4(),
            dish_id="dish-101",
            name="Guacamole",
            quantity=1,
            unit_price=Decimal("50.00"),
        )
    )
    test_db[reopen_order.public_id] = reopen_order

    first_res = client.post(
        f"/orders/{reopen_order.public_id}/confirm",
        headers=auth_headers("waiter"),
    )
    assert first_res.status_code == 200
    assert (
        fake_session.outbox_rows[-1].event_id
        == OrderCreatedEvent.for_order(
            reopen_order.public_id,
            attempt_key="reopen:1",
        ).event_id
    )

    colliding_order = Order(
        public_id=uuid4(),
        table_number=15,
        status=OrderStatus.EXPIRED,
        version=1,
        confirmed_at=None,
        confirmed_by=None,
    )
    colliding_order.items.append(
        OrderItem(
            public_id=uuid4(),
            dish_id="dish-101",
            name="Guacamole",
            quantity=1,
            unit_price=Decimal("50.00"),
        )
    )
    test_db[colliding_order.public_id] = colliding_order
    fake_session.outbox_rows.extend(
        [
            Outbox(
                event_id=OrderCreatedEvent.for_order(
                    colliding_order.public_id,
                    attempt_key="reopen:1",
                ).event_id,
                event_type="ordenes.orden.creada",
                payload={},
            ),
            Outbox(
                event_id=OrderCreatedEvent.for_order(
                    colliding_order.public_id,
                    attempt_key="reopen:1:1",
                ).event_id,
                event_type="ordenes.orden.creada",
                payload={},
            ),
        ]
    )

    second_res = client.post(
        f"/orders/{colliding_order.public_id}/confirm",
        headers=auth_headers("waiter"),
    )
    assert second_res.status_code == 200
    assert second_res.json()["status"] == OrderStatus.CREATED
    assert (
        fake_session.outbox_rows[-1].event_id
        == OrderCreatedEvent.for_order(
            colliding_order.public_id,
            attempt_key="reopen:1:2",
        ).event_id
    )
