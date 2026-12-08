import pkgx.sub  #=> import pkgx.sub | internal pkgx/sub.py exact
import pkgx  #=> import pkgx | internal pkgx/__init__.py exact


def f():
    pkgx.sub.leaf()  #=> pkgx.sub.leaf | internal pkgx/sub.py::leaf exact | tags=submodule_attribute


def g():
    return pkgx.nothing()  #=> pkgx.nothing | unresolvable member_not_found | tags=module_attr
