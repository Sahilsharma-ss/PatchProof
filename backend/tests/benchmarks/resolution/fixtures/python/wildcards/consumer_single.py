from provider1 import *  #=> import provider1:* | internal provider1.py exact


def f():
    alpha()  #=> alpha | internal provider1.py::alpha exact | tags=wildcard
    _hidden()  #=> _hidden | unresolvable name_not_found | tags=wildcard,all_filter
