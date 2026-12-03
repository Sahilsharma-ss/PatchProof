from .sub.c import fc  #=> import .sub.c:fc | internal top/sub/c.py::fc exact
from . import b  #=> import .:b | internal top/b.py exact
from .. import nothing  #=> import ..:nothing | unresolvable relative_beyond_root


def fa():
    fc()  #=> fc | internal top/sub/c.py::fc exact
    b.fb()  #=> b.fb | internal top/b.py::fb exact
    nothing()  #=> nothing | unresolvable import_unresolved
