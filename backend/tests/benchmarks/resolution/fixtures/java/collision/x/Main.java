package x;

public class Main {
    void t(A a, B b, Object o) {
        a.open();  //=> a.open | internal x/A.java::A.open exact
        b.open();  //=> b.open | internal x/B.java::B.open exact
        a.close();  //=> a.close | internal x/A.java::A.close exact
        A.make();  //=> A.make | internal x/A.java::A.make exact | tags=static_call
        B.make();  //=> B.make | internal x/B.java::B.make exact | tags=static_call
        o.open();  //=> o.open | unresolvable member_not_found
        new A().open();  //=> new A().open | internal x/A.java::A.open exact | tags=constructor_receiver ;; A | internal x/A.java::A exact | tags=constructor
    }
}
