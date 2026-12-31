"""A problem instance: the input files of one design problem, read and checked
together, and the YAML file that names them.

A problem file lists the files by key; relative paths are relative to the
problem file (docs/inputs.md#problem-file). An application file of SDF3 type
``fsmsadf`` is an application with scenarios of its own
(docs/inputs.md#applications-with-scenarios)::

    name: rasta_mixed                      # optional, default: the file name
    applications: [../apps/c_rasta.hsdf.xml]
    platform: ../platform/mixed.xml
    wcet: ../WCETs_mixed.xml
    constraints: ../desConst.xml           # optional
    safety: ../safety_rasta.xml            # optional
    cost_model: ../cost_model.xml          # optional
    patterns: ../patterns.yaml             # optional: the pattern catalogue

Reading a problem checks what no single file can: the actors that the safety
specification names exist, the cost profile it names exists, every actor has a
WCET entry on some core type of the platform, and every graph is consistent
(docs/design.md#input-checks).
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType

import yaml

from .catalogue import Catalogue, load_catalogue
from .constraints import DesignConstraints, parse_constraints
from .cost import CostModel, CostProfile, parse_cost_model
from .errors import InputError
from .fsmsadf_input import ScenarioApplication, is_fsmsadf, parse_scenario_app
from .platform import Platform, parse_platform
from .safety import RECOVER, SafetySpec, parse_safety
from .sdf import SdfActor, SdfGraph, parse_sdf
from .wcet import WcetTable, parse_wcet

REQUIRED_KEYS = ("applications", "platform", "wcet")
Application = SdfGraph | ScenarioApplication
OPTIONAL_KEYS = ("name", "constraints", "safety", "cost_model", "patterns")


@dataclass(frozen=True)
class Problem:
    """The immutable input of analysis and search.

    ``sources`` maps an input (``"platform"``, ``"wcet"``, ...) to the file it
    was read from; it only improves messages and is empty for a problem built
    in memory. An application is an :class:`SdfGraph` or, with scenarios of
    its own, a :class:`ScenarioApplication`.
    """
    name: str
    applications: tuple[Application, ...]
    platform: Platform
    wcet: WcetTable
    constraints: DesignConstraints = DesignConstraints({})
    safety: SafetySpec = SafetySpec()
    cost_model: CostModel | None = None
    catalogue: Catalogue | None = None
    sources: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "applications", tuple(self.applications))
        object.__setattr__(self, "sources", MappingProxyType(dict(self.sources)))
        self._check()

    # ---- lookups ---------------------------------------------------------
    def application(self, name: str) -> Application:
        for g in self.applications:
            if g.name == name:
                return g
        raise KeyError(f"no application named {name!r}; have {[g.name for g in self.applications]}")

    def graphs(self, app: str) -> tuple[tuple[str | None, SdfGraph], ...]:
        """The graphs of an application with the scenario each belongs to:
        ``((None, graph),)`` for an SDF application, one pair per scenario for
        an application with scenarios."""
        a = self.application(app)
        if isinstance(a, ScenarioApplication):
            return tuple(a.graphs.items())
        return ((None, a),)

    @property
    def has_scenarios(self) -> bool:
        """Whether an application has scenarios of its own."""
        return any(isinstance(a, ScenarioApplication) for a in self.applications)

    @property
    def modal(self) -> bool:
        """Whether designs of this problem have health scenarios to compose:
        the catalogue has a template with modes, an application has scenarios
        of its own, or an actor recovers on another core after a loss. The
        designs of other problems are static: one scenario in which every
        pattern component fires."""
        return self.has_scenarios or self.recovers or (
            self.catalogue is not None and any(p.has_modes for p in self.catalogue.patterns))

    @property
    def recovers(self) -> bool:
        """Whether the loss reaction of some actor is ``recover``, so that
        designs may hold recovery bindings (docs/design.md#recovery-bindings)."""
        return any(self.loss_reaction(g.name, a.name) == RECOVER
                   for g in self.applications for a in g.actors)

    def require_static(self, what: str) -> None:
        """Raise :class:`InputError` when an application has scenarios of its
        own: ``what`` (the static evaluator, the exhaustive enumeration)
        handles SDF applications only."""
        names = [a.name for a in self.applications if isinstance(a, ScenarioApplication)]
        if names:
            raise InputError(f"{what} handles SDF applications only; {names} have scenarios of "
                             f"their own. Use `safesadf analyse` for a design of this problem "
                             f"and `safesadf search` to search it")

    def required_sil(self, app: str, actor: str) -> int:
        """The SIL the safety specification requires of an actor: its entry
        ``app.actor``, else its entry ``actor`` (which names the actor in every
        application that has one), else the default."""
        sil = self.safety.sil
        return sil.get(f"{app}.{actor}", sil.get(actor, self.safety.default_sil))

    def loss_reaction(self, app: str, actor: str) -> str:
        """The reaction to the loss of an actor that no pattern reaction
        covers (docs/design.md#loss-reactions): its entry ``app.actor``, else
        its entry ``actor``, else the default."""
        loss = self.safety.loss
        return loss.get(f"{app}.{actor}", loss.get(actor, self.safety.default_loss))

    def output_actors(self, app: str, scenario: str | None = None) -> tuple[str, ...]:
        """The actors whose output counts as the application's output, in
        the graph of a scenario: those of its declared safety-related outputs
        that the graph has, or its sinks when none are declared
        (docs/design.md#safety-related-outputs)."""
        declared = self.safety.application(app).outputs
        g = dict(self.graphs(app))[scenario]
        if not declared:
            return g.sinks
        return tuple(a.name for a in g.actors if a.name in declared)

    def safety_actors(self, app: str) -> frozenset[str]:
        """The actors whose failure can make the application's output wrong
        or late: those from which channels of any of its graphs lead to a
        declared safety-related output; every actor when none are declared."""
        graphs = [g for _, g in self.graphs(app)]
        declared = self.safety.application(app).outputs
        if not declared:
            return frozenset(a.name for g in graphs for a in g.actors)
        feeding: dict[str, set[str]] = {}
        for g in graphs:
            for c in g.channels:
                feeding.setdefault(c.dst, set()).add(c.src)
        found: set[str] = set()
        ahead = list(declared)
        while ahead:
            actor = ahead.pop()
            if actor not in found:
                found.add(actor)
                ahead.extend(feeding.get(actor, ()))
        return frozenset(found)

    def period_bound(self, app: str, mode: str = "nominal") -> int | None:
        """The period bound of an application in a mode of the kind ``mode``
        (docs/design.md#per-mode-timing); ``None``: unconstrained."""
        return self.constraints.period_bound(app, mode)

    def process_safety_time(self, app: str) -> int | None:
        """The bound on the takeover latency of an application
        (docs/design.md#takeover-latency); ``None``: unconstrained."""
        return self.constraints.pst(app)

    @property
    def cost_profile(self) -> CostProfile | None:
        """The profile that prices development: the one the safety
        specification names, else the cost model's default; ``None`` without
        a cost model."""
        if self.cost_model is None:
            return None
        name = self.safety.cost_profile or self.cost_model.default_profile
        if name is None:
            raise InputError(f"{self._src('safety')} names no cost profile and "
                             f"{self._src('cost_model')} marks none as default")
        return self.cost_model.profile(name)

    def wcet_key(self, app: str, actor: str, scenario: str | None = None) -> str:
        """The WCET-table key of an actor: its name when the table has it,
        else its type. In an application with scenarios the type is the one
        of the scenario's graph, so ``scenario`` is required there
        (docs/design.md#applications-with-scenarios)."""
        application = self.application(app)
        if isinstance(application, ScenarioApplication):
            if scenario is None:
                raise ValueError(f"application {app!r} has scenarios; the WCET key of "
                                 f"{actor!r} depends on the scenario")
            a = application.graph(scenario).actor(actor)
        else:
            a = application.actor(actor)
        return self.wcet.key_for(a.name, a.type)

    def wcet_of(self, app: str, actor: str, core_type: str, mode: str,
                scenario: str | None = None) -> int | None:
        """The WCET of an actor on a core type in a mode; ``None`` when the
        table has no entry, which forbids the binding."""
        return self.wcet.get(self.wcet_key(app, actor, scenario), core_type, mode)

    def _all_graphs(self) -> list[tuple[str, str | None, SdfGraph]]:
        return [(a.name, s, g) for a in self.applications for s, g in self.graphs(a.name)]

    # ---- checks ----------------------------------------------------------
    def _src(self, key: str) -> str:
        return self.sources.get(key, {"wcet": "the WCET table", "safety": "the safety specification",
                                      "cost_model": "the cost model",
                                      "constraints": "the design constraints",
                                      "platform": "the platform"}[key])

    def _check(self) -> None:
        if not self.applications:
            raise InputError("a problem needs at least one application")
        names = [g.name for g in self.applications]
        for n in names:
            if names.count(n) > 1:
                raise InputError(f"two applications are named {n!r}; names must be unique")
        for _, _, g in self._all_graphs():
            g.repetition_vector()
        self._check_safety()
        self._check_constraints()
        for app, scenario, g in self._all_graphs():
            for a in g.actors:
                self._check_wcet(app, scenario, a)
        self._check_mode_keys()

    def _check_mode_keys(self) -> None:
        """A mode that selects a WCET key needs an entry in the table. A
        pattern whose components lack an entry for an owner is not admissible
        for it and is dropped (docs/design.md#admissible-patterns); once its
        components have entries, a missing mode key is a mistake."""
        if self.catalogue is None:
            return
        have = self.wcet.task_types()
        owners = sorted({self.wcet.key_for(a.name, a.type)
                         for _, _, g in self._all_graphs() for a in g.actors})
        for p in self.catalogue.patterns:
            if not p.has_modes:
                continue
            for owner in owners:
                if not all(c.wcet_key(owner) in have for c in p.components):
                    continue
                missing = sorted(k for k in p.mode_wcet_keys(owner) if k not in have)
                if missing:
                    raise InputError(
                        f"{self._src('wcet')}: pattern {p.id!r} selects the WCET key "
                        f"{missing[0]!r} in a mode when it protects an actor with the key "
                        f"{owner!r}, but the table has no entry for it. "
                        f'Add <mapping task_type="{missing[0]}"><wcet processor="..." '
                        f'mode="..." wcet="..."/></mapping>')

    def _check_safety(self) -> None:
        actors = {a.name for g in self.applications for a in g.actors}
        qualified = {f"{g.name}.{a.name}" for g in self.applications for a in g.actors}
        for key in sorted(self.safety.actors):
            if key not in actors and key not in qualified:
                raise InputError(f"{self._src('safety')}: names actor {key!r}, which is in no "
                                 f"application. Known actors: {sorted(actors)}")
        have = [g.name for g in self.applications]
        for name in sorted(self.safety.applications):
            if name not in have:
                raise InputError(f"{self._src('safety')}: names application {name!r}, which the "
                                 f"problem does not have. Its applications: {sorted(have)}")
            strangers = sorted(set(self.safety.application(name).outputs)
                               - set(self.application(name).actor_names))
            if strangers:
                raise InputError(f"{self._src('safety')}: application {name!r} has no actors "
                                 f"{strangers}, which are named as its outputs")
        if not any(self.safety.application(n).safety_related for n in have):
            raise InputError(f"{self._src('safety')}: no application is safety-related")
        if self.cost_model is not None and self.safety.cost_profile is not None \
                and self.safety.cost_profile not in self.cost_model.profiles:
            raise InputError(f"{self._src('safety')}: cost_profile={self.safety.cost_profile!r} "
                             f"is not a profile of {self._src('cost_model')}; available: "
                             f"{sorted(self.cost_model.profiles)}")

    def _check_constraints(self) -> None:
        # A constraints file may serve several problems, so applications it names
        # that this problem lacks are ignored; one that matches none is a mistake.
        named = set(self.constraints.period)
        have = {g.name for g in self.applications}
        if named and not named & have:
            raise InputError(f"{self._src('constraints')}: names {sorted(named)}, "
                             f"none of which is an application of this problem {sorted(have)}")
        # The takeover latency is measured at the application's outputs.
        for app, scenario, _ in self._all_graphs():
            if self.constraints.pst(app) is not None and not self.output_actors(app, scenario):
                where = "" if scenario is None else f" in scenario {scenario!r}"
                if self.safety.application(app).outputs:
                    raise InputError(f"{self._src('safety')}: application {app!r} has a "
                                     f"process_safety_time but none of its safety-related "
                                     f"outputs{where}, so its output time is not defined")
                raise InputError(f"{self._src('constraints')}: application {app!r} has a "
                                 f"process_safety_time but no sink actor{where} (every actor "
                                 f"has a channel to another), so its output time is not defined")

    def _check_wcet(self, app: str, scenario: str | None, actor: SdfActor) -> None:
        key = self.wcet.key_for(actor.name, actor.type)
        for ct in self.platform.core_types:
            if any(self.wcet.get(key, ct.model, m.name) is not None for m in ct.modes):
                return
        first = self.platform.core_types[0]
        where = "" if scenario is None else f" in scenario {scenario!r}"
        raise InputError(
            f"{self._src('wcet')}: no WCET for actor {app}.{actor.name}{where} (key {key!r}) on "
            f"any core type of platform {self.platform.name!r}, so it cannot be bound anywhere. "
            f'Add <mapping task_type="{key}"><wcet processor="{first.model}" '
            f'mode="{first.modes[0].name}" wcet="..."/></mapping>')


def load_problem(path: str | Path) -> Problem:
    """Read a problem file and the input files it names.

    Raises :class:`InputError` naming the file and the element at fault.
    """
    path = Path(path)
    spec = _read_yaml(path)
    base = path.parent

    def file(key: str, value: object) -> str:
        if not isinstance(value, str) or not value:
            raise InputError(f"{key!r} must be a file name", path=str(path))
        return str(base / value)

    sources: dict[str, str] = {}
    try:
        apps_value = spec["applications"]
        if not isinstance(apps_value, list) or not apps_value:
            raise InputError("'applications' must be a list of file names", path=str(path))
        app_files = [file("applications", v) for v in apps_value]
        for key in ("platform", "wcet", "constraints", "safety", "cost_model", "patterns"):
            if key in spec:
                sources[key] = file(key, spec[key])
        name = spec.get("name", path.stem)
        if not isinstance(name, str) or not name:
            raise InputError("'name' must be a string", path=str(path))
        return Problem(
            name=name,
            applications=tuple(parse_scenario_app(f) if is_fsmsadf(f) else parse_sdf(f)
                               for f in app_files),
            platform=parse_platform(sources["platform"]),
            wcet=parse_wcet(sources["wcet"]),
            constraints=parse_constraints(sources["constraints"]) if "constraints" in sources
            else DesignConstraints({}),
            safety=parse_safety(sources["safety"]) if "safety" in sources else SafetySpec(),
            cost_model=parse_cost_model(sources["cost_model"]) if "cost_model" in sources else None,
            catalogue=load_catalogue(sources["patterns"]) if "patterns" in sources else None,
            sources=sources)
    except InputError as e:
        # an error from the cross-checks names no file of its own: it is the problem's
        raise e.located(str(path)) from None


def _read_yaml(path: Path) -> dict:
    try:
        spec = yaml.safe_load(path.read_text())
    except FileNotFoundError:
        raise InputError("file not found", path=str(path)) from None
    except (OSError, UnicodeDecodeError) as e:
        raise InputError(f"cannot be read ({e})", path=str(path)) from None
    except yaml.YAMLError as e:
        raise InputError(f"not valid YAML ({e})", path=str(path)) from None
    if not isinstance(spec, dict):
        raise InputError("a problem file is a mapping of keys to file names", path=str(path))
    unknown = sorted(set(spec) - set(REQUIRED_KEYS) - set(OPTIONAL_KEYS))
    if unknown:
        raise InputError(f"unknown key {unknown[0]!r}; the keys are "
                         f"{list(REQUIRED_KEYS + OPTIONAL_KEYS)}", path=str(path))
    missing = [k for k in REQUIRED_KEYS if k not in spec]
    if missing:
        raise InputError(f"missing key {missing[0]!r}", path=str(path))
    return spec
