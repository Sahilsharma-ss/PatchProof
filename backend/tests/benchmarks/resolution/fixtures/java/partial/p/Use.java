package p;

public class Use {
    void t(Ok ok, Broken b) {
        ok.fine();  //=> ok.fine | internal p/Ok.java::Ok.fine exact
        b.good();  //=> b.good | internal p/Broken.java::Broken.good inferred | tags=partial_target
        b.after();  //=> b.after | internal p/Broken.java::Broken.after inferred | tags=partial_target
    }
}
