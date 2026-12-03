from models import A, B, Config, Helper  #=> import models:A | internal models.py::A exact ;; import models:B | internal models.py::B exact ;; import models:Config | internal models.py::Config exact ;; import models:Helper | internal models.py::Helper exact


def other():
    return 0


class Svc:
    helper_cls = Helper()  #=> Helper | internal models.py::Helper exact | tags=constructor

    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.helper = Helper()  #=> Helper | internal models.py::Helper exact | tags=constructor
        self.maybe = None
        self.mixed = Helper()  #=> Helper | internal models.py::Helper exact | tags=constructor

    def reset(self):
        self.helper = Helper()  #=> Helper | internal models.py::Helper exact | tags=constructor
        self.maybe = Helper()  #=> Helper | internal models.py::Helper exact | tags=constructor
        self.mixed = other()  #=> other | internal services.py::other exact

    def go(self):
        self.cfg.load()  #=> self.cfg.load | internal models.py::Config.load inferred | tags=annotation_chain,instance_attribute
        self.helper.assist()  #=> self.helper.assist | internal models.py::Helper.assist inferred | tags=instance_attribute
        self.maybe.other()  #=> self.maybe.other | internal models.py::Helper.other inferred | tags=optional_attribute
        self.mixed.assist()  #=> self.mixed.assist | unresolvable untyped_receiver | tags=attribute_unknown
        self.helper_cls.assist()  #=> self.helper_cls.assist | internal models.py::Helper.assist inferred | tags=class_variable
        self.never.assist()  #=> self.never.assist | unresolvable member_not_found | tags=no_such_attribute


class SubSvc(Svc):  #=> base Svc | internal services.py::Svc exact
    def more(self):
        self.helper.other()  #=> self.helper.other | internal models.py::Helper.other inferred | tags=inherited_attribute


class P:
    @property
    def helper(self) -> Helper:
        return Helper()  #=> Helper | internal models.py::Helper exact | tags=constructor

    def go(self):
        self.helper.assist()  #=> self.helper.assist | internal models.py::Helper.assist inferred | tags=property_return


class Both:
    def __init__(self, flag):
        if flag:
            self.v = A()  #=> A | internal models.py::A exact | tags=constructor
        else:
            self.v = B()  #=> B | internal models.py::B exact | tags=constructor

    def go(self):
        self.v.ping()  #=> self.v.ping | ambiguous models.py::A.ping, models.py::B.ping | tags=union_type,instance_attribute
