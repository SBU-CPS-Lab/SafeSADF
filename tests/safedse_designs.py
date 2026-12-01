"""Conversion of SafeDSE solutions into Designs.

SafeDSE writes an instance as a MiniZinc data file (``out/<name>.dzn``) and a
solution as JSON (``out/<name>.sol.json``). :func:`convert` reads both and
returns the same design as a :class:`Design`: the pinned files in
``tests/designs/`` were made with it, and with ``SAFEDSE`` set the tests make
them again and compare.

The conversion:

* patterns: ``pat`` of every base actor, by ``pat_name``;
* nodes: SafeDSE's ``owner~k`` is component slot ``owner_c<k>``;
* binding: ``proc`` (1-based) is the slot index plus one; the platform's
  slots must have the core types and cards of the instance's ``ctype`` and
  ``fcr``;
* static orders: from the heads (``ishead``) along ``succ`` (0 ends the
  chain), with the nodes that do not fire (``active`` false) left out, as
  SafeDSE's verifier splices them out;
* cores: ``pmode`` (1-based, the core type's mode order), ``csil`` and
  ``partition`` of every slot that holds a node that fires.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from safesadf.design import CoreConfig, Design, PatternChoice
from safesadf.model.problem import Problem

SCENARIO = "nominal"


def read_dzn(path: Path) -> dict[str, str]:
    text = "\n".join(line for line in path.read_text().splitlines()
                     if not line.lstrip().startswith("%"))
    out = {}
    for stmt in text.split(";"):
        m = re.match(r"\s*(\w+)\s*=\s*(.*)\Z", stmt, re.S)
        if m:
            out[m.group(1)] = m.group(2).strip()
    return out


def items(v: str) -> list[str]:
    body = v[v.index("[") + 1:v.rindex("]")]
    return [x.strip().strip('"') for x in body.split(",") if x.strip()]


def node_name(dzn_node: str) -> tuple[str, str]:
    app, bare = dzn_node.split(".", 1)
    owner, _, k = bare.partition("~")
    return app, (f"{owner}_c{k}" if k else owner)


def convert(dzn: Path, sol: Path, problem: Problem, name: str | None = None) -> Design:
    d = read_dzn(dzn)
    s = json.loads(sol.read_text())
    nodes = [f"{a}.{n}" for a, n in map(node_name, items(d["node_name"]))]
    if any(int(k) != 0 for k in items(d["copy_index"])):
        raise ValueError("multi-rate instances are not handled by this conversion")

    # the instance's slots are the platform's
    models = items(d["core_model"])
    ctype, fcr = (list(map(int, items(d[k]))) for k in ("ctype", "fcr"))
    slots = problem.platform.slots
    assert [models[t - 1] for t in ctype] == [sl.core_type.model for sl in slots]
    assert [f - 1 for f in fcr] == [sl.fcr for sl in slots]

    pats = items(d["pat_name"])
    owner = list(map(int, items(d["par_owner"])))
    parents = [f"{a}.{n}" for a, n in map(node_name, items(d["parent_name"]))]
    patterns = {parents[i]: PatternChoice(pats[s["pat"][i] - 1])
                for i in range(len(parents)) if owner[i] == i + 1}

    active, proc, succ, head = s["active"], s["proc"], s["succ"], s["ishead"]
    orders: dict[int, list[str]] = {}
    for i in range(len(nodes)):
        if not head[i]:
            continue
        chain, j = [], i
        while True:
            chain.append(j)
            if succ[j] == 0:
                break
            j = succ[j] - 1
        assert all(proc[k] == proc[i] for k in chain)
        fired = [nodes[k] for k in chain if active[k]]
        if fired:
            assert proc[i] - 1 not in orders
            orders[proc[i] - 1] = fired
    assert sorted(n for o in orders.values() for n in o) == \
        sorted(nodes[i] for i in range(len(nodes)) if active[i])

    cores = {}
    for slot in orders:
        ct = slots[slot].core_type
        cores[slot] = CoreConfig(ct.modes[s["pmode"][slot] - 1].name, s["csil"][slot],
                                 bool(s["partition"][slot]))
    return Design(patterns, cores, {SCENARIO: orders}, problem=name)
