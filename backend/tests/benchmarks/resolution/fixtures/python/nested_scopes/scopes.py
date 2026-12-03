def helper():
    return 0


def outer():
    def helper():
        return 1

    def inner():
        return helper()  #=> helper | internal scopes.py::outer.helper exact | tags=closure

    return inner()  #=> inner | internal scopes.py::outer.inner exact


def uses_module():
    return helper()  #=> helper | internal scopes.py::helper exact


def make_counter():
    count = 0

    def inc():
        nonlocal count
        count += 1
        return count

    return inc


def bump():
    c = make_counter()  #=> make_counter | internal scopes.py::make_counter exact
    return c()  #=> c | unresolvable callable_value


def loop_shadow(items):
    for helper in items:
        helper()  #=> helper | unresolvable callable_value


def comp():
    return [helper() for _ in range(3)]  #=> helper | internal scopes.py::helper exact ;; range | external builtin range


class K:
    value = helper()  #=> helper | internal scopes.py::helper exact | tags=class_body
