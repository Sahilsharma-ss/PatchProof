package n;

import java.util.List;  //=> import java.util:List | external stdlib java.util.List

class A {
    private void secret() {}
    protected void prot() {}
    void pkg() {}
    private static void hidden() {}
}
class B extends A {  //=> base A | internal n/Traps.java::A exact
    void t() {
        secret();  //=> secret | unresolvable name_not_found | tags=private_not_inherited
        prot();  //=> prot | internal n/Traps.java::A.prot exact | tags=inherited
        pkg();  //=> pkg | internal n/Traps.java::A.pkg exact | tags=inherited
        this.secret();  //=> this.secret | unresolvable member_not_found | tags=private_not_inherited
    }
}
class Outer {
    private void helper() {}
    private static void sh() {}
    class In {
        void f() { helper(); }  //=> helper | internal n/Traps.java::Outer.helper exact | tags=outer_private
        void g() { sh(); }  //=> sh | internal n/Traps.java::Outer.sh exact | tags=outer_private_static
    }
    void local() {
        class Loc { void m() {} }
        new Loc().m();  //=> new Loc().m | internal n/Traps.java::Outer.local.Loc.m exact | tags=constructor_receiver,local_class ;; Loc | internal n/Traps.java::Outer.local.Loc exact | tags=constructor,local_class
        Loc l = new Loc();  //=> Loc | internal n/Traps.java::Outer.local.Loc exact | tags=constructor,local_class
        l.m();  //=> l.m | internal n/Traps.java::Outer.local.Loc.m exact | tags=local_class
    }
}
class Shadow {
    void f() {}
    void f(int x) {}
    class Inner {
        void f() {}
        void g() { f(); }  //=> f | internal n/Traps.java::Shadow.Inner.f@37 exact | tags=innermost_class_first
        void h() { f(1); }  //=> f | unresolvable unsupported_construct | tags=innermost_class_first
    }
}
class Vars {
    Other Util;
    void t() {
        Util.go();  //=> Util.go | internal n/Traps.java::Other.go exact | tags=variable_obscures_type
        Class<?> c = Other.class;
        Other.class.getName();  //=> Other.class.getName | external stdlib java.lang.Class.getName | tags=class_literal
        int[] arr = new int[2];
        arr.clone();  //=> arr.clone | external stdlib java.lang.Object.clone | tags=array
    }
}
class Other { void go() {} static class Util { static void ping() {} } }
class Nested {
    static class Util { static void ping() {} }
    void t() { Util.ping(); }  //=> Util.ping | internal n/Traps.java::Nested.Util.ping exact | tags=member_type_first
}
