class Helper:
    def assist(self):
        return 1


class Config:
    def load(self):
        return 2


class Engine:
    def __init__(self, cfg: "Config"):
        self.cfg = cfg
        self.helper = Helper()  #=> Helper | internal receivers.py::Helper exact | tags=constructor

    def go(self):
        self.helper.assist()  #=> self.helper.assist | internal receivers.py::Helper.assist inferred | tags=instance_attribute
        self.cfg.load()  #=> self.cfg.load | internal receivers.py::Config.load inferred | tags=instance_attribute,annotation_chain


class A:
    def ping(self):
        return "a"


class B:
    def ping(self):
        return "b"


def make_engine() -> Engine:
    return Engine(None)  #=> Engine | internal receivers.py::Engine exact | tags=constructor


def use(x: Engine, y, flag):
    e = Engine(None)  #=> Engine | internal receivers.py::Engine exact | tags=constructor
    e.go()  #=> e.go | internal receivers.py::Engine.go inferred | tags=local_instance
    x.go()  #=> x.go | internal receivers.py::Engine.go inferred | tags=annotation
    y.go()  #=> y.go | unresolvable untyped_receiver
    if flag:
        r = A()  #=> A | internal receivers.py::A exact | tags=constructor
    else:
        r = B()  #=> B | internal receivers.py::B exact | tags=constructor
    r.ping()  #=> r.ping | ambiguous receivers.py::A.ping, receivers.py::B.ping | tags=union_type
    s = Helper()  #=> Helper | internal receivers.py::Helper exact | tags=constructor
    s = Config()  #=> Config | internal receivers.py::Config exact | tags=constructor
    s.load()  #=> s.load | internal receivers.py::Config.load inferred | tags=reassigned,flow_sensitive
    make_engine().go()  #=> make_engine | internal receivers.py::make_engine exact ;; make_engine().go | internal receivers.py::Engine.go inferred | tags=return_annotation
