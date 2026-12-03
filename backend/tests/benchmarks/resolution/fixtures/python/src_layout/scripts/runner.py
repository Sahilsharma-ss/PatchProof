import utils  #=> import utils | ambiguous src/utils.py, lib/utils.py | tags=multiple_roots


def f():
    utils.u()  #=> utils.u | ambiguous src/utils.py::u, lib/utils.py::u | tags=multiple_roots
