import os.path  #=> import os.path | external stdlib os.path
import numpy as np  #=> import numpy | external third_party numpy
import pkg.core as core  #=> import pkg.core | internal pkg/core.py exact
from pkg.util import helper as h  #=> import pkg.util:helper | internal pkg/util.py::helper exact
from pkg import core as c2  #=> import pkg:core | internal pkg/core.py exact
from pkg.core import compute  #=> import pkg.core:compute | internal pkg/core.py::compute exact


def main():
    core.compute()  #=> core.compute | internal pkg/core.py::compute exact
    h()  #=> h | internal pkg/util.py::helper exact
    c2.compute()  #=> c2.compute | internal pkg/core.py::compute exact
    compute()  #=> compute | internal pkg/core.py::compute exact
    os.path.join("a", "b")  #=> os.path.join | external stdlib os.path.join
    np.zeros(3)  #=> np.zeros | external third_party numpy.zeros
    print("x")  #=> print | external builtin print
    core.Engine()  #=> core.Engine | internal pkg/core.py::Engine exact | tags=constructor
    e = c2.Engine()  #=> c2.Engine | internal pkg/core.py::Engine exact | tags=constructor
    e.start()  #=> e.start | internal pkg/core.py::Engine.start inferred | tags=local_instance
