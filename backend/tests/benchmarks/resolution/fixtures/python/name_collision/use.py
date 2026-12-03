from carts import Cart  #=> import carts:Cart | internal carts.py::Cart exact


def total():
    return 0


def f(x):
    x.total()  #=> x.total | unresolvable untyped_receiver | tags=name_trap
    total()  #=> total | internal use.py::total exact | tags=name_trap


def g():
    c = Cart()  #=> Cart | internal carts.py::Cart exact | tags=constructor
    return c.total()  #=> c.total | internal carts.py::Cart.total inferred | tags=local_instance,name_trap


def h(items):
    return len(items)  #=> len | external builtin len
