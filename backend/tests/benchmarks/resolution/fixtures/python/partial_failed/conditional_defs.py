import sys  #=> import sys | external stdlib sys

if sys.platform == "win32":
    def sep():
        return "\\"
else:
    def sep():
        return "/"


def use():
    return sep()  #=> sep | ambiguous conditional_defs.py::sep@4, conditional_defs.py::sep@7 | tags=conditional_definitions
