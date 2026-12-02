"""The mode schema of pattern templates (docs/inputs.md#pattern-template-with-modes,
docs/design.md#pattern-templates-with-modes).

- the duplex and the doer/checker of ``data/patterns_modes.yaml`` load, with
  the variants and reactions that their sources give (the other records of
  the library: tests/test_library.py);
- SafeDSE's catalogue files still load, every record with one implicit
  variant in which every role fires;
- each class of ill-formed mode is rejected with a message that names the
  record and the fault, whether the record is read from a file or built in
  memory;
- a WCET key that a mode selects must be in the problem's WCET table.

The execution times in the tests are illustrative.
"""
from __future__ import annotations

import copy
from pathlib import Path

import pytest
import yaml

from safesadf import design
from safesadf.model import InputError, Problem, WcetTable, parse_platform, parse_sdf, parse_wcet
from safesadf.model.catalogue import (
    DEFAULT_VARIANT, OFF, ON, LocalMode, PatternTemplate, Reaction, RoleState, Variant,
    load_catalogue, pattern_from_record)

DATA = Path(__file__).resolve().parent.parent / "data"
MODES = DATA / "patterns_modes.yaml"
STATIC = ("patterns.yaml", "patterns_explicit_voter.yaml", "patterns_explicit_voter_demo.yaml")


def record(pid: str) -> dict:
    """The YAML record ``pid`` of the modes catalogue, to be damaged."""
    recs = yaml.safe_load(MODES.read_text())["patterns"]
    return copy.deepcopy(next(r for r in recs if r["id"] == pid))


def rejects(rec: dict, phrase: str) -> str:
    with pytest.raises(InputError) as info:
        pattern_from_record(rec)
    assert phrase in str(info.value), str(info.value)
    return str(info.value)


# ---------------------------------------------------------------------------
# The two records
# ---------------------------------------------------------------------------
def test_both_records_load() -> None:
    cat = load_catalogue(MODES)
    # `none` is SafeDSE's baseline record, for actors without protection
    assert cat.ids[:3] == ("none", "duplex_standby", "doer_checker_failsafe")
    assert [p.id for p in cat.patterns if p.has_modes][:2] == ["duplex_standby",
                                                               "doer_checker_failsafe"]
    static = load_catalogue(DATA / "patterns.yaml").pattern("none")
    assert cat.pattern("none") == static


def test_duplex_standby() -> None:
    p = load_catalogue(MODES).pattern("duplex_standby")
    assert p.detector == "detector" and p.roles == ("owner", "backup", "detector")
    assert (p.voter, p.output_from) == ("explicit", "detector")
    assert [v.id for v in p.all_variants] == ["hot", "warm", "cold"]
    hot, warm, cold = (p.variant(i).nominal for i in ("hot", "warm", "cold"))
    assert hot.state("backup") == ON and hot.fires("backup")
    assert warm.state("backup") == RoleState("wcet", "standby_<owner>") and warm.fires("backup")
    assert cold.state("backup") == OFF and not cold.fires("backup")
    assert cold.state("owner") == ON             # a role that a mode does not name is on
    # warm and cold take over in one iteration and then stay in the post-fault mode
    for v in ("warm", "cold"):
        (r,) = p.reactions_of(v)
        assert r.when_lost == ("owner",) and r.outcome == "operational"
        assert r.transition is not None and not r.transition.fires("owner")
        assert r.transition.state("backup") == RoleState("wcet", "takeover_<owner>")
        assert not r.post.fires("owner") and r.post.state("backup") == ON
    # hot standby already works: it switches without a takeover iteration
    (r,) = p.reactions_of("hot")
    assert r.transition is None and not r.post.fires("owner")
    assert p.mode_wcet_keys("P") == {"standby_P", "takeover_P"}


def test_doer_checker_failsafe() -> None:
    p = load_catalogue(MODES).pattern("doer_checker_failsafe")
    assert p.detector == "checker" and [v.id for v in p.all_variants] == [DEFAULT_VARIANT]
    (r,) = p.reactions_of(DEFAULT_VARIANT)
    assert (r.when_lost, r.outcome, r.transition) == (("owner",), "fail_safe", None)
    assert not r.post.fires("owner") and r.post.fires("checker")
    assert p.mode_wcet_keys("P") == frozenset()


def test_records_cite_publications_not_paths() -> None:
    for p in load_catalogue(MODES).patterns:
        if not p.has_modes:
            continue
        assert p.source and any("Armoush" in s or "Koopman" in s for s in p.source)
        assert not any("/" in s.split(",")[0] for s in p.source)


def test_yaml_booleans_are_role_states() -> None:
    """Unquoted on and off are booleans in YAML 1.1; both spellings are read."""
    rec = record("duplex_standby")
    rec["variants"] = {"hot": {"nominal": {"backup": "on"}}, "cold": {"nominal": {"backup": False}}}
    p = pattern_from_record(rec)
    assert p.variant("hot").nominal.state("backup") == ON
    assert p.variant("cold").nominal.state("backup") == OFF


# ---------------------------------------------------------------------------
# SafeDSE's records
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("name", STATIC)
def test_static_records_have_one_implicit_variant(name: str) -> None:
    for p in load_catalogue(DATA / name).patterns:
        assert not p.has_modes
        assert p.detector is None and p.variants == () and p.reactions == ()
        (v,) = p.all_variants
        assert v.id == DEFAULT_VARIANT and all(v.nominal.fires(r) for r in p.roles)
        assert p.reactions_of(DEFAULT_VARIANT) == ()
        assert p.mode_wcet_keys("X") == frozenset()


def test_the_implicit_variant_is_the_one_designs_name() -> None:
    assert DEFAULT_VARIANT == design.DEFAULT_VARIANT


def test_unknown_variant_is_an_error() -> None:
    with pytest.raises(KeyError, match="no variant 'warm'"):
        load_catalogue(DATA / "patterns.yaml").pattern("none").variant("warm")


# ---------------------------------------------------------------------------
# Ill-formed modes, from files
# ---------------------------------------------------------------------------
def test_unknown_role_in_a_mode() -> None:
    rec = record("duplex_standby")
    rec["variants"]["cold"]["nominal"] = {"spare": "off"}
    msg = rejects(rec, "names 'spare', which is not a role of the pattern")
    assert "pattern 'duplex_standby'" in msg and "variant 'cold'" in msg


def test_unknown_role_in_when_lost() -> None:
    rec = record("duplex_standby")
    rec["reactions"][0]["when_lost"] = ["owner", "spare"]
    rejects(rec, "when_lost names 'spare', which is not a role of the pattern")


def test_detector_must_be_a_role() -> None:
    rec = record("duplex_standby")
    rec["detector"] = "monitor"
    rejects(rec, "detector 'monitor' is not a role of the pattern")


def test_reactions_need_a_detector() -> None:
    rec = record("duplex_standby")
    del rec["detector"]
    rejects(rec, "has reactions but the record names no detector")


def test_the_detector_fires_in_the_nominal_mode() -> None:
    rec = record("duplex_standby")
    rec["variants"]["warm"]["nominal"] = {"detector": "off"}
    rejects(rec, "the detector 'detector' is off in the nominal mode")


def test_the_owner_fires_in_the_nominal_mode() -> None:
    rec = record("duplex_standby")
    rec["variants"]["warm"]["nominal"] = {"owner": "off"}
    rejects(rec, "the owner is off in the nominal mode")


def test_post_fault_mode_is_absorbing() -> None:
    """The lost role stays off: a post-fault mode that revives it is no
    absorbing mode of a single permanent fault."""
    rec = record("duplex_standby")
    rec["reactions"][0]["post"] = {"owner": "on", "backup": "on"}
    msg = rejects(rec, "the lost role 'owner' fires")
    assert "post-fault mode" in msg and "absorbing" in msg


def test_takeover_mode_keeps_the_lost_role_off() -> None:
    rec = record("duplex_standby")
    rec["reactions"][0]["transition"] = {"backup": {"wcet_type": "takeover_<owner>"}}
    rejects(rec, "takeover mode: the lost role 'owner' fires")


def test_takeover_lasts_one_iteration() -> None:
    """A transition is one mode; a sequence of modes would last several
    iterations."""
    rec = record("duplex_standby")
    one = rec["reactions"][0]["transition"]
    rec["reactions"][0]["transition"] = [one, one]
    rejects(rec, "'transition' is one mode, not a sequence: a takeover lasts one iteration")


def test_wcet_key_of_a_role_state() -> None:
    rec = record("duplex_standby")
    rec["variants"]["warm"]["nominal"] = {"backup": {"wcet_type": ""}}
    rejects(rec, "needs a non-empty key")
    rec["variants"]["warm"]["nominal"] = {"backup": {"wcet_type": "k", "extra": 1}}
    rejects(rec, "a state with an execution time is {wcet_type: <key>}")
    rec["variants"]["warm"]["nominal"] = {"backup": {"wcet_type": 3}}
    rejects(rec, "a state with an execution time is {wcet_type: <key>}")


def test_a_role_that_loses_its_inputs() -> None:
    """Switching off both channels leaves the detector without an input."""
    rec = record("duplex_standby")
    rec["reactions"][0]["post"] = {"owner": "off", "backup": "off"}
    rejects(rec, "'detector' fires but every role that feeds it (['backup', 'owner']) is off")


def test_a_role_turned_off_keeps_its_consumer_alive_through_the_application_input() -> None:
    """The checker of the doer/checker keeps the application's inputs through
    ``input_fanout``, so turning the doer off leaves it a consumer with an
    input."""
    pattern_from_record(record("doer_checker_failsafe"))


def test_the_output_producer_fires_unless_the_outcome_is_fail_safe() -> None:
    rec = record("doer_checker_failsafe")
    rec["reactions"][0]["outcome"] = "operational"
    msg = rejects(rec, "'owner', the role that produces the pattern's output, is off")
    assert "fail_safe" in msg
    rec["reactions"][0]["outcome"] = "degraded"
    rejects(rec, "the role that produces the pattern's output, is off")
    rec["reactions"][0]["outcome"] = "fail_safe"
    pattern_from_record(rec)


def test_the_output_producer_fires_in_the_nominal_mode() -> None:
    rec = record("doer_checker_failsafe")
    rec["variants"]["default"]["nominal"] = {"owner": "off"}
    rejects(rec, "nominal mode: 'owner', the role that produces the pattern's output, is off")


def test_unknown_outcome() -> None:
    rec = record("duplex_standby")
    rec["reactions"][0]["outcome"] = "safe"
    rejects(rec, "outcome 'safe' is not one of ['operational', 'degraded', 'fail_safe']")


def test_two_reactions_for_the_same_lost_roles() -> None:
    rec = record("duplex_standby")
    rec["reactions"].append(copy.deepcopy(rec["reactions"][0]))
    rejects(rec, "a second reaction for the same lost roles")


def test_a_reaction_names_a_lost_role() -> None:
    rec = record("duplex_standby")
    rec["reactions"][0]["when_lost"] = []
    rejects(rec, "a reaction names no lost role")


def test_a_lost_role_is_named_once() -> None:
    rec = record("duplex_standby")
    rec["reactions"][0]["when_lost"] = ["owner", "owner"]
    rejects(rec, "a role is named twice")


@pytest.mark.parametrize("bad", ["maybe", 3, ["on"], 1.5])
def test_a_role_state_is_on_off_or_a_wcet_key(bad: object) -> None:
    rec = record("duplex_standby")
    rec["variants"]["warm"]["nominal"] = {"backup": bad}
    rejects(rec, "is not a role state; use on, off or {wcet_type: <key>}")


def test_strict_keys_in_the_new_records() -> None:
    rec = record("duplex_standby")
    rec["reactions"][0]["then"] = {}
    rejects(rec, "reaction has unknown key 'then'")
    rec = record("duplex_standby")
    rec["variants"]["hot"]["initial"] = {}
    rejects(rec, "variant 'hot' has unknown key 'initial'")
    rec = record("duplex_standby")
    del rec["reactions"][0]["post"]
    rejects(rec, "reaction lacks the key 'post'")
    rec = record("duplex_standby")
    rec["detectr"] = "detector"
    rejects(rec, "unknown key 'detectr'")


def test_shapes_of_the_new_keys() -> None:
    rec = record("duplex_standby")
    rec["variants"] = ["hot"]
    rejects(rec, "'variants' must be a mapping")
    rec = record("duplex_standby")
    rec["variants"]["hot"] = ["backup"]
    rejects(rec, "variant 'hot' is a mapping")
    rec = record("duplex_standby")
    rec["variants"]["hot"]["nominal"] = ["backup"]
    rejects(rec, "a mode is a mapping of role to state")
    rec = record("duplex_standby")
    rec["reactions"] = {"when_lost": ["owner"]}
    rejects(rec, "'reactions' must be a list")
    rec = record("duplex_standby")
    rec["reactions"][0]["when_lost"] = "owner"
    rejects(rec, "'when_lost' must be a list of roles")
    rec = record("duplex_standby")
    rec["variants"]["hot"]["reactions"] = {}
    rejects(rec, "variant 'hot': 'reactions' must be a list")
    rec = record("duplex_standby")
    rec["variants"]["bad__id"] = {}
    rejects(rec, "variant id 'bad__id' must be an identifier")


def test_a_variant_may_override_the_reactions_of_the_record() -> None:
    p = load_catalogue(MODES).pattern("duplex_standby")
    assert p.reactions_of("hot") != p.reactions_of("cold") == p.reactions
    rec = record("duplex_standby")
    rec["variants"]["hot"]["reactions"] = []
    assert pattern_from_record(rec).reactions_of("hot") == ()


def test_the_catalogue_reports_every_malformed_record(tmp_path: Path) -> None:
    bad = record("duplex_standby")
    bad["detector"] = "monitor"
    worse = record("doer_checker_failsafe")
    worse["reactions"][0]["outcome"] = "safe"
    path = tmp_path / "modes.yaml"
    path.write_text(yaml.safe_dump({"patterns": [bad, worse]}))
    with pytest.raises(InputError) as info:
        load_catalogue(path)
    text = str(info.value)
    assert "modes.yaml" in text
    assert "pattern 'duplex_standby'" in text and "detector 'monitor'" in text
    assert "pattern 'doer_checker_failsafe'" in text and "outcome 'safe'" in text


# ---------------------------------------------------------------------------
# Ill-formed modes, built in memory
# ---------------------------------------------------------------------------
def static_kw(**more) -> dict:
    """The structure of the duplex record, without modes."""
    p = load_catalogue(MODES).pattern("duplex_standby")
    kw = {f: getattr(p, f) for f in p.__dataclass_fields__
          if f not in ("detector", "variants", "reactions")}
    return kw | more


def test_in_memory_records_obey_the_same_rules() -> None:
    PatternTemplate(**static_kw())                        # a static record
    bad = Reaction(("owner",), LocalMode({"owner": ON}), "operational")
    with pytest.raises(InputError, match="the lost role 'owner' fires"):
        PatternTemplate(**static_kw(detector="detector", reactions=(bad,)))
    with pytest.raises(InputError, match="variant 'v' is declared twice"):
        PatternTemplate(**static_kw(variants=(Variant("v"), Variant("v"))))
    with pytest.raises(InputError, match="is not one of on, off, wcet"):
        RoleState("sometimes")
    with pytest.raises(InputError, match="takes no WCET key"):
        RoleState("on", "k")
    with pytest.raises(InputError, match="not a role state"):
        PatternTemplate(**static_kw(variants=(Variant("v", LocalMode({"backup": "off"})),)))


def test_reactions_without_variants_apply_to_the_implicit_variant() -> None:
    off = LocalMode({"owner": OFF})
    p = PatternTemplate(**static_kw(detector="detector", reactions=(
        Reaction(("owner",), off, "operational"),)))
    assert [v.id for v in p.all_variants] == [DEFAULT_VARIANT]
    assert p.reactions_of(DEFAULT_VARIANT)[0].post == off


# ---------------------------------------------------------------------------
# WCET keys of the modes against the problem's table
# ---------------------------------------------------------------------------
def problem_with(extra: list[str]) -> Problem:
    """c_rasta on SafeDSE's mixed platform; the WCET table gets an entry for
    each key in ``extra`` for every actor key (illustrative times)."""
    base = parse_wcet(DATA / "WCETs_mixed.xml")
    app = parse_sdf(DATA / "apps" / "c_rasta.hsdf.xml")
    keys = sorted({base.key_for(a.name, a.type) for a in app.actors})
    entries = dict(base.entries)
    for k in keys:
        for pattern_key in extra:
            entries[(pattern_key.replace("<owner>", k), "default", "default")] = 3
    return Problem("modes", (app,), parse_platform(DATA / "platform" / "mixed.xml"),
                   WcetTable(entries, "WCETs.xml"), catalogue=load_catalogue(MODES),
                   sources={"wcet": "WCETs.xml"})


def test_mode_keys_in_the_wcet_table() -> None:
    problem_with(["detector_<owner>", "standby_<owner>", "takeover_<owner>", "checker_<owner>"])


def test_a_missing_mode_key_is_an_error() -> None:
    with pytest.raises(InputError) as info:
        problem_with(["detector_<owner>", "takeover_<owner>"])
    text = str(info.value)
    assert "pattern 'duplex_standby' selects the WCET key 'standby_" in text
    assert "no entry for it" in text and text.startswith("WCETs.xml:")
    assert "<mapping task_type=" in text


def test_a_pattern_without_component_entries_is_left_to_admissibility() -> None:
    """Without entries for its components a pattern is dropped for the owner
    (docs/design.md#admissible-patterns): its modes are not checked."""
    problem_with([])
