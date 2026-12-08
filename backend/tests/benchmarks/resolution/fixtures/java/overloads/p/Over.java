package p;

class Base {}
class Derived extends Base {}  //=> base Base | internal p/Over.java::Base exact

class Over {
    static void f(int a) {}
    static void f(long a) {}
    static void f(String a) {}
    static void f(Object a) {}
    static void f(int a, int b) {}
    static void g(int... xs) {}
    static void g(String s, int... xs) {}
    static void h(Integer a) {}
    static void h(double a) {}
    static void k(Base b) {}
    static void k(Derived d) {}
    Over() {}
    Over(int a) {}
    Over(String s, int a) { this(a); }  //=> this | internal p/Over.java::Over.Over@19 exact | tags=explicit_constructor
    void use(Base base, Derived derived, Object o, String s, long l, int i) {
        f(1);  //=> f | internal p/Over.java::Over.f@7 exact | tags=overload
        f(1L);  //=> f | internal p/Over.java::Over.f@8 exact | tags=overload
        f("a");  //=> f | internal p/Over.java::Over.f@9 exact | tags=overload
        f(o);  //=> f | internal p/Over.java::Over.f@10 exact | tags=overload
        f(1, 2);  //=> f | internal p/Over.java::Over.f@11 exact | tags=overload
        f(s);  //=> f | internal p/Over.java::Over.f@9 exact | tags=overload,most_specific
        f(null);  //=> f | internal p/Over.java::Over.f@9 exact | tags=overload,most_specific
        f(l);  //=> f | internal p/Over.java::Over.f@8 exact | tags=overload
        f(i);  //=> f | internal p/Over.java::Over.f@7 exact | tags=overload
        g();  //=> g | internal p/Over.java::Over.g@12 exact | tags=varargs
        g(1, 2, 3);  //=> g | internal p/Over.java::Over.g@12 exact | tags=varargs
        g("x", 1);  //=> g | internal p/Over.java::Over.g@13 exact | tags=varargs
        h(1);  //=> h | internal p/Over.java::Over.h@15 exact | tags=overload,widening_before_boxing
        k(derived);  //=> k | internal p/Over.java::Over.k@17 exact | tags=overload
        k(base);  //=> k | internal p/Over.java::Over.k@16 exact | tags=overload
        k(null);  //=> k | internal p/Over.java::Over.k@17 exact | tags=overload,most_specific
        new Over();  //=> Over | internal p/Over.java::Over exact | tags=constructor
        new Over(2);  //=> Over | internal p/Over.java::Over exact | tags=constructor
        this.f(i);  //=> this.f | internal p/Over.java::Over.f@7 exact | tags=overload
        Over.f("z");  //=> Over.f | internal p/Over.java::Over.f@9 exact | tags=overload,static_call
    }
    void unknown(java.util.List<String> list) {
        list.forEach(x -> f(x));  //=> list.forEach | external stdlib java.util.List.forEach ;; f | ambiguous p/Over.java::Over.f@7, p/Over.java::Over.f@8, p/Over.java::Over.f@9, p/Over.java::Over.f@10 | tags=overload,lambda_parameter
    }
}
