"""Writer for SDF3's FSM-SADF XML format.

Each scenario gets a scenario graph of its own. Ports are numbered per channel
and written with their rate twice: on the port of the scenario graph (the
default rate) and in the scenario's actor properties (the rate in that
scenario), which is where SDF3 reads scenario-specific rates. Every actor has
one execution time, on a single processor type, because the binding has
already been resolved. Every scenario has reward 1, so throughput is counted
in graph iterations per time unit.

For the latency analysis, the actors named in ``outputs`` get the type
``output`` (SDF3 counts their firings as the outputs), and ``regex`` adds the
scenario sequence that ``--algo latency-regex`` analyses. Every other actor's
type is its name.
"""
from __future__ import annotations

import xml.etree.ElementTree as ET

from collections.abc import Collection

from safesadf.model.fsmsadf import FsmSadf, Scenario

PROCESSOR_TYPE = "core"


def _graph_name(s: Scenario) -> str:
    return f"graph__{s.name}"


def _ports(s: Scenario) -> dict[str, list[tuple[str, str, int]]]:
    """Per actor: (port name, direction, rate), in channel order."""
    ports: dict[str, list[tuple[str, str, int]]] = {a: [] for a in s.exec_time}
    for i, c in enumerate(s.channels):
        ports[c.src].append((f"o{i}", "out", c.prod))
        ports[c.dst].append((f"i{i}", "in", c.cons))
    return ports


def to_element(model: FsmSadf, outputs: Collection[str] = (),
               regex: str | None = None) -> ET.Element:
    root = ET.Element("sdf3", type="fsmsadf", version="1.0")
    app = ET.SubElement(root, "applicationGraph", name=model.name)

    graphs = ET.SubElement(app, "fsmsadf")
    for s in model.scenarios:
        g = ET.SubElement(graphs, "scenariograph", name=_graph_name(s), type=_graph_name(s))
        ports = _ports(s)
        for actor in s.exec_time:
            a = ET.SubElement(g, "actor", name=actor,
                              type="output" if actor in outputs else actor)
            for pname, direction, rate in ports[actor]:
                ET.SubElement(a, "port", name=pname, type=direction, rate=str(rate))
        for i, c in enumerate(s.channels):
            initial = len(c.tokens) + c.free
            attrs = {"name": c.name, "srcActor": c.src, "srcPort": f"o{i}",
                     "dstActor": c.dst, "dstPort": f"i{i}",
                     "initialTokens": str(initial)}
            if initial:
                # SDF3 requires the attribute on every channel with initial
                # tokens; the tokens beyond the named ones are not persistent
                attrs["persistentTokenNames"] = ",".join(c.tokens)
            ET.SubElement(g, "channel", attrs)

    props = ET.SubElement(app, "fsmsadfProperties")
    scenarios = ET.SubElement(props, "scenarios")
    for s in model.scenarios:
        sn = ET.SubElement(scenarios, "scenario", name=s.name, graph=_graph_name(s),
                           reward="1")
        ports = _ports(s)
        for actor, t in s.exec_time.items():
            ap = ET.SubElement(sn, "actorProperties", actor=actor)
            proc = ET.SubElement(ap, "processor", type=PROCESSOR_TYPE, default="true")
            ET.SubElement(proc, "executionTime", time=str(t))
            for pname, _, rate in ports[actor]:
                ET.SubElement(ap, "port", name=pname, rate=str(rate))

    fsm_attrs = {"initialstate": model.initial}
    if model.detector is not None:
        fsm_attrs["detector"] = model.detector
    fsm = ET.SubElement(app, "fsm", fsm_attrs)
    for q in model.states:
        st = ET.SubElement(fsm, "state", name=q.name, scenario=q.scenario)
        for d in q.successors:
            ET.SubElement(st, "transition", destination=d)
    if regex is not None:
        ET.SubElement(app, "regex", string=regex)
    return root


def to_xml(model: FsmSadf, outputs: Collection[str] = (), regex: str | None = None) -> str:
    root = to_element(model, outputs, regex)
    ET.indent(root)
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(root, encoding="unicode") + "\n"
