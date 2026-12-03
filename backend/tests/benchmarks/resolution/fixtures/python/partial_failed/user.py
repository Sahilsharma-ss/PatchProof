from broken import thing  #=> import broken:thing | internal broken.py::thing inferred | tags=partial_target
from dead import gone  #=> import dead:gone | unresolvable module_failed | tags=failed_target


def f():
    thing()  #=> thing | internal broken.py::thing inferred | tags=partial_target
    gone()  #=> gone | unresolvable import_unresolved | tags=failed_target
