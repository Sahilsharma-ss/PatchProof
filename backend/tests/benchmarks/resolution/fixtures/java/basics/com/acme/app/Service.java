package com.acme.app;

import java.util.List;  //=> import java.util:List | external stdlib java.util.List
import java.util.ArrayList;  //=> import java.util:ArrayList | external stdlib java.util.ArrayList
import java.util.*;  //=> import java.util:* | external stdlib java.util
import static java.lang.Math.max;  //=> import java.lang.Math:max | external stdlib java.lang.Math.max
import static com.acme.util.Helper.*;  //=> import com.acme.util.Helper:* | internal com/acme/util/Helper.java::Helper exact
import com.acme.util.Repo;  //=> import com.acme.util:Repo | internal com/acme/util/Repo.java::Repo exact
import com.acme.util.Repo.Inner;  //=> import com.acme.util.Repo:Inner | internal com/acme/util/Repo.java::Repo.Inner exact
import com.acme.util.Repo.Nested;  //=> import com.acme.util.Repo:Nested | internal com/acme/util/Repo.java::Repo.Nested exact
import com.acme.util.Helper;  //=> import com.acme.util:Helper | internal com/acme/util/Helper.java::Helper exact
import com.acme.missing.Gone;  //=> import com.acme.missing:Gone | external third_party com.acme.missing.Gone
import com.acme.util.Nothing;  //=> import com.acme.util:Nothing | unresolvable member_not_found

public class Service extends Base implements Runnable {  //=> base Base | internal com/acme/app/Base.java::Base exact ;; base Runnable | external stdlib java.lang.Runnable
    private final Repo repo;
    private List<String> names = new ArrayList<>();  //=> ArrayList | external stdlib java.util.ArrayList | tags=constructor
    public Service(Repo repo) { super(); this.repo = repo; }  //=> super | internal com/acme/app/Base.java::Base exact | tags=super_constructor
    public Service() { this(new Repo()); }  //=> this | internal com/acme/app/Service.java::Service.Service@18 exact | tags=explicit_constructor ;; Repo | internal com/acme/util/Repo.java::Repo exact | tags=constructor
    @Override public void run() {
        repo.save(1);  //=> repo.save | internal com/acme/util/Repo.java::Repo.save@4 exact | tags=overload
        repo.save("s");  //=> repo.save | internal com/acme/util/Repo.java::Repo.save@5 exact | tags=overload
        this.helper();  //=> this.helper | internal com/acme/app/Service.java::Service.helper exact
        super.shared();  //=> super.shared | internal com/acme/app/Base.java::Base.shared exact | tags=super_call
        shared();  //=> shared | internal com/acme/app/Base.java::Base.shared exact | tags=inherited
        int m = max(1, 2);  //=> max | external stdlib java.lang.Math.max | tags=static_import
        names.add("x");  //=> names.add | external stdlib java.util.List.add
        tool();  //=> tool | internal com/acme/util/Helper.java::Helper.tool exact | tags=static_import
        int t = twice(3);  //=> twice | internal com/acme/util/Helper.java::Helper.twice exact | tags=static_import
        Repo r = Repo.create();  //=> Repo.create | internal com/acme/util/Repo.java::Repo.create exact | tags=static_call
        r.load().trim();  //=> r.load | internal com/acme/util/Repo.java::Repo.load exact ;; r.load().trim | external stdlib java.lang.String.trim | tags=return_type
        var v = new Repo();  //=> Repo | internal com/acme/util/Repo.java::Repo exact | tags=constructor
        v.save(2);  //=> v.save | internal com/acme/util/Repo.java::Repo.save@4 inferred | tags=var_inferred
        undefined();  //=> undefined | unresolvable name_not_found
        names.forEach(this::accept);  //=> names.forEach | external stdlib java.util.List.forEach ;; this::accept | internal com/acme/app/Service.java::Service.accept inferred | tags=method_reference
        names.forEach(n -> n.length());  //=> names.forEach | external stdlib java.util.List.forEach ;; n.length | unresolvable untyped_receiver | tags=lambda_parameter
        toString();  //=> toString | external stdlib java.lang.Object.toString | tags=object_method
        Inner in = null;
        Nested.make();  //=> Nested.make | internal com/acme/util/Repo.java::Repo.Nested.make exact | tags=static_call
        Helper.tool();  //=> Helper.tool | internal com/acme/util/Helper.java::Helper.tool exact | tags=static_call
        System.out.println("x");  //=> System.out.println | external stdlib java.io.PrintStream.println
        Math.abs(1);  //=> Math.abs | external stdlib java.lang.Math.abs
        String.valueOf(1);  //=> String.valueOf | external stdlib java.lang.String.valueOf
    }
    private void helper() {}
    void accept(String s) {}
}
