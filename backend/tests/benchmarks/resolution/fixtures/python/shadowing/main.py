from a import load  #=> import a:load | internal a.py::load exact
import b  #=> import b | internal b.py exact


def helper():
    return 1


def run():
    load()  #=> load | internal a.py::load exact
    b.load()  #=> b.load | internal b.py::load exact
    helper()  #=> helper | internal main.py::helper exact


def run_shadow():
    def helper():
        return 2

    helper()  #=> helper | internal main.py::run_shadow.helper exact


def run_param(helper):
    helper()  #=> helper | unresolvable callable_value


class Loader:
    def load(self):
        return 0

    def go(self):
        load()  #=> load | internal a.py::load exact | tags=class_scope_not_visible
        self.load()  #=> self.load | internal main.py::Loader.load inferred | tags=self_method
