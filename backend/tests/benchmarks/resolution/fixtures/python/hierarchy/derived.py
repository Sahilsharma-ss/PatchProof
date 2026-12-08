import abc  #=> import abc | external stdlib abc
import base as b  #=> import base | internal base.py exact
import sys  #=> import sys | external stdlib sys
from base import Mixin, Root as R  #=> import base:Mixin | internal base.py::Mixin exact ;; import base:Root | internal base.py::Root exact
from typing import Generic, TypeVar  #=> import typing:Generic | external stdlib typing.Generic ;; import typing:TypeVar | external stdlib typing.TypeVar

T = TypeVar("T")  #=> TypeVar | external stdlib typing.TypeVar


class A(R):  #=> base R | internal base.py::Root exact
    pass


class B(b.Mixin, R):  #=> base b.Mixin | internal base.py::Mixin exact ;; base R | internal base.py::Root exact
    pass


class C(Generic[T]):  #=> base Generic[T] | external stdlib typing.Generic
    pass


class D(abc.ABC):  #=> base abc.ABC | external stdlib abc.ABC
    pass


class E(object):  #=> base object | external builtin object
    pass


class F(Missing):  #=> base Missing | unresolvable name_not_found
    pass


class G(make_base()):  #=> base make_base() | unresolvable unsupported_construct ;; make_base | unresolvable name_not_found
    pass


class Outer:
    class Inner(R):  #=> base R | internal base.py::Root exact
        pass


if sys.platform == "win32":
    class Opt(R):  #=> base R | internal base.py::Root exact
        pass
else:
    class Opt(Mixin):  #=> base Mixin | internal base.py::Mixin exact
        pass


class User(Opt):  #=> base Opt | ambiguous derived.py::Opt@44, derived.py::Opt@47
    pass
