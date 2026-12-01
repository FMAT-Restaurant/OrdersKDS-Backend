"""Event names and typed payloads emitted and consumed by Orders & KDS.

Spanish field names appear strictly inside Anti-Corruption Layer (ACL) aliases
on inbound Pydantic models. Domain and persistence code only use English names.

Satisfies: RF-10, RF-18, RF-21, RF-33, RF-34, RNF-02, RNF-13, OP-11
"""

from __future__ import annotations

from decimal import Decimal
from enum import StrEnum
from typing import Any, ClassVar, Self, TypeGuard, cast
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from pydantic import (
    AliasChoices,
    BaseModel,
    ConfigDict,
    Field,
    field_serializer,
    model_serializer,
    model_validator,
)

from app.core.logging import get_correlation_id


def _is_string_keyed_dict(value: object) -> TypeGuard[dict[str, object]]:
    if not isinstance(value, dict):
        return False
    keys = cast(dict[object, object], value)
    return all(isinstance(key, str) for key in keys)


class EventName(StrEnum):
    """Routing keys owned by publishing and subscribing contracts."""

    # Published events
    ORDER_CREATED = "ordenes.orden.creada"
    ORDER_CONFIRMED = "ordenes.order.confirmed"
    ORDER_IN_PREPARATION = "ordenes.orden.en_preparacion"
    KITCHEN_DISH_REJECTED = "ordenes.platillo.rechazado_cocina"
    DISH_REDO_REQUESTED = "ordenes.platillo.rehecho"
    DISH_REDO_REQUESTED_EN = "ordenes.dish.redo"
    ORDER_CANCELLED = "ordenes.orden.cancelada"
    DISH_PREPARED = "ordenes.platillo.preparado"
    ORDER_WASTED = "ordenes.comanda.mermada"
    CHARGE_REQUESTED = "ordenes.cobro.solicitado"
    BILL_REQUESTED = "ordenes.cuenta.solicitada"
    ORDER_EXPIRED = "ordenes.orden.expirada"
    ORDER_CREATED_EN = "ordenes.order.created"
    ORDER_CANCELLED_EN = "ordenes.order.cancelled"
    ORDER_SERVED_EN = "ordenes.order.served"
    MENU_DISH_PRICE_UPDATED = "menu.platillo.precio_actualizado"
    MENU_CATALOG_UPDATED = "menu.catalogo.actualizado"
    MENU_DISH_AVAILABILITY_UPDATED = "menu.platillo.disponibilidad_actualizada"
    MENU_DISH_STATE_UPDATED = "menu.platillo.estado_actualizado"
    MENU_ITEM_AVAILABLE = "menu.item.disponible"
    MENU_ITEM_AVAILABLE_EN = "menu.item.available"
    MENU_ITEM_DEPLETED = "menu.item.agotado"
    MENU_ITEM_UNAVAILABLE_EN = "menu.item.unavailable"
    MENU_OFFER_CREATED = "menu.oferta.creada"
    MENU_OFFER_UPDATED = "menu.oferta.actualizada"
    MENU_OFFER_DELETED = "menu.oferta.eliminada"
    MENU_OFFER_CREATED_EN = "menu.offer.created"
    MENU_OFFER_UPDATED_EN = "menu.offer.updated"
    MENU_OFFER_DELETED_EN = "menu.offer.deleted"
    MENU_SOURCE_CREATED = "menu.source.created"
    MENU_SOURCE_UPDATED = "menu.source.updated"
    MENU_SOURCE_DELETED = "menu.source.deleted"

    # Consumed events
    STOCK_RESERVED = "inventario.stock.reservado"
    STOCK_INSUFFICIENT = "inventario.stock.insuficiente"
    STOCK_RESERVED_EN = "inventory.reservation.confirmed"
    STOCK_INSUFFICIENT_EN = "inventory.reservation.rejected"
    INVENTORY_RESERVATION_EXPIRED = "inventory.reservation.expired"
    INVENTORY_RESERVATION_CONSUMED = "inventory.reservation.consumed"
    INVENTORY_RESERVATION_RELEASED = "inventory.reservation.released"
    INVENTORY_REDO_CONFIRMED = "inventory.redo.confirmed"
    INVENTORY_REDO_REJECTED = "inventory.redo.rejected"
    INVENTORY_RECIPE_AVAILABILITY_CHANGED = "inventory.recipe.availability-changed"
    INVENTORY_RECIPE_NOT_AVAILABLE = "inventory.recipe.not-available"
    INVENTORY_RECIPE_INCOMPLETE = "inventory.recipe.incomplete"
    INVENTORY_SOURCE_AVAILABILITY_UPDATED = "inventory.source.availability.updated"
    PAYMENT_COMPLETED = "pagos.pago.completado"
    DINING_SESSION_STARTED = "sala.dining_session.iniciada"
    DINING_SESSION_WAITER_REASSIGNED = "sala.dining_session.mesero_reasignado"


class OrderEvent(BaseModel):
    """Base event with a stable id for one order and event type."""

    model_config = ConfigDict(populate_by_name=True)
    event_name: ClassVar[EventName]
    unique_per_order: ClassVar[bool] = True

    event_id: UUID = Field(alias="eventId")
    order_id: UUID = Field(alias="orderId")
    correlation_id: UUID | None = Field(default=None, alias="correlationId")

    @model_validator(mode="after")
    def _ensure_correlation_id(self) -> Self:
        """Default correlationId to active request correlation or orderId."""
        if self.correlation_id is None:
            self.correlation_id = get_correlation_id() or self.order_id
        return self

    @classmethod
    def for_order(
        cls,
        order_id: UUID,
        *,
        correlation_id: UUID | None = None,
    ) -> Self:
        """Build an event whose id is stable across retries and re-entrance."""
        event_type = getattr(cls, "event_name", EventName.ORDER_CREATED)
        event_id = (
            uuid5(NAMESPACE_URL, f"{event_type}:{order_id}") if cls.unique_per_order else uuid4()
        )
        return cls(eventId=event_id, orderId=order_id, correlationId=correlation_id)


class OrderCreatedItem(BaseModel):
    """Inventory-facing offer and quantity included in an order-created event."""

    model_config = ConfigDict(populate_by_name=True)

    offer_id: str = Field(
        alias="offerId",
        validation_alias=AliasChoices(
            "offerId",
            "offer_id",
            "plateId",
            "plate_id",
            "itemId",
            "item_id",
            "sourceId",
            "source_id",
        ),
        serialization_alias="offerId",
        min_length=1,
    )
    recipe_plate_id: str | None = Field(default=None, alias="plateId")
    recipe_source_id: str | None = Field(default=None, alias="sourceId")
    quantity: int = Field(gt=0)

    @model_validator(mode="after")
    def _populate_recipe_aliases(self) -> Self:
        """Guarantee plateId and sourceId are always populated alongside offerId for Inventory."""
        effective_plate = self.recipe_plate_id or self.recipe_source_id or self.offer_id
        if self.recipe_plate_id is None:
            self.recipe_plate_id = effective_plate
        if self.recipe_source_id is None:
            self.recipe_source_id = effective_plate
        return self

    @property
    def plate_id(self) -> str:
        """Universal property alias preferring physical recipe plateId over commercial offerId."""
        return self.recipe_plate_id or self.offer_id

    @property
    def source_id(self) -> str:
        """Universal property alias preferring Menu sourceId over commercial offerId."""
        return self.recipe_source_id or self.recipe_plate_id or self.offer_id

    @property
    def item_id(self) -> str:
        """Universal property alias for item conventions."""
        return self.recipe_plate_id or self.offer_id


class OrderCreatedEvent(OrderEvent):
    """Event emitted when an order enters the inventory reservation flow."""

    event_name: ClassVar[EventName] = EventName.ORDER_CREATED
    items: list[OrderCreatedItem] = Field(alias="items")

    @classmethod
    def for_order(
        cls,
        order_id: UUID,
        *,
        items: list[OrderCreatedItem] | None = None,
        correlation_id: UUID | None = None,
        attempt_key: str | int | None = None,
    ) -> OrderCreatedEvent:
        """Build the deterministic inventory-reservation event for an order."""
        seed = f"{cls.event_name}:{order_id}"
        if attempt_key is not None:
            seed = f"{seed}:{attempt_key}"
        event_id = uuid5(NAMESPACE_URL, seed)
        return cls(
            eventId=event_id,
            orderId=order_id,
            correlationId=correlation_id,
            items=items or [],
        )


class OrderConfirmedEvent(OrderEvent):
    """Event emitted when order reservation is confirmed by inventory (moves to RESERVED)."""

    event_name: ClassVar[EventName] = EventName.ORDER_CONFIRMED

    @classmethod
    def for_order(
        cls,
        order_id: UUID,
        *,
        correlation_id: UUID | None = None,
    ) -> OrderConfirmedEvent:
        """Build the deterministic order confirmed event."""
        event_id = uuid5(NAMESPACE_URL, f"{cls.event_name}:{order_id}")
        return cls(
            eventId=event_id,
            orderId=order_id,
            correlationId=correlation_id,
        )


class OrderInPreparationEvent(OrderEvent):
    """Event emitted when kitchen starts order preparation (moves to IN_PREPARATION)."""

    event_name: ClassVar[EventName] = EventName.ORDER_IN_PREPARATION
    reason: str = Field(default="Started preparation in kitchen", alias="reason")
    items: list[OrderCreatedItem] = Field(default_factory=list, alias="items")

    @classmethod
    def for_order(
        cls,
        order_id: UUID,
        *,
        items: list[OrderCreatedItem] | None = None,
        correlation_id: UUID | None = None,
    ) -> OrderInPreparationEvent:
        """Build the deterministic order in preparation event."""
        event_id = uuid5(NAMESPACE_URL, f"{cls.event_name}:{order_id}")
        return cls(
            eventId=event_id,
            orderId=order_id,
            correlationId=correlation_id,
            items=items or [],
        )


class _DishItemReasonEvent(OrderEvent):
    """Shared base for repeatable item-scoped events carrying dish IDs and reason."""

    unique_per_order: ClassVar[bool] = False

    item_id: UUID = Field(alias="itemId")
    offer_id: str = Field(alias="offerId")
    plate_id: str | None = Field(
        default=None,
        alias="plateId",
        validation_alias=AliasChoices("plateId", "plate_id"),
        serialization_alias="plateId",
    )
    source_id: str | None = Field(
        default=None,
        alias="sourceId",
        validation_alias=AliasChoices("sourceId", "source_id"),
        serialization_alias="sourceId",
    )
    quantity: int = Field(alias="quantity", gt=0)
    reason: str = Field(alias="reason", min_length=1)
    motivo: str | None = Field(default=None, alias="motivo")

    @model_validator(mode="after")
    def _populate_aliases(self) -> Self:
        if self.plate_id is None:
            self.plate_id = self.offer_id
        if self.source_id is None:
            self.source_id = self.offer_id
        if self.motivo is None:
            self.motivo = self.reason
        return self

    @staticmethod
    def _resolve_recipe_aliases(
        *,
        offer_id: str,
        plate_id: str | None,
        source_id: str | None,
    ) -> tuple[str, str]:
        effective_plate_id = plate_id or source_id or offer_id
        effective_source_id = source_id or plate_id or offer_id
        return effective_plate_id, effective_source_id


class KitchenDishRejectedEvent(_DishItemReasonEvent):
    """Event emitted when kitchen rejects an item in RESERVED due to physical lack of stock."""

    event_name: ClassVar[EventName] = EventName.KITCHEN_DISH_REJECTED

    @classmethod
    def for_item(
        cls,
        order_id: UUID,
        item_id: UUID,
        *,
        offer_id: str,
        quantity: int,
        reason: str,
        plate_id: str | None = None,
        source_id: str | None = None,
        attempt: int | str | None = None,
        correlation_id: UUID | None = None,
    ) -> KitchenDishRejectedEvent:
        """Build a deterministic UUIDv5 event for item rejected by kitchen."""
        effective_plate_id, effective_source_id = cls._resolve_recipe_aliases(
            offer_id=offer_id,
            plate_id=plate_id,
            source_id=source_id,
        )
        attempt_segment = str(attempt) if attempt is not None else "1"
        event_id = uuid5(
            NAMESPACE_URL,
            f"{cls.event_name}:{order_id}:{item_id}:{attempt_segment}",
        )
        return cls(
            eventId=event_id,
            orderId=order_id,
            itemId=item_id,
            offerId=offer_id,
            plateId=effective_plate_id,
            sourceId=effective_source_id,
            quantity=quantity,
            reason=reason,
            motivo=reason,
            correlationId=correlation_id,
        )


class DishRedoRequestedEvent(_DishItemReasonEvent):
    """Event emitted when a delivered item is returned for redo (RF-22, Inventory FEFO check)."""

    event_name: ClassVar[EventName] = EventName.DISH_REDO_REQUESTED

    redo_id: UUID = Field(default_factory=uuid4, alias="redoId")

    @classmethod
    def for_item(
        cls,
        order_id: UUID,
        item_id: UUID,
        *,
        offer_id: str,
        quantity: int,
        reason: str,
        redo_id: UUID | None = None,
        plate_id: str | None = None,
        source_id: str | None = None,
        attempt: int | str | None = None,
        correlation_id: UUID | None = None,
    ) -> DishRedoRequestedEvent:
        """Build a deterministic UUIDv5 event requesting Inventory FEFO consumption."""
        effective_plate_id, effective_source_id = cls._resolve_recipe_aliases(
            offer_id=offer_id,
            plate_id=plate_id,
            source_id=source_id,
        )
        attempt_segment = str(attempt) if attempt is not None else "1"
        resolved_redo_id = redo_id or uuid5(
            NAMESPACE_URL,
            f"{cls.event_name}:redo:{order_id}:{item_id}:{attempt_segment}",
        )
        event_id = uuid5(
            NAMESPACE_URL,
            f"{cls.event_name}:{order_id}:{item_id}:{resolved_redo_id}",
        )
        return cls(
            eventId=event_id,
            redoId=resolved_redo_id,
            orderId=order_id,
            itemId=item_id,
            offerId=offer_id,
            plateId=effective_plate_id,
            sourceId=effective_source_id,
            quantity=quantity,
            reason=reason,
            motivo=reason,
            correlationId=correlation_id,
        )


class DishPreparedEvent(OrderEvent):
    """Repeatable event: each preparation emission gets a new identifier (RF-10)."""

    event_name: ClassVar[EventName] = EventName.DISH_PREPARED
    unique_per_order: ClassVar[bool] = False

    item_id: UUID | None = Field(default=None, alias="itemId")
    offer_id: str | None = Field(default=None, alias="offerId")
    plate_id: str | None = Field(default=None, alias="plateId")
    source_id: str | None = Field(default=None, alias="sourceId")
    quantity: int = Field(default=1, gt=0, alias="quantity")
    is_redo: bool = Field(default=False, alias="isRedo")

    @model_validator(mode="after")
    def _populate_prepared_aliases(self) -> Self:
        """Guarantee plateId, sourceId, and offerId stay aligned when any dish ID is present."""
        effective_plate = self.plate_id or self.source_id or self.offer_id
        if effective_plate is not None:
            if self.plate_id is None:
                self.plate_id = effective_plate
            if self.source_id is None:
                self.source_id = effective_plate
            if self.offer_id is None:
                self.offer_id = effective_plate
        return self

    @model_serializer(mode="wrap")
    def _serialize_prepared(self, handler: Any) -> dict[str, Any]:
        data = cast(dict[str, Any], handler(self))
        if self.plate_id is None:
            data.pop("plateId", None)
            data.pop("plate_id", None)
        if self.source_id is None:
            data.pop("sourceId", None)
            data.pop("source_id", None)
        return data

    @classmethod
    def for_item(
        cls,
        order_id: UUID,
        item_id: UUID,
        *,
        offer_id: str | None = None,
        plate_id: str | None = None,
        source_id: str | None = None,
        quantity: int = 1,
        is_redo: bool = False,
        attempt: int | str | None = None,
        correlation_id: UUID | None = None,
    ) -> DishPreparedEvent:
        """Build a deterministic UUIDv5 event per (orderId, itemId, attempt/isRedo) (RF-10)."""
        if attempt is not None:
            attempt_segment = f"redo:{attempt}" if is_redo else f"attempt:{attempt}"
        else:
            attempt_segment = "redo" if is_redo else "initial"
        event_id = uuid5(
            NAMESPACE_URL,
            f"{cls.event_name}:{order_id}:{item_id}:{attempt_segment}",
        )
        return cls(
            eventId=event_id,
            orderId=order_id,
            itemId=item_id,
            offerId=offer_id,
            plateId=plate_id,
            sourceId=source_id,
            quantity=quantity,
            isRedo=is_redo,
            correlationId=correlation_id,
        )


class OrderExpiredEvent(OrderEvent):
    """Event emitted when Inventory does not answer before the saga timeout.

    The identifier is deterministic per order, so retries or concurrent scans
    stage at most one outbox row for the same expiration (RNF-02, OP-01, OP-04).
    """

    event_name: ClassVar[EventName] = EventName.ORDER_EXPIRED
    elapsed_seconds: int | None = Field(default=None, alias="elapsedSeconds")
    reason: str = Field(default="timeout", alias="reason")
    motivo: str = Field(default="timeout", alias="motivo")
    items: list[OrderCreatedItem] = Field(default_factory=list, alias="items")

    @classmethod
    def for_order(
        cls,
        order_id: UUID,
        *,
        items: list[OrderCreatedItem] | None = None,
        elapsed_seconds: int | None = None,
        reason: str = "timeout",
        correlation_id: UUID | None = None,
        attempt_key: str | int | None = None,
    ) -> OrderExpiredEvent:
        """Build the deterministic expiration event for an order."""
        seed = f"{cls.event_name}:{order_id}"
        if attempt_key is not None:
            seed = f"{seed}:{attempt_key}"
        event_id = uuid5(NAMESPACE_URL, seed)
        return cls(
            eventId=event_id,
            orderId=order_id,
            correlationId=correlation_id,
            elapsedSeconds=elapsed_seconds,
            reason=reason,
            motivo=reason,
            items=items or [],
        )


class OrderCancelledEvent(OrderEvent):
    """Event emitted when an order in CREATED/RESERVED status is cancelled (RF-24, RF-25, OP-05).

    Stages compensation in outbox so Inventory releases any reservation.
    """

    event_name: ClassVar[EventName] = EventName.ORDER_CANCELLED
    reason: str = Field(default="Order cancelled", alias="reason")
    items_cancelled: list[OrderCreatedItem] = Field(
        default_factory=list,
        alias="itemsCancelados",
        validation_alias=AliasChoices("itemsCancelados", "itemsCancelled", "items"),
        serialization_alias="itemsCancelados",
    )

    @classmethod
    def for_order(
        cls,
        order_id: UUID,
        *,
        items: list[OrderCreatedItem] | None = None,
        reason: str = "Order cancelled",
        correlation_id: UUID | None = None,
    ) -> OrderCancelledEvent:
        """Build the deterministic cancellation event for an order."""
        event_id = uuid5(NAMESPACE_URL, f"{cls.event_name}:{order_id}")
        return cls(
            eventId=event_id,
            orderId=order_id,
            correlationId=correlation_id,
            reason=reason,
            itemsCancelados=items or [],
        )


class OrderWastedEvent(OrderEvent):
    """Event emitted when an in-preparation order is voided/wasted (RF-26, RF-27, RF-28)."""

    event_name: ClassVar[EventName] = EventName.ORDER_WASTED
    reason: str = Field(default="ADMINISTRATIVE", alias="reason")
    motivo: str = Field(default="administrativo", alias="motivo")
    note: str | None = Field(default=None, alias="note")
    items_affected: list[OrderCreatedItem] = Field(
        default_factory=list,
        alias="itemsAfectados",
        validation_alias=AliasChoices(
            "itemsAfectados", "items_affected", "items", "itemsMermados"
        ),
        serialization_alias="itemsAfectados",
    )
    items: list[OrderCreatedItem] = Field(default_factory=list, alias="items")

    @classmethod
    def for_order(
        cls,
        order_id: UUID,
        *,
        items: list[OrderCreatedItem] | None = None,
        reason: str = "ADMINISTRATIVE",
        motivo: str = "administrativo",
        note: str | None = None,
        correlation_id: UUID | None = None,
    ) -> OrderWastedEvent:
        """Build the deterministic order wasted event."""
        event_id = uuid5(NAMESPACE_URL, f"{cls.event_name}:{order_id}")
        items_list = items or []
        return cls(
            eventId=event_id,
            orderId=order_id,
            correlationId=correlation_id,
            reason=reason,
            motivo=motivo,
            note=note,
            itemsAfectados=items_list,
            items=items_list,
        )


class ChargeRequestedItem(BaseModel):
    """Single item entry included in a charge requested event."""

    model_config = ConfigDict(populate_by_name=True)

    item_id: UUID = Field(alias="itemId")
    plate_id: str = Field(
        alias="plateId",
        validation_alias=AliasChoices("plateId", "offerId", "dish_id"),
        serialization_alias="plateId",
    )
    name: str = Field(default="")
    quantity: int = Field(gt=0)
    unit_price: Decimal = Field(alias="unitPrice")
    subtotal: Decimal = Field(alias="subtotal")
    modifiers: list[dict[str, object] | str] = Field(default_factory=list)
    notes: str | None = Field(default=None)

    @field_serializer("unit_price", "subtotal", mode="plain")
    def _serialize_prices(self, value: Decimal) -> float:
        return float(value)


class BasePaymentRequestEvent(OrderEvent):
    """Base event for outbound monetary settlement requests (charge or bill requested)."""

    default_status: ClassVar[str] = ""

    session_id: UUID | None = Field(default=None, alias="sessionId")
    table_id: str | None = Field(default=None, alias="tableId")
    waiter_id: UUID | None = Field(default=None, alias="waiterId")
    status: str = Field(default="", alias="status")
    total_amount: Decimal = Field(default=Decimal("0.00"), alias="totalAmount")
    items: list[ChargeRequestedItem] = Field(default_factory=list, alias="items")
    data: dict[str, Any] | None = Field(default=None, alias="data")

    @field_serializer("total_amount", mode="plain")
    def _serialize_total_amount(self, value: Decimal) -> float:
        return float(value)

    @classmethod
    def for_order(
        cls,
        order_id: UUID,
        *,
        total_amount: Decimal = Decimal("0.00"),
        items: list[ChargeRequestedItem] | None = None,
        session_id: UUID | None = None,
        table_id: str | None = None,
        waiter_id: UUID | None = None,
        status: str | None = None,
        correlation_id: UUID | None = None,
        data: dict[str, Any] | None = None,
        attempt_key: str | int | None = None,
    ) -> Self:
        """Build the deterministic payment request event for an order."""
        seed = f"{cls.event_name}:{order_id}"
        if attempt_key is not None:
            seed = f"{seed}:{attempt_key}"
        event_id = uuid5(NAMESPACE_URL, seed)
        items_list = items or []
        effective_total = total_amount if total_amount is not None else Decimal("0.00")
        effective_status = status if status is not None else cls.default_status
        payload_data = data or {
            "orderId": str(order_id),
            "sessionId": str(session_id) if session_id else None,
            "tableId": table_id,
            "waiterId": str(waiter_id) if waiter_id else None,
            "status": effective_status,
            "totalAmount": float(effective_total),
            "items": [
                {
                    "itemId": str(it.item_id),
                    "plateId": it.plate_id,
                    "name": it.name,
                    "quantity": it.quantity,
                    "unitPrice": float(it.unit_price) if it.unit_price is not None else 0.0,
                    "subtotal": float(it.subtotal) if it.subtotal is not None else 0.0,
                    "modifiers": it.modifiers,
                    "notes": it.notes,
                }
                for it in items_list
            ],
        }
        return cls(
            eventId=event_id,
            orderId=order_id,
            correlationId=correlation_id,
            sessionId=session_id,
            tableId=table_id,
            waiterId=waiter_id,
            status=effective_status,
            totalAmount=effective_total,
            items=items_list,
            data=payload_data,
        )


class ChargeRequestedEvent(BasePaymentRequestEvent):
    """Event emitted when payment is requested for an order (RF-20, RF-26, RF-27)."""

    event_name: ClassVar[EventName] = EventName.CHARGE_REQUESTED
    default_status: ClassVar[str] = "WASTED"
    status: str = Field(default="WASTED", alias="status")


class BillRequestedEvent(BasePaymentRequestEvent):
    """Event emitted when payment is requested for a delivered order (RF-20, RF-21)."""

    event_name: ClassVar[EventName] = EventName.BILL_REQUESTED
    default_status: ClassVar[str] = "DELIVERED"
    status: str = Field(default="DELIVERED", alias="status")


# ---------------------------------------------------------------------------
# Inbound event models (Anti-Corruption Layer)
# Spanish external names exist exclusively as Field aliases here.
# ---------------------------------------------------------------------------


class StockReservedMessage(BaseModel):
    """Inbound message from Inventory confirming ingredient reservation."""

    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    event_id: UUID = Field(
        default_factory=uuid4,
        validation_alias=AliasChoices("eventId", "event_id", "id"),
    )
    order_id: UUID = Field(
        validation_alias=AliasChoices("orderId", "order_id", "id"),
    )
    correlation_id: UUID | None = Field(default=None, alias="correlationId")
    reservations: list[dict[str, object] | str] = Field(
        default_factory=list[dict[str, object] | str],
        validation_alias=AliasChoices("reservas", "reservations", "items"),
    )


class RejectedItemDetail(BaseModel):
    """Detail of a single item that could not be fully reserved by Inventory."""

    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    offer_id: str = Field(
        validation_alias=AliasChoices(
            "offerId",
            "offer_id",
            "plateId",
            "plate_id",
            "dishId",
            "itemId",
            "item_id",
            "sourceId",
            "source_id",
        ),
        serialization_alias="offerId",
    )
    item_name: str | None = Field(
        default=None,
        validation_alias=AliasChoices("itemName", "item_name", "name", "nombre"),
        serialization_alias="itemName",
    )
    requested_quantity: int | float | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "requestedQuantity",
            "requested_quantity",
            "requested",
            "solicitado",
            "quantity",
            "cantidad",
        ),
        serialization_alias="requestedQuantity",
    )
    available_quantity: int | float = Field(
        default=0,
        validation_alias=AliasChoices(
            "availableQuantity",
            "available_quantity",
            "available",
            "disponible",
            "availableStock",
            "available_stock",
            "stockDisponible",
        ),
        serialization_alias="availableQuantity",
    )


class StockInsufficientMessage(BaseModel):
    """Inbound message from Inventory rejecting order due to lack of stock."""

    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    event_id: UUID = Field(
        default_factory=uuid4,
        validation_alias=AliasChoices("eventId", "event_id", "id"),
    )
    order_id: UUID = Field(
        validation_alias=AliasChoices("orderId", "order_id", "id"),
    )
    correlation_id: UUID | None = Field(default=None, alias="correlationId")
    error_code: str | None = Field(
        default=None,
        validation_alias=AliasChoices("errorCode", "error_code"),
    )
    reason: str | None = Field(
        default=None,
        validation_alias=AliasChoices("reason", "motivo", "error", "mensaje"),
    )
    missing_ingredients: list[str] = Field(
        default_factory=list,
        validation_alias=AliasChoices("faltantes", "missingIngredients", "missing_ingredients"),
    )
    rejected_items: list[RejectedItemDetail] = Field(
        default_factory=list,
        validation_alias=AliasChoices(
            "rejectedItems", "rejected_items", "itemsRechazados", "items"
        ),
    )
    reserved_items: list[OrderCreatedItem] = Field(
        default_factory=list,
        validation_alias=AliasChoices(
            "reservedItems", "reserved_items", "itemsReservados", "reservations", "reservas"
        ),
    )


class ReservationExpiredMessage(BaseModel):
    """Inbound message from Inventory signaling reservation TTL expiration."""

    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    event_id: UUID = Field(
        default_factory=uuid4,
        validation_alias=AliasChoices("eventId", "event_id", "id"),
    )
    order_id: UUID = Field(
        validation_alias=AliasChoices("orderId", "order_id", "id"),
    )
    correlation_id: UUID | None = Field(default=None, alias="correlationId")
    reason: str | None = Field(
        default=None,
        validation_alias=AliasChoices("reason", "motivo", "error", "mensaje"),
    )
    items: list[dict[str, object]] = Field(default_factory=list)


class ReservationLifecycleAckMessage(BaseModel):
    """Informational inbound ack from Inventory (e.g. consumed/released reservation)."""

    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    event_id: UUID = Field(
        default_factory=uuid4,
        validation_alias=AliasChoices("eventId", "event_id", "id"),
    )
    order_id: UUID = Field(
        validation_alias=AliasChoices("orderId", "order_id", "id"),
    )
    correlation_id: UUID | None = Field(default=None, alias="correlationId")
    status: str | None = Field(default=None)
    reason: str | None = Field(
        default=None,
        validation_alias=AliasChoices("reason", "motivo", "error", "mensaje"),
    )
    items: list[dict[str, object]] = Field(default_factory=list)


class _InventoryRedoMessage(BaseModel):
    """Shared inbound fields for Inventory responses to dish redo requests."""

    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    event_id: UUID = Field(
        default_factory=uuid4,
        validation_alias=AliasChoices("eventId", "event_id", "id"),
    )
    redo_id: UUID | None = Field(
        default=None,
        validation_alias=AliasChoices("redoId", "redo_id"),
    )
    order_id: UUID = Field(
        validation_alias=AliasChoices("orderId", "order_id"),
    )
    item_id: UUID | None = Field(
        default=None,
        validation_alias=AliasChoices("itemId", "item_id"),
    )
    correlation_id: UUID | None = Field(default=None, alias="correlationId")
    status: str | None = Field(default=None)
    reason: str | None = Field(
        default=None,
        validation_alias=AliasChoices("reason", "motivo", "error", "mensaje"),
    )


class RedoConfirmedMessage(_InventoryRedoMessage):
    """Informational inbound confirmation when Inventory FEFO-consumed a redone dish."""

    items: list[dict[str, object]] = Field(default_factory=list)


class RedoRejectedMessage(_InventoryRedoMessage):
    """Inbound rejection from Inventory when a redone dish lacks stock or valid recipe."""

    error_code: str | None = Field(
        default=None,
        validation_alias=AliasChoices("errorCode", "error_code"),
    )
    missing_ingredients: list[str] = Field(
        default_factory=list,
        validation_alias=AliasChoices("missingIngredients", "missing_ingredients", "faltantes"),
    )
    items: list[RejectedItemDetail] = Field(
        default_factory=list,
        validation_alias=AliasChoices("items", "rejectedItems", "rejected_items"),
    )


def _unwrap_event_envelope(data: Any) -> Any:
    """Merge nested ``data`` payload fields with top-level envelope keys when present."""
    if not _is_string_keyed_dict(data):
        return data
    nested = data.get("data")
    if _is_string_keyed_dict(nested):
        return {**nested, **data}
    return data


class PaymentCompletedMessage(BaseModel):
    """Inbound message from Payments confirming monetary settlement."""

    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    event_id: UUID = Field(alias="eventId")
    order_id: UUID = Field(alias="orderId")
    correlation_id: UUID | None = Field(default=None, alias="correlationId")
    session_id: UUID | None = Field(default=None, alias="sessionId")
    payment_id: str | None = Field(default=None, alias="paymentId")
    payment_method: str | None = Field(default=None, alias="paymentMethod")
    total_amount: Decimal | None = Field(
        default=None,
        alias="montoTotal",
        ge=Decimal("0.00"),
    )
    total_paid: Decimal | None = Field(
        default=None,
        alias="totalPaid",
        ge=Decimal("0.00"),
    )
    status: str | None = Field(default=None)

    @model_validator(mode="before")
    @classmethod
    def _extract_nested_data(cls, data: Any) -> Any:
        return _unwrap_event_envelope(data)


class DiningSessionCreatedMessage(BaseModel):
    """Inbound Floor event that starts one order for a dining session."""

    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    event_id: UUID = Field(
        default_factory=uuid4,
        validation_alias=AliasChoices("eventId", "event_id"),
    )
    session_id: UUID = Field(alias="sessionId")
    waiter_id: UUID | None = Field(default=None, alias="waiterId")
    table_number: int | None = Field(
        default=None,
        validation_alias=AliasChoices("tableNumber", "numeroMesa", "table_number"),
    )
    diners: int | None = Field(default=None, alias="dinersCount")

    @model_validator(mode="before")
    @classmethod
    def _normalize_payload(cls, data: Any) -> Any:
        unwrapped = _unwrap_event_envelope(data)
        if not _is_string_keyed_dict(unwrapped):
            return unwrapped
        payload: dict[str, object] = dict(unwrapped)
        if "meseroId" in payload and "waiterId" not in payload:
            payload["waiterId"] = payload["meseroId"]
        if "comensales" in payload and "dinersCount" not in payload:
            payload["dinersCount"] = payload["comensales"]
        if "numComensales" in payload and "dinersCount" not in payload:
            payload["dinersCount"] = payload["numComensales"]
        return payload


class DiningSessionWaiterReassignedMessage(BaseModel):
    """Inbound Floor event reassigning waiter ownership for active orders (OBS-04)."""

    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    event_id: UUID = Field(
        default_factory=uuid4,
        validation_alias=AliasChoices("eventId", "event_id"),
    )
    session_id: UUID | None = Field(
        default=None,
        validation_alias=AliasChoices("sessionId", "session_id"),
    )
    table_id: str | None = Field(
        default=None,
        validation_alias=AliasChoices("mesaId", "tableId", "table_id"),
    )
    table_number: int | None = Field(
        default=None,
        validation_alias=AliasChoices("tableNumber", "numeroMesa", "table_number"),
    )
    previous_waiter_id: UUID | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "previousWaiterId", "previous_waiter_id", "meseroAnteriorId"
        ),
    )
    new_waiter_id: UUID = Field(
        validation_alias=AliasChoices("newWaiterId", "new_waiter_id", "meseroId"),
    )
    reassigned_by: str | None = Field(
        default=None,
        validation_alias=AliasChoices("reassignedBy", "reassigned_by"),
    )

    @model_validator(mode="before")
    @classmethod
    def _extract_nested_data(cls, data: Any) -> Any:
        return _unwrap_event_envelope(data)
