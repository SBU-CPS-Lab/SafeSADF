"""The WCET table: ``(task type, core type, mode) -> worst-case execution time``.

Derived from SafeDSE (``tools/sdf3.py``, ``WCETTable``, BSD-3-Clause, see
NOTICE). The table is the only source of timing for analysis, including for
the components that patterns add (their ``wcet_type`` keys are in the table
too). A missing ``(task, core type, mode)`` entry forbids that binding; an
actor without any entry is an error that names the element to add: silently
substituting a scaled value is how unpublishable numbers happen
(docs/design.md#wcet-table-and-forbidden-bindings).
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType

from ._xml import Reader
from .errors import InputError

DEFAULT = "default"


@dataclass(frozen=True)
class WcetTable:
    """``entries`` maps ``(task_type, processor, mode)`` to the time. A
    ``processor`` or ``mode`` that the file leaves out is ``"default"``."""
    entries: Mapping[tuple[str, str, str], int]
    path: str = "<memory>"
    _task_types: frozenset[str] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "entries", MappingProxyType(dict(self.entries)))
        # every lookup of an actor's key asks for them: collected once, not per call
        object.__setattr__(self, "_task_types", frozenset(k[0] for k in self.entries))

    def task_types(self) -> frozenset[str]:
        return self._task_types

    def get(self, task_type: str, processor: str, mode: str) -> int | None:
        """The time for this core type and mode, else for the core type
        ``"default"`` in the same mode, else ``None`` (the binding is forbidden)."""
        e = self.entries
        found = e.get((task_type, processor, mode))
        return found if found is not None else e.get((task_type, DEFAULT, mode))

    def require(self, task_type: str, processor: str, mode: str) -> int:
        found = self.get(task_type, processor, mode)
        if found is None:
            raise KeyError(
                f"{self.path}: no WCET for task_type={task_type!r} on processor={processor!r} "
                f"mode={mode!r}. Add:\n"
                f'  <mapping task_type="{task_type}">\n'
                f'    <wcet processor="{processor}" mode="{mode}" wcet="..."/>\n'
                f"  </mapping>")
        return found

    def key_for(self, actor_name: str, actor_type: str) -> str:
        """The table key of an actor: its name when the table knows it, else
        its type. DeSyDe's tables key on actor names, pattern components on
        task types."""
        return actor_name if actor_name in self.task_types() else actor_type


def parse_wcet(path: str | Path) -> WcetTable:
    r = Reader(str(path), "WCET_table")
    entries: dict[tuple[str, str, str], int] = {}
    for m in r.root.findall("mapping"):
        task = r.text(m, "task_type")
        for w in m.findall("wcet"):
            key = (task, r.text(w, "processor", DEFAULT), r.text(w, "mode", DEFAULT))
            value = r.integer(w, "wcet", minimum=0)
            if key in entries:
                raise r.error(w, f"a second entry for task_type={key[0]!r} "
                                 f"processor={key[1]!r} mode={key[2]!r}")
            entries[key] = value
    if not entries:
        raise InputError("no <mapping> with a <wcet> entry", path=r.path)
    return WcetTable(entries, r.path)
