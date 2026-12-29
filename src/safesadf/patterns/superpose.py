"""Guarded superposition of the pattern catalogue on the application graphs.

Derived from SafeDSE (``tools/patterns.py``: ``slot_layout``, ``expand`` and
its applicability, placement and explicit-voter rerouting steps; the pairwise
placement expansion of ``tools/build_dzn.py``; BSD-3-Clause, see NOTICE).

Topology is a parameter, selection is a variable: every component of every
admissible pattern of an actor is instantiated once, in a *component slot*,
and every added node and channel carries a guard that says under which
pattern choices it exists (docs/design.md#guarded-superposition). The search
then needs one pattern gene per actor and a genome of fixed length.

Patterns are applied at SDF level. A component mirrors its owner's rates, so
the superposed graph has the same repetition vector extended by the owner's
count for each slot, and unfolding it to HSDF needs no new balance equations.
Placement relations are therefore read pairwise across firing copies: copy k
of a component with copy k of its partner (:meth:`AppSuperposition.copy_placements`).

Differences from SafeDSE:

- placeability is decided exactly, per actor and pattern, by searching for a
  placement of the pattern's roles on the platform that meets the placement
  relations, the SIL limits of the core types and the WCET table; a pattern
  that cannot be placed is dropped as a candidate for that actor, and only an
  actor left with none is an error (docs/design.md#admissible-patterns);
- component slots and pattern channels get identifier names
  (docs/design.md#names-of-pattern-components);
- a rerouted output channel is created per voter *node*, not per voter role
  name, so two explicit-voter patterns whose voters sit in different slots do
  not share one rerouted channel;
- guards are conjunctions of (actor, pattern set) terms, which covers
  SafeDSE's second guard of rerouted fan-out channels without a special case.
"""
from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType

from safesadf.model.catalogue import OWNER, Catalogue, Pattern, faults_of
from safesadf.model.errors import InputError
from safesadf.model.fsmsadf_input import ScenarioApplication
from safesadf.model.platform import Slot
from safesadf.model.problem import Problem
from safesadf.model.sdf import SdfActor, SdfChannel, SdfGraph


# ---------------------------------------------------------------------------
# Guards
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Guard:
    """A conjunction of terms ``(actor, patterns)``: the term holds when the
    actor's chosen pattern is one of ``patterns``. No terms: always holds."""
    terms: tuple[tuple[str, frozenset[str]], ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "terms", tuple(sorted(
            ((a, frozenset(ps)) for a, ps in self.terms), key=lambda t: (t[0], sorted(t[1])))))

    @property
    def always(self) -> bool:
        return not self.terms

    def holds(self, choice: Mapping[str, str]) -> bool:
        return all(choice[a] in ps for a, ps in self.terms)

    def conjoin(self, actor: str, patterns: Iterable[str]) -> Guard:
        return Guard(self.terms + ((actor, frozenset(patterns)),))

    @property
    def actors(self) -> tuple[str, ...]:
        return tuple(a for a, _ in self.terms)


@dataclass(frozen=True)
class ComponentSlot:
    """A node of the superposed graph that patterns of ``owner`` share.

    ``index`` numbers the owner's slots; ``wcet_type`` is the record's type
    with ``<owner>`` still in it, ``wcet_key`` the resolved key of the WCET
    table; ``roles`` maps each pattern that uses the slot to the role it
    gives it. The slot fires exactly when the owner's pattern is one of
    ``patterns``.
    """
    name: str
    owner: str
    index: int
    wcet_type: str
    wcet_key: str
    roles: Mapping[str, str]

    def __post_init__(self) -> None:
        object.__setattr__(self, "roles", MappingProxyType(dict(self.roles)))

    @property
    def patterns(self) -> frozenset[str]:
        return frozenset(self.roles)


@dataclass(frozen=True)
class PlacementPair:
    """Nodes ``u`` and ``v`` must satisfy ``relation`` when ``owner`` takes
    one of ``patterns``. At SDF level; see :class:`CopyPlacement`."""
    u: str
    v: str
    relation: str
    owner: str
    patterns: frozenset[str]


@dataclass(frozen=True)
class CopyPlacement:
    """A placement relation between firing copy ``copy`` of ``u`` and the copy
    of ``v`` with the same index."""
    u: str
    v: str
    copy: int
    relation: str
    owner: str
    patterns: frozenset[str]


# ---------------------------------------------------------------------------
# The result
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class AppSuperposition:
    """The superposition of one application.

    ``graph`` holds the application's actors, every component slot and every
    channel; ``channel_guards`` holds the guard of each channel that does not
    always exist (an application channel is unguarded unless an explicit voter
    reroutes it). ``applicable`` lists each actor's admissible patterns in
    catalogue order.
    """
    base: SdfGraph
    graph: SdfGraph
    applicable: Mapping[str, tuple[str, ...]]
    slots: Mapping[str, ComponentSlot]
    channel_guards: Mapping[str, Guard]
    placements: tuple[PlacementPair, ...]
    role_nodes: Mapping[tuple[str, str, str], str]
    notes: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        for name in ("applicable", "slots", "channel_guards", "role_nodes"):
            object.__setattr__(self, name, MappingProxyType(dict(getattr(self, name))))
        object.__setattr__(self, "placements", tuple(self.placements))
        object.__setattr__(self, "notes", tuple(self.notes))

    @property
    def name(self) -> str:
        return self.base.name

    def owner(self, node: str) -> str:
        """The application actor a node belongs to: itself for an actor."""
        slot = self.slots.get(node)
        return slot.owner if slot is not None else node

    def node_of(self, actor: str, pattern: str, role: str) -> str:
        """The node that plays ``role`` when ``actor`` takes ``pattern``."""
        if role == OWNER:
            return actor
        return self.role_nodes[(actor, pattern, role)]

    def guard(self, channel: str) -> Guard:
        return self.channel_guards.get(channel, Guard())

    def check_choice(self, choice: Mapping[str, str]) -> None:
        """Raise :class:`ValueError` unless ``choice`` gives every actor one of
        its admissible patterns."""
        missing = [a for a in self.applicable if a not in choice]
        if missing:
            raise ValueError(f"application {self.name!r}: no pattern chosen for {missing}")
        for a, p in choice.items():
            if a not in self.applicable:
                raise ValueError(f"application {self.name!r} has no actor {a!r}")
            if p not in self.applicable[a]:
                raise ValueError(f"{self.name}.{a}: pattern {p!r} is not admissible; "
                                 f"admissible: {list(self.applicable[a])}")

    def node_active(self, node: str, choice: Mapping[str, str]) -> bool:
        slot = self.slots.get(node)
        return slot is None or choice[slot.owner] in slot.roles

    def active_graph(self, choice: Mapping[str, str]) -> SdfGraph:
        """The graph of one pattern choice: the actors, the slots whose
        guard holds and the channels whose guard holds."""
        self.check_choice(choice)
        actors = tuple(a for a in self.graph.actors if self.node_active(a.name, choice))
        channels = tuple(c for c in self.graph.channels if self.guard(c.name).holds(choice))
        return SdfGraph(self.graph.name, actors, channels)

    def active_placements(self, choice: Mapping[str, str]) -> tuple[PlacementPair, ...]:
        self.check_choice(choice)
        return tuple(p for p in self.placements if choice[p.owner] in p.patterns)

    def copy_placements(self) -> tuple[CopyPlacement, ...]:
        """The placement relations expanded pairwise over firing copies: copy
        k of one member with copy k of the other, for k below the owner's
        repetition count (docs/design.md#guarded-superposition)."""
        q = self.base.repetition_vector()
        return tuple(CopyPlacement(p.u, p.v, k, p.relation, p.owner, p.patterns)
                     for p in self.placements for k in range(q[p.owner]))


@dataclass(frozen=True)
class Superposition:
    """The superposition of every application of a problem.

    ``applications`` holds the SDF applications; ``scenario_apps`` maps every
    application with scenarios to the superposition of each scenario's graph
    (:meth:`scenario`). Every graph of such an application is superposed with
    the patterns admissible in all its graphs that contain the actor, so a
    node has the same name in every scenario
    (docs/design.md#applications-with-scenarios).
    """
    catalogue: Catalogue
    faults: frozenset[str]
    applications: tuple[AppSuperposition, ...]
    scenario_apps: Mapping[str, Mapping[str, AppSuperposition]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "applications", tuple(self.applications))
        object.__setattr__(self, "scenario_apps", MappingProxyType(
            {a: MappingProxyType(dict(s)) for a, s in self.scenario_apps.items()}))

    def application(self, name: str) -> AppSuperposition:
        for a in self.applications:
            if a.name == name:
                return a
        if name in self.scenario_apps:
            raise KeyError(f"application {name!r} has scenarios: use scenario({name!r}, "
                           f"<scenario>)")
        raise KeyError(f"no application {name!r}; have {[a.name for a in self.applications]}")

    def scenario(self, app: str, scenario: str | None) -> AppSuperposition:
        """The superposition of the graph of ``app`` in ``scenario``
        (``None``: the SDF application's only graph)."""
        if scenario is None:
            return self.application(app)
        try:
            return self.scenario_apps[app][scenario]
        except KeyError:
            raise KeyError(f"no scenario {scenario!r} of an application {app!r} with "
                           f"scenarios") from None

    @property
    def notes(self) -> tuple[str, ...]:
        found = [n for a in self.applications for n in a.notes]
        found += [n for graphs in self.scenario_apps.values() for a in graphs.values()
                  for n in a.notes]
        return tuple(dict.fromkeys(found))


# ---------------------------------------------------------------------------
# Admissibility
# ---------------------------------------------------------------------------
def relation_holds(relation: str, a: Slot, b: Slot) -> bool:
    """Whether two nodes on slots ``a`` and ``b`` meet a placement relation:
    ``SAME`` one slot, ``DIFFERENT`` different slots, ``DIFFERENT_FCR``
    different fault containment regions, ``DIVERSE`` different core types."""
    if relation == "SAME":
        return a.index == b.index
    if relation == "DIFFERENT":
        return a.index != b.index
    if relation == "DIFFERENT_FCR":
        return a.fcr != b.fcr
    if relation == "DIVERSE":
        return a.core_type.model != b.core_type.model
    raise ValueError(f"unknown placement relation {relation!r}")


def role_keys(problem: Problem, app: str, actor: str, pattern: Pattern,
              scenario: str | None = None) -> dict[str, str]:
    """The WCET-table key of every role of a pattern applied to an actor (in
    a scenario of an application with scenarios)."""
    owner_key = problem.wcet_key(app, actor, scenario)
    return {OWNER: owner_key, **{c.role: c.wcet_key(owner_key) for c in pattern.components}}


def mode_keys(problem: Problem, app: str, actor: str, pattern: Pattern, variant: str,
              scenario: str | None = None) -> dict[str, frozenset[str]]:
    """The WCET-table keys that every role of a pattern may fire with in some
    mode of ``variant`` (its nominal mode, and the takeover and post-fault
    modes of its reactions), its own key included. A core that hosts the role
    needs an entry for each of them (docs/design.md#variants-of-a-pattern)."""
    keys = {r: {k} for r, k in role_keys(problem, app, actor, pattern, scenario).items()}
    owner_key = problem.wcet_key(app, actor, scenario)
    modes = [pattern.variant(variant).nominal]
    for r in pattern.reactions_of(variant):
        modes += [r.post] if r.transition is None else [r.transition, r.post]
    for mode in modes:
        for role, state in mode.states.items():
            key = state.wcet_key(owner_key)
            if key is not None:
                keys[role].add(key)
    return {r: frozenset(k) for r, k in keys.items()}


def placement_obstacle(problem: Problem, app: str, actor: str, pattern: Pattern,
                       faults: frozenset[str], scenario: str | Collection[str] | None = None,
                       variant: str | None = None) -> str | None:
    """Why the pattern cannot be placed for this actor on the platform, or
    ``None`` when it can. With ``variant``, a role's core needs an entry for
    every key of :func:`mode_keys`, in one mode; without it, for the role's
    own key. With a collection of scenarios of the application, one placement
    must serve them all, because they share the binding: a role's core needs
    an entry for its keys in each of them.

    Every role must go to a core slot whose type can be certified to the
    actor's required SIL and has a WCET entry for the role's key in some mode,
    and the placement relations that apply under ``faults`` must hold
    pairwise: ``SAME`` one slot, ``DIFFERENT`` different slots,
    ``DIFFERENT_FCR`` different fault containment regions, ``DIVERSE``
    different core types. Every role carries the actor's SIL, as in SafeDSE
    (docs/design.md#admissible-patterns). Cores may be shared with other
    actors, so each actor is decided on its own.

    The search is exhaustive up to symmetry: slots of one core type in one
    used card are interchangeable, and so are cards of one template that are
    not used yet.
    """
    need = problem.required_sil(app, actor)
    keys: dict[str, frozenset[str]] = {r: frozenset() for r in pattern.roles}
    for s in (scenario,) if scenario is None or isinstance(scenario, str) else scenario:
        if variant is None:
            found = {r: frozenset((k,))
                     for r, k in role_keys(problem, app, actor, pattern, s).items()}
        else:
            found = mode_keys(problem, app, actor, pattern, variant, s)
        keys = {r: keys[r] | found[r] for r in keys}
    wcet = problem.wcet
    slots = problem.platform.slots

    def hosts(slot: Slot, wanted: frozenset[str]) -> bool:
        ct = slot.core_type
        return ct.max_sil >= need and any(
            all(wcet.get(k, ct.model, m.name) is not None for k in wanted) for m in ct.modes)

    roles = list(pattern.roles)
    candidates = {r: [s for s in slots if hosts(s, keys[r])] for r in roles}
    for r in roles:
        if not candidates[r]:
            named = ", ".join(map(repr, sorted(keys[r])))
            return (f"no core type can host role {r!r} (WCET key {named}) at SIL {need}: "
                    f"none is certifiable to SIL {need} with a WCET entry for that key")
    pairs: list[tuple[str, str, str]] = []
    for pl in pattern.placements(faults):
        for i, x in enumerate(pl.members):
            for y in pl.members[i + 1:]:
                pairs.append((x, y, pl.relation))
    fcr_template = {f.index: f.template for f in problem.platform.fcrs}

    placed: dict[str, Slot] = {}

    def search(i: int) -> bool:
        if i == len(roles):
            return True
        role = roles[i]
        used_slots = {s.index for s in placed.values()}
        used_fcrs = {s.fcr for s in placed.values()}
        tried: set[tuple] = set()
        for s in candidates[role]:
            sig = (s.core_type.model,
                   s.index if s.index in used_slots else None,
                   s.fcr if s.fcr in used_fcrs else ("new", fcr_template[s.fcr]))
            if sig in tried:
                continue
            tried.add(sig)
            if all(relation_holds(rel, s, placed[y]) if x == role
                   else relation_holds(rel, placed[x], s)
                   for x, y, rel in pairs
                   if (x == role and y in placed) or (y == role and x in placed)):
                placed[role] = s
                if search(i + 1):
                    return True
                del placed[role]
        return False

    if search(0):
        return None
    relations = sorted({f"{rel} {x}/{y}" for x, y, rel in pairs})
    return (f"no placement of roles {roles} on platform {problem.platform.name!r} meets "
            f"{relations or 'the SIL and WCET limits'} with every role at SIL {need}")


def admissible(problem: Problem, catalogue: Catalogue, app: str, actor: str,
               scenario: str | None = None) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """The patterns that may protect an actor, in catalogue order, and a note
    per pattern excluded only because it cannot be placed.

    A pattern is admissible when it achieves the actor's required SIL, covers
    every fault class of the fault model, and can be placed on the platform
    (:func:`placement_obstacle`). Raises :class:`InputError` when no pattern
    is admissible.
    """
    need = problem.required_sil(app, actor)
    faults = faults_of(problem.safety.fault_model)
    chosen: list[str] = []
    dropped: list[str] = []
    for p in catalogue.patterns:
        if not p.admits(need, faults):
            continue
        why = placement_obstacle(problem, app, actor, p, faults, scenario)
        if why is None:
            chosen.append(p.id)
        else:
            dropped.append(f"{p.id} ({why})")
    if not chosen:
        reachable = sorted({s for p in catalogue.patterns
                            if faults <= set(p.covers_faults) for s in p.achieves_sil})
        raise InputError(
            f"actor {app}.{actor} requires SIL {need} under fault model "
            f"{problem.safety.fault_model!r}, but no pattern of {catalogue.path} both achieves "
            f"it and can be placed on platform {problem.platform.name!r}. "
            + (f"Excluded as unplaceable: {'; '.join(dropped)}. " if dropped else "")
            + f"SILs reachable under this fault model: {reachable}. Add a pattern, relax "
              f"the requirement or select another fault model.")
    notes = tuple(f"actor {app}.{actor}: pattern excluded as unplaceable: {d}" for d in dropped)
    return tuple(chosen), notes


# ---------------------------------------------------------------------------
# Slots and superposition
# ---------------------------------------------------------------------------
def slot_layout(patterns: Sequence[Pattern]) -> tuple[list[str], list[list[int]]]:
    """Assign the components of an actor's admissible patterns to slots.

    Returns the ``wcet_type`` of every slot and, per pattern, the slot of each
    of its components in component order. A slot is shared only by components
    with the same ``wcet_type``, first fit, so a checker is never priced as a
    full replica and a voter never shares a slot with the replicas it votes on.
    An actor gets, per WCET type, as many slots as its most demanding pattern
    needs of that type.
    """
    types: list[str] = []
    layout: list[list[int]] = []
    for p in patterns:
        used: set[int] = set()
        ks: list[int] = []
        for c in p.components:
            k = next((s for s, t in enumerate(types) if t == c.wcet_type and s not in used), None)
            if k is None:
                k = len(types)
                types.append(c.wcet_type)
            used.add(k)
            ks.append(k)
        layout.append(ks)
    return types, layout


def slot_name(actor: str, index: int) -> str:
    """The node name of an actor's component slot ``index``."""
    return f"{actor}_c{index}"


def superpose(problem: Problem, catalogue: Catalogue | None = None) -> Superposition:
    """Superpose the catalogue (by default the problem's) on every application.

    Raises :class:`InputError` when the problem has no catalogue, when an
    actor has no admissible pattern, and when a generated name collides with
    a name of the application.
    """
    cat = catalogue if catalogue is not None else problem.catalogue
    if cat is None:
        raise InputError("the problem names no pattern catalogue; add the key 'patterns' to "
                         "the problem file")
    faults = faults_of(problem.safety.fault_model)
    plain: list[AppSuperposition] = []
    with_scenarios: dict[str, dict[str, AppSuperposition]] = {}
    for app in problem.applications:
        if isinstance(app, ScenarioApplication):
            common, notes = _common_admissible(problem, cat, app)
            with_scenarios[app.name] = {
                s: _superpose_app(problem, cat, faults, g, s,
                                  {a.name: common[a.name] for a in g.actors}, notes)
                for s, g in app.graphs.items()}
        else:
            plain.append(_superpose_app(problem, cat, faults, app))
    return Superposition(cat, faults, tuple(plain), with_scenarios)


def _common_admissible(problem: Problem, cat: Catalogue, app: ScenarioApplication
                       ) -> tuple[dict[str, tuple[str, ...]], tuple[str, ...]]:
    """Per actor of an application with scenarios, the patterns admissible in
    every scenario whose graph contains it, in catalogue order."""
    found: dict[str, list[set[str]]] = {}
    notes: list[str] = []
    for s, g in app.graphs.items():
        for a in g.actors:
            ids, why = admissible(problem, cat, app.name, a.name, s)
            found.setdefault(a.name, []).append(set(ids))
            notes.extend(f"{n} (scenario {s})" for n in why)
    common: dict[str, tuple[str, ...]] = {}
    for actor, sets in found.items():
        both = set.intersection(*sets)
        common[actor] = tuple(p.id for p in cat.patterns if p.id in both)
        if not common[actor]:
            raise InputError(f"actor {app.name}.{actor}: no pattern is admissible in every "
                             f"scenario that contains it (admissible per scenario: "
                             f"{[sorted(x) for x in sets]})")
    return common, tuple(notes)


def _superpose_app(problem: Problem, cat: Catalogue, faults: frozenset[str],
                   g: SdfGraph, scenario: str | None = None,
                   given: Mapping[str, tuple[str, ...]] | None = None,
                   given_notes: Sequence[str] = ()) -> AppSuperposition:
    """The superposition of one graph: an SDF application's, or the graph of
    ``scenario`` of an application with scenarios, whose admissible patterns
    are ``given``."""
    notes: list[str] = list(given_notes)
    applicable: dict[str, tuple[str, ...]] = {}
    for a in g.actors:
        if given is not None:
            applicable[a.name] = given[a.name]
            continue
        ids, why = admissible(problem, cat, g.name, a.name)
        applicable[a.name] = ids
        notes.extend(why)

    taken = set(g.actor_names) | {c.name for c in g.channels}

    def fresh(name: str, what: str) -> str:
        if name in taken or "__" in name:
            raise InputError(f"application {g.name!r}: the generated {what} name {name!r} "
                             + ("collides with a name of the application" if name in taken
                                else "contains '__', which is reserved")
                             + "; rename the actor or channel it is derived from")
        taken.add(name)
        return name

    # ---- component slots -----------------------------------------------
    actors = list(g.actors)
    slots: dict[str, ComponentSlot] = {}
    role_nodes: dict[tuple[str, str, str], str] = {}
    for a in g.actors:
        pats = [cat.pattern(pid) for pid in applicable[a.name]]
        types, layout = slot_layout(pats)
        owner_key = problem.wcet_key(g.name, a.name, scenario)
        roles_of_slot: list[dict[str, str]] = [{} for _ in types]
        for p, ks in zip(pats, layout):
            for c, k in zip(p.components, ks):
                roles_of_slot[k][p.id] = c.role
        for k, wt in enumerate(types):
            name = fresh(slot_name(a.name, k), "component slot")
            key = wt.replace("<owner>", owner_key)
            slots[name] = ComponentSlot(name, a.name, k, wt, key, roles_of_slot[k])
            actors.append(SdfActor(name, key, a.exec_time, a.state_size))
            for pid, role in roles_of_slot[k].items():
                role_nodes[(a.name, pid, role)] = name

    def node(actor: str, pid: str, role: str) -> str:
        return actor if role == OWNER else role_nodes[(actor, pid, role)]

    # ---- pattern edges, input fan-out, placement -------------------------
    channels: list[SdfChannel] = list(g.channels)
    guards: dict[str, Guard] = {}
    placements: list[PlacementPair] = []
    for a in g.actors:
        for pid in applicable[a.name]:
            p = cat.pattern(pid)
            guard = Guard(((a.name, frozenset((pid,))),))
            for i, e in enumerate(p.edges):
                name = fresh(f"{a.name}_{pid}_e{i}", "pattern channel")
                channels.append(SdfChannel(name, node(a.name, pid, e.src),
                                           node(a.name, pid, e.dst), 1, 1, e.tokens))
                guards[name] = guard
            # a role in input_fanout also consumes the owner's inputs: every
            # channel into the owner is copied to it at the same rates
            for role in p.input_fanout:
                target = node(a.name, pid, role)
                for ch in g.channels:
                    if ch.dst == a.name:
                        name = fresh(f"{a.name}_{pid}_in_{ch.name}_{role}", "fan-out channel")
                        channels.append(SdfChannel(name, ch.src, target, ch.prod, ch.cons,
                                                   ch.initial_tokens, ch.token_size))
                        guards[name] = guard
            for pl in p.placements(faults):
                ms = pl.members
                for x in range(len(ms)):
                    for y in range(x + 1, len(ms)):
                        placements.append(PlacementPair(
                            node(a.name, pid, ms[x]), node(a.name, pid, ms[y]),
                            pl.relation, a.name, frozenset((pid,))))

    # ---- output rerouting for explicit voters ---------------------------
    # With a folded voter the owner produces the pattern's output, so the
    # channels leaving it stand. With an explicit voter the voter produces it:
    # every channel leaving the owner is copied to leave the voter instead,
    # guarded by the patterns that use that voter, and the original survives
    # only under the owner's folded-voter patterns. Leaving the original in
    # place would let the output bypass the voter. The pattern's own edges
    # out of the owner (owner -> voter) are not rerouted.
    kept: list[SdfChannel] = []
    rerouted: list[SdfChannel] = []
    for ch in channels:
        guard = guards.get(ch.name, Guard())
        src_patterns = applicable.get(ch.src)
        if src_patterns is None or (guard.actors and guard.actors[0] == ch.src
                                    and len(guard.actors) == 1):
            kept.append(ch)
            continue
        folded = [pid for pid in src_patterns if cat.pattern(pid).output_from == OWNER]
        voters: dict[str, list[str]] = {}
        for pid in src_patterns:
            out = cat.pattern(pid).output_from
            if out != OWNER:
                voters.setdefault(node(ch.src, pid, out), []).append(pid)
        if not voters:
            kept.append(ch)
            continue
        if folded:
            kept.append(ch)
            guards[ch.name] = guard.conjoin(ch.src, folded)
        else:
            guards.pop(ch.name, None)
        for voter, pids in voters.items():
            name = fresh(f"{voter}_out_{ch.name}", "rerouted channel")
            rerouted.append(SdfChannel(name, voter, ch.dst, ch.prod, ch.cons,
                                       ch.initial_tokens, ch.token_size))
            guards[name] = guard.conjoin(ch.src, pids)
            notes.append(f"output of {g.name}.{ch.src} on channel {ch.name} is produced by "
                         f"{voter} under pattern(s) {pids} (explicit voter)")
    present = {c.name for c in kept} | {c.name for c in rerouted}
    guards = {n: gd for n, gd in guards.items() if n in present}

    graph = SdfGraph(g.name, tuple(actors), tuple(kept + rerouted))
    return AppSuperposition(g, graph, applicable, slots, guards, tuple(placements),
                            role_nodes, tuple(notes))
