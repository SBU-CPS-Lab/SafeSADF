"""Design constraints: period bounds per application, and per kind of mode;
process safety times.

Derived from SafeDSE (``parse_design_constraints`` in ``tools/sdf3.py``,
BSD-3-Clause, see NOTICE). ``period="-1"`` in the file means unconstrained.
The bounds of degraded and fail-safe modes (``degraded_period``,
``fail_safe_period``) are SafeSADF's additions for pattern modes
(docs/design.md#per-mode-timing); without them the ``period`` bound applies
in every mode. ``process_safety_time`` bounds the takeover latency of the
application (docs/design.md#takeover-latency); without it there is no bound.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType

from ._xml import Reader
from .errors import InputError

MODE_KINDS = ("nominal", "operational", "degraded", "fail_safe")
"""The kinds of mode an application can be in for a period bound: nominal
operation, the post-fault outcomes of a pattern reaction, and degraded for an
actor dropped by its loss reaction."""


@dataclass(frozen=True)
class DesignConstraints:
    """``period[app]`` is the bound on the period of application ``app``, or
    ``None`` when the file leaves it unconstrained. An application that the
    file does not name is unconstrained as well. ``degraded`` and
    ``fail_safe`` hold the bounds that the file states for modes of that
    kind (``None``: explicitly unconstrained); a mode without one of its own
    takes ``period``. ``process_safety_time`` holds the bounds on the
    takeover latency; an application without an entry has none."""
    period: Mapping[str, int | None]
    degraded: Mapping[str, int | None] = field(default_factory=dict)
    fail_safe: Mapping[str, int | None] = field(default_factory=dict)
    process_safety_time: Mapping[str, int | None] = field(default_factory=dict)

    def __post_init__(self) -> None:
        for name in ("period", "degraded", "fail_safe", "process_safety_time"):
            object.__setattr__(self, name, MappingProxyType(dict(getattr(self, name))))

    def period_bound(self, app: str, mode: str = "nominal") -> int | None:
        """The bound on the period of ``app`` in a mode of kind ``mode``."""
        if mode not in MODE_KINDS:
            raise ValueError(f"mode kind {mode!r} is not one of {list(MODE_KINDS)}")
        own = {"degraded": self.degraded, "fail_safe": self.fail_safe}.get(mode, {})
        if app in own:
            return own[app]
        return self.period.get(app)

    def pst(self, app: str) -> int | None:
        """The process safety time of ``app``, the bound on its takeover
        latency; ``None``: unconstrained."""
        return self.process_safety_time.get(app)


def parse_constraints(path: str | Path) -> DesignConstraints:
    r = Reader(str(path), "designConstraints")
    bounds: dict[str, dict[str, int | None]] = {"period": {}, "degraded_period": {},
                                                 "fail_safe_period": {},
                                                 "process_safety_time": {}}
    for c in r.root.findall("constraint"):
        app = r.text(c, "app_name")
        if app in bounds["period"]:
            raise r.error(c, "a second constraint for this application")
        for attr, found in bounds.items():
            if attr != "period" and attr not in c.attrib:
                continue
            bound = r.integer(c, attr, -1, minimum=-1)
            if bound == 0:
                raise r.error(c, f"{attr}=0: use a positive bound, or -1 for none")
            found[app] = None if bound == -1 else bound
    if not bounds["period"]:
        raise InputError("no <constraint>", path=r.path)
    return DesignConstraints(bounds["period"], bounds["degraded_period"],
                             bounds["fail_safe_period"], bounds["process_safety_time"])
