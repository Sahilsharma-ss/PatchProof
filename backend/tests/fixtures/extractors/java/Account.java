package com.acme;

import java.util.List;
import java.util.*;
import static java.lang.Math.max;
import static java.util.Collections.*;
import com.acme.util.Helper;

/** An account. */
@Entity
@Table(name = "accounts")
public class Account<T extends Comparable<T>, ID> extends BaseEntity<ID> implements Serializable, Comparable<Account<T, ID>> {
    public static final int LIMIT = 10;
    private final List<String> tags = new ArrayList<>();
    protected String owner;
    private int[] counts = new int[5];
    static { Helper.init(); }
    { this.owner = "x"; }

    public Account() { this("anon"); }

    public Account(String owner) {
        super();
        this.owner = owner;
    }

    @Override
    public int compareTo(Account<T, ID> o) { return owner.compareTo(o.owner); }

    public static <R extends Number> R pick(List<? extends R> xs, R... rest) throws IOException, IllegalStateException {
        if (xs.isEmpty()) { throw new IllegalStateException("empty"); }
        try (var in = new FileInputStream("f"); BufferedReader br = open(in)) {
            return xs.get(max(0, 1));
        } catch (IOException | RuntimeException e) {
            log.warn("x", e);
            throw e;
        } finally {
            cleanup();
        }
    }

    public void run(Runnable r, int times) {
        for (String t : tags) { System.out.println(t); }
        list.stream().map(String::trim).filter(s -> !s.isEmpty()).forEach(this::handle);
        Runnable anon = new Runnable() { public void run() { helper(); } };
        int x = switch (times) { case 1 -> 10; case 2 -> 20; default -> 0; };
        Object o = new Account<String, Long>("n");
        String sb = new StringBuilder().append("a").append(1).toString();
        class Local { void go() { other(); } }
        new Local().go();
    }

    void handle(String s) {}
    private void log(String s) {}

    public interface Visitor<V> { V visit(Account<?, ?> a); default void done() {} }
    public enum Status { ACTIVE("a"), CLOSED("c"); private final String code; Status(String c) { this.code = c; } String code() { return code; } }
    public record Point(int x, int y) { public Point { if (x < 0) throw new IllegalArgumentException(); } int sum() { return x + y; } }
    @interface Marker { String value() default ""; }
    public sealed interface Shape permits Circle, Square {}
    public static void main(String[] args) { new Account("m").run(null, 1); }
}
