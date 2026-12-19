"""A tiny named registry used by evaluators and reporters."""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from typing import Generic, Protocol, TypeVar, runtime_checkable

from .errors import GateError


@runtime_checkable
class Named(Protocol):
    """Anything with a unique id can be stored in a Registry."""

    @property
    def id(self) -> str: ...


T = TypeVar("T", bound=Named)


class RegistryError(GateError, LookupError):
    """An item is already registered, or a requested id is unknown."""


class Registry(Generic[T]):
    """Insertion-ordered mapping of id to item."""

    def __init__(self, kind: str = "item") -> None:
        self._kind = kind
        self._items: dict[str, T] = {}

    def register(self, item: T, *, replace: bool = False) -> T:
        """Add item. Raises RegistryError if its id is taken unless replace is True."""
        item_id = item.id
        if not item_id:
            raise RegistryError(f"A {self._kind} needs a non-empty id")
        if item_id in self._items and not replace:
            raise RegistryError(
                f"A {self._kind} with id {item_id!r} is already registered; "
                "pass replace=True to override it"
            )
        self._items[item_id] = item
        return item

    def register_all(self, items: Iterable[T], *, replace: bool = False) -> None:
        for item in items:
            self.register(item, replace=replace)

    def unregister(self, item_id: str) -> None:
        try:
            del self._items[item_id]
        except KeyError:
            raise RegistryError(f"No {self._kind} with id {item_id!r}") from None

    def get(self, item_id: str) -> T:
        try:
            return self._items[item_id]
        except KeyError:
            known = ", ".join(self._items) or "none"
            raise RegistryError(
                f"No {self._kind} with id {item_id!r}. Registered: {known}"
            ) from None

    def ids(self) -> list[str]:
        return list(self._items)

    def __contains__(self, item_id: object) -> bool:
        return item_id in self._items

    def __iter__(self) -> Iterator[T]:
        return iter(list(self._items.values()))

    def __len__(self) -> int:
        return len(self._items)
