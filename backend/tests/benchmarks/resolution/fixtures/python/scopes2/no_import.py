import pkgx  #=> import pkgx | internal pkgx/__init__.py exact


def f():
    pkgx.sub.leaf()  #=> pkgx.sub.leaf | internal pkgx/sub.py::leaf inferred | tags=submodule_attribute
