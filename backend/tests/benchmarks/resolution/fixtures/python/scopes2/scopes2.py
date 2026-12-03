import functools  #=> import functools | external stdlib functools
from dataclasses import dataclass  #=> import dataclasses:dataclass | external stdlib dataclasses.dataclass
from os import path as p  #=> import os:path | external stdlib os.path


def tool():
    return 0


class A:
    tool = 1
    x = tool()  #=> tool | unresolvable callable_value | tags=class_body

    def m(self):
        return tool()  #=> tool | internal scopes2.py::tool exact | tags=class_scope_not_visible


def reader():
    global tool
    return tool()  #=> tool | internal scopes2.py::tool exact | tags=global_read


def step():
    return "module"


def make():
    def step():
        return "make"

    def run():
        nonlocal step
        return step()  #=> step | internal scopes2.py::make.step exact | tags=nonlocal_read

    return run


def lazy():
    import json as j  #=> import json | external stdlib json | tags=local_import

    j.dumps({})  #=> j.dumps | external stdlib json.dumps | tags=local_import
    return p.join("a")  #=> p.join | external stdlib os.path.join | tags=from_import_module


def real():
    return 1


alias = real


def use_alias():
    alias()  #=> alias | internal scopes2.py::real inferred | tags=alias_assignment
    g = real
    g()  #=> g | internal scopes2.py::real inferred | tags=alias_assignment
    h = real()  #=> real | internal scopes2.py::real exact
    h()  #=> h | unresolvable callable_value


f = lambda tool: tool()  #=> tool | unresolvable callable_value | tags=lambda_param
g = lambda x: tool()  #=> tool | internal scopes2.py::tool exact | tags=lambda_body


def comp2(items):
    return [real() for real in items]  #=> real | unresolvable callable_value | tags=comprehension_variable


def early():
    return late()  #=> late | internal scopes2.py::late exact | tags=defined_later


def late():
    return 1


def fact(n):
    return fact(n - 1)  #=> fact | internal scopes2.py::fact exact | tags=recursion


@functools.lru_cache(maxsize=None)  #=> functools.lru_cache | external stdlib functools.lru_cache
def cached():
    return 1


def call_cached():
    return cached()  #=> cached | internal scopes2.py::cached exact | tags=transparent_decorator


@dataclass
class P:
    x: int = 0


def mk():
    return P()  #=> P | internal scopes2.py::P exact | tags=constructor,transparent_decorator


def matcher(command):
    match command:
        case ("go", real):
            return real()  #=> real | unresolvable callable_value | tags=match_capture
    return None
