"""The safety specification: required SIL per actor, fault model, cost profile,
the fault hypothesis of pattern modes (the unit of a single fault and the
reaction to the loss of an actor), the delay of a recovery, the parameters of
the risk figure, and what an application's safety depends on.

Derived from SafeDSE (``load_safety`` in ``tools/build_dzn.py``, BSD-3-Clause,
see NOTICE). The parser reads the file alone; the actors it names are checked
against the application graphs by :class:`~safesadf.model.problem.Problem`.
The fault unit, the loss reactions and the ``<recovery>``, ``<risk>`` and
``<application>`` elements are SafeSADF's additions
(docs/inputs.md#fault-units-loss-reactions-and-per-mode-bounds,
docs/inputs.md#risk-parameters); SafeDSE's files do not state them and get
the defaults (no ``<recovery>``: no actor recovers; no ``<risk>``: the risk
figure cannot be computed; no ``<application>``: an application that stops is
safe).
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, fields
from fractions import Fraction
from math import ceil
from pathlib import Path
from types import MappingProxyType

from ._xml import Reader
from .errors import InputError

FAULT_MODELS = ("random_hw", "systematic_sw", "both")
SIL_LEVELS = range(5)
FAULT_UNITS = ("fcr", "core", "node")
"""What a single fault takes away: a fault containment region (card) of the
platform, one core, or one node (an actor or a pattern component with all its
firing copies) (docs/design.md#fault-units)."""
RECOVER = "recover"
LOSS_REACTIONS = ("fail_safe", "drop", RECOVER)
"""What happens to an actor whose loss no pattern reaction covers
(docs/design.md#loss-reactions): its application stops, the actor stops, or
its lost nodes continue on surviving cores
(docs/design.md#recovery-bindings)."""
FAILED_SPARE = ("safe", "unsafe")
"""What a detected loss leads to when the reaction to it needs a unit that has
failed silently before (docs/design.md#risk-figure)."""


@dataclass(frozen=True)
class RecoverySpec:
    """The migration delay of a node that continues on another core after the
    loss of its own (docs/design.md#migration-delay): ``restart`` time units,
    plus ``transfer`` time units per unit of the node's state size. The delay
    is rounded up to a whole time unit; ``transfer`` is exact, so that every
    reader of the file gets the same delay."""
    restart: int
    transfer: Fraction

    def __post_init__(self) -> None:
        object.__setattr__(self, "transfer", Fraction(self.transfer))
        if not isinstance(self.restart, int) or isinstance(self.restart, bool) or self.restart < 0:
            raise InputError(f"restart={self.restart!r} must be a whole number of time units, "
                             f"at least 0")
        if self.transfer < 0:
            raise InputError(f"transfer={self.transfer} must be at least 0")

    def delay(self, state_size: int) -> int:
        """The migration delay of a node with this state size."""
        return self.restart + ceil(self.transfer * state_size)


@dataclass(frozen=True)
class RiskSpec:
    """The parameters of the risk figure (docs/design.md#risk-figure).

    ``coverage`` is the probability that a failure of a fault unit is
    detected (IEC 61508's diagnostic coverage), for every unit whose card or
    core type states none of its own; ``beta`` and ``beta_detected`` are the
    common-cause factors of the undetected and the detected failures of
    identical channels; ``mission_time`` is the period over which the figure
    is computed, in hours. ``repair_time`` (the mean time to restoration of a
    detected failure) and ``proof_test_interval`` are in hours; ``None`` means
    no repair and no proof test.

    The others refine the figure (docs/design.md#risk-figure-options); each
    default leaves it as it is without them. ``dormancy`` multiplies the
    failure rate of a unit on which nothing fires, and ``dormant_coverage`` is
    its coverage (``None``: the unit's own). ``startup_failure`` is the
    probability that a node which a reaction starts, restores or moves fails
    to do so. ``proof_test_coverage`` is the fraction of the undetected
    failures that a proof test can find. ``failed_spare`` says where a
    detected loss leads when its reaction needs a unit that failed silently.
    ``service`` asks for the service measure besides the figure."""
    coverage: float
    beta: float
    mission_time: float
    beta_detected: float | None = None
    repair_time: float | None = None
    proof_test_interval: float | None = None
    dormancy: float = 1.0
    dormant_coverage: float | None = None
    startup_failure: float = 0.0
    proof_test_coverage: float = 1.0
    failed_spare: str = "safe"
    service: bool = False

    def __post_init__(self) -> None:
        if self.beta_detected is None:
            object.__setattr__(self, "beta_detected", self.beta)
        for name in ("coverage", "beta", "beta_detected", "dormancy", "dormant_coverage",
                     "startup_failure", "proof_test_coverage"):
            value = getattr(self, name)
            if value is not None and not 0 <= value <= 1:
                raise InputError(f"{name}={value} must lie between 0 and 1")
        if self.failed_spare not in FAILED_SPARE:
            raise InputError(f"failed_spare={self.failed_spare!r} must be one of "
                             f"{list(FAILED_SPARE)}")
        for name in ("mission_time", "repair_time", "proof_test_interval"):
            value = getattr(self, name)
            if value is not None and not 0 < value < float("inf"):
                raise InputError(f"{name}={value} must be a positive number of hours")


@dataclass(frozen=True)
class ApplicationSpec:
    """What the safety of an application depends on
    (docs/design.md#risk-figure-options). ``safe_state``: whether the
    application is safe when it has stopped or runs in its fail-safe mode;
    when not, a detected loss that ends its function is a dangerous
    failure. ``outputs`` names the actors whose output is safety-related, so
    that only a late, wrong or missing output of theirs is dangerous; empty:
    the sinks, and every actor counts
    (docs/design.md#safety-related-outputs). ``safety_related``: whether the
    application has a safety function at all; when not, its figure is left
    out of the design's sum."""
    safe_state: bool = True
    outputs: tuple[str, ...] = ()
    safety_related: bool = True

    def __post_init__(self) -> None:
        object.__setattr__(self, "outputs", tuple(self.outputs))
        if self.outputs and not self.safety_related:
            raise InputError("states safety-related outputs of an application that is not "
                             "safety-related")


@dataclass(frozen=True)
class SafetySpec:
    """``sil`` holds the actors that the file names, ``default_sil`` applies to
    every other actor. ``cost_profile`` is ``None`` when the file names none:
    the cost model's default profile applies. ``fault_unit`` is one of
    :data:`FAULT_UNITS`; ``loss`` holds the loss reactions that the file
    names, ``default_loss`` applies to every other actor. ``recovery`` holds
    the migration delay, which must be stated when an actor recovers;
    ``risk`` holds the parameters of the risk figure, ``None`` when the file
    states none; ``applications`` holds the entries of the applications that
    the file names (:meth:`application` gives the default for the others).
    Without a file, every actor has SIL 0, the fault model is ``random_hw``,
    SIL promotion is allowed, the fault unit is ``fcr``, every loss reaction
    ``fail_safe``, and there are no recovery or risk parameters."""
    fault_model: str = "random_hw"
    cost_profile: str | None = None
    allow_promotion: bool = True
    default_sil: int = 0
    sil: Mapping[str, int] = field(default_factory=dict)
    fault_unit: str = "fcr"
    default_loss: str = "fail_safe"
    loss: Mapping[str, str] = field(default_factory=dict)
    risk: RiskSpec | None = None
    recovery: RecoverySpec | None = None
    applications: Mapping[str, ApplicationSpec] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "sil", MappingProxyType(dict(self.sil)))
        object.__setattr__(self, "loss", MappingProxyType(dict(self.loss)))
        object.__setattr__(self, "applications", MappingProxyType(dict(self.applications)))
        if self.fault_model not in FAULT_MODELS:
            raise InputError(f"fault_model={self.fault_model!r} must be one of {list(FAULT_MODELS)}")
        for sil in (self.default_sil, *self.sil.values()):
            if sil not in SIL_LEVELS:
                raise InputError(f"SIL {sil} is outside 0 to 4")
        if self.fault_unit not in FAULT_UNITS:
            raise InputError(f"fault_unit={self.fault_unit!r} must be one of {list(FAULT_UNITS)}")
        for loss in (self.default_loss, *self.loss.values()):
            if loss not in LOSS_REACTIONS:
                raise InputError(f"loss={loss!r} must be one of {list(LOSS_REACTIONS)}")
        if RECOVER in (self.default_loss, *self.loss.values()):
            if self.recovery is None:
                raise InputError(f"loss={RECOVER!r} needs the migration delay: add "
                                 f'<recovery restart="..." transfer="..."/>')
            if self.fault_unit == "node":
                raise InputError(f"loss={RECOVER!r} needs a fault unit of hardware, 'fcr' or "
                                 f"'core': with fault_unit='node' the fault is in the software, "
                                 f"and it would move with the node")

    @property
    def actors(self) -> frozenset[str]:
        """The actor names the file states something for."""
        return frozenset(self.sil) | frozenset(self.loss)

    def application(self, name: str) -> ApplicationSpec:
        """The entry of an application, or the default."""
        return self.applications.get(name, _DEFAULT_APPLICATION)


_DEFAULT_APPLICATION = ApplicationSpec()


def parse_safety(path: str | Path) -> SafetySpec:
    r = Reader(str(path), "safety")
    root = r.root
    fault_model = r.text(root, "fault_model", "random_hw")
    if fault_model not in FAULT_MODELS:
        raise r.error(root, f"fault_model={fault_model!r} must be one of {list(FAULT_MODELS)}")
    fault_unit = r.text(root, "fault_unit", "fcr")
    if fault_unit not in FAULT_UNITS:
        raise r.error(root, f"fault_unit={fault_unit!r} must be one of {list(FAULT_UNITS)}")

    def loss_of(el, default: str | None) -> str | None:
        value = r.text(el, "loss", default)
        if value is not None and value not in LOSS_REACTIONS:
            raise r.error(el, f"loss={value!r} must be one of {list(LOSS_REACTIONS)}")
        return value

    default = root.find("default")
    default_sil = r.integer(default, "sil", 0, minimum=0, maximum=4) if default is not None else 0
    default_loss = loss_of(default, "fail_safe") if default is not None else "fail_safe"
    sil: dict[str, int] = {}
    loss: dict[str, str] = {}
    seen: set[str] = set()
    for a in root.findall("actor"):
        name = r.text(a, "name")
        if name in seen:
            raise r.error(a, "a second entry for this actor")
        seen.add(name)
        if "sil" not in a.attrib and "loss" not in a.attrib:
            raise r.error(a, "states neither 'sil' nor 'loss'")
        if "sil" in a.attrib:
            sil[name] = r.integer(a, "sil", minimum=0, maximum=4)
        reaction = loss_of(a, None)
        if reaction is not None:
            loss[name] = reaction
    risk, recovery, applications = _risk(r), _recovery(r), _applications(r)
    try:
        return SafetySpec(fault_model, root.get("cost_profile"),
                          r.boolean(root, "allow_promotion", True), default_sil, sil,
                          fault_unit, default_loss, loss, risk, recovery, applications)
    except InputError as e:
        raise e.located(r.path) from None


def _recovery(r: Reader) -> RecoverySpec | None:
    """The ``<recovery>`` element: at most one, with both attributes."""
    found = r.root.findall("recovery")
    if not found:
        return None
    if len(found) > 1:
        raise r.error(found[1], "a second <recovery> element")
    el = found[0]
    r.number(el, "transfer", minimum=0.0)                       # finite, at least 0
    return RecoverySpec(r.integer(el, "restart", minimum=0),
                        Fraction(el.attrib["transfer"].strip()))


def _applications(r: Reader) -> dict[str, ApplicationSpec]:
    """The ``<application>`` elements: at most one per application."""
    out: dict[str, ApplicationSpec] = {}
    for a in r.root.findall("application"):
        r.only(a, "name", "safe_state", "outputs", "safety_related")
        name = r.text(a, "name")
        if name in out:
            raise r.error(a, "a second entry for this application")
        outputs = tuple(dict.fromkeys(r.text(a, "outputs", "").replace(",", " ").split()))
        if "outputs" in a.attrib and not outputs:
            raise r.error(a, "attribute 'outputs' names no actor")
        try:
            out[name] = ApplicationSpec(r.boolean(a, "safe_state", True), outputs,
                                        r.boolean(a, "safety_related", True))
        except InputError as e:
            raise e.located(r.path, f"<application name={name!r}>") from None
    return out


def _risk(r: Reader) -> RiskSpec | None:
    """The ``<risk>`` element: at most one; ``coverage``, ``beta`` and
    ``mission_time`` are required, the rest optional."""
    found = r.root.findall("risk")
    if not found:
        return None
    if len(found) > 1:
        raise r.error(found[1], "a second <risk> element")
    el = found[0]
    r.only(el, *(f.name for f in fields(RiskSpec)))

    def share(attr: str, default: float | None) -> float | None:
        return r.number(el, attr, default, minimum=0.0, maximum=1.0)

    def hours(attr: str) -> float | None:
        if attr not in el.attrib:
            return None
        value = r.number(el, attr)
        if value <= 0:
            raise r.error(el, f"attribute {attr}={el.attrib[attr]!r} must be a positive number "
                              f"of hours")
        return value

    mission = hours("mission_time")
    if mission is None:
        raise r.error(el, "missing attribute 'mission_time'")
    failed_spare = r.text(el, "failed_spare", "safe")
    if failed_spare not in FAILED_SPARE:
        raise r.error(el, f"failed_spare={failed_spare!r} must be one of {list(FAILED_SPARE)}")
    return RiskSpec(r.number(el, "coverage", minimum=0.0, maximum=1.0),
                    r.number(el, "beta", minimum=0.0, maximum=1.0), mission,
                    share("beta_detected", None), hours("repair_time"),
                    hours("proof_test_interval"), share("dormancy", 1.0),
                    share("dormant_coverage", None), share("startup_failure", 0.0),
                    share("proof_test_coverage", 1.0), failed_spare,
                    r.boolean(el, "service", False))
