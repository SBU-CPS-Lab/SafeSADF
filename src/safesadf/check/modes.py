"""The checker's own composition of health scenarios and their exact timing.

Written from the rules of docs/design.md (sections "Health scenarios and the
fault hypothesis", "Fault units", "Loss reactions", "Takeover latency",
"Per-mode timing" and "Applications with scenarios"), sharing no code with
:mod:`safesadf.patterns.modes` or :mod:`safesadf.evaluate.timing`. Where an
independent formulation exists, it is used:

* The composition works on firing copies of the checker's own unfolding
  (:mod:`.structure`), per scenario graph of an application, not on nodes of
  a superposed graph.
* Groups of applications are the weakly connected components of the union
  of the binding-aware graphs of every scenario, not the applications that
  share a core slot.
* The period of a health mode is the maximum cycle mean over its whole
  region, any state of which may start, not the largest result of models
  that cover the region from one start state each.
* Every figure is exact (:mod:`.maxplus`).

Only the single-fault hypothesis is checked.
"""
from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from fractions import Fraction

from . import maxplus
from .inputs import OFF, ON, OWNER, OWNER_PLACEHOLDER, Pattern, Problem, ScenarioApp
from .structure import NO_PATTERN, Active, Patterns

SERVICES = ("nominal", "operational", "degraded", "fail_safe")
NOMINAL, TAKEOVER, POST = "nominal", "takeover", "post"
JOIN = "__"
OUT, END = "_out", "end"


class CompositionError(ValueError):
    """A pattern choice or binding that the composition cannot take."""


@dataclass(frozen=True)
class Combined:
    """A scenario of the design: health mode ``health`` (kind ``nominal``,
    ``takeover`` or ``post``, of fault unit ``unit``) with the scenario of
    every application that has scenarios (``app_scenarios``). ``firing``
    maps every firing copy (``app.copy``) to its WCET key, ``services`` every
    running application to its service, ``lost`` the applications that lose
    the output of the iteration of the fault."""
    name: str
    health: str
    kind: str
    unit: str | None
    app_scenarios: Mapping[str, str]
    firing: Mapping[str, str]
    services: Mapping[str, str]
    lost: frozenset[str] = frozenset()


@dataclass
class Composition:
    """The scenarios in product order, their state machine, the fault units
    (name -> members as (app, node)), the unfolded active graph of every
    (application, application scenario) and its output copies. ``roles``
    maps every node (app, node) of the chosen patterns to its actor, pattern
    (``None`` without a catalogue) and role; ``node_of`` every firing copy
    (``app.copy``) to its node. ``home`` is the binding before a fault,
    ``unit_of_slot`` the fault unit of every slot of a hardware unit,
    ``moving`` the copies that the loss of a unit must move
    (docs/design.md#recovery-bindings), and ``settled`` the slots that the
    design gives them; the checker fills it in. ``vital`` holds, for every
    application that declares safety-related outputs, the nodes that they
    depend on (docs/design.md#safety-related-outputs)."""
    scenarios: dict[str, Combined]
    transitions: dict[str, tuple[str, ...]]
    initial: str
    units: dict[str, frozenset[tuple[str, str]]]
    actives: dict[tuple[str, str | None], Active]
    outputs: dict[tuple[str, str | None], tuple[str, ...]]
    health_modes: list[str] = field(default_factory=list)
    roles: dict[tuple[str, str], tuple[str, str | None, str]] = field(default_factory=dict)
    node_of: dict[str, tuple[str, str]] = field(default_factory=dict)
    home: dict[str, int] = field(default_factory=dict)
    unit_of_slot: dict[int, str] = field(default_factory=dict)
    moving: dict[str, frozenset[str]] = field(default_factory=dict)
    settled: dict[str, dict[str, int]] = field(default_factory=dict)
    vital: dict[str, frozenset[tuple[str, str]]] = field(default_factory=dict)

    def counts(self, node: tuple[str, str]) -> bool:
        """Whether the application's output depends on a node."""
        return node[0] not in self.vital or node in self.vital[node[0]]

    def held(self, health: str, unit: str) -> frozenset[tuple[str, str]]:
        """The nodes that fire in a health mode and have a copy on ``unit`` in
        it: at home, unless the mode's own loss moved the copy."""
        here = self.in_mode(health)
        fires = {self.node_of[c] for sc in here for c in sc.firing}
        moved = self.settled.get(here[0].unit, {}) if here else {}
        if not moved:
            return self.units[unit] & fires
        return frozenset(n for c, n in self.node_of.items() if n in fires
                         and self.unit_of_slot.get(moved.get(c, self.home.get(c))) == unit)

    def awaited(self, unit: str) -> frozenset[tuple[str, str]]:
        """The nodes with a copy that some other loss moves to ``unit``."""
        return frozenset(self.node_of[c] for moved in self.settled.values()
                         for c, s in moved.items() if self.unit_of_slot.get(s) == unit)

    def in_mode(self, health: str) -> list[Combined]:
        return [c for c in self.scenarios.values() if c.health == health]

    def service(self, health: str, app: str) -> str | None:
        for c in self.in_mode(health):
            return c.services.get(app)
        return None


# ---------------------------------------------------------------------------
# Composition
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class _Actor:
    app: str
    name: str
    pattern: Pattern | None
    variant: str
    roles: Mapping[str, str]                   # role -> node name


def compose(problem: Problem, pats: Patterns, choice: Mapping[str, Mapping[str, tuple[str, str]]],
            binding: Mapping[str, int], others: Collection[int] = ()) -> Composition:
    """The health scenarios of a pattern choice (``app -> actor -> (pattern,
    variant)``) and a binding of firing copies (``app.copy -> slot``) under
    the single-fault hypothesis. ``others`` are slots that the design uses
    only after a loss: their cards or cores can fail too."""
    actives: dict[tuple[str, str | None], Active] = {}
    outputs: dict[tuple[str, str | None], tuple[str, ...]] = {}
    actors: list[_Actor] = []
    node_of: dict[str, tuple[str, str]] = {}            # app.copy -> (app, node)
    for app in problem.apps:
        for s, g in app.graphs:
            act = pats.active(app.name, {a.name: choice[app.name][a.name][0] for a in g.actors}, s)
            actives[(app.name, s)] = act
            for f in act.firings.values():
                node_of[f"{app.name}.{f.name}"] = (app.name, f.node.name)
        for a in app.actors:
            pid, variant = choice[app.name][a.name]
            pat = problem.pattern(pid) if problem.catalogue is not None else None
            if pat is not None and variant not in pat.variants:
                raise CompositionError(f"{app.name}.{a.name}: pattern {pid!r} has no variant "
                                       f"{variant!r}")
            roles = {OWNER: a.name}
            if pat is not None:
                roles.update({r: pats.node(app.name, a.name, pid, r) for r, _ in pat.components})
            actors.append(_Actor(app.name, a.name, pat, variant, roles))
    for (app, s), act in actives.items():
        g = dict(problem.app(app).graphs)[s]
        feeding = {c.src for c in g.channels if c.src != c.dst}
        out: list[str] = []
        declared = problem.safety.outputs.get(app)
        for a in g.actors:
            if (a.name in feeding) if declared is None else (a.name not in declared):
                continue
            pat = next(x.pattern for x in actors if x.app == app and x.name == a.name)
            node = a.name if pat is None or pat.output_from == OWNER else \
                pats.node(app, a.name, pat.id, pat.output_from)
            out.extend(f"{app}.{f.name}" for f in act.firings.values() if f.node.name == node)
        outputs[(app, s)] = tuple(out)
    vital = {app: _behind(app, actives, outputs, actors) for app in problem.safety.outputs}

    def firing(x: _Actor, mode: Mapping[str, str], s: str | None) -> dict[str, str]:
        act = actives[(x.app, s)]
        if x.name not in act.nodes:
            return {}
        owner_key = act.nodes[x.name].key
        out: dict[str, str] = {}
        for role, node in x.roles.items():
            state = mode.get(role, ON)
            if state == OFF:
                continue
            key = act.nodes[node].key if state == ON else \
                state.replace(OWNER_PLACEHOLDER, owner_key)
            for f in act.firings.values():
                if f.node.name == node:
                    out[f"{x.app}.{f.name}"] = key
        return out

    def scenarios_of(app: str) -> list[str | None]:
        return [s for (a, s) in actives if a == app]

    def nominal(x: _Actor) -> Mapping[str, str]:
        return x.pattern.variants[x.variant][0] if x.pattern is not None else {}

    # fault units of the binding
    slots = problem.platform.slots
    unit_of: dict[str, set[tuple[str, str]]] = {}
    order: dict[str, tuple] = {}
    for copy, slot in binding.items():
        if copy not in node_of or not 0 <= slot < len(slots):
            continue
        member = node_of[copy]
        if problem.safety.fault_unit == "fcr":
            name, key = f"f{slots[slot].card}", (slots[slot].card,)
        elif problem.safety.fault_unit == "core":
            name, key = f"s{slot}", (slot,)
        else:
            name = f"{member[0]}_{member[1]}"
            key = ([a.name for a in problem.apps].index(member[0]), name)
        unit_of.setdefault(name, set()).add(member)
        order[name] = key
    if problem.safety.fault_unit != "node":
        by_card = problem.safety.fault_unit == "fcr"
        names = {s.index: f"f{s.card}" if by_card else f"s{s.index}" for s in slots}
        for slot in others:
            if slot in names and names[slot] not in unit_of:
                unit_of[names[slot]] = set()
                order[names[slot]] = (slots[slot].card if by_card else slot,)
    else:
        names = {}
    units = {u: frozenset(unit_of[u]) for u in sorted(unit_of, key=lambda u: order[u])}

    # health modes: name -> (kind, unit, local modes, services, lost)
    healths: dict[str, tuple[str, str | None, dict, dict, frozenset[str]]] = {}
    healths[NOMINAL] = (NOMINAL, None, {(x.app, x.name): nominal(x) for x in actors},
                        {a.name: NOMINAL for a in problem.apps}, frozenset())
    following: dict[str, tuple[str, ...]] = {}
    firsts: list[str] = []
    moving: dict[str, frozenset[str]] = {}
    for u, members in units.items():
        reacting: dict[tuple[str, str], tuple[Mapping, Mapping, str, bool, bool]] = {}
        affected: set[str] = set()
        stopped: set[str] = set()
        leaving: set[str] = set()
        for x in actors:
            lost = frozenset(r for r, n in x.roles.items() if (x.app, n) in members)
            if not lost:
                continue
            affected.add(x.app)
            reactions = x.pattern.reactions_of(x.variant) if x.pattern is not None else ()
            match = next((r for r in reactions if r.lost == lost), None)
            if match is not None:
                out_role = x.pattern.output_from if x.pattern is not None else OWNER
                keeps = match.transition is None and out_role not in lost and all(
                    set(firing(x, match.post, s).items()) <= set(firing(x, nominal(x), s).items())
                    for s in scenarios_of(x.app))
                reacting[(x.app, x.name)] = (match.transition if match.transition is not None
                                             else match.post, match.post, match.outcome,
                                             match.transition is not None, keeps)
            elif problem.safety.loss_of(x.app, x.name) == "fail_safe":
                stopped.add(x.app)
            elif problem.safety.loss_of(x.app, x.name) == "recover":
                # what fires before the fault and lies on the unit continues
                # elsewhere, in the mode it was in
                mode0 = nominal(x)
                gone = {c for s in scenarios_of(x.app) for c in firing(x, mode0, s)
                        if names.get(binding.get(c)) == u}
                leaving |= gone
                reacting[(x.app, x.name)] = (mode0, mode0, "operational", bool(gone), not gone)
            else:
                off = {r: OFF for r in x.roles}
                reacting[(x.app, x.name)] = (off, off, "degraded", False, False)
        losing = {app for (app, name), r in reacting.items()
                  if not r[4] and (app not in vital or (app, name) in vital[app])}
        leaving = {c for c in leaving if node_of[c][0] not in stopped}
        if leaving:
            moving[u] = frozenset(leaving)

        def mode(phase: int) -> tuple[dict, dict]:
            local: dict[tuple[str, str], Mapping] = {}
            services: dict[str, str] = {}
            for app in problem.apps:
                if app.name in stopped:
                    continue
                mine = [x for x in actors if x.app == app.name]
                here = {(x.app, x.name): (reacting[(x.app, x.name)][phase]
                                          if (x.app, x.name) in reacting else nominal(x))
                        for x in mine}
                if not any(firing(x, here[(x.app, x.name)], s) for x in mine
                           for s in scenarios_of(app.name)):
                    continue
                local.update(here)
                rs = [reacting[(x.app, x.name)] for x in mine if (x.app, x.name) in reacting]
                if app.name not in affected:
                    services[app.name] = NOMINAL
                elif phase == 0 and any(r[3] for r in rs):
                    services[app.name] = TAKEOVER
                else:
                    services[app.name] = max((r[2] for r in rs), key=SERVICES.index)
            return local, services

        post_local, post_services = mode(1)
        if not post_services:
            continue
        post = f"{POST}_{u}"
        if any(r[3] for (app, _), r in reacting.items() if app in post_services):
            take_local, take_services = mode(0)
            take = f"{TAKEOVER}_{u}"
            healths[take] = (TAKEOVER, u, take_local, take_services,
                             frozenset(losing & set(take_services)))
            following[take] = (post,)
            firsts.append(take)
        else:
            firsts.append(post)
        healths[post] = (POST, u, post_local, post_services,
                         frozenset(losing & set(post_services)))
        following[post] = (post,)
    following[NOMINAL] = (NOMINAL, *firsts)

    # product with the state machines of the applications with scenarios
    machines = [(a.name, a.machine) for a in problem.apps if isinstance(a, ScenarioApp)]

    def name(h: str, combo: tuple[str, ...]) -> str:
        return JOIN.join((h, *combo))

    start = (NOMINAL, tuple(m[1] for _, m in machines))
    seen = {start}
    queue = [start]
    transitions: dict[str, tuple[str, ...]] = {}
    while queue:
        h, combo = queue.pop(0)
        nexts: list[tuple[str, tuple[str, ...]]] = [(h2, ()) for h2 in following[h]]
        for (_, (succ, _)), s in zip(machines, combo):
            nexts = [(h2, c + (s2,)) for h2, c in nexts for s2 in succ[s]]
        transitions[name(h, combo)] = tuple(dict.fromkeys(name(*n) for n in nexts))
        for n in nexts:
            if n not in seen:
                seen.add(n)
                queue.append(n)
    rank = {h: i for i, h in enumerate(healths)}
    scenarios: dict[str, Combined] = {}
    for h, combo in sorted(seen, key=lambda st: (rank[st[0]], st[1])):
        kind, unit, local, services, lost = healths[h]
        chosen = {app: s for (app, _), s in zip(machines, combo)}
        fires: dict[str, str] = {}
        for x in actors:
            if x.app in services:
                fires.update(firing(x, local[(x.app, x.name)], chosen.get(x.app)))
        scenarios[name(h, combo)] = Combined(name(h, combo), h, kind, unit, chosen, fires,
                                             services, lost)
    roles = {(x.app, node): (x.name, x.pattern.id if x.pattern is not None else None, role)
             for x in actors for role, node in x.roles.items()}
    return Composition(scenarios, transitions, name(*start), units, actives, outputs,
                       [h for h in healths if any(c.health == h for c in scenarios.values())],
                       roles, node_of, dict(binding), names, moving, vital=vital)


def _behind(app: str, actives: Mapping[tuple[str, str | None], Active],
            outputs: Mapping[tuple[str, str | None], Sequence[str]],
            actors: Sequence[_Actor]) -> frozenset[tuple[str, str]]:
    """The nodes that the declared outputs of an application depend on: the
    firing copies are traced backwards from the output copies through the
    unfolded graphs of all its scenarios, and a copy of one role brings in
    all roles of its actor."""
    here = {s: act for (a, s), act in actives.items() if a == app}
    sources: dict[str, set[str]] = {}
    copies: dict[str, set[str]] = {}                        # node -> its copies
    for act in here.values():
        for e in act.edges:
            sources.setdefault(e.dst, set()).add(e.src)
        for f in act.firings.values():
            copies.setdefault(f.node.name, set()).add(f.name)
    node_of = {c: n for n, cs in copies.items() for c in cs}
    together = {n: x for x in actors if x.app == app for n in x.roles.values()}
    seen: set[str] = set()
    ahead = {c.split(".", 1)[1] for s in here for c in outputs[(app, s)]}
    while ahead:
        seen |= ahead
        nodes = {n for c in ahead for n in together[node_of[c]].roles.values()}
        ahead = {c for n in nodes for c in copies.get(n, ())} \
            | {src for c in ahead for src in sources.get(c, ())}
        ahead -= seen
    return frozenset((app, node_of[c]) for c in seen)


# ---------------------------------------------------------------------------
# Exact timing
# ---------------------------------------------------------------------------
@dataclass
class Group:
    """Applications whose copies are connected through data or static
    orders in some scenario, and their exact model (plain data of
    :mod:`.maxplus`) with its live states. ``exact`` is the same model read
    once, so that every figure of the group uses the same matrices, and
    ``observed`` keeps what the latencies of an application share."""
    apps: list[str]
    copies: set[str]
    model: dict
    load: dict[str, dict[int, int]]
    exact: maxplus.Model
    observed: dict[str, Observed] = field(default_factory=dict)


@dataclass
class Observed:
    """The model of a group with the outputs of one application observed, and
    the figures that do not depend on the lost unit: the reference period
    and the latency without a fault."""
    exact: maxplus.Model
    lost: list[str]                     # the nominal scenarios without output
    reference: Fraction
    at_nominal: Fraction


def groups(problem: Problem, comp: Composition, orders: Mapping[str, Mapping[int, Sequence[str]]],
           times: Mapping[str, Mapping[str, int]]) -> list[Group]:
    """The groups of a design and their models: per scenario of the group,
    the firing copies with their times, the data edges between firing copies
    with tokens named after their channel, the static orders closed by a
    token per core, and every token of another scenario of the group parked
    on a zero-time self-loop. The state machine is the composition's,
    restricted to the group's scenarios, without states from which no
    infinite sequence stays among them."""
    edges: dict[str, list[tuple[str, str, list[str]]]] = {}
    for sc in comp.scenarios.values():
        here: list[tuple[str, str, list[str]]] = []
        for app in sc.services:
            act = comp.actives[(app, sc.app_scenarios.get(app))]
            for e in act.edges:
                u, v = f"{app}.{e.src}", f"{app}.{e.dst}"
                if u in sc.firing and v in sc.firing:
                    here.append((u, v, [f"{app}.{e.name}#{k}" for k in range(e.tokens)]))
        edges[sc.name] = here

    parent: dict[str, str] = {}

    def find(x: str) -> str:
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for sc in comp.scenarios.values():
        for c in sc.firing:
            find(c)
        for u, v, _ in edges[sc.name]:
            parent[find(u)] = find(v)
        for order in orders.get(sc.name, {}).values():
            for u, v in zip(order, order[1:]):
                parent[find(u)] = find(v)
    app_names = [a.name for a in problem.apps]
    members: dict[str, set[str]] = {}
    for c in parent:
        members.setdefault(find(c), set()).add(c)
    out = []
    for copies in sorted(members.values(),
                         key=lambda m: min(app_names.index(c.rpartition(".")[0]) for c in m)):
        apps = [a for a in app_names if any(c.rpartition(".")[0] == a for c in copies)]
        scen: dict[str, dict] = {}
        load: dict[str, dict[int, int]] = {}
        for sc in comp.scenarios.values():
            actors = {c: times[sc.name][c] for c in sc.firing if c in copies}
            if not actors:
                continue
            channels = [{"src": u, "dst": v, "tokens": t} for u, v, t in edges[sc.name]
                        if u in copies]
            load[sc.name] = {}
            for slot, order in sorted(orders.get(sc.name, {}).items()):
                if not order or order[0] not in copies:
                    continue
                channels.extend({"src": u, "dst": v} for u, v in zip(order, order[1:]))
                channels.append({"src": order[-1], "dst": order[0], "tokens": [f"core{slot}"]})
                load[sc.name][slot] = sum(times[sc.name][c] for c in order)
            scen[sc.name] = {"actors": actors, "channels": channels}
        tokens = {t for s in scen.values() for c in s["channels"] for t in c.get("tokens", ())}
        for s in scen.values():
            have = {t for c in s["channels"] for t in c.get("tokens", ())}
            for t in sorted(tokens - have):
                s["actors"][f"park:{t}"] = 0
                s["channels"].append({"src": f"park:{t}", "dst": f"park:{t}", "tokens": [t]})
        live = _live(set(scen), comp.transitions)
        states = {q: {"scenario": q, "next": [d for d in comp.transitions[q] if d in live]}
                  for q in comp.scenarios if q in live}
        if comp.initial not in states:
            raise CompositionError(f"no infinite scenario sequence of applications {apps} starts "
                                   f"in {comp.initial!r}")
        model = {"scenarios": {q: scen[q] for q in states}, "states": states,
                 "initial": comp.initial}
        out.append(Group(apps, copies, model, load, maxplus.Model(model)))
    return out


def _live(present: set[str], transitions: Mapping[str, Sequence[str]]) -> set[str]:
    live = set(present)
    while True:
        dead = {q for q in live if not any(d in live for d in transitions[q])}
        if not dead:
            return live
        live -= dead


def mode_period(group: Group, names: Sequence[str]) -> Fraction:
    """The period of a health mode whose scenarios in the group are
    ``names``: a single scenario's own period; else the worst long-run period
    over every infinite sequence within the region, from any of its states;
    for a region without an infinite sequence (a takeover), the largest
    period of its scenarios."""
    if len(names) == 1:
        return maxplus.period(group.exact, names[0])
    trans = {q: [d for d in group.model["states"][q]["next"] if d in names] for q in names}
    live = _live(set(names), trans)
    if not live:
        return max(maxplus.period(group.exact, n) for n in names)
    return maxplus.region_period(group.exact, {q: [d for d in trans[q] if d in live]
                                               for q in names if q in live})


def reference(group: Group, nominal: Sequence[str]) -> Fraction:
    """The reference period of the latency: the nominal scenarios of the
    group in any order."""
    if len(nominal) == 1:
        return maxplus.period(group.exact, nominal[0])
    return maxplus.region_period(group.exact, {q: nominal for q in nominal})


def _observe(group: Group, app: str, outs: Mapping[str, Sequence[str]],
             nominal: Sequence[str]) -> Observed:
    """The group's model with a zero-time actor that collects the outputs
    ``outs`` of ``app`` per scenario, the nominal scenarios without it (the
    outputs that a fault makes wrong), and a final scenario that takes no
    time."""
    model = group.model
    scen: dict[str, dict] = {}
    for q, s in model["scenarios"].items():
        fired = outs.get(q, [])
        scen[q] = {"actors": {**s["actors"], **({OUT: 0} if fired else {})},
                   "channels": s["channels"] + [{"src": c, "dst": OUT} for c in fired]}
    lost = []
    for q in nominal:
        lq = "lost" + q[len(NOMINAL):]
        scen[lq] = model["scenarios"][q]
        lost.append(lq)
    first = model["scenarios"][nominal[0]]
    scen[END] = {"actors": {a: 0 for a in first["actors"]}, "channels": first["channels"]}
    every = list(scen)
    exact = maxplus.Model({"scenarios": scen, "initial": nominal[0],
                           "states": {q: {"scenario": q, "next": every} for q in every}})
    mu = reference(group, nominal)
    return Observed(exact, lost, mu, maxplus.latency(
        exact, {"repeat": None, "then": [], "forever": nominal}, mu, OUT))


def latency(comp: Composition, group: Group, app: str, unit: str
            ) -> tuple[Fraction, Fraction, Fraction, Fraction, bool] | None:
    """The takeover latency of ``app`` on the loss of ``unit``
    (docs/design.md#takeover-latency): ``(value, mu, nominal, fault, lost)``
    with ``value = mu + fault - nominal``; ``None`` when the application does
    not run after the loss or has no output there."""
    model = group.model
    present = set(model["scenarios"])

    def names(h: str) -> list[str]:
        return [c.name for c in comp.in_mode(h) if c.name in present]

    post = names(f"{POST}_{unit}")
    if not post or comp.service(f"{POST}_{unit}", app) is None:
        return None
    outs = {q: [c for c in comp.outputs[(app, sc.app_scenarios.get(app))]
                if c in model["scenarios"][q]["actors"]]
            for q, sc in comp.scenarios.items() if q in present and app in sc.services}
    if not any(outs.get(q) for q in post):
        return None
    nominal = names(NOMINAL)
    if app not in group.observed:
        group.observed[app] = _observe(group, app, outs, nominal)
    seen = group.observed[app]
    mu, at_nominal = seen.reference, seen.at_nominal
    lost = app in comp.in_mode(f"{POST}_{unit}")[0].lost
    then = ([seen.lost] if lost else []) + \
        ([names(f"{TAKEOVER}_{unit}")] if names(f"{TAKEOVER}_{unit}") else []) + [post]
    at_fault = maxplus.latency(seen.exact, {"repeat": nominal, "then": then, "forever": END},
                               mu, OUT)
    return mu + at_fault - at_nominal, mu, at_nominal, at_fault, lost
