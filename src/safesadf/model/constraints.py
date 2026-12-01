"""Design constraints: a period bound per application.

Derived from SafeDSE (``parse_design_constraints`` in ``tools/sdf3.py``,
BSD-3-Clause, see NOTICE). ``period="-1"`` in the file means unconstrained.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType

from ._xml import Reader
from .errors import InputError


@dataclass(frozen=True)
class DesignConstraints:
    """``period[app]`` is the bound on the period of application ``app``, or
    ``None`` when the file leaves it unconstrained. An application that the
    file does not name is unconstrained as well."""
    period: Mapping[str, int | None]

    def __post_init__(self) -> None:
        object.__setattr__(self, "period", MappingProxyType(dict(self.period)))

    def period_bound(self, app: str) -> int | None:
        return self.period.get(app)


def parse_constraints(path: str | Path) -> DesignConstraints:
    r = Reader(str(path), "designConstraints")
    period: dict[str, int | None] = {}
    for c in r.root.findall("constraint"):
        app = r.text(c, "app_name")
        if app in period:
            raise r.error(c, "a second constraint for this application")
        bound = r.integer(c, "period", -1, minimum=-1)
        if bound == 0:
            raise r.error(c, "period=0: use a positive bound, or -1 for none")
        period[app] = None if bound == -1 else bound
    if not period:
        raise InputError("no <constraint>", path=r.path)
    return DesignConstraints(period)
