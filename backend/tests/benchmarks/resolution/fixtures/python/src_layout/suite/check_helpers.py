from helpers import make  #=> import helpers:make | internal suite/helpers.py::make exact
from mylib.engine import start  #=> import mylib.engine:start | internal src/mylib/engine.py::start exact


def check():
    make()  #=> make | internal suite/helpers.py::make exact
    start()  #=> start | internal src/mylib/engine.py::start exact
