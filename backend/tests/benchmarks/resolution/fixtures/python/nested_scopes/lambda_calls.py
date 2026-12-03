def target(q):
    return q


def build():
    f = lambda q: target(q)  #=> target | internal lambda_calls.py::target exact
    return f(1)  #=> f | unresolvable callable_value
