import models  #=> import models | internal models.py exact
import pathlib  #=> import pathlib | external stdlib pathlib
from models import A, B, Base, Config, Helper  #=> import models:A | internal models.py::A exact ;; import models:B | internal models.py::B exact ;; import models:Base | internal models.py::Base exact ;; import models:Config | internal models.py::Config exact ;; import models:Helper | internal models.py::Helper exact
from typing import Optional, Union  #=> import typing:Optional | external stdlib typing.Optional ;; import typing:Union | external stdlib typing.Union


def f1(x: "Helper", y: Optional[Helper], z: Helper | None, w: Union[A, B], b: Base):
    x.assist()  #=> x.assist | internal models.py::Helper.assist inferred | tags=annotation
    y.assist()  #=> y.assist | internal models.py::Helper.assist inferred | tags=annotation,optional
    z.assist()  #=> z.assist | internal models.py::Helper.assist inferred | tags=annotation,optional
    w.ping()  #=> w.ping | ambiguous models.py::A.ping, models.py::B.ping | tags=union_type
    b.run()  #=> b.run | internal models.py::Base.run inferred | tags=annotation,may_be_subclass


def f2(items: list[Helper], q: pathlib.Path, s: str):
    items.append(1)  #=> items.append | external builtin list.append | tags=external_receiver_type
    q.exists()  #=> q.exists | external stdlib pathlib.Path.exists | tags=external_receiver_type
    s.upper()  #=> s.upper | external builtin str.upper | tags=external_receiver_type


def other_name():
    return 0


def f3(flag):
    h = Helper()  #=> Helper | internal models.py::Helper exact | tags=constructor
    h.assist()  #=> h.assist | internal models.py::Helper.assist inferred | tags=local_instance
    h2 = models.Helper()  #=> models.Helper | internal models.py::Helper exact | tags=constructor
    h2.other()  #=> h2.other | internal models.py::Helper.other inferred | tags=local_instance
    k = None
    if flag:
        k = Helper()  #=> Helper | internal models.py::Helper exact | tags=constructor
    k.other()  #=> k.other | internal models.py::Helper.other inferred | tags=optional_local
    for e in [Helper()]:  #=> Helper | internal models.py::Helper exact | tags=constructor
        e.assist()  #=> e.assist | unresolvable untyped_receiver | tags=loop_variable
    with Helper() as c:  #=> Helper | internal models.py::Helper exact | tags=constructor
        c.assist()  #=> c.assist | unresolvable untyped_receiver | tags=with_target
    p, q = make_pair()  #=> make_pair | unresolvable name_not_found
    p.assist()  #=> p.assist | unresolvable untyped_receiver | tags=unpack


def f4(x: Helper):
    x = other()  #=> other | unresolvable name_not_found
    x.assist()  #=> x.assist | unresolvable untyped_receiver | tags=annotation_reassigned


def make() -> Helper:
    return Helper()  #=> Helper | internal models.py::Helper exact | tags=constructor


def make_opt() -> "Optional[Helper]":
    return None


def make_plain():
    return Helper()  #=> Helper | internal models.py::Helper exact | tags=constructor


def make_list() -> list[Helper]:
    return []


def f5():
    make().assist()  #=> make | internal use.py::make exact ;; make().assist | internal models.py::Helper.assist inferred | tags=return_annotation
    make_opt().other()  #=> make_opt | internal use.py::make_opt exact ;; make_opt().other | internal models.py::Helper.other inferred | tags=return_annotation,optional
    make_plain().assist()  #=> make_plain | internal use.py::make_plain exact ;; make_plain().assist | unresolvable untyped_receiver | tags=unannotated_return
    make_list().append(1)  #=> make_list | internal use.py::make_list exact ;; make_list().append | external builtin list.append | tags=external_receiver_type
    Helper().assist()  #=> Helper | internal models.py::Helper exact | tags=constructor ;; Helper().assist | internal models.py::Helper.assist inferred | tags=constructor_chain
