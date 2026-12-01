"""Redis-backed local view of the menu catalog."""

from __future__ import annotations

import logging
import unicodedata
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Protocol, cast
from uuid import UUID

from redis.asyncio import Redis

from app.domain.errors import DishUnavailableError

logger = logging.getLogger(__name__)

MAX_STATION_LENGTH = 50
MAX_PREPARATION_TIME_LENGTH = 100


class RedisHash(Protocol):
    async def hgetall(self, name: str) -> Mapping[object, object]: ...

    async def hset(self, name: str, mapping: Mapping[str, str]) -> int: ...


class RedisHashAdapter:
    """Adapt redis-py's command signatures to the catalog hash port."""

    def __init__(self, redis: Redis) -> None:
        self._redis = redis

    async def hgetall(self, name: str) -> dict[object, object]:
        values = await self._redis.hgetall(name)
        return dict(values.items())

    async def hset(self, name: str, mapping: Mapping[str, str]) -> int:
        return await self._redis.hset(name, mapping=cast(Mapping[Any, Any], mapping))

    async def hgetall_many(self, names: Sequence[str]) -> list[dict[object, object]]:
        """Fetch multiple catalog hashes in a single non-transactional Redis pipeline."""
        if not names:
            return []
        async with self._redis.pipeline(transaction=False) as pipe:
            for name in names:
                pipe.hgetall(name)
            results = await pipe.execute()
        return [dict(entry.items()) for entry in results]


def normalize_station(value: str | None) -> str | None:
    """Normalize station text for stable comparisons and cache lookups."""
    if value is None:
        return None
    normalized = "".join(
        character
        for character in unicodedata.normalize("NFD", value.strip().lower())
        if unicodedata.category(character) != "Mn"
    )
    if len(normalized) > MAX_STATION_LENGTH:
        logger.warning(
            "Catalog field station exceeded %d characters; truncating value",
            MAX_STATION_LENGTH,
        )
    return normalized[:MAX_STATION_LENGTH] or None


def _bounded_text(value: str | None, *, field: str, maximum: int) -> str | None:
    if value is None:
        return None
    text = value.strip()
    if len(text) > maximum:
        logger.warning(
            "Catalog field %s exceeded %d characters; truncating value",
            field,
            maximum,
        )
        text = text[:maximum]
    return text or None


def _decode(value: object) -> str:
    return value.decode() if isinstance(value, bytes) else str(value)


def _extract_catalog_info(values: Mapping[str, str]) -> dict[str, str | None]:
    """Normalize station and preparation time metadata from a decoded Redis hash."""
    station = values.get("station")
    prep_time = values.get("preparation_time_text")
    return {
        "station": station if station else None,
        "preparation_time_text": prep_time if prep_time else None,
    }


def _parse_updated_at(value: str) -> datetime | None:
    try:
        timestamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if timestamp.tzinfo is None:
        return timestamp.replace(tzinfo=UTC)
    return timestamp.astimezone(UTC)


def _is_stale(
    current: Mapping[str, str],
    *,
    updated_at: str | None,
    menu_version: int | str | None,
) -> bool:
    current_updated_at = current.get("updated_at")
    if updated_at is not None and current_updated_at and current_updated_at != updated_at:
        current_timestamp = _parse_updated_at(current_updated_at)
        incoming_timestamp = _parse_updated_at(updated_at)
        if current_timestamp is None or incoming_timestamp is None:
            logger.warning("Unable to compare catalog updated_at values; preserving cached item")
            return True
        if current_timestamp > incoming_timestamp:
            return True
    return (
        menu_version is not None
        and current.get("menu_version") is not None
        and int(menu_version) <= int(current["menu_version"])
    )


class CatalogRepository:
    """Stores one normalized menu item per Redis hash."""

    def __init__(self, redis: RedisHash, *, key_prefix: str = "catalog:platillo") -> None:
        self._redis = redis
        self._key_prefix = key_prefix

    def key(self, dish_id: UUID | str) -> str:
        return f"{self._key_prefix}:{dish_id}"

    async def get(self, dish_id: UUID | str) -> dict[str, str]:
        values = await self._redis.hgetall(self.key(dish_id))
        return {_decode(key): _decode(value) for key, value in values.items()}

    async def get_price(self, dish_id: UUID | str) -> Decimal | None:
        """Return the positive authoritative catalog price for ``dish_id`` if present."""
        values = await self.get(dish_id)
        raw_price = values.get("price")
        if raw_price is None or not raw_price.strip():
            return None
        try:
            parsed = Decimal(raw_price.strip())
        except InvalidOperation:
            logger.warning("Ignoring invalid catalog price for %s: %r", dish_id, raw_price)
            return None
        return parsed if parsed > Decimal("0.00") else None

    async def get_catalog_info(self, dish_id: UUID | str) -> dict[str, str | None]:
        """Return projected station and preparation_time_text for ``dish_id`` from Redis."""
        values = await self.get(dish_id)
        return _extract_catalog_info(values)

    async def get_catalog_info_many(
        self, dish_ids: Sequence[UUID | str]
    ) -> dict[str, dict[str, str | None]]:
        """Return projected station and preparation_time_text for multiple items cleanly."""
        if not dish_ids:
            return {}
        id_strs = [str(dish_id) for dish_id in dish_ids]
        keys = [self.key(dish_id) for dish_id in id_strs]
        batch_getter = getattr(self._redis, "hgetall_many", None)
        if callable(batch_getter):
            raw_entries = await cast(Any, batch_getter)(keys)
        else:
            raw_entries = [await self._redis.hgetall(key) for key in keys]

        catalog_map: dict[str, dict[str, str | None]] = {}
        for id_str, raw in zip(id_strs, raw_entries, strict=True):
            decoded = {_decode(k): _decode(v) for k, v in raw.items()}
            catalog_map[id_str] = _extract_catalog_info(decoded)
        return catalog_map

    async def validate_dish_available(self, dish_id: str) -> None:
        """Raise DishUnavailableError when the item is absent or unavailable in Redis."""
        values = await self.get(dish_id)
        if not values:
            raise DishUnavailableError(
                dish_id=dish_id,
                reason="Dish not found in catalog",
            )
        if values.get("available", "true").lower() != "true":
            raise DishUnavailableError(
                dish_id=dish_id,
                reason="Dish marked unavailable in catalog",
            )

    async def set_availability(self, dish_id: UUID | str, available: bool) -> None:
        """Explicitly override the availability flag in cache (e.g. kitchen rejection)."""
        key = self.key(dish_id)
        await self._redis.hset(key, mapping={"available": str(available).lower()})

    @staticmethod
    def _merge_linked_offers(current_links: str, incoming_links: str) -> str:
        merged = [part for part in current_links.split(",") if part]
        for offer_ref in (part for part in incoming_links.split(",") if part):
            if offer_ref not in merged:
                merged.append(offer_ref)
        return ",".join(merged)

    @classmethod
    def _build_upsert_mapping(
        cls,
        current: Mapping[str, str],
        *,
        price: Decimal | str | int | float | None,
        available: bool | None,
        category: str | None,
        station: str | None,
        preparation_time_text: str | None,
        updated_at: str | None,
        menu_version: int | str | None,
        source_ids: str | None,
        linked_offers: str | None,
    ) -> dict[str, str]:
        mapping: dict[str, str] = {}
        scalar_fields: tuple[tuple[str, object], ...] = (
            ("price", str(price) if price is not None else None),
            ("available", str(available).lower() if available is not None else None),
            ("category", category),
            ("updated_at", updated_at),
            ("menu_version", str(menu_version) if menu_version is not None else None),
            ("source_ids", source_ids),
        )
        for field_name, val in scalar_fields:
            if isinstance(val, str):
                mapping[field_name] = val
        if station is not None:
            mapping["station"] = normalize_station(station) or ""
        if preparation_time_text is not None:
            mapping["preparation_time_text"] = (
                _bounded_text(
                    preparation_time_text,
                    field="preparation_time_text",
                    maximum=MAX_PREPARATION_TIME_LENGTH,
                )
                or ""
            )
        if linked_offers is not None:
            mapping["linked_offers"] = cls._merge_linked_offers(
                current.get("linked_offers", ""),
                linked_offers,
            )
        return mapping

    async def upsert(
        self,
        dish_id: UUID | str,
        *,
        price: Decimal | str | int | float | None = None,
        available: bool | None = None,
        category: str | None = None,
        station: str | None = None,
        preparation_time_text: str | None = None,
        updated_at: str | None = None,
        menu_version: int | str | None = None,
        source_ids: str | None = None,
        linked_offers: str | None = None,
    ) -> bool:
        """Update an item unless the event is older than the cached version."""
        key = self.key(dish_id)
        current = await self.get(dish_id)
        if _is_stale(current, updated_at=updated_at, menu_version=menu_version):
            return False

        mapping = self._build_upsert_mapping(
            current,
            price=price,
            available=available,
            category=category,
            station=station,
            preparation_time_text=preparation_time_text,
            updated_at=updated_at,
            menu_version=menu_version,
            source_ids=source_ids,
            linked_offers=linked_offers,
        )
        if not mapping:
            return False
        await self._redis.hset(key, mapping=mapping)
        return True

    async def _are_all_offer_sources_available(
        self,
        offer_id: str,
        updated_source_id: UUID | str,
    ) -> bool:
        """Return True when every peer source required by ``offer_id`` is available."""
        offer_entry = await self.get(offer_id)
        raw_sources = offer_entry.get("source_ids", "")
        required_sources = [part.strip() for part in raw_sources.split(",") if part.strip()]
        for req_source in required_sources:
            if req_source == str(updated_source_id):
                continue
            peer = await self.get(req_source)
            if peer.get("available", "true").lower() != "true":
                return False
        return True

    async def propagate_source_availability(
        self,
        source_id: UUID | str,
        available: bool,
    ) -> None:
        """Propagate a source's availability change to any reconciled commercial offers."""
        source_entry = await self.get(source_id)
        raw_links = source_entry.get("linked_offers", "")
        if not raw_links:
            return
        offer_ids = [part.strip() for part in raw_links.split(",") if part.strip()]
        for offer_id in offer_ids:
            if not available:
                await self.set_availability(offer_id, False)
            elif await self._are_all_offer_sources_available(offer_id, source_id):
                await self.set_availability(offer_id, True)
