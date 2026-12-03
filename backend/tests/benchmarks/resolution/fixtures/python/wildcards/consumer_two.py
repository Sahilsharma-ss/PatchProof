from provider1 import *  #=> import provider1:* | internal provider1.py exact
from provider2 import *  #=> import provider2:* | internal provider2.py exact


def f():
    alpha()  #=> alpha | internal provider2.py::alpha exact | tags=wildcard,star_order
    beta()  #=> beta | internal provider2.py::beta exact | tags=wildcard
