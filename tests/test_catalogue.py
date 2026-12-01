"""The pattern catalogue: SafeDSE's three catalogue files load unchanged, and
every class of malformed record is rejected with a message that names the
file, the record and the fault (docs/design.md#pattern-catalogue)."""
from __future__ import annotations

import copy
from pathlib import Path

import pytest
import yaml

from safesadf.model import InputError, load_problem
from safesadf.model.catalogue import (
    Component, GeneralScenario, Pattern, PatternEdge, Placement, faults_of, load_catalogue,
    pattern_from_record)

DATA = Path(__file__).resolve().parent.parent / "data"

CATALOGUES = {
    "patterns.yaml": ("none", "low_sil_doer_checker", "same_cpu_doer_checker",
                      "two_of_two_high_sil", "high_sil_isolated_checker",
                      "mixed_sil_doer_checker", "dual_two_of_two", "one_of_two_failover",
                      "low_sil_diverse_doer_checker"),
    "patterns_explicit_voter.yaml": ("none", "nvp_three_version"),
    "patterns_explicit_voter_demo.yaml": ("none", "low_sil_diverse_doer_checker",
                                          "nvp_three_version"),
}


@pytest.mark.parametrize("name", sorted(CATALOGUES))
def test_catalogue_loads(name: str) -> None:
    cat = load_catalogue(DATA / name)
    assert cat.ids == CATALOGUES[name]


def test_records_keep_every_field() -> None:
    cat = load_catalogue(DATA / "patterns.yaml")
    p = cat.pattern("two_of_two_high_sil")
    assert p.components == (Component("channel_b", "<owner>", 0),)
    assert p.edges == (PatternEdge("owner", "channel_b", 0), PatternEdge("channel_b", "owner", 1))
    assert p.input_fanout == ("channel_b",)
    assert p.placement == (Placement("DIFFERENT_FCR", ("owner", "channel_b"), "random_hw"),
                           Placement("DIVERSE", ("owner", "channel_b"), "systematic_sw"))
    assert p.achieves_sil == (3, 4)
    assert p.covers_faults == ("random_hw", "systematic_sw")
    assert (p.failure_mode, p.voter, p.output_from) == ("silent", "folded", "owner")
    assert dict(p.dev_cost_multiplier) == {"channel_b": 1.0}
    assert dict(p.dev_cost_multiplier_diverse) == {"channel_b": 2.0}
    assert p.recurring_cost_units == 2
    assert [s.id for s in p.scenarios] == ["SC1", "SC2", "SC3", "SC4"]
    assert p.scenarios[1].covers == "random_hw"
    assert p.tactics == ("Replication Redundancy", "Comparison", "Voting", "Diverse Redundancy")
    assert p.source == ("koopman", "Two Channel (2-of-2)")
    assert p.description.startswith("Two channels")
    assert p.roles == ("owner", "channel_b")
    nvp = load_catalogue(DATA / "patterns_explicit_voter.yaml").pattern("nvp_three_version")
    assert (nvp.voter, nvp.output_from, nvp.failure_mode) == ("explicit", "voter", "masking")
    assert nvp.component("voter").wcet_key("CC") == "voter_CC"


def test_none_is_capped_at_sil_1() -> None:
    # SafeDSE's catalogue test: from SIL 2 up IEC 61508 expects diagnostics
    none = load_catalogue(DATA / "patterns.yaml").pattern("none")
    assert max(none.achieves_sil) == 1


def test_placement_relations_depend_on_the_fault_model() -> None:
    p = load_catalogue(DATA / "patterns.yaml").pattern("two_of_two_high_sil")
    assert [pl.relation for pl in p.placements(faults_of("random_hw"))] == ["DIFFERENT_FCR"]
    assert [pl.relation for pl in p.placements(faults_of("systematic_sw"))] == ["DIVERSE"]
    assert [pl.relation for pl in p.placements(faults_of("both"))] == ["DIFFERENT_FCR", "DIVERSE"]
    assert p.admits(3, faults_of("both")) and not p.admits(2, faults_of("random_hw"))
    with pytest.raises(InputError, match="fault model"):
        faults_of("cosmic_rays")


# ---------------------------------------------------------------------------
# Malformed records
# ---------------------------------------------------------------------------
def _base() -> dict:
    """low_sil_doer_checker as SafeDSE writes it: a valid record to break."""
    recs = yaml.safe_load((DATA / "patterns.yaml").read_text())["patterns"]
    return copy.deepcopy(next(r for r in recs if r["id"] == "low_sil_doer_checker"))


def _set(**kw):
    def change(r: dict) -> None:
        r.update(kw)
    return change


def _drop(key):
    def change(r: dict) -> None:
        del r[key]
    return change


def _explicit(**kw):
    """A record turned into an explicit-voter pattern, then changed."""
    def change(r: dict) -> None:
        r.update(voter="explicit", output_from="voter",
                 components=[{"role": "checker", "wcet_type": "checker_<owner>"},
                             {"role": "voter", "wcet_type": "voter_<owner>"}],
                 edges=[{"from": "owner", "to": "voter", "tokens": 0},
                        {"from": "checker", "to": "voter", "tokens": 0}])
        r.update(kw)
    return change


# (class, change to a valid record, a phrase of the message)
SAFEDSE_CLASSES = [
    ("edge names an unknown role",
     _set(edges=[{"from": "owner", "to": "ghost", "tokens": 0},
                 {"from": "checker", "to": "owner", "tokens": 1}]),
     "edge references unknown role 'ghost'"),
    ("input_fanout names an unknown role", _set(input_fanout=["ghost"]),
     "input_fanout references unknown role 'ghost'"),
    ("placement names an unknown role",
     _set(placement=[{"relation": "DIFFERENT", "members": ["owner", "ghost"]}]),
     "placement references unknown role 'ghost'"),
    ("unknown placement relation",
     _set(placement=[{"relation": "FAR_APART", "members": ["owner", "checker"]}]),
     "unknown placement relation 'FAR_APART'"),
    ("a cycle without an initial token",
     _set(edges=[{"from": "owner", "to": "checker", "tokens": 0},
                 {"from": "checker", "to": "owner", "tokens": 0}]),
     "carries no initial token and will deadlock"),
    ("Koopman's Attempted High SIL Doer/Checker",
     _set(failure_mode="silent", achieves_sil=[3],
          placement=[{"relation": "SAME", "members": ["owner", "checker"]}]),
     "Attempted High SIL Doer/Checker"),
    ("SIL 3 claimed with no redundancy",
     _set(components=[], edges=[], input_fanout=[], placement=[], scenarios=[],
          achieves_sil=[3]),
     "claims SIL 3 with no redundant component"),
    ("duplicate scenario ids",
     _set(scenarios=[{"id": "SC1", "text": "a", "tactics": []},
                     {"id": "SC1", "text": "b", "tactics": []}]),
     "duplicate scenario ids"),
    ("a scenario without text", _set(scenarios=[{"id": "SC1", "text": " ", "tactics": []}]),
     "scenario SC1 has no text"),
    ("a scenario invokes an undeclared tactic",
     _set(scenarios=[{"id": "SC1", "text": "a", "tactics": ["Voting"]}]),
     "invokes tactic 'Voting', which the pattern does not declare"),
    ("components without a general scenario", _set(scenarios=[]),
     "states no general scenario"),
    ("an explicit voter whose output still comes from the owner",
     _explicit(output_from="owner"), "voter=explicit but output_from is still 'owner'"),
    ("an explicit voter that is not a component", _explicit(output_from="checker_9"),
     "output_from='checker_9' is not one of this pattern's components"),
    ("an explicit voter with one input",
     _explicit(edges=[{"from": "owner", "to": "voter", "tokens": 0},
                      {"from": "checker", "to": "owner", "tokens": 1}]),
     "has 1 incoming edge(s)"),
    ("an explicit voter fed over an edge with initial tokens",
     _explicit(edges=[{"from": "owner", "to": "voter", "tokens": 0},
                      {"from": "checker", "to": "voter", "tokens": 1}]),
     "compare results from different iterations"),
    ("a folded voter whose output does not come from the owner", _set(output_from="checker"),
     "output_from='checker' but voter=folded"),
    ("not SDF-compatible", _set(sdf_compatible=False), "sdf_compatible=false"),
]

ADDED_CLASSES = [
    ("an unknown key", _set(colour="red"), "unknown key 'colour'"),
    ("no id", _drop("id"), "lacks the key 'id'"),
    ("an id that is not an identifier", _set(id="low sil"), "must be an identifier"),
    ("an id with '__'", _set(id="low__sil"), "must be an identifier"),
    ("a role declared twice",
     _set(components=[{"role": "checker", "wcet_type": "checker_<owner>"},
                      {"role": "checker", "wcet_type": "checker_<owner>"}]),
     "role 'checker' is declared twice"),
    ("a component named owner",
     _set(components=[{"role": "owner", "wcet_type": "checker_<owner>"}]),
     "may not take the role name 'owner'"),
    ("a component without a role", _set(components=[{"wcet_type": "x"}]),
     "component lacks the key 'role'"),
    ("an unknown component key",
     _set(components=[{"role": "checker", "wcet": "x"}]), "unknown key 'wcet'"),
    ("a component not connected to the owner",
     _set(components=[{"role": "checker", "wcet_type": "checker_<owner>"},
                      {"role": "spare", "wcet_type": "<owner>"}]),
     "['spare'] are not connected to the owner"),
    ("negative initial tokens",
     _set(edges=[{"from": "owner", "to": "checker", "tokens": -1},
                 {"from": "checker", "to": "owner", "tokens": 1}]),
     "tokens must be a non-negative integer"),
    ("tokens given as a boolean",
     _set(edges=[{"from": "owner", "to": "checker", "tokens": 0},
                 {"from": "checker", "to": "owner", "tokens": True}]),
     "tokens must be a non-negative integer"),
    ("owner in input_fanout", _set(input_fanout=["owner"]), "input_fanout names 'owner'"),
    ("a placement with one member",
     _set(placement=[{"relation": "DIFFERENT", "members": ["owner"]}]),
     "needs at least two distinct members"),
    ("a placement for an unknown fault class",
     _set(placement=[{"relation": "DIFFERENT", "members": ["owner", "checker"],
                      "for": "cosmic"}]),
     "for='cosmic' is not a fault class"),
    ("a SIL outside 0 to 4", _set(achieves_sil=[1, 5]), "5 is not a SIL 0 to 4"),
    ("no SIL", _set(achieves_sil=[]), "achieves_sil is empty"),
    ("an unknown fault class", _set(covers_faults=["cosmic"]), "'cosmic' is not a fault class"),
    ("no fault class", _set(covers_faults=[]), "covers_faults is empty"),
    ("an unknown failure mode", _set(failure_mode="loud"), "failure_mode 'loud'"),
    ("an unknown voter kind", _set(voter="majority"), "voter 'majority'"),
    ("a negative recurring cost", _set(recurring_cost_units=-2),
     "recurring_cost_units must be a non-negative integer"),
    ("a negative cost multiplier", _set(dev_cost_multiplier={"checker": -1}),
     "must be a non-negative number"),
    ("sdf_compatible not a boolean", _set(sdf_compatible="yes"),
     "'sdf_compatible' must be true or false"),
    ("a list given as a scalar", _set(achieves_sil=2), "'achieves_sil' must be a list"),
]


def _write(tmp_path: Path, records: list) -> Path:
    path = tmp_path / "catalogue.yaml"
    path.write_text(yaml.safe_dump({"patterns": records}, sort_keys=False))
    return path


@pytest.mark.parametrize("label, change, phrase", SAFEDSE_CLASSES + ADDED_CLASSES,
                         ids=[c[0] for c in SAFEDSE_CLASSES + ADDED_CLASSES])
def test_malformed_record_is_rejected(tmp_path: Path, label, change, phrase) -> None:
    rec = _base()
    change(rec)
    path = _write(tmp_path, [rec])
    with pytest.raises(InputError) as info:
        load_catalogue(path)
    message = str(info.value)
    assert phrase in message, message
    assert message.startswith(str(path)), message
    assert "pattern " in message or "record " in message


def test_base_record_is_valid(tmp_path: Path) -> None:
    assert load_catalogue(_write(tmp_path, [_base()])).ids == ("low_sil_doer_checker",)


def test_every_malformed_record_is_reported(tmp_path: Path) -> None:
    good, bad1, bad2 = _base(), _base(), _base()
    good["id"], bad1["id"], bad2["id"] = "good", "bad_one", "bad_two"
    bad1["sdf_compatible"] = False
    bad2["voter"] = "majority"
    bad2["achieves_sil"] = [7]
    with pytest.raises(InputError) as info:
        load_catalogue(_write(tmp_path, [good, bad1, bad2]))
    message = str(info.value)
    for phrase in ("pattern 'bad_one'", "sdf_compatible=false", "pattern 'bad_two'",
                   "voter 'majority'", "7 is not a SIL"):
        assert phrase in message
    assert "'good'" not in message


@pytest.mark.parametrize("text, phrase", [
    ("[]", "single key 'patterns'"),
    ("patterns: []", "non-empty list"),
    ("patterns: [1]", "record 0: a record is a mapping"),
    ("patterns: [{id: a,", "not valid YAML"),
    ("other: 1\npatterns: []", "single key 'patterns'"),
])
def test_malformed_file_is_rejected(tmp_path: Path, text: str, phrase: str) -> None:
    path = tmp_path / "c.yaml"
    path.write_text(text)
    with pytest.raises(InputError) as info:
        load_catalogue(path)
    assert phrase in str(info.value)


def test_duplicate_pattern_ids_are_rejected(tmp_path: Path) -> None:
    with pytest.raises(InputError, match="two patterns have the id 'low_sil_doer_checker'"):
        load_catalogue(_write(tmp_path, [_base(), _base()]))


def test_missing_file() -> None:
    with pytest.raises(InputError, match="file not found"):
        load_catalogue(DATA / "no_such_catalogue.yaml")


# SafeDSE's own rejection tests (tests/run_tests.py), as records built in memory
@pytest.mark.parametrize("kw, phrase", [
    (dict(id="attempted", components=[Component("c", "x")],
          edges=[PatternEdge("owner", "c", 0), PatternEdge("c", "owner", 1)],
          placement=[Placement("SAME", ("owner", "c"))], achieves_sil=[3],
          covers_faults=["random_hw"], failure_mode="silent",
          scenarios=[GeneralScenario("S", "t")]),
     "Attempted High SIL Doer/Checker"),
    (dict(id="deadlocks", components=[Component("r", "x")],
          edges=[PatternEdge("owner", "r", 0), PatternEdge("r", "owner", 0)],
          achieves_sil=[3], covers_faults=["random_hw"], scenarios=[GeneralScenario("S", "t")]),
     "carries no initial token"),
    (dict(id="bare", achieves_sil=[3], covers_faults=["random_hw"]),
     "claims SIL 3 with no redundant component"),
    (dict(id="nvp", components=[Component("v", "x")], edges=[PatternEdge("owner", "v", 0)],
          voter="explicit", achieves_sil=[3], covers_faults=["random_hw"],
          scenarios=[GeneralScenario("S", "t")]),
     "voter=explicit but output_from is still 'owner'"),
])
def test_pattern_built_in_memory_is_checked(kw: dict, phrase: str) -> None:
    with pytest.raises(InputError) as info:
        Pattern(**kw)
    assert phrase in str(info.value)
    assert f"pattern {kw['id']!r}" in str(info.value)


def test_pattern_from_record() -> None:
    assert pattern_from_record(_base()).id == "low_sil_doer_checker"
    with pytest.raises(InputError, match="a record is a mapping"):
        pattern_from_record([1])


# ---------------------------------------------------------------------------
# Problem file
# ---------------------------------------------------------------------------
def test_problem_file_names_the_catalogue() -> None:
    p = load_problem(DATA / "problems" / "rasta_patterns.yaml")
    assert p.catalogue is not None and p.catalogue.ids == CATALOGUES["patterns.yaml"]
    assert load_problem(DATA / "problems" / "rasta_mixed.yaml").catalogue is None


def test_problem_file_with_a_malformed_catalogue(tmp_path: Path) -> None:
    rec = _base()
    rec["voter"] = "majority"
    _write(tmp_path, [rec])
    spec = yaml.safe_load((DATA / "problems" / "rasta_patterns.yaml").read_text())
    for key in ("applications",):
        spec[key] = [str((DATA / "problems" / v).resolve()) for v in spec[key]]
    for key in ("platform", "wcet", "constraints", "safety", "cost_model"):
        spec[key] = str((DATA / "problems" / spec[key]).resolve())
    spec["patterns"] = "catalogue.yaml"
    (tmp_path / "p.yaml").write_text(yaml.safe_dump(spec))
    with pytest.raises(InputError, match="voter 'majority'") as info:
        load_problem(tmp_path / "p.yaml")
    assert "catalogue.yaml" in str(info.value)
