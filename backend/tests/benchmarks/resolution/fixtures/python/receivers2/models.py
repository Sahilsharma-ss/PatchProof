class Helper:
    def assist(self):
        return 1

    def other(self):
        return 2


class Config:
    def load(self):
        return 3


class Base:
    def run(self):
        return 4


class Sub(Base):  #=> base Base | internal models.py::Base exact
    def run(self):
        return 5


class A:
    def ping(self):
        return "a"


class B:
    def ping(self):
        return "b"
