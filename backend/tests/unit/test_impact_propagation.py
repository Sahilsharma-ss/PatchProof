"""S5: the propagation core. Pure functions, no database."""
import random

from app.impact.propagate import (BEHAVIOR, CONTRACT, Budgets, Edge, NodeMeta, Rules, Seed, State, propagate,
                                  propagate_worklist)


class G:
    def __init__(self, deps, metas=None):
        self.deps, self.metas = deps, metas or {}

    def dependents(self, node):
        return self.deps.get(node, [])

    def meta(self, node):
        return self.metas.get(node, NodeMeta())


def S(x):
    return ("S", x)


KINDS = ["CALL", "REFERENCE", "IMPORT", "NAME_MATCH", "INHERITS", "IMPLEMENTS", "OVERRIDES", "DISPATCH", "STYLES", "FILE_IMPORT"]


def random_graph(rng, n):
    nodes = [S(str(i)) for i in range(n)]
    deps = {}
    for t in nodes:
        for _ in range(rng.randint(0, 3)):
            deps.setdefault(t, []).append(Edge(rng.choice(nodes), rng.choice(KINDS), rng.random() < 0.7, "r"))
    names = ["a", "b", "c"]
    metas = {x: NodeMeta(incomplete=rng.random() < 0.15, typed=rng.random() < 0.5,
                         mentions=frozenset(rng.sample(names, rng.randint(0, 2)))) for x in nodes}
    seeds = [Seed(rng.choice(nodes), rng.choice([CONTRACT, BEHAVIOR]), rng.choice([State.IMPACTED, State.UNCERTAIN]),
                  "s", rng.choice(names)) for _ in range(rng.randint(1, 3))]
    return G(deps, metas), seeds


def test_depth_first_result_equals_the_worklist_oracle_on_random_graphs_with_cycles():
    for seed in range(300):
        rng = random.Random(seed)
        g, seeds = random_graph(rng, rng.randint(2, 14))
        for rules in (Rules(), Rules(contract_reexposure=False)):
            got = propagate(g, seeds, rules=rules).states()
            assert got == propagate_worklist(g, seeds, rules=rules), f"seed {seed}"


def test_result_does_not_depend_on_edge_or_seed_order():
    for seed in range(100):
        rng = random.Random(1000 + seed)
        g, seeds = random_graph(rng, 10)
        shuffled = G({k: rng.sample(v, len(v)) for k, v in g.deps.items()}, g.metas)
        assert propagate(g, seeds).states() == propagate(shuffled, rng.sample(seeds, len(seeds))).states()


def test_turning_a_stop_rule_off_never_loses_impact():
    for seed in range(200):
        rng = random.Random(5000 + seed)
        g, seeds = random_graph(rng, 12)
        on, off = propagate(g, seeds).states(), propagate(g, seeds, rules=Rules(contract_reexposure=False)).states()
        assert all(off.get(k, State.NONE) >= v for k, v in on.items()), f"seed {seed}"


def test_a_cycle_terminates_and_reports_every_member():
    a, b, c = S("a"), S("b"), S("c")
    g = G({a: [Edge(b, "CALL")], b: [Edge(c, "CALL")], c: [Edge(a, "CALL")]})
    r = propagate(g, [Seed(a, BEHAVIOR)])
    assert r.nodes(BEHAVIOR, State.IMPACTED) == {a, b, c} and not r.truncated


def test_no_dependents_means_only_the_seed_itself():
    a = S("a")
    r = propagate(G({}), [Seed(a, BEHAVIOR)])
    assert r.nodes() == {a}


def test_behavior_reaches_every_transitive_caller_and_uncertain_edges_stay_uncertain():
    a, b, c, d = S("a"), S("b"), S("c"), S("d")
    g = G({a: [Edge(b, "CALL"), Edge(d, "NAME_MATCH", certain=False)], b: [Edge(c, "CALL")], d: [Edge(c, "CALL")]})
    st = propagate(g, [Seed(a, BEHAVIOR)]).states()
    assert st[(b, BEHAVIOR)] == st[(c, BEHAVIOR)] == State.IMPACTED
    assert st[(d, BEHAVIOR)] == State.UNCERTAIN            # an uncertain edge never yields a certain impact


def test_a_caller_in_an_incomplete_file_is_at_most_uncertain():
    a, b = S("a"), S("b")
    g = G({a: [Edge(b, "CALL")]}, {b: NodeMeta(incomplete=True)})
    assert propagate(g, [Seed(a, BEHAVIOR)]).states()[(b, BEHAVIOR)] == State.UNCERTAIN


def test_an_import_never_gives_a_certain_behavior_impact():
    a, f = S("a"), ("F", "f")
    g = G({a: [Edge(f, "IMPORT")]})
    assert propagate(g, [Seed(a, BEHAVIOR)]).states()[(f, BEHAVIOR)] == State.UNCERTAIN


# --- stop rule 2: the contract does not travel through a typed user that does not re-expose it --------------------------

def contract_chain(metas, rules=Rules()):
    a, b, c = S("a"), S("b"), S("c")
    g = G({a: [Edge(b, "CALL")], b: [Edge(c, "CALL")]}, metas)
    return propagate(g, [Seed(a, CONTRACT, name="foo")], rules=rules), (a, b, c)


def test_contract_stops_at_a_typed_user_that_does_not_mention_the_name_but_behavior_continues():
    r, (a, b, c) = contract_chain({S("b"): NodeMeta(typed=True)})
    st = r.states()
    assert st[(b, BEHAVIOR)] == State.IMPACTED and st[(c, BEHAVIOR)] == State.IMPACTED     # nothing is lost
    assert (b, CONTRACT) not in st and (c, CONTRACT) not in st                              # the stop rule


def test_contract_continues_through_a_typed_user_that_mentions_the_name():
    r, (a, b, c) = contract_chain({S("b"): NodeMeta(typed=True, mentions=frozenset({"foo"}))})
    assert r.states()[(b, CONTRACT)] == State.IMPACTED and r.states()[(c, CONTRACT)] == State.UNCERTAIN


def test_contract_continues_uncertain_through_untyped_users():
    r, (a, b, c) = contract_chain({})
    assert r.states()[(b, CONTRACT)] == State.UNCERTAIN


def test_without_the_rule_the_contract_continues_through_the_typed_user_so_the_stop_test_fails():
    r, (a, b, c) = contract_chain({S("b"): NodeMeta(typed=True)}, Rules(contract_reexposure=False))
    assert (b, CONTRACT) in r.states(), "removing the rule's condition must change the result (mutation check)"


def test_contract_always_reaches_overriders_and_subtypes():
    a, b = S("a"), S("b")
    for kind in ("INHERITS", "IMPLEMENTS", "OVERRIDES"):
        g = G({a: [Edge(b, kind)]}, {b: NodeMeta(typed=True)})
        assert propagate(g, [Seed(a, CONTRACT, name="x")]).states()[(b, CONTRACT)] == State.IMPACTED


# --- budgets are explicit ---------------------------------------------------------------------------------------------

def test_a_distance_budget_marks_the_frontier_instead_of_dropping_it_silently():
    nodes = [S(str(i)) for i in range(10)]
    g = G({nodes[i]: [Edge(nodes[i + 1], "CALL")] for i in range(9)})
    r = propagate(g, [Seed(nodes[0], BEHAVIOR)], budgets=Budgets(max_distance=3))
    assert r.truncated and r.nodes(BEHAVIOR) == set(nodes[:4])
    assert r.impacts[(nodes[3], BEHAVIOR, "")].truncated and not r.impacts[(nodes[2], BEHAVIOR, "")].truncated


def test_a_node_budget_marks_truncation():
    hub = S("hub")
    g = G({hub: [Edge(S(str(i)), "CALL") for i in range(50)]})
    r = propagate(g, [Seed(hub, BEHAVIOR)], budgets=Budgets(max_nodes=10))
    assert r.truncated and any(i.truncated for i in r.impacts.values())
