from enum import Enum
from typing import NamedTuple, TypedDict, Protocol, overload
import sys


class Color(Enum):
    RED = 1
    GREEN = "g"

    def label(self):
        return self.name


class Point(NamedTuple):
    x: int
    y: int = 0


class Opts(TypedDict, total=False):
    verbose: bool


class Greeter(Protocol):
    def greet(self, who: str) -> str: ...


@overload
def conv(x: int) -> int: ...
@overload
def conv(x: str) -> str: ...
def conv(x):
    return x


if sys.version_info >= (3, 9):
    def compat():
        return 1
else:
    def compat():
        return 2


def generic[T](x: T) -> T:
    return x


type Alias = list[int]


def matcher(cmd):
    match cmd:
        case ["go", direction]:
            move(direction)
        case {"stop": _}:
            halt()
        case _:
            pass


def calls(f, a, k):
    f(*a, **k)
    result = f()()
    registry["x"](1)
    return (lambda y=helper(): y)()


class Slots:
    __slots__ = ("a", "b")

    def m(self):
        print(self.a, self.b)
        return [self.helper(i) for i in range(3)]
