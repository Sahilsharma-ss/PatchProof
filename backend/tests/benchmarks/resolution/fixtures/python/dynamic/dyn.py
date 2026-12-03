import functools  #=> import functools | external stdlib functools
import importlib  #=> import importlib | external stdlib importlib
import os  #=> import os | external stdlib os


def traced(fn):
    @functools.wraps(fn)  #=> functools.wraps | external stdlib functools.wraps
    def wrapper(*args, **kwargs):
        return fn(*args, **kwargs)  #=> fn | unresolvable callable_value

    return wrapper


@traced
def work():
    return 1


HANDLERS = {"w": work}
os.getcwd = lambda: "patched"


def main(name):
    work()  #=> work | internal dyn.py::work inferred | tags=decorated
    fn = getattr(main, name)  #=> getattr | external builtin getattr
    fn()  #=> fn | unresolvable callable_value
    mod = importlib.import_module("os")  #=> importlib.import_module | external stdlib importlib.import_module
    mod.getcwd()  #=> mod.getcwd | unresolvable untyped_receiver
    HANDLERS[name]()  #=> HANDLERS[name] | unresolvable dynamic_callee
    eval("work()")  #=> eval | external builtin eval


def patched():
    return os.getcwd()  #=> os.getcwd | external stdlib os.getcwd | tags=monkeypatched
