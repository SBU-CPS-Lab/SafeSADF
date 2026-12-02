"""The pattern catalogue: safety architecture patterns as immutable records.

Derived from SafeDSE (``tools/patterns.py``: ``Pattern``, ``load_patterns``,
``check_pattern``, BSD-3-Clause, see NOTICE). The catalogue files are
SafeDSE's (docs/inputs.md#pattern-catalogue); every record of
``data/patterns.yaml`` and ``data/patterns_explicit_voter*.yaml`` loads
unchanged. Differences:

- reading is strict: an unknown key, a value of the wrong type, a duplicate
  pattern id or role, a SIL outside 0 to 4 and an unknown fault class are
  errors, where SafeDSE dropped unknown keys silently
  (docs/design.md#pattern-catalogue);
- the well-formedness checks of SafeDSE run when a record is constructed, so
  a pattern built in memory obeys the same rules as one read from a file;
- three checks are added: every component is connected to the owner through
  the pattern's edges (an unconnected one would make the superposed graph
  disconnected), ``input_fanout`` names components only, and a record states
  at least one SIL and one fault class.

A record may also state operating modes (``detector``, ``variants``,
``reactions``): the roles of the pattern that fire in nominal operation, and
what a single fault does to them (docs/design.md#pattern-templates-with-modes).
A record without them is a static pattern, as in SafeDSE.

A pattern applies to one actor, its *owner*. It adds *components* (roles such
as a checker or a replica), *edges* between owner and components, copies of
the owner's input channels to the roles in ``input_fanout``, and *placement
relations* between roles. Placement is part of the record because two patterns
with the same structure may differ only there (``low_sil_doer_checker`` and
``same_cpu_doer_checker``).
"""
from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType

import yaml

from .errors import InputError

OWNER = "owner"
"""The role name of the actor a pattern is applied to."""

FAULT_CLASSES = ("random_hw", "systematic_sw")
RELATIONS = ("SAME", "DIFFERENT", "DIFFERENT_FCR", "DIVERSE")
FAILURE_MODES = ("none", "active", "silent", "operational", "masking")
VOTERS = ("folded", "explicit")
OWNER_PLACEHOLDER = "<owner>"
OUTCOMES = ("operational", "degraded", "fail_safe")
DEFAULT_VARIANT = "default"
"""The variant of a record without modes; the name that a design gives it
(``safesadf.design.DEFAULT_VARIANT``)."""

# Pattern ids and roles become parts of generated node and channel names
# (docs/design.md#names-of-pattern-components), so they are identifiers that
# neither start nor end with '_' and contain no '__'.
_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_]*\Z")


def faults_of(fault_model: str) -> frozenset[str]:
    """The fault classes of a fault model of the safety specification:
    ``both`` stands for every class."""
    if fault_model == "both":
        return frozenset(FAULT_CLASSES)
    if fault_model not in FAULT_CLASSES:
        raise InputError(f"fault model {fault_model!r} is not one of "
                         f"{list(FAULT_CLASSES) + ['both']}")
    return frozenset((fault_model,))


def _name_ok(name: object) -> bool:
    return (isinstance(name, str) and _NAME.match(name) is not None
            and not name.endswith("_") and "__" not in name)


@dataclass(frozen=True)
class Component:
    """A role that a pattern adds. ``wcet_type`` is a key of the WCET table in
    which ``<owner>`` stands for the owner's key; ``sil_offset`` says how many
    levels below the actor's SIL the owner could be developed (recorded, not
    used: docs/design.md#pattern-catalogue)."""
    role: str
    wcet_type: str = OWNER_PLACEHOLDER
    sil_offset: int = 0

    def wcet_key(self, owner_key: str) -> str:
        return self.wcet_type.replace(OWNER_PLACEHOLDER, owner_key)


@dataclass(frozen=True)
class PatternEdge:
    """A channel between two roles of a pattern, one token per firing at each
    end, with ``tokens`` initial tokens."""
    src: str
    dst: str
    tokens: int = 0


@dataclass(frozen=True)
class Placement:
    """A mapping relation between roles, required pairwise. ``fault`` is the
    fault class that motivates it: the relation applies only under a fault
    model that includes that class; ``None`` means always."""
    relation: str
    members: tuple[str, ...]
    fault: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "members", tuple(self.members))

    def applies(self, faults: frozenset[str]) -> bool:
        return self.fault is None or self.fault in faults


@dataclass(frozen=True)
class GeneralScenario:
    """A general scenario of the pattern for a safety argument (Preschern et
    al., EuroPLoP 2015): a claim, the fault class it is specific to, and the
    tactics that achieve it. Not a scenario of the dataflow model."""
    id: str
    text: str
    covers: str | None = None
    tactics: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "tactics", tuple(self.tactics))


@dataclass(frozen=True)
class RoleState:
    """What a role does in a mode (docs/inputs.md#role-states): ``on`` fires
    with its own execution time, ``off`` does not fire, ``wcet`` fires with the
    execution time of the WCET key ``wcet_type`` (``<owner>`` stands for the
    owner's key)."""
    kind: str
    wcet_type: str | None = None

    def __post_init__(self) -> None:
        if self.kind not in ("on", "off", "wcet"):
            raise InputError(f"role state {self.kind!r} is not one of on, off, wcet")
        if self.kind == "wcet":
            if not isinstance(self.wcet_type, str) or not self.wcet_type.strip():
                raise InputError("a role state with a WCET key needs a non-empty key")
        elif self.wcet_type is not None:
            raise InputError(f"role state {self.kind!r} takes no WCET key")

    @property
    def fires(self) -> bool:
        return self.kind != "off"

    def wcet_key(self, owner_key: str) -> str | None:
        """The WCET key this state selects, with the owner's key filled in;
        ``None`` for ``on`` and ``off``."""
        if self.wcet_type is None:
            return None
        return self.wcet_type.replace(OWNER_PLACEHOLDER, owner_key)


ON = RoleState("on")
OFF = RoleState("off")


@dataclass(frozen=True)
class LocalMode:
    """A mode of one pattern: the state of the roles it names. A role that it
    does not name is ``on``."""
    states: Mapping[str, RoleState] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "states", MappingProxyType(dict(self.states)))

    def state(self, role: str) -> RoleState:
        return self.states.get(role, ON)

    def fires(self, role: str) -> bool:
        return self.state(role).fires


@dataclass(frozen=True)
class Reaction:
    """What a single fault does to the pattern (docs/inputs.md#pattern-template-with-modes).

    ``when_lost`` are the roles on the failed fault unit. ``transition``, if
    given, is the mode of the one iteration in which the pattern takes over;
    without it the pattern goes to ``post`` at the next iteration boundary.
    ``post`` is the absorbing mode that follows. ``outcome`` is the service
    that remains."""
    when_lost: tuple[str, ...]
    post: LocalMode
    outcome: str
    transition: LocalMode | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "when_lost", tuple(self.when_lost))


@dataclass(frozen=True)
class Variant:
    """One allele of the pattern gene: the nominal mode of the pattern, and
    the reactions that apply to it (``None``: those of the record)."""
    id: str
    nominal: LocalMode = field(default_factory=LocalMode)
    reactions: tuple[Reaction, ...] | None = None

    def __post_init__(self) -> None:
        if self.reactions is not None:
            object.__setattr__(self, "reactions", tuple(self.reactions))


@dataclass(frozen=True)
class PatternTemplate:
    """A catalogue record. Construction runs :func:`check_pattern` and raises
    :class:`InputError` listing every violation."""
    id: str
    components: tuple[Component, ...] = ()
    edges: tuple[PatternEdge, ...] = ()
    input_fanout: tuple[str, ...] = ()
    output_from: str = OWNER
    placement: tuple[Placement, ...] = ()
    achieves_sil: tuple[int, ...] = ()
    covers_faults: tuple[str, ...] = ()
    failure_mode: str = "none"
    voter: str = "folded"
    dev_cost_multiplier: Mapping[str, float] = field(default_factory=dict)
    dev_cost_multiplier_diverse: Mapping[str, float] = field(default_factory=dict)
    recurring_cost_units: int = 0
    scenarios: tuple[GeneralScenario, ...] = ()
    tactics: tuple[str, ...] = ()
    sdf_compatible: bool = True
    source: tuple[str, ...] = ()
    description: str = ""
    detector: str | None = None
    variants: tuple[Variant, ...] = ()
    reactions: tuple[Reaction, ...] = ()

    def __post_init__(self) -> None:
        for name in ("components", "edges", "input_fanout", "placement", "achieves_sil",
                     "covers_faults", "scenarios", "tactics", "source", "variants", "reactions"):
            object.__setattr__(self, name, tuple(getattr(self, name)))
        for name in ("dev_cost_multiplier", "dev_cost_multiplier_diverse"):
            object.__setattr__(self, name, MappingProxyType(dict(getattr(self, name))))
        bad = check_pattern(self)
        if bad:
            raise InputError("; ".join(bad), where=f"pattern {self.id!r}")

    @property
    def roles(self) -> tuple[str, ...]:
        """``owner`` followed by the component roles in record order."""
        return (OWNER, *(c.role for c in self.components))

    def component(self, role: str) -> Component:
        for c in self.components:
            if c.role == role:
                return c
        raise KeyError(f"pattern {self.id!r} has no component {role!r}")

    @property
    def has_modes(self) -> bool:
        """Whether the record states modes; without them it is a static
        pattern with one implicit variant."""
        return bool(self.detector or self.variants or self.reactions)

    @property
    def all_variants(self) -> tuple[Variant, ...]:
        """The declared variants, or the implicit one (named ``default``) in
        which every role fires."""
        return self.variants or (Variant(DEFAULT_VARIANT),)

    def variant(self, variant_id: str) -> Variant:
        for v in self.all_variants:
            if v.id == variant_id:
                return v
        raise KeyError(f"pattern {self.id!r} has no variant {variant_id!r}; "
                       f"have {[v.id for v in self.all_variants]}")

    def reactions_of(self, variant_id: str) -> tuple[Reaction, ...]:
        """The reactions that apply to a variant: its own, else the record's."""
        v = self.variant(variant_id)
        return self.reactions if v.reactions is None else v.reactions

    def mode_wcet_keys(self, owner_key: str) -> frozenset[str]:
        """The WCET keys that the modes of this record use, for an owner with
        this key. The problem checks that its WCET table has each of them."""
        keys: set[str] = set()
        for mode in _all_modes(self):
            keys.update(k for st in mode.states.values()
                        if (k := st.wcet_key(owner_key)) is not None)
        return frozenset(keys)

    def placements(self, faults: frozenset[str]) -> tuple[Placement, ...]:
        """The placement relations that apply under these fault classes."""
        return tuple(p for p in self.placement if p.applies(faults))

    def admits(self, sil: int, faults: frozenset[str]) -> bool:
        """Whether the record may protect an actor of this SIL under these
        fault classes; placeability on a platform is decided elsewhere
        (:mod:`safesadf.patterns.superpose`)."""
        return sil in self.achieves_sil and faults <= set(self.covers_faults)


Pattern = PatternTemplate
"""The record under its older name: static code and the catalogue files speak of
patterns, the modes of a record make it a template."""


def check_pattern(p: PatternTemplate) -> list[str]:
    """The violations of a record; empty when it is well formed.

    SafeDSE's checks (docs/design.md#pattern-catalogue): roles that edges,
    fan-out and placement name exist; relations are known; every cycle of the
    pattern's edges carries an initial token (else the graph deadlocks); a
    record that fails silent does not co-locate its channels (Koopman's
    "Attempted High SIL Doer/Checker"); SIL 3 or higher needs a redundant
    component; general scenarios have unique ids and text and invoke declared
    tactics; a record with components states a scenario; an explicit voter is
    a component named in ``output_from`` that receives at least two results,
    none of them over an edge with initial tokens; a folded voter's output
    comes from the owner; the record is SDF-compatible. Added here: names,
    value ranges, duplicate roles, connectivity of components, ``input_fanout``
    without the owner, at least one SIL and one fault class.
    """
    bad: list[str] = []
    if not _name_ok(p.id):
        bad.append(f"id {p.id!r} must be an identifier that neither starts nor ends "
                   f"with '_' and contains no '__'")
    roles = [OWNER]
    for c in p.components:
        if not _name_ok(c.role):
            bad.append(f"role {c.role!r} must be an identifier that neither starts nor ends "
                       f"with '_' and contains no '__'")
        elif c.role in roles:
            bad.append(f"role {c.role!r} is declared twice" if c.role != OWNER
                       else "a component may not take the role name 'owner'")
        roles.append(c.role)
        if not isinstance(c.wcet_type, str) or not c.wcet_type:
            bad.append(f"component {c.role!r}: wcet_type must be a non-empty string")
        if _bad_int(c.sil_offset) or not 0 <= c.sil_offset <= 4:
            bad.append(f"component {c.role!r}: sil_offset must be an integer 0 to 4")
    known = set(roles)

    for e in p.edges:
        for end in (e.src, e.dst):
            if end not in known:
                bad.append(f"edge references unknown role {end!r}")
        if _bad_int(e.tokens) or e.tokens < 0:
            bad.append(f"edge {e.src}->{e.dst}: tokens must be a non-negative integer")
    for r in p.input_fanout:
        if r == OWNER:
            bad.append("input_fanout names 'owner', which receives its inputs already")
        elif r not in known:
            bad.append(f"input_fanout references unknown role {r!r}")
    if len(set(p.input_fanout)) != len(p.input_fanout):
        bad.append("input_fanout names a role twice")
    for pl in p.placement:
        if pl.relation not in RELATIONS:
            bad.append(f"unknown placement relation {pl.relation!r}; known: {list(RELATIONS)}")
        for m in pl.members:
            if m not in known:
                bad.append(f"placement references unknown role {m!r}")
        if len(pl.members) < 2 or len(set(pl.members)) != len(pl.members):
            bad.append(f"placement {pl.relation} needs at least two distinct members, "
                       f"got {list(pl.members)}")
        if pl.fault is not None and pl.fault not in FAULT_CLASSES:
            bad.append(f"placement {pl.relation}: for={pl.fault!r} is not a fault class "
                       f"{list(FAULT_CLASSES)}")

    # every introduced cycle must carry an initial token, or the graph deadlocks
    if all(e.src in known and e.dst in known for e in p.edges):
        for cycle in _cycles(p.edges):
            if sum(t for _, t in cycle) == 0:
                names = " -> ".join(r for r, _ in cycle)
                bad.append(f"cycle {names} carries no initial token and will deadlock; "
                           f"add tokens to one of its edges")
        unconnected = _unconnected(p)
        if unconnected:
            bad.append(f"component(s) {unconnected} are not connected to the owner by the "
                       f"pattern's edges")

    if not p.achieves_sil:
        bad.append("achieves_sil is empty: the pattern would never apply")
    for s in p.achieves_sil:
        if _bad_int(s) or not 0 <= s <= 4:
            bad.append(f"achieves_sil: {s!r} is not a SIL 0 to 4")
    if not p.covers_faults:
        bad.append("covers_faults is empty: the pattern would never apply")
    for f in p.covers_faults:
        if f not in FAULT_CLASSES:
            bad.append(f"covers_faults: {f!r} is not a fault class {list(FAULT_CLASSES)}")
    if p.failure_mode not in FAILURE_MODES:
        bad.append(f"failure_mode {p.failure_mode!r} is not one of {list(FAILURE_MODES)}")
    if p.voter not in VOTERS:
        bad.append(f"voter {p.voter!r} is not one of {list(VOTERS)}")
    if _bad_int(p.recurring_cost_units) or p.recurring_cost_units < 0:
        bad.append("recurring_cost_units must be a non-negative integer")

    # anti-patterns
    if p.failure_mode == "silent" and any(pl.relation == "SAME" for pl in p.placement):
        bad.append("claims to fail silent but co-locates its channels on one processor; this "
                   "is Koopman's 'Attempted High SIL Doer/Checker' anti-pattern")
    sils = [s for s in p.achieves_sil if not _bad_int(s)]
    if max(sils, default=0) >= 3 and not p.components:
        bad.append(f"claims SIL {max(sils)} with no redundant component")

    # general scenarios: claims of a safety argument, so a malformed one is
    # worse than a malformed edge
    ids = [s.id for s in p.scenarios]
    if len(ids) != len(set(ids)):
        bad.append(f"duplicate scenario ids {sorted(ids)}")
    for s in p.scenarios:
        if not isinstance(s.text, str) or not s.text.strip():
            bad.append(f"scenario {s.id} has no text")
        if s.covers is not None and s.covers not in FAULT_CLASSES:
            bad.append(f"scenario {s.id}: covers={s.covers!r} is not a fault class")
        for t in s.tactics:
            if t not in p.tactics:
                bad.append(f"scenario {s.id} invokes tactic {t!r}, which the pattern does "
                           f"not declare")
    if p.components and not p.scenarios:
        bad.append("has redundant components but states no general scenario, so no safety "
                   "argument can be generated for it")

    # voters
    component_roles = [c.role for c in p.components]
    if p.voter == "explicit":
        if p.output_from == OWNER:
            bad.append("voter=explicit but output_from is still 'owner'; name the voter "
                       "component that produces the pattern's output")
        elif p.output_from not in component_roles:
            bad.append(f"output_from={p.output_from!r} is not one of this pattern's "
                       f"components {component_roles}")
        else:
            fan_in = [e for e in p.edges if e.dst == p.output_from]
            if len(fan_in) < 2:
                bad.append(f"the explicit voter {p.output_from!r} has {len(fan_in)} incoming "
                           f"edge(s); a voter must receive at least two redundant results")
            stale = [e.src for e in fan_in if not _bad_int(e.tokens) and e.tokens > 0]
            if stale:
                bad.append(f"voter {p.output_from!r} has incoming edge(s) from {stale} "
                           f"carrying initial tokens, so it would compare results from "
                           f"different iterations")
    elif p.output_from != OWNER:
        bad.append(f"output_from={p.output_from!r} but voter=folded; a folded voter is "
                   f"subsumed into the owner, so the output must come from the owner")
    if not p.sdf_compatible:
        bad.append("marked sdf_compatible=false; a pattern whose run-time behaviour is "
                   "rate-inconsistent or data-dependent cannot be expressed in SDF")
    bad.extend(check_modes(p))
    return bad


def _all_modes(p: PatternTemplate) -> list[LocalMode]:
    """Every mode that a record states: nominal modes, transitions, post-fault
    modes."""
    modes = [v.nominal for v in p.all_variants]
    for r in (*p.reactions, *(r for v in p.variants for r in v.reactions or ())):
        modes.append(r.post)
        if r.transition is not None:
            modes.append(r.transition)
    return modes


def check_modes(p: PatternTemplate) -> list[str]:
    """The violations of a record's modes (docs/design.md#pattern-templates-with-modes).

    - roles: the detector, the roles of every mode and the roles in
      ``when_lost`` are roles of the pattern;
    - variants: identifiers, unique; a record with reactions names a detector;
    - the nominal mode of a variant fires the owner and the detector (a
      detector that never fires detects nothing);
    - a reaction names a known outcome, is unique per set of lost roles, and a
      lost role is off in its takeover mode and in its post-fault mode (a
      failed role does not come back: the post-fault mode is absorbing);
    - a role that fires has an input: a role turned off must not leave a
      consumer without any (the owner and the roles in ``input_fanout`` keep
      the application's inputs);
    - the role that produces the pattern's output fires, unless the outcome is
      ``fail_safe``, where the consumers run on the safe value;
    - a WCET key of a role state is a non-empty string; that the WCET table has
      it is checked against the problem.
    """
    bad: list[str] = []
    roles = set(p.roles)
    if p.detector is not None and p.detector not in roles:
        bad.append(f"detector {p.detector!r} is not a role of the pattern {sorted(roles)}")
    ids = [v.id for v in p.variants]
    for v in p.variants:
        if not _name_ok(v.id):
            bad.append(f"variant id {v.id!r} must be an identifier that neither starts nor ends "
                       f"with '_' and contains no '__'")
    for i in sorted(set(ids)):
        if ids.count(i) > 1:
            bad.append(f"variant {i!r} is declared twice")
    for v in p.all_variants:
        bad.extend(_check_variant(p, v, roles))
    return bad


def _check_variant(p: PatternTemplate, v: Variant, roles: set[str]) -> list[str]:
    bad: list[str] = []
    where = f"variant {v.id!r}"
    reactions = p.reactions if v.reactions is None else v.reactions
    if reactions and p.detector is None:
        bad.append(f"{where} has reactions but the record names no detector: the detector's "
                   f"verdict selects the scenario that follows a fault")
    bad.extend(_check_mode(p, v.nominal, f"{where}, nominal mode", roles, output_needed=True))
    if v.nominal.states.get(OWNER, ON) == OFF:
        bad.append(f"{where}: the owner is off in the nominal mode, so the protected function "
                   f"never runs")
    if p.detector in roles and not v.nominal.fires(p.detector):
        bad.append(f"{where}: the detector {p.detector!r} is off in the nominal mode, so no "
                   f"fault is ever detected")
    seen: list[frozenset[str]] = []
    for r in reactions:
        label = f"{where}, reaction on loss of {list(r.when_lost)}"
        lost = frozenset(r.when_lost)
        if not r.when_lost:
            bad.append(f"{where}: a reaction names no lost role")
            continue
        if len(lost) != len(r.when_lost):
            bad.append(f"{label}: a role is named twice")
        for role in sorted(lost - roles):
            bad.append(f"{label}: when_lost names {role!r}, which is not a role of the pattern")
        if lost in seen:
            bad.append(f"{label}: a second reaction for the same lost roles")
        seen.append(lost)
        if r.outcome not in OUTCOMES:
            bad.append(f"{label}: outcome {r.outcome!r} is not one of {list(OUTCOMES)}")
        modes = [("post-fault mode", r.post)]
        if r.transition is not None:
            modes.insert(0, ("takeover mode", r.transition))
        for name, mode in modes:
            bad.extend(_check_mode(p, mode, f"{label}, {name}", roles,
                                   output_needed=r.outcome != "fail_safe"))
            for role in sorted(lost & roles):
                if mode.fires(role):
                    bad.append(f"{label}, {name}: the lost role {role!r} fires; a failed role "
                               f"stays off (the post-fault mode is absorbing, the takeover lasts "
                               f"one iteration)")
    return bad


def _check_mode(p: PatternTemplate, mode: LocalMode, where: str, roles: set[str],
                output_needed: bool) -> list[str]:
    bad: list[str] = []
    for role, st in mode.states.items():
        if role not in roles:
            bad.append(f"{where}: names {role!r}, which is not a role of the pattern "
                       f"{sorted(roles)}")
        if not isinstance(st, RoleState):
            bad.append(f"{where}: the state of {role!r} is not a role state")
    if bad:
        return bad
    for c in p.components:
        ins = [e for e in p.edges if e.dst == c.role]
        if (mode.fires(c.role) and ins and c.role not in p.input_fanout
                and not any(mode.fires(e.src) for e in ins)):
            bad.append(f"{where}: {c.role!r} fires but every role that feeds it "
                       f"({sorted({e.src for e in ins})}) is off, so it has no input; turn "
                       f"{c.role!r} off too")
    if output_needed and p.output_from in roles and not mode.fires(p.output_from):
        bad.append(f"{where}: {p.output_from!r}, the role that produces the pattern's output, is "
                   f"off, so the actors that consume it have no input; give the pattern an "
                   f"explicit voter that produces the output, or use the outcome fail_safe")
    return bad


def _bad_int(v: object) -> bool:
    return isinstance(v, bool) or not isinstance(v, int)


def _cycles(edges: Sequence[PatternEdge]) -> list[list[tuple[str, int]]]:
    """The simple cycles of the role graph, one per role set, by depth-first
    search (pattern graphs are tiny). A cycle is a list of (role, tokens on
    the edge leaving it)."""
    adj: dict[str, list[tuple[str, int]]] = {}
    for e in edges:
        adj.setdefault(e.src, []).append((e.dst, e.tokens if not _bad_int(e.tokens) else 0))
    found: list[list[tuple[str, int]]] = []
    seen: set[frozenset[tuple[str, str]]] = set()

    def walk(start: str, node: str, path: list[tuple[str, int]], nodes: list[str]) -> None:
        for nxt, tok in adj.get(node, ()):
            if nxt == start:
                cycle = path + [(node, tok)]
                rs = [r for r, _ in cycle]
                key = frozenset(zip(rs, rs[1:] + rs[:1]))
                if key not in seen:
                    seen.add(key)
                    found.append(cycle)
            elif nxt not in nodes:
                walk(start, nxt, path + [(node, tok)], nodes + [nxt])

    for s in list(adj):
        walk(s, s, [], [s])
    return found


def _unconnected(p: Pattern) -> list[str]:
    adjacent: dict[str, set[str]] = {r: set() for r in p.roles}
    for e in p.edges:
        adjacent[e.src].add(e.dst)
        adjacent[e.dst].add(e.src)
    reached = {OWNER}
    stack = [OWNER]
    while stack:
        for v in adjacent[stack.pop()] - reached:
            reached.add(v)
            stack.append(v)
    return [c.role for c in p.components if c.role not in reached]


@dataclass(frozen=True)
class Catalogue:
    """The records of a catalogue file, in file order (the order in which
    superposition lays out component slots)."""
    patterns: tuple[Pattern, ...]
    path: str = "<memory>"

    def __post_init__(self) -> None:
        object.__setattr__(self, "patterns", tuple(self.patterns))
        ids = [p.id for p in self.patterns]
        for i in ids:
            if ids.count(i) > 1:
                raise InputError(f"two patterns have the id {i!r}")
        if not self.patterns:
            raise InputError("the catalogue holds no pattern")

    @property
    def ids(self) -> tuple[str, ...]:
        return tuple(p.id for p in self.patterns)

    def pattern(self, pattern_id: str) -> Pattern:
        for p in self.patterns:
            if p.id == pattern_id:
                return p
        raise KeyError(f"no pattern {pattern_id!r} in {self.path}; have {list(self.ids)}")


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------
_RECORD_KEYS = frozenset(Pattern.__dataclass_fields__)
_COMPONENT_KEYS = frozenset(("role", "wcet_type", "sil_offset"))
_EDGE_KEYS = frozenset(("from", "to", "tokens"))
_PLACEMENT_KEYS = frozenset(("relation", "members", "for"))
_SCENARIO_KEYS = frozenset(("id", "text", "covers", "tactics"))
_VARIANT_KEYS = frozenset(("nominal", "reactions"))
_REACTION_KEYS = frozenset(("when_lost", "transition", "post", "outcome"))


class _Bad(Exception):
    """A structural error inside one record, before it can be constructed."""


def load_catalogue(path: str | Path) -> Catalogue:
    """Read a catalogue file: a mapping with the key ``patterns`` holding a
    list of records (docs/inputs.md#pattern-catalogue).

    Raises :class:`InputError` naming the file and the record. All malformed
    records are reported at once, each with all its violations.
    """
    path = str(path)
    try:
        doc = yaml.safe_load(Path(path).read_text())
    except FileNotFoundError:
        raise InputError("file not found", path=path) from None
    except (OSError, UnicodeDecodeError) as e:
        raise InputError(f"cannot be read ({e})", path=path) from None
    except yaml.YAMLError as e:
        raise InputError(f"not valid YAML ({e})", path=path) from None
    if not isinstance(doc, dict) or set(doc) != {"patterns"}:
        raise InputError("a catalogue is a mapping with the single key 'patterns'", path=path)
    records = doc["patterns"]
    if not isinstance(records, list) or not records:
        raise InputError("'patterns' must be a non-empty list of records", path=path)
    patterns: list[Pattern] = []
    errors: list[str] = []
    for i, rec in enumerate(records):
        label = f"pattern {rec.get('id')!r}" if isinstance(rec, dict) else f"record {i}"
        try:
            patterns.append(pattern_from_record(rec))
        except _Bad as e:
            errors.append(f"{label}: {e}")
        except InputError as e:
            errors.append(f"{label}: {e.message}")
    if errors:
        raise InputError("; ".join(errors), path=path)
    try:
        return Catalogue(tuple(patterns), path)
    except InputError as e:
        raise e.located(path) from None


def pattern_from_record(rec: object) -> Pattern:
    """A :class:`Pattern` from one YAML record; raises :class:`InputError`."""
    try:
        return _record(rec)
    except _Bad as e:
        raise InputError(str(e)) from None


def _record(rec: object) -> Pattern:
    if not isinstance(rec, dict):
        raise _Bad("a record is a mapping")
    _keys(rec, _RECORD_KEYS, "record", required=("id",))
    pid = rec["id"]
    if not isinstance(pid, str):
        raise _Bad("'id' must be a string")
    kw: dict[str, object] = {"id": pid}
    kw["components"] = tuple(_component(c) for c in _list(rec, "components"))
    kw["edges"] = tuple(_edge(e) for e in _list(rec, "edges"))
    kw["input_fanout"] = tuple(_str(r, "input_fanout") for r in _list(rec, "input_fanout"))
    kw["placement"] = tuple(_placement(pl) for pl in _list(rec, "placement"))
    kw["achieves_sil"] = tuple(_list(rec, "achieves_sil"))
    kw["covers_faults"] = tuple(_list(rec, "covers_faults"))
    kw["scenarios"] = tuple(_scenario(s) for s in _list(rec, "scenarios"))
    kw["tactics"] = tuple(_str(t, "tactics") for t in _list(rec, "tactics"))
    kw["source"] = tuple(str(s) for s in _list(rec, "source"))
    if "detector" in rec:
        kw["detector"] = _str(rec["detector"], "detector")
    kw["reactions"] = tuple(_reaction(r) for r in _list(rec, "reactions"))
    kw["variants"] = _variants(rec.get("variants"))
    for key in ("output_from", "failure_mode", "voter", "description"):
        if key in rec:
            kw[key] = _str(rec[key], key)
    if "recurring_cost_units" in rec:
        kw["recurring_cost_units"] = rec["recurring_cost_units"]
    if "sdf_compatible" in rec:
        if not isinstance(rec["sdf_compatible"], bool):
            raise _Bad("'sdf_compatible' must be true or false")
        kw["sdf_compatible"] = rec["sdf_compatible"]
    for key in ("dev_cost_multiplier", "dev_cost_multiplier_diverse"):
        if key in rec:
            kw[key] = _multipliers(rec[key], key)
    return Pattern(**kw)  # type: ignore[arg-type]


def _keys(d: dict, allowed: frozenset[str], what: str, required: Sequence[str] = ()) -> None:
    unknown = sorted(set(map(str, d)) - allowed)
    if unknown:
        raise _Bad(f"{what} has unknown key {unknown[0]!r}; the keys are {sorted(allowed)}")
    for k in required:
        if k not in d:
            raise _Bad(f"{what} lacks the key {k!r}")


def _list(rec: dict, key: str) -> list:
    v = rec.get(key, [])
    if v is None:
        return []
    if not isinstance(v, list):
        raise _Bad(f"{key!r} must be a list")
    return v


def _str(v: object, what: str) -> str:
    if not isinstance(v, str):
        raise _Bad(f"{what}: {v!r} must be a string")
    return v


def _component(c: object) -> Component:
    if not isinstance(c, dict):
        raise _Bad("a component is a mapping")
    _keys(c, _COMPONENT_KEYS, "component", required=("role",))
    return Component(_str(c["role"], "component role"),
                     _str(c.get("wcet_type", OWNER_PLACEHOLDER), "wcet_type"),
                     c.get("sil_offset", 0))


def _edge(e: object) -> PatternEdge:
    if not isinstance(e, dict):
        raise _Bad("an edge is a mapping")
    _keys(e, _EDGE_KEYS, "edge", required=("from", "to"))
    return PatternEdge(_str(e["from"], "edge from"), _str(e["to"], "edge to"), e.get("tokens", 0))


def _placement(pl: object) -> Placement:
    if not isinstance(pl, dict):
        raise _Bad("a placement is a mapping")
    _keys(pl, _PLACEMENT_KEYS, "placement", required=("relation", "members"))
    members = pl["members"]
    if not isinstance(members, list):
        raise _Bad("placement members must be a list of roles")
    fault = pl.get("for")
    return Placement(_str(pl["relation"], "relation"),
                     tuple(_str(m, "placement member") for m in members),
                     None if fault is None else _str(fault, "placement for"))


def _scenario(s: object) -> GeneralScenario:
    if not isinstance(s, dict):
        raise _Bad("a scenario is a mapping")
    _keys(s, _SCENARIO_KEYS, "scenario", required=("id",))
    tactics = s.get("tactics", [])
    if not isinstance(tactics, list):
        raise _Bad(f"scenario {s['id']}: tactics must be a list")
    covers = s.get("covers")
    return GeneralScenario(str(s["id"]), s.get("text", ""),
                           None if covers is None else _str(covers, "scenario covers"),
                           tuple(_str(t, "scenario tactic") for t in tactics))


def _variants(v: object) -> tuple[Variant, ...]:
    if v is None:
        return ()
    if not isinstance(v, dict):
        raise _Bad("'variants' must be a mapping of variant id to its modes")
    out: list[Variant] = []
    for vid, body in v.items():
        if not isinstance(vid, str):
            raise _Bad(f"variant id {vid!r} must be a string")
        if body is None:
            body = {}
        if not isinstance(body, dict):
            raise _Bad(f"variant {vid!r} is a mapping with the keys {sorted(_VARIANT_KEYS)}")
        _keys(body, _VARIANT_KEYS, f"variant {vid!r}")
        reactions = body.get("reactions")
        if reactions is not None and not isinstance(reactions, list):
            raise _Bad(f"variant {vid!r}: 'reactions' must be a list")
        out.append(Variant(vid, _mode(body.get("nominal"), f"variant {vid!r}, nominal"),
                           None if reactions is None
                           else tuple(_reaction(r) for r in reactions)))
    return tuple(out)


def _reaction(r: object) -> Reaction:
    if not isinstance(r, dict):
        raise _Bad("a reaction is a mapping")
    _keys(r, _REACTION_KEYS, "reaction", required=("when_lost", "post", "outcome"))
    lost = r["when_lost"]
    if not isinstance(lost, list):
        raise _Bad("reaction: 'when_lost' must be a list of roles")
    label = f"reaction on loss of {lost}"
    transition = r.get("transition")
    if isinstance(transition, list):
        raise _Bad(f"{label}: 'transition' is one mode, not a sequence: a takeover lasts one "
                   f"iteration")
    return Reaction(tuple(_str(x, "when_lost role") for x in lost),
                    _mode(r["post"], f"{label}, post"), _str(r["outcome"], "outcome"),
                    None if transition is None else _mode(transition, f"{label}, transition"))


def _mode(m: object, where: str) -> LocalMode:
    if m is None:
        return LocalMode()
    if not isinstance(m, dict):
        raise _Bad(f"{where}: a mode is a mapping of role to state")
    return LocalMode({_str(role, f"{where}: role"): _state(st, f"{where}: {role}")
                      for role, st in m.items()})


def _state(st: object, where: str) -> RoleState:
    # YAML 1.1 reads an unquoted on and off as booleans
    if st is True or st == "on":
        return ON
    if st is False or st == "off":
        return OFF
    if isinstance(st, dict):
        if set(st) != {"wcet_type"} or not isinstance(st["wcet_type"], str):
            raise _Bad(f"{where}: a state with an execution time is {{wcet_type: <key>}}")
        return RoleState("wcet", st["wcet_type"])
    raise _Bad(f"{where}: {st!r} is not a role state; use on, off or {{wcet_type: <key>}}")


def _multipliers(v: object, key: str) -> dict[str, float]:
    if not isinstance(v, dict):
        raise _Bad(f"{key!r} must be a mapping of role to multiplier")
    out: dict[str, float] = {}
    for role, m in v.items():
        if isinstance(m, bool) or not isinstance(m, (int, float)) or m < 0:
            raise _Bad(f"{key}: {role}={m!r} must be a non-negative number")
        out[str(role)] = float(m)
    return out
