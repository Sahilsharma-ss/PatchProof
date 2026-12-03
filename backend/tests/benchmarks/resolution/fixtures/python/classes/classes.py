from collections import OrderedDict  #=> import collections:OrderedDict | external stdlib collections.OrderedDict


class Base:
    def run(self):
        return self.step()  #=> self.step | internal classes.py::Base.step inferred | tags=self_method

    def step(self):
        return 0

    @staticmethod
    def make():
        return Base()  #=> Base | internal classes.py::Base exact | tags=constructor

    @classmethod
    def build(cls):
        return cls()  #=> cls | internal classes.py::Base inferred | tags=cls_constructor


class Mid(Base):  #=> base Base | internal classes.py::Base exact
    def step(self):
        return super().step()  #=> super().step | internal classes.py::Base.step inferred | tags=super ;; super | external builtin super


class Leaf(Mid):  #=> base Mid | internal classes.py::Mid exact
    def go(self):
        self.run()  #=> self.run | internal classes.py::Base.run inferred | tags=inherited_method
        self.step()  #=> self.step | internal classes.py::Mid.step inferred | tags=inherited_method
        Base.make()  #=> Base.make | internal classes.py::Base.make exact | tags=static_method
        Leaf.build()  #=> Leaf.build | internal classes.py::Base.build exact | tags=class_method,inherited_method


class A:
    def f(self):
        return 1


class B(A):  #=> base A | internal classes.py::A exact
    def f(self):
        return 2


class C(A):  #=> base A | internal classes.py::A exact
    def f(self):
        return 3


class D(B, C):  #=> base B | internal classes.py::B exact ;; base C | internal classes.py::C exact
    def g(self):
        return self.f()  #=> self.f | internal classes.py::B.f inferred | tags=c3_mro


class MyErr(Exception):  #=> base Exception | external builtin Exception
    def describe(self):
        self.helper()  #=> self.helper | internal classes.py::MyErr.helper inferred | tags=self_method
        return self.with_traceback(None)  #=> self.with_traceback | unresolvable external_base

    def helper(self):
        return 1


class Store(OrderedDict):  #=> base OrderedDict | external stdlib collections.OrderedDict
    def put(self, k, v):
        self.move_to_end(k)  #=> self.move_to_end | unresolvable external_base
        self.fire(k)  #=> self.fire | internal classes.py::Store.fire inferred | tags=self_method

    def fire(self, k):
        return k


class Animal:
    def __init__(self, name):
        self.name = name


class Dog(Animal):  #=> base Animal | internal classes.py::Animal exact
    pass


def adopt():
    d = Dog("rex")  #=> Dog | internal classes.py::Dog exact | tags=constructor
    return d
