package com.acme.util;

public class Repo {
    public void save(int x) {}
    public void save(String s) {}
    public String load() { return ""; }
    public static Repo create() { return new Repo(); }  //=> Repo | internal com/acme/util/Repo.java::Repo exact | tags=constructor
    public class Inner { public void go() {} }
    public static class Nested { public static void make() {} }
}
