"""Guarded superposition (docs/design.md#guarded-superposition).

Three kinds of evidence:

- the counts of nodes, component slots, guarded channels and placement
  relations equal those of the MiniZinc instances that SafeDSE's front end
  built from the same inputs (pinned below; with ``SAFEDSE`` pointing to a
  SafeDSE checkout, every guard is compared with the instance files);
- for random pattern choices, the active graph equals a reference that
  applies the chosen patterns directly, without slots or guards, and is
  consistent, connected and live;
- admissibility agrees with an exhaustive placement search without symmetry
  reduction.
"""
from __future__ import annotations

import itertools
import os
import random
import re
from collections import Counter
from pathlib import Path

import pytest

from safesadf.evaluate.hsdf import check_unfolding, node_name, unfold
from safesadf.model import (InputError, Problem, SafetySpec, SdfActor, SdfChannel, SdfGraph,
                            WcetTable, load_catalogue, load_problem, parse_platform, parse_safety,
                            parse_sdf, parse_wcet)
from safesadf.model.catalogue import OWNER, faults_of
from safesadf.patterns import Guard, admissible, placement_obstacle, slot_layout, superpose

DATA = Path(__file__).resolve().parent.parent / "data"
SAFEDSE = os.environ.get("SAFEDSE")


def problem(app: str, platform: str, wcet: str, safety: str | SafetySpec,
            catalogue: str = "patterns.yaml") -> Problem:
    return Problem(
        Path(app).stem, (parse_sdf(DATA / app),), parse_platform(DATA / "platform" / platform),
        parse_wcet(DATA / wcet),
        safety=safety if isinstance(safety, SafetySpec) else parse_safety(DATA / safety),
        catalogue=load_catalogue(DATA / catalogue))


RASTA = "apps/c_rasta.hsdf.xml"
# SafeDSE instance -> (inputs as in SafeDSE's tools/build_all.sh,
#                      (nodes, component slots, guarded channels, placement relations))
# The counts are n, n minus the 7 actors of c_rasta, nPE and nPL of SafeDSE's
# out/<instance>.dzn.
INSTANCES = {
    "p_rasta": ((RASTA, "mixed.xml", "WCETs_mixed.xml", "safety_rasta.xml"), (26, 19, 107, 28)),
    "p_rasta_noiso": ((RASTA, "mixed_noiso.xml", "WCETs_mixed.xml", "safety_rasta.xml"),
                      (26, 19, 107, 28)),
    "p_sw": ((RASTA, "mixed_noiso.xml", "WCETs_mixed.xml", "safety_rasta_sw.xml"),
             (14, 7, 58, 14)),
    "d_random_hw": ((RASTA, "mixed_noiso.xml", "WCETs_mixed.xml",
                     "safety_rasta_random_hw.xml"), (18, 11, 72, 18)),
    "d_systematic_sw": ((RASTA, "mixed_noiso.xml", "WCETs_mixed.xml",
                         "safety_rasta_systematic_sw.xml"), (14, 7, 58, 14)),
    "f_random_hw": ((RASTA, "mixed_noiso.xml", "WCETs_mixed.xml", "safety_fm_random_hw.xml"),
                    (26, 19, 107, 28)),
    "f_sw3": ((RASTA, "mixed_3type.xml", "WCETs_3type.xml", "safety_fm_systematic_sw.xml"),
              (18, 11, 67, 14)),
    "f_both3": ((RASTA, "mixed_3type.xml", "WCETs_3type.xml", "safety_fm_both.xml"),
                (18, 11, 45, 20)),
    "v_nvp": ((RASTA, "mixed_4type.xml", "WCETs_4type.xml", "safety_fm_both.xml",
               "patterns_explicit_voter_demo.yaml"), (18, 11, 41, 24)),
}


def instance(name: str):
    return superpose(problem(*INSTANCES[name][0])).applications[0]


def counts(s) -> tuple[int, int, int, int]:
    return len(s.graph.actors), len(s.slots), len(s.channel_guards), len(s.placements)


# ---------------------------------------------------------------------------
# Counts against SafeDSE
# ---------------------------------------------------------------------------
def test_rasta_counts_equal_safedse() -> None:
    """The exit test: c_rasta, safety_rasta.xml, patterns.yaml, as in
    SafeDSE's out/p_rasta.dzn (n = 26, nPE = 107, nPL = 28)."""
    s = superpose(load_problem(DATA / "problems" / "rasta_patterns.yaml")).application("c_rasta")
    assert counts(s) == (26, 19, 107, 28)
    assert len(s.graph.channels) - len(s.channel_guards) == len(s.base.channels)


@pytest.mark.parametrize("name", sorted(INSTANCES))
def test_counts_equal_safedse(name: str) -> None:
    assert counts(instance(name)) == INSTANCES[name][1]


def test_explicit_voter_problem_file() -> None:
    s = superpose(load_problem(DATA / "problems" / "rasta_nvp.yaml")).application("c_rasta")
    assert counts(s) == INSTANCES["v_nvp"][1]
    assert any("explicit voter" in n for n in s.notes)


# ---- full comparison with SafeDSE's instance files -----------------------
def _dzn(path: Path) -> dict[str, str]:
    text = "\n".join(line for line in path.read_text().splitlines()
                     if not line.lstrip().startswith("%"))
    out = {}
    for stmt in text.split(";"):
        m = re.match(r"\s*(\w+)\s*=\s*(.*)\Z", stmt, re.S)
        if m:
            out[m.group(1)] = m.group(2).strip()
    return out


def _items(v: str) -> list[str]:
    body = v[v.index("[") + 1:v.rindex("]")]
    return [x.strip().strip('"') for x in body.split(",") if x.strip()]


def _matrix(v: str) -> list[list[bool]]:
    body = v[v.index("[|") + 2:v.rindex("|]")]
    return [[x.strip() == "true" for x in row.split(",")] for row in body.split("|")]


def _name(dzn_node: str) -> str:
    bare = dzn_node.split(".", 1)[1]
    owner, _, k = bare.partition("~")
    return f"{owner}_c{k}" if k else owner


@pytest.mark.skipif(not SAFEDSE, reason="SAFEDSE does not point to a SafeDSE checkout")
@pytest.mark.parametrize("name", sorted(INSTANCES))
def test_guards_equal_safedse(name: str) -> None:
    """Every admissible set, slot guard, guarded channel and placement
    relation equals the corresponding entry of SafeDSE's instance file."""
    d = _dzn(Path(SAFEDSE) / "out" / f"{name}.dzn")
    s = instance(name)
    pats = _items(d["pat_name"])
    nodes = [_name(n) for n in _items(d["node_name"])]
    parents = [_name(n) for n in _items(d["parent_name"])]
    assert len(nodes) == len(s.graph.actors)

    def chosen(row: list[bool]) -> frozenset[str]:
        return frozenset(p for p, t in zip(pats, row) if t)

    allowed = _matrix(d["pat_allowed"])
    guards = _matrix(d["node_guard"])
    for i, n in enumerate(nodes):
        if n in s.slots:
            assert chosen(guards[i]) == s.slots[n].patterns, n
        else:
            assert chosen(allowed[i]) == frozenset(s.applicable[n]), n

    src, dst, tok = (list(map(int, _items(d[k]))) for k in ("pe_src", "pe_dst", "pe_tok"))
    own, own2 = (list(map(int, _items(d[k]))) for k in ("pe_owner", "pe_owner2"))
    g1, g2 = _matrix(d["pe_guard"]), _matrix(d["pe_guard2"])
    theirs = Counter()
    for i in range(int(d["nPE"])):
        terms = {(parents[own[i] - 1], chosen(g1[i]))}
        if not all(g2[i]):
            terms.add((parents[own2[i] - 1], chosen(g2[i])))
        theirs[(nodes[src[i] - 1], nodes[dst[i] - 1], tok[i], frozenset(terms))] += 1
    ours = Counter()
    for c in s.graph.channels:
        if c.name in s.channel_guards:
            ours[(c.src, c.dst, c.initial_tokens, frozenset(s.channel_guards[c.name].terms))] += 1
    assert ours == theirs

    relation = {1: "SAME", 2: "DIFFERENT", 3: "DIFFERENT_FCR", 4: "DIVERSE"}
    u, v, rel, plo = (list(map(int, _items(d[k]))) for k in ("pl_u", "pl_v", "pl_rel", "pl_owner"))
    plg = _matrix(d["pl_guard"])
    theirs_pl = Counter((nodes[u[i] - 1], nodes[v[i] - 1], relation[rel[i]],
                         parents[plo[i] - 1], chosen(plg[i])) for i in range(int(d["nPL"])))
    ours_pl = Counter((p.u, p.v, p.relation, p.owner, p.patterns) for p in s.placements)
    assert ours_pl == theirs_pl


# ---------------------------------------------------------------------------
# Active graphs against a direct application of the chosen patterns
# ---------------------------------------------------------------------------
def reference(s, cat, choice) -> Counter:
    """The chosen patterns applied directly to the application graph: nodes
    labelled (actor, role), the owner's outputs leaving its explicit voter."""
    def producer(actor: str) -> tuple[str, str]:
        return (actor, cat.pattern(choice[actor]).output_from)

    out: Counter = Counter()
    for ch in s.base.channels:
        out[(producer(ch.src), (ch.dst, OWNER), ch.prod, ch.cons, ch.initial_tokens)] += 1
    for a in s.base.actor_names:
        p = cat.pattern(choice[a])
        for e in p.edges:
            out[((a, e.src), (a, e.dst), 1, 1, e.tokens)] += 1
        for role in p.input_fanout:
            for ch in s.base.channels:
                if ch.dst == a:
                    out[(producer(ch.src), (a, role), ch.prod, ch.cons, ch.initial_tokens)] += 1
    return out


def labelled(s, choice, g: SdfGraph) -> Counter:
    def label(n: str) -> tuple[str, str]:
        slot = s.slots.get(n)
        return (n, OWNER) if slot is None else (slot.owner, slot.roles[choice[slot.owner]])
    return Counter((label(c.src), label(c.dst), c.prod, c.cons, c.initial_tokens)
                   for c in g.channels)


def live(g: SdfGraph) -> bool:
    """No cycle of the unfolded graph without initial tokens."""
    h = unfold(g)
    succ: dict[str, list[str]] = {n: [] for n in h.node_names}
    indeg = dict.fromkeys(h.node_names, 0)
    for e in h.edges:
        if e.tokens == 0:
            succ[e.src].append(e.dst)
            indeg[e.dst] += 1
    ready = [n for n, k in indeg.items() if k == 0]
    seen = 0
    while ready:
        n = ready.pop()
        seen += 1
        for m in succ[n]:
            indeg[m] -= 1
            if indeg[m] == 0:
                ready.append(m)
    return seen == len(h.node_names)


@pytest.mark.parametrize("name", sorted(INSTANCES))
def test_random_choices_match_reference(name: str) -> None:
    s = instance(name)
    cat = load_catalogue(DATA / INSTANCES[name][0][4]) if len(INSTANCES[name][0]) > 4 \
        else load_catalogue(DATA / "patterns.yaml")
    rng = random.Random(4)
    for _ in range(40):
        choice = {a: rng.choice(ps) for a, ps in s.applicable.items()}
        g = s.active_graph(choice)
        assert labelled(s, choice, g) == reference(s, cat, choice), choice
        active_slots = {n for n in s.slots if s.node_active(n, choice)}
        assert {a.name for a in g.actors} == set(s.base.actor_names) | active_slots
        q = g.repetition_vector()           # consistent and connected
        assert all(q[n] == q[s.slots[n].owner] for n in active_slots)
        assert check_unfolding(g, unfold(g)) == []
        assert live(g), choice


def test_every_pattern_of_every_actor_is_reachable() -> None:
    s = instance("p_rasta")
    for a, ps in s.applicable.items():
        for p in ps:
            choice = {b: qs[0] for b, qs in s.applicable.items()}
            choice[a] = p
            g = s.active_graph(choice)
            want = len(load_catalogue(DATA / "patterns.yaml").pattern(p).components)
            assert sum(1 for n in g.actor_names if n in s.slots and s.slots[n].owner == a) == want


def test_no_pattern_choice_is_neutral() -> None:
    """With every actor unprotected, the active graph is the application
    graph itself (SafeDSE's forced-none regression)."""
    p = problem(RASTA, "mixed.xml", "WCETs_mixed.xml", SafetySpec(default_sil=1))
    s = superpose(p).applications[0]
    g = s.active_graph(dict.fromkeys(s.base.actor_names, "none"))
    assert g == s.base


def test_explicit_voter_rerouting() -> None:
    s = instance("v_nvp")
    cat = load_catalogue(DATA / "patterns_explicit_voter_demo.yaml")
    a = "frontEnd"
    assert "nvp_three_version" in s.applicable[a]
    voter = s.node_of(a, "nvp_three_version", "voter")
    outputs = [c for c in s.base.channels if c.src == a]
    base = {b: ps[0] for b, ps in s.applicable.items()}
    for pattern in s.applicable[a]:
        choice = dict(base, **{a: pattern})
        g = s.active_graph(choice)
        from_owner = {c.dst for c in g.channels if c.src == a and c.dst not in s.slots}
        from_voter = {c.dst for c in g.channels if c.src == voter and c.dst not in s.slots}
        if cat.pattern(pattern).output_from == OWNER:
            assert from_owner == {c.dst for c in outputs} and voter not in g.actor_names
        else:
            # every output leaves the voter; none bypasses it
            assert from_owner == set() and from_voter == {c.dst for c in outputs}
            assert {c.src for c in g.channels if c.dst == voter} == {
                a, s.node_of(a, pattern, "version_2"), s.node_of(a, pattern, "version_3")}
    # a fan-out copy into a downstream actor's pattern is selected by both
    # actors' choices: the destination's pattern and the source's voter
    two = [c for c in s.graph.channels if len(s.guard(c.name).terms) == 2]
    assert two
    for c in two:
        assert set(s.guard(c.name).actors) == {s.owner(c.src), s.owner(c.dst)}
        assert c.dst in s.slots


# ---------------------------------------------------------------------------
# Slots, guards, names
# ---------------------------------------------------------------------------
def test_voter_gets_its_own_slot() -> None:
    """SafeDSE's slot test: none, dual_two_of_two and nvp_three_version on one
    actor give four slots, the voter's used by nvp_three_version alone."""
    pats = [load_catalogue(DATA / "patterns.yaml").pattern(i) for i in ("none", "dual_two_of_two")]
    pats.append(load_catalogue(DATA / "patterns_explicit_voter.yaml").pattern("nvp_three_version"))
    types, layout = slot_layout(pats)
    assert types == ["<owner>", "<owner>", "<owner>", "voter_<owner>"]
    assert layout == [[], [0, 1, 2], [0, 1, 3]]


def test_slots_resolve_the_owner_key() -> None:
    s = instance("p_rasta")
    slot = s.slots["frontEnd_c1"]
    assert slot.wcet_type == "checker_<owner>" and slot.wcet_key == "checker_FrontEnd"
    assert s.graph.actor("frontEnd_c1").type == "checker_FrontEnd"
    assert dict(slot.roles) == {"high_sil_isolated_checker": "checker",
                                "mixed_sil_doer_checker": "checker_1"}


def test_guard() -> None:
    g = Guard((("b", {"x"}), ("a", {"y", "z"})))
    assert g.actors == ("a", "b") and not g.always and Guard().always
    assert g.holds({"a": "z", "b": "x"}) and not g.holds({"a": "x", "b": "x"})
    assert g.conjoin("c", ["w"]).holds({"a": "y", "b": "x", "c": "w"})


def test_choice_is_checked() -> None:
    s = instance("p_rasta")
    choice = {a: ps[0] for a, ps in s.applicable.items()}
    with pytest.raises(ValueError, match="not admissible"):
        s.active_graph(dict(choice, frontEnd="none"))
    with pytest.raises(ValueError, match="no pattern chosen"):
        s.active_graph({a: p for a, p in choice.items() if a != "rasta"})


def test_generated_name_collision_is_an_error() -> None:
    g = SdfGraph("app", (SdfActor("a", "ta"), SdfActor("a_c0", "tb")),
                 (SdfChannel("ch", "a", "a_c0"),))
    wcet = WcetTable({(t, "cortexR", "standard"): 5 for t in ("ta", "tb", "checker_ta",
                                                                    "checker_tb")})
    p = Problem("collide", (g,), parse_platform(DATA / "platform" / "mixed.xml"), wcet,
                safety=SafetySpec(default_sil=2), catalogue=load_catalogue(DATA / "patterns.yaml"))
    with pytest.raises(InputError, match="'a_c0' collides with a name of the application"):
        superpose(p)


def test_problem_without_catalogue() -> None:
    with pytest.raises(InputError, match="names no pattern catalogue"):
        superpose(load_problem(DATA / "problems" / "rasta_mixed.yaml"))


# ---------------------------------------------------------------------------
# Admissibility and placeability
# ---------------------------------------------------------------------------
ONE_CARD = """<platform name="one_card">
  <fcr_template name="R" max_instances="1" monetary="1">
    <processor model="cortexR" count="2" max_sil="4">
      <mode name="standard" cycle="1"/>
    </processor>
  </fcr_template>
</platform>"""

THREE_TYPES = """<platform name="three_types">
  <fcr_template name="A" max_instances="2" monetary="1">
    <processor model="cortexR" count="1" max_sil="4"><mode name="standard"/></processor>
    <processor model="cortexM" count="1" max_sil="2"><mode name="standard"/></processor>
  </fcr_template>
  <fcr_template name="B" max_instances="2" monetary="1">
    <processor model="ppcE200" count="2" max_sil="3"><mode name="standard"/></processor>
  </fcr_template>
</platform>"""


def _with_platform(tmp_path: Path, xml: str, safety: SafetySpec,
                   wcet: WcetTable | None = None) -> Problem:
    (tmp_path / "pf.xml").write_text(xml)
    w = wcet or parse_wcet(DATA / "WCETs_3type.xml")
    return Problem("t", (parse_sdf(DATA / RASTA),), parse_platform(tmp_path / "pf.xml"), w,
                   safety=safety, catalogue=load_catalogue(DATA / "patterns.yaml"))


def test_unplaceable_patterns_are_dropped_with_a_note(tmp_path: Path) -> None:
    p = _with_platform(tmp_path, ONE_CARD, SafetySpec(default_sil=2))
    ids, notes = admissible(p, p.catalogue, "c_rasta", "rasta")
    # DIFFERENT fits on two cores of one card; DIFFERENT_FCR does not
    assert ids == ("low_sil_doer_checker",)
    assert len(notes) == 1 and "low_sil_diverse_doer_checker" in notes[0]
    assert "DIFFERENT_FCR owner/checker" in notes[0]


def test_actor_without_placeable_pattern_is_an_error(tmp_path: Path) -> None:
    p = _with_platform(tmp_path, ONE_CARD, SafetySpec(default_sil=3))
    with pytest.raises(InputError) as info:
        superpose(p)
    message = str(info.value)
    assert "requires SIL 3" in message and "Excluded as unplaceable" in message
    assert "two_of_two_high_sil" in message


def test_missing_wcet_entries_make_a_pattern_unplaceable() -> None:
    p = problem(RASTA, "mixed.xml", "WCETs_mixed.xml", SafetySpec(default_sil=2))
    wcet = WcetTable({k: v for k, v in p.wcet.entries.items() if k[0] != "checker_Rasta"})
    p2 = Problem(p.name, p.applications, p.platform, wcet, safety=p.safety,
                 catalogue=p.catalogue)
    assert admissible(p, p.catalogue, "c_rasta", "rasta")[0] == (
        "low_sil_doer_checker", "low_sil_diverse_doer_checker")
    with pytest.raises(InputError, match="WCET key 'checker_Rasta'"):
        admissible(p2, p2.catalogue, "c_rasta", "rasta")


def test_diverse_needs_types_certifiable_at_the_sil() -> None:
    p = problem(RASTA, "mixed.xml", "WCETs_mixed.xml", SafetySpec("systematic_sw", default_sil=3))
    two = p.catalogue.pattern("two_of_two_high_sil")
    why = placement_obstacle(p, "c_rasta", "frontEnd", two, faults_of("systematic_sw"))
    assert why is not None and "DIVERSE owner/channel_b" in why
    # cortexM is certifiable to SIL 2, so at SIL 2 two types qualify
    p2 = problem(RASTA, "mixed.xml", "WCETs_mixed.xml", SafetySpec("systematic_sw", default_sil=2))
    assert placement_obstacle(p2, "c_rasta", "frontEnd", two, faults_of("systematic_sw")) is None


def _exhaustive(p: Problem, app: str, actor: str, pattern, faults) -> bool:
    """Every assignment of roles to slots, without symmetry reduction."""
    need = p.required_sil(app, actor)
    owner_key = p.wcet_key(app, actor)
    keys = {OWNER: owner_key, **{c.role: c.wcet_key(owner_key) for c in pattern.components}}
    roles = list(pattern.roles)
    ok = {r: [s for s in p.platform.slots if s.core_type.max_sil >= need and any(
        p.wcet.get(keys[r], s.core_type.model, m.name) is not None for m in s.core_type.modes)]
        for r in roles}
    test = {"SAME": lambda a, b: a.index == b.index, "DIFFERENT": lambda a, b: a.index != b.index,
            "DIFFERENT_FCR": lambda a, b: a.fcr != b.fcr,
            "DIVERSE": lambda a, b: a.core_type.model != b.core_type.model}
    pairs = [(x, y, pl.relation) for pl in pattern.placements(faults)
             for i, x in enumerate(pl.members) for y in pl.members[i + 1:]]
    for combo in itertools.product(*(ok[r] for r in roles)):
        at = dict(zip(roles, combo))
        if all(test[rel](at[x], at[y]) for x, y, rel in pairs):
            return True
    return False


@pytest.mark.parametrize("platform", ["one_card", "three_types", "mixed_small.xml"])
def test_placeability_equals_exhaustive_search(tmp_path: Path, platform: str) -> None:
    pats = list(load_catalogue(DATA / "patterns.yaml").patterns)
    pats.append(load_catalogue(DATA / "patterns_explicit_voter.yaml").pattern("nvp_three_version"))
    xml = {"one_card": ONE_CARD, "three_types": THREE_TYPES}.get(platform) \
        or (DATA / "platform" / platform).read_text()
    wcet = parse_wcet(DATA / "WCETs_4type.xml")
    checked = placeable = 0
    for sil in range(5):
        p = _with_platform(tmp_path, xml, SafetySpec(default_sil=sil), wcet)
        for fm in ("random_hw", "systematic_sw", "both"):
            faults = faults_of(fm)
            for pattern in pats:
                fast = placement_obstacle(p, "c_rasta", "frontEnd", pattern, faults) is None
                assert fast == _exhaustive(p, "c_rasta", "frontEnd", pattern, faults), \
                    (platform, sil, fm, pattern.id)
                checked += 1
                placeable += fast
    assert checked == 150 and 0 < placeable < checked


# ---------------------------------------------------------------------------
# Pairwise placement over firing copies
# ---------------------------------------------------------------------------
def test_copy_placements_are_pairwise() -> None:
    p = problem("apps/jpeg_r3.sdf.xml", "mixed.xml", "WCETs_mixed.xml",
                SafetySpec(default_sil=1, sil={"DCT": 3}))
    s = superpose(p).applications[0]
    q = s.base.repetition_vector()
    assert q["DCT"] == 3
    copies = s.copy_placements()
    assert len(copies) == sum(q[pl.owner] for pl in s.placements)
    h = unfold(s.graph)
    qs = s.graph.repetition_vector()
    for c in copies:
        assert qs[c.u] == qs[c.v] == q[c.owner]
        for n in (node_name(c.u, c.copy, qs[c.u]), node_name(c.v, c.copy, qs[c.v])):
            assert h.node(n).copy_index == c.copy
    # copy k of the owner sends its result to copy k of the replica; the
    # verdict edge back carries one initial token, so by the unfolding rule
    # copy k's verdict reaches copy k + 1 (mod 3) of the owner
    choice = {a: ps[0] for a, ps in s.applicable.items()}
    choice["DCT"] = "two_of_two_high_sil"
    replica = s.node_of("DCT", "two_of_two_high_sil", "channel_b")
    h = unfold(s.active_graph(choice))
    def pairs(src: str, dst: str) -> set[tuple[int, int]]:
        return {(h.node(e.src).copy_index, h.node(e.dst).copy_index) for e in h.edges
                if (h.node(e.src).parent, h.node(e.dst).parent) == (src, dst)}
    assert pairs("DCT", replica) == {(0, 0), (1, 1), (2, 2)}
    assert pairs(replica, "DCT") == {(0, 1), (1, 2), (2, 0)}
    assert [c.copy for c in copies if c.owner == "DCT"
            and choice["DCT"] in c.patterns] == [0, 1, 2]
