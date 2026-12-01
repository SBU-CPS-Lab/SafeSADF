"""The design data model (safesadf.design) and its JSON form.

The JSON round trip must be the identity in both directions: a design written
and read back is the same design, and canonical text read and written back is
the same text. Every structural rule is exercised by a malformed design that
must be rejected with a message naming the element at fault. Names, slots and
SILs here are illustrative.
"""
from __future__ import annotations

import ast
import json
import random
from pathlib import Path

import pytest

from safesadf import design as design_module
from safesadf.design import (FORMAT_VERSION, CoreConfig, Design, DesignError, PatternChoice,
                             split_node)

SEEDS = range(200)

SMALL = Design(
    patterns={"app.a": PatternChoice("low_sil_doer_checker"),
              "app.b": PatternChoice("none")},
    cores={4: CoreConfig("fast", sil=2), 1: CoreConfig("slow", sil=0, partitioned=True)},
    scenarios={"nominal": {4: ["app.a", "app.a_chk"], 1: ["app.b"]},
               "post": {1: ["app.a_chk", "app.b"]}},
    problem="example")

SMALL_JSON = """\
{
  "format": "safesadf-design",
  "version": 1,
  "problem": "example",
  "patterns": {
    "app.a": {
      "pattern": "low_sil_doer_checker",
      "variant": "default"
    },
    "app.b": {
      "pattern": "none",
      "variant": "default"
    }
  },
  "cores": [
    {
      "slot": 1,
      "mode": "slow",
      "sil": 0,
      "partitioned": true
    },
    {
      "slot": 4,
      "mode": "fast",
      "sil": 2,
      "partitioned": false
    }
  ],
  "scenarios": {
    "nominal": [
      {
        "slot": 1,
        "order": [
          "app.b"
        ]
      },
      {
        "slot": 4,
        "order": [
          "app.a",
          "app.a_chk"
        ]
      }
    ],
    "post": [
      {
        "slot": 1,
        "order": [
          "app.a_chk",
          "app.b"
        ]
      }
    ]
  }
}
"""


def random_design(seed: int) -> Design:
    """A structurally valid design with random names, slots, orders and settings."""
    rng = random.Random(seed)
    apps = [f"app{i}" for i in range(rng.randint(1, 3))]
    actors = [f"{app}.a{j}" for app in apps for j in range(rng.randint(1, 4))]
    nodes = [f"{a}__{rng.randint(0, 5)}" if rng.random() < 0.3 else a for a in actors]
    nodes += [f"{a}_chk" for a in actors if rng.random() < 0.4]
    patterns = {a: PatternChoice(rng.choice(["none", "duplex_standby", "tmr"]),
                                 rng.choice(["default", "hot", "cold"])) for a in actors}
    slots = rng.sample(range(12), rng.randint(1, 5))
    scenarios: dict[str, dict[int, list[str]]] = {}
    used: set[int] = set()
    for s in range(rng.randint(1, 4)):
        firing = rng.sample(nodes, rng.randint(1, len(nodes)))
        orders: dict[int, list[str]] = {}
        for n in firing:
            orders.setdefault(rng.choice(slots), []).append(n)
        used.update(orders)
        scenarios[f"s{s}"] = orders
    cores = {slot: CoreConfig(rng.choice(["m0", "m1"]), rng.randint(0, 4), rng.random() < 0.5)
             for slot in used}
    return Design(patterns, cores, scenarios,
                  problem=rng.choice([None, f"problem{seed}"]))


# --------------------------------------------------------------------------
# Round trip
# --------------------------------------------------------------------------
def test_json_form_of_a_small_design():
    assert SMALL.to_json() == SMALL_JSON


def test_round_trip_of_a_small_design():
    assert Design.from_json(SMALL.to_json()) == SMALL
    assert Design.from_json(SMALL_JSON).to_json() == SMALL_JSON


@pytest.mark.parametrize("seed", SEEDS)
def test_round_trip_is_the_identity(seed):
    d = random_design(seed)
    text = d.to_json()
    back = Design.from_json(text)
    assert back == d
    assert back.to_json() == text
    for s in d.scenarios:
        assert back.binding(s) == d.binding(s)


def test_save_and_load(tmp_path):
    path = tmp_path / "design.json"
    SMALL.save(path)
    assert path.read_text() == SMALL_JSON
    assert Design.load(path) == SMALL


def test_equal_designs_written_in_another_order_give_the_same_text():
    shuffled = Design(dict(reversed(SMALL.patterns.items())),
                      dict(reversed(SMALL.cores.items())),
                      {"post": SMALL.scenarios["post"], "nominal": SMALL.scenarios["nominal"]},
                      problem="example")
    assert shuffled == SMALL
    assert shuffled.to_json() == SMALL_JSON


def test_order_within_a_core_is_significant():
    swapped = Design(SMALL.patterns, SMALL.cores,
                     {"nominal": {4: ["app.a_chk", "app.a"], 1: ["app.b"]},
                      "post": SMALL.scenarios["post"]}, problem="example")
    assert swapped != SMALL


# --------------------------------------------------------------------------
# Derived quantities
# --------------------------------------------------------------------------
def test_binding_follows_from_the_orders():
    assert SMALL.binding("nominal") == {"app.a": 4, "app.a_chk": 4, "app.b": 1}
    assert SMALL.binding("post") == {"app.a_chk": 1, "app.b": 1}
    assert SMALL.used_slots() == {1, 4}
    with pytest.raises(KeyError, match="no scenario 'takeover'"):
        SMALL.binding("takeover")


def test_split_node():
    assert split_node("app.a__2") == ("app", "a__2")
    assert split_node("my.app.a") == ("my.app", "a")
    for bad in ("a", ".a", "app.", "app. a"):
        with pytest.raises(DesignError, match="<application>.<node>"):
            split_node(bad)


def test_design_is_immutable():
    with pytest.raises(AttributeError):
        SMALL.problem = "other"
    with pytest.raises(TypeError):
        SMALL.cores[7] = CoreConfig("fast", 1)
    with pytest.raises(TypeError):
        SMALL.scenarios["nominal"][4] = ("app.b",)


# --------------------------------------------------------------------------
# Malformed designs
# --------------------------------------------------------------------------
def _doc() -> dict:
    return json.loads(SMALL_JSON)


def _set(path: list, value):
    def mutate(doc):
        target = doc
        for key in path[:-1]:
            target = target[key]
        if value is _DELETE:
            del target[path[-1]]
        elif isinstance(target, list) and path[-1] == len(target):
            target.append(value)
        else:
            target[path[-1]] = value
    return mutate


_DELETE = object()

MALFORMED = {
    "wrong format": (_set(["format"], "other"), "format 'other'"),
    "newer version": (_set(["version"], FORMAT_VERSION + 1), "version 2 is not supported"),
    "version as text": (_set(["version"], "1"), "version '1'"),
    "unknown key": (_set(["objectives"], {}), "unknown key 'objectives'"),
    "missing key": (_set(["cores"], _DELETE), "missing key 'cores'"),
    "problem not text": (_set(["problem"], None), "problem must be a non-empty string"),
    "no actors": (_set(["patterns"], {}), "at least one actor"),
    "actor name unqualified": (_set(["patterns", "a"], {"pattern": "none", "variant": "default"}),
                               "'a' must have the form"),
    "pattern choice misspelt": (_set(["patterns", "app.a"], {"pattern": "none", "varaint": "x"}),
                                "patterns\\['app.a'\\]: unknown key 'varaint'"),
    "empty pattern": (_set(["patterns", "app.a", "pattern"], ""), "pattern must be"),
    "cores not a list": (_set(["cores"], {}), "cores must be a list"),
    "negative slot": (_set(["cores", 0, "slot"], -1), "cores\\[0\\]: a slot is a non-negative"),
    "slot as bool": (_set(["cores", 0, "slot"], True), "a slot is a non-negative integer"),
    "slot listed twice": (_set(["cores", 1, "slot"], 1), "slot 1 is listed twice"),
    "SIL out of range": (_set(["cores", 1, "sil"], 5), "slot 4\\): sil must be an integer"),
    "SIL as bool": (_set(["cores", 1, "sil"], True), "sil must be an integer"),
    "partitioned not bool": (_set(["cores", 0, "partitioned"], 1), "partitioned must be true"),
    "unused core": (_set(["cores", 2], {"slot": 9, "mode": "fast", "sil": 0,
                                        "partitioned": False}), "slots \\[9\\], which no"),
    "no scenarios": (_set(["scenarios"], {}), "at least one health scenario"),
    "bad scenario name": (_set(["scenarios", "post-fault"], [{"slot": 1, "order": ["app.b"]}]),
                          "scenario name 'post-fault'"),
    "scenario binds nothing": (_set(["scenarios", "post"], []), "scenario 'post' binds no node"),
    "empty order": (_set(["scenarios", "post", 0, "order"], []), "empty static order"),
    "slot without config": (_set(["scenarios", "post", 0, "slot"], 7),
                            "slot 7: the slot has no entry in cores"),
    "second order for a slot": (_set(["scenarios", "nominal", 1, "slot"], 1),
                                "slot 1 has a second order"),
    "node bound twice": (_set(["scenarios", "nominal", 1, "order"], ["app.a", "app.b"]),
                         "node 'app.b' is already bound to slot 1"),
    "node twice on a core": (_set(["scenarios", "post", 0, "order"], ["app.b", "app.b"]),
                             "node 'app.b' is already bound"),
    "node of unknown app": (_set(["scenarios", "post", 0, "order"], ["other.b"]),
                            "application 'other', which has no actor"),
    "node not text": (_set(["scenarios", "post", 0, "order"], [3]), "node name 3"),
    "order not a list": (_set(["scenarios", "post", 0, "order"], "app.b"), "order must be a list"),
}


@pytest.mark.parametrize("mutate, message", MALFORMED.values(), ids=MALFORMED.keys())
def test_malformed_designs_are_rejected(mutate, message):
    doc = _doc()
    mutate(doc)
    with pytest.raises(DesignError, match=message):
        Design.from_json(json.dumps(doc))


def test_invalid_json_and_duplicate_keys_are_rejected():
    with pytest.raises(DesignError, match="not valid JSON"):
        Design.from_json(SMALL_JSON[:-3])
    duplicate = SMALL_JSON.replace('"problem": "example",',
                                   '"problem": "example",\n  "problem": "other",')
    with pytest.raises(DesignError, match="key 'problem' appears twice"):
        Design.from_json(duplicate)
    with pytest.raises(DesignError, match="the design must be an object"):
        Design.from_json("[]")


def test_load_names_the_file(tmp_path):
    path = tmp_path / "broken.json"
    path.write_text(SMALL_JSON.replace('"sil": 2', '"sil": 7'))
    with pytest.raises(DesignError, match=r"broken\.json: cores\[1\]"):
        Design.load(path)
    with pytest.raises(DesignError, match="cannot be read"):
        Design.load(tmp_path / "missing.json")


def test_designs_built_in_memory_obey_the_same_rules():
    with pytest.raises(DesignError, match="already bound"):
        Design(SMALL.patterns, {1: CoreConfig("slow", 0)}, {"s": {1: ["app.a", "app.a"]}})
    with pytest.raises(DesignError, match="is not a PatternChoice"):
        Design({"app.a": "none"}, {1: CoreConfig("slow", 0)}, {"s": {1: ["app.a"]}})
    with pytest.raises(DesignError, match="a slot is a non-negative integer"):
        Design(SMALL.patterns, {"1": CoreConfig("slow", 0)}, {"s": {"1": ["app.a"]}})
    with pytest.raises(DesignError, match="sil must be"):
        CoreConfig("slow", -1)


def test_design_module_imports_nothing_from_the_package():
    # decode, evaluate and search share the module; nothing it imports may
    # depend on them (docs/architecture.md#import-rule)
    source = Path(design_module.__file__).read_text()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ImportFrom):
            assert node.level == 0 and not (node.module or "").startswith("safesadf"), \
                f"line {node.lineno}: imports {node.module!r}"
        elif isinstance(node, ast.Import):
            assert not any(a.name.startswith("safesadf") for a in node.names), f"line {node.lineno}"
