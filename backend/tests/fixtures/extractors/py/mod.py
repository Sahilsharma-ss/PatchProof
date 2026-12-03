"""Billing module docstring."""
from __future__ import annotations

import os, sys as system
import os.path as osp
from typing import TYPE_CHECKING, Optional, List
from collections import abc as cabc, OrderedDict
from . import sibling
from .pkg import thing as other_thing
from ..up import *

try:
    import ujson as json
except ImportError:
    import json

if TYPE_CHECKING:
    from .models import Invoice

__all__ = ["Account", "apply_discount", "TAX"]

TAX: float = 0.18
DEBUG = os.environ.get("DEBUG") == "1"
a, (b, *rest) = 1, (2, 3, 4)


def apply_discount(price: float, pct: float = 0.0, /, *, round_to: int = 2, **opts) -> float:
    """Apply a percentage discount."""
    if pct < 0 or pct > 100:
        raise ValueError("bad pct")
    total = price * (1 - pct / 100)
    return round(total, round_to)


async def fetch(url: str, *args: int, timeout: Optional[float] = None) -> List[str]:
    async with session() as s:
        async for chunk in s.stream(url):
            yield chunk.decode()
    result = await s.get(url)
    return result


class Base(metaclass=Meta):
    registry: dict[str, "Base"] = {}

    def __init_subclass__(cls, **kw):
        super().__init_subclass__(**kw)


@dataclass(frozen=True)
class Account(Base, Mixin, cabc.Mapping):
    """An account."""
    owner: str
    balance: float = 0.0
    tags = ["x"]

    def __init__(self, owner: str):
        super().__init__()
        self.owner = owner
        self._cache: dict = {}
        self.balance += 1

    @property
    def total(self) -> float:
        return self.balance

    @total.setter
    def total(self, v):
        self.balance = v

    @staticmethod
    def make(name):
        return Account(name)

    @classmethod
    def from_dict(cls, d):
        return cls(**d)

    @abstractmethod
    def run(self): ...

    def deposit(self, amount):
        try:
            self._validate(amount)
        except (ValueError, TypeError) as exc:
            logger.warning("x %s", exc)
            raise
        finally:
            self.audit()
        with open("f") as fh, lock:
            data = [x for x in fh if (n := len(x)) > 3]
        return {k: v for k, v in data}

    def __repr__(self):
        return f"Account({self.owner!r})"

    class Meta:
        ordering = ["x"]


def outer():
    count = 0
    def inner():
        nonlocal count
        count += 1
        return count
    global TAX
    TAX = 1
    return inner


handler = lambda x: x * 2
if __name__ == "__main__":
    main()
