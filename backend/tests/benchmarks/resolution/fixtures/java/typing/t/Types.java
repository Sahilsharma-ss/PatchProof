package t;

import java.util.List;  //=> import java.util:List | external stdlib java.util.List
import java.util.Map;  //=> import java.util:Map | external stdlib java.util.Map

class Repo { void save() {} Repo self() { return this; } Other other() { return new Other(); }  //=> Other | internal t/Types.java::Other exact | tags=constructor
    static Repo make() { return new Repo(); } }  //=> Repo | internal t/Types.java::Repo exact | tags=constructor
class Other { void go() {} }
class Box<T extends Repo> {
    T item;
    T get() { return item; }
    void put(T t) { t.save(); }  //=> t.save | internal t/Types.java::Repo.save inferred | tags=type_variable_bound
}
class Plain<T> {
    void put(T t) { t.save(); }  //=> t.save | unresolvable untyped_receiver | tags=type_variable
}
class Use {
    Repo field;
    Repo[] many;
    Map<String, Repo> map;
    void t(Repo p, Object o, List<Repo> list, Box<Repo> box) {
        p.save();  //=> p.save | internal t/Types.java::Repo.save exact
        field.save();  //=> field.save | internal t/Types.java::Repo.save exact | tags=field
        this.field.save();  //=> this.field.save | internal t/Types.java::Repo.save exact | tags=field
        many[0].save();  //=> many[0].save | internal t/Types.java::Repo.save exact | tags=array_element
        Repo local = new Repo();  //=> Repo | internal t/Types.java::Repo exact | tags=constructor
        local.save();  //=> local.save | internal t/Types.java::Repo.save exact
        local.self().save();  //=> local.self | internal t/Types.java::Repo.self exact ;; local.self().save | internal t/Types.java::Repo.save exact | tags=return_type
        local.other().go();  //=> local.other | internal t/Types.java::Repo.other exact ;; local.other().go | internal t/Types.java::Other.go exact | tags=return_type
        Repo.make().save();  //=> Repo.make | internal t/Types.java::Repo.make exact | tags=static_call ;; Repo.make().save | internal t/Types.java::Repo.save exact | tags=return_type
        ((Repo) o).save();  //=> ((Repo) o).save | internal t/Types.java::Repo.save exact | tags=cast
        if (o instanceof Repo r) { r.save(); }  //=> r.save | internal t/Types.java::Repo.save exact | tags=pattern_variable
        for (Repo item : list) { item.save(); }  //=> item.save | internal t/Types.java::Repo.save exact | tags=for_each
        try (Repo res = new Repo()) { res.save(); }  //=> Repo | internal t/Types.java::Repo exact | tags=constructor ;; res.save | internal t/Types.java::Repo.save exact | tags=try_with_resources
        list.get(0).save();  //=> list.get | external stdlib java.util.List.get ;; list.get(0).save | unresolvable untyped_receiver | tags=generic_result
        map.get("k").save();  //=> map.get | external stdlib java.util.Map.get ;; map.get("k").save | unresolvable untyped_receiver | tags=generic_result
        box.get().save();  //=> box.get | internal t/Types.java::Box.get exact ;; box.get().save | unresolvable untyped_receiver | tags=generic_result
        o.save();  //=> o.save | unresolvable member_not_found | tags=object_has_no_save
        o.toString();  //=> o.toString | external stdlib java.lang.Object.toString | tags=object_method
        var v = Repo.make();  //=> Repo.make | internal t/Types.java::Repo.make exact | tags=static_call
        v.save();  //=> v.save | internal t/Types.java::Repo.save inferred | tags=var_inferred
        list.forEach(x -> x.save());  //=> list.forEach | external stdlib java.util.List.forEach ;; x.save | unresolvable untyped_receiver | tags=lambda_parameter
        list.forEach((Repo y) -> y.save());  //=> list.forEach | external stdlib java.util.List.forEach ;; y.save | internal t/Types.java::Repo.save exact | tags=typed_lambda_parameter
        Runnable run = new Runnable() { public void run() { local.save(); } };  //=> Runnable | external stdlib java.lang.Runnable | tags=constructor,anonymous_class ;; local.save | unresolvable unsupported_construct | tags=anonymous_class
    }
}
