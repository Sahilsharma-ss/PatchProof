from helpers import make  #=> import helpers:make | internal suite/helpers.py::make inferred | tags=own_root
from mylib.engine import start  #=> import mylib.engine:start | internal src/mylib/engine.py::start exact


def check():
    make()  #=> make | internal suite/helpers.py::make inferred | tags=own_root
    start()  #=> start | internal src/mylib/engine.py::start exact
