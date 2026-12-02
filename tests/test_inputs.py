"""The input parsers and the Problem: every shipped input loads, values match
what the files say, and a malformed file is reported with the element at fault.

Expected numbers are counted or computed by hand from the input files, as the
comments say.
"""
from __future__ import annotations

import dataclasses
import os
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from safesadf.design import Design
from safesadf.model import (
    InputError, Problem, SdfActor, SdfChannel, SdfGraph, load_problem, parse_constraints,
    parse_cost_model, parse_platform, parse_safety, parse_sdf, parse_wcet,
)
from safesadf.model.fsmsadf_input import is_fsmsadf, parse_scenario_app


def parse_sdf3(path: Path):
    """An SDF graph, or an application with scenarios (``type="fsmsadf"``)."""
    return parse_scenario_app(path) if is_fsmsadf(path) else parse_sdf(path)


DATA = Path(__file__).resolve().parent.parent / "data"

# root element of an input file -> its parser
PARSERS = {
    "sdf3": parse_sdf3,
    "platform": parse_platform,
    "WCET_table": parse_wcet,
    "safety": parse_safety,
    "cost_model": parse_cost_model,
    "designConstraints": parse_constraints,
}
# SafeDSE inputs that SafeSADF does not read (docs/inputs.md#reused-and-added)
NOT_READ = {"latency"}


def root_tag(path: Path) -> str:
    return ET.parse(path).getroot().tag


def xml_files(base: Path) -> list[Path]:
    return sorted(base.rglob("*.xml"))


def write(tmp_path: Path, name: str, text: str) -> Path:
    path = tmp_path / name
    path.write_text(text)
    return path


# ---------------------------------------------------------------------------
# every input loads
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("path", xml_files(DATA), ids=lambda p: str(p.relative_to(DATA)))
def test_every_input_in_data_loads(path: Path) -> None:
    tag = root_tag(path)
    assert tag in PARSERS, f"{path}: no parser for root element <{tag}>"
    PARSERS[tag](path)


@pytest.mark.parametrize("path", sorted((DATA / "problems").glob("*.yaml")), ids=lambda p: p.stem)
def test_every_problem_file_loads(path: Path) -> None:
    problem = load_problem(path)
    assert problem.name == path.stem
    assert problem.applications and problem.platform.slots


def test_data_has_no_file_that_the_tests_ignore() -> None:
    kinds = {p.suffix for p in DATA.rglob("*") if p.is_file()}
    assert kinds == {".xml", ".yaml", ".md", ".json"}


@pytest.mark.parametrize("path", sorted(DATA.rglob("*.json")),
                         ids=lambda p: str(p.relative_to(DATA)))
def test_every_json_file_in_data_is_a_design(path: Path) -> None:
    # the designs are checked against their problems in tests/test_check_modes.py
    assert Design.load(path).scenarios


SAFEDSE = os.environ.get("SAFEDSE")


@pytest.mark.skipif(not SAFEDSE, reason="SAFEDSE does not point to a SafeDSE checkout")
def test_every_safedse_xml_input_loads() -> None:
    files = xml_files(Path(SAFEDSE) / "data")
    assert files, f"no XML under {SAFEDSE}/data"
    loaded = 0
    for path in files:
        tag = root_tag(path)
        if tag in NOT_READ:
            continue
        assert tag in PARSERS, f"{path}: no parser for root element <{tag}>"
        PARSERS[tag](path)
        loaded += 1
    assert loaded == len(files) - sum(root_tag(p) in NOT_READ for p in files) == 35


# ---------------------------------------------------------------------------
# repetition vectors
# ---------------------------------------------------------------------------
def test_repetition_vector_of_the_multirate_jpeg_graphs() -> None:
    # d_jpegEnc1.sdf.xml: CC produces 6 tokens per firing, DCT and Huffman take
    # and give 1, CS takes 6. So q = (1, 1, 6, 6, 1, 1) for
    # (getImage, CC, DCT, Huffman, CS, writeImage). jpeg_r3 is the same with 3.
    names = ("getImage", "CC", "DCT", "Huffman", "CS", "writeImage")
    for file, branches in (("d_jpegEnc1.sdf.xml", 6), ("jpeg_r3.sdf.xml", 3)):
        q = parse_sdf(DATA / "apps" / file).repetition_vector()
        assert tuple(q) == names
        assert tuple(q.values()) == (1, 1, branches, branches, 1, 1)


def test_the_unfolded_jpeg_graph_is_single_rate() -> None:
    g = parse_sdf(DATA / "apps" / "d_jpegEnc1.hsdf.xml")
    assert len(g.actors) == 16 and set(g.repetition_vector().values()) == {1}


def graph(*channels: tuple[str, str, int, int], actors: str = "abc") -> SdfGraph:
    return SdfGraph("g", tuple(SdfActor(n, n) for n in actors),
                    tuple(SdfChannel(f"c{i}", s, d, p, c) for i, (s, d, p, c) in enumerate(channels)))


def test_repetition_vector_by_hand() -> None:
    # a -2/3-> b: 2 q[a] = 3 q[b], so q = (3, 2); b -1/2-> c: q[b] = 2 q[c], so q[c] = 1.
    assert graph(("a", "b", 2, 3), ("b", "c", 1, 2)).repetition_vector() == {"a": 3, "b": 2, "c": 1}
    # a -4/6-> b -3/2-> c: q[a]=3 q[b]/2 ... 4 q[a] = 6 q[b] -> q = (3, 2); 3 q[b] = 2 q[c] -> q[c] = 3
    assert graph(("a", "b", 4, 6), ("b", "c", 3, 2)).repetition_vector() == {"a": 3, "b": 2, "c": 3}
    # a cycle with matching rates has the all-ones solution; a self-loop changes nothing
    assert graph(("a", "b", 1, 1), ("b", "c", 1, 1), ("c", "a", 1, 1),
                 ("a", "a", 1, 1)).repetition_vector() == {"a": 1, "b": 1, "c": 1}
    assert SdfGraph("empty", ()).repetition_vector() == {}


def test_inconsistent_graph_names_the_channel() -> None:
    # the path a-b-c demands q[c] = q[a], the channel a-c demands q[c] = 2 q[a]; the
    # message names the channel at which the traversal closes the cycle, one of the three
    g = graph(("a", "b", 1, 1), ("b", "c", 1, 1), ("a", "c", 2, 1))
    with pytest.raises(InputError, match=r"graph 'g' is inconsistent at channel 'c[012]'"):
        g.repetition_vector()
    # an inconsistency on a single channel is named exactly: a-b needs q[a] = q[b] and 2 q[a] = q[b]
    two = graph(("a", "b", 1, 1), ("a", "b", 2, 1), actors="ab")
    with pytest.raises(InputError, match=r"inconsistent at channel 'c1'"):
        two.repetition_vector()


def test_disconnected_graph_is_rejected() -> None:
    with pytest.raises(InputError, match=r"disconnected.*\['c'\]"):
        graph(("a", "b", 1, 1)).repetition_vector()


# ---------------------------------------------------------------------------
# values read from the files
# ---------------------------------------------------------------------------
def test_sdf_graph_values() -> None:
    g = parse_sdf(DATA / "apps" / "jpeg_r3.sdf.xml")
    assert g.name == "jpeg_r3"
    assert g.actor("DCT") == SdfActor("DCT", "DCT", exec_time=252, state_size=8)
    cc_to_dct = next(c for c in g.channels if c.name == "c2")
    assert (cc_to_dct.src, cc_to_dct.dst, cc_to_dct.prod, cc_to_dct.cons) == ("CC", "DCT", 3, 1)
    with pytest.raises(KeyError, match="nothing"):
        g.actor("nothing")


def test_rosvall_platform_expands_to_nine_single_core_fcrs() -> None:
    # platform.xml: 5 + 1 + 3 processors in the flat dialect
    p = parse_platform(DATA / "rosvall" / "platform.xml")
    assert len(p.slots) == 9 and len(p.fcrs) == 9
    assert [t.model for t in p.core_types] == ["default", "CS_HWacc"]
    assert sum(s.core_type.model == "default" for s in p.slots) == 8
    assert all(len(p.slots_of(f.index)) == 1 for f in p.fcrs)
    assert all(f.monetary == 0 for f in p.fcrs)
    # DeSyDe puts the memory on the modes (16000, 20000, 20000): the largest stands for the type
    default = p.core_type("default")
    assert default.mem == 20000 and default.max_sil == 4        # max_sil absent: top of the scale
    assert [m.name for m in default.modes] == ["eco", "standard", "performance"]
    assert default.mode("eco").cycle == 1.2 and default.mode("performance").monetary == 12
    assert p.bus is not None and (p.bus.tdma_slots, p.bus.flit_size, p.bus.cycle_length) == (9, 32, 1)


def test_card_platform_expands_to_cards_and_cores() -> None:
    # mixed.xml: 3 R-cards of 2 cortexR and 4 M-cards of 4 cortexM
    p = parse_platform(DATA / "platform" / "mixed.xml")
    assert len(p.fcrs) == 7 and len(p.slots) == 3 * 2 + 4 * 4
    assert sum(s.core_type.model == "cortexR" for s in p.slots) == 6
    assert [len(p.slots_of(f.index)) for f in p.fcrs] == [2, 2, 2, 4, 4, 4, 4]
    assert [f.name for f in p.fcrs][:2] == ["R-card#0", "R-card#1"]
    assert (p.fcrs[0].monetary, p.fcrs[3].monetary) == (120, 25)
    r = p.core_type("cortexR")
    assert (r.max_sil, r.mem, r.partitionable, r.partition_cost) == (4, 64000, True, 15)
    assert p.core_type("cortexM").max_sil == 2
    # the same inventory with every core alone on its card
    flat = parse_platform(DATA / "platform" / "mixed_flat.xml")
    assert len(flat.slots) == 22 and len(flat.fcrs) == 22


def test_wcet_table_lookup_and_forbidden_bindings() -> None:
    t = parse_wcet(DATA / "rosvall" / "WCETs.xml")
    assert t.get("get_pixel", "default", "standard") == 320
    assert t.get("get_pixel", "CS_HWacc", "standard") == 320          # falls back to "default"
    assert t.get("CS_0", "default", "standard") is not None
    assert t.get("no_such_task", "default", "standard") is None
    with pytest.raises(KeyError, match=r'<mapping task_type="no_such_task">'):
        t.require("no_such_task", "default", "standard")
    t2 = parse_wcet(DATA / "WCETs_mixed.xml")
    assert t2.get("BackEnd", "cortexR", "eco") == 173
    assert t2.get("BackEnd", "ppcE200", "eco") is None               # forbidden binding
    assert t.key_for("get_pixel", "Whatever") == "get_pixel"          # the table knows the name
    assert t2.key_for("backEnd", "BackEnd") == "BackEnd"              # else the type


def test_safety_specification() -> None:
    s = parse_safety(DATA / "safety_rasta.xml")
    assert (s.fault_model, s.cost_profile, s.allow_promotion, s.default_sil) == \
        ("random_hw", "myklebust2015", True, 1)
    assert dict(s.sil) == {"frontEnd": 3, "compJah": 3, "backEnd": 2}
    assert parse_safety(DATA / "safety_rasta_nopromo.xml").allow_promotion is False
    assert parse_safety(DATA / "safety_fm_both.xml").fault_model == "both"


def test_cost_model_profiles() -> None:
    m = parse_cost_model(DATA / "cost_model.xml")
    assert set(m.profiles) == {"myklebust2015", "klosterman", "do178b"}
    assert m.default_profile == "myklebust2015"
    assert m.profile("myklebust2015").multipliers == (100, 113, 225, 518, 906)
    assert m.profile("klosterman").multiplier(3) == 170
    assert m.profile("do178b").multipliers == (100, 200, 300, 500, 900)
    assert m.baseline_cost("anything") == 100
    with pytest.raises(InputError, match="not defined"):
        m.profile("nope")


def test_design_constraints() -> None:
    c = parse_constraints(DATA / "rosvall" / "desConst.xml")
    assert [c.period_bound(a) for a in ("a_sobel", "b_susan", "c_rasta", "d_jpegEnc1")] == \
        [400, 2050, 550, None]
    assert c.period_bound("not_named") is None


# ---------------------------------------------------------------------------
# problems
# ---------------------------------------------------------------------------
def test_problem_resolves_inputs() -> None:
    p = load_problem(DATA / "problems" / "rasta_mixed.yaml")
    assert [g.name for g in p.applications] == ["c_rasta"]
    assert p.required_sil("c_rasta", "frontEnd") == 3
    assert p.required_sil("c_rasta", "rasta") == 1                  # the default
    assert p.cost_profile is not None and p.cost_profile.name == "myklebust2015"
    assert p.period_bound("c_rasta") is None                        # period="-1"
    assert p.wcet_key("c_rasta", "backEnd") == "BackEnd"
    assert p.wcet_of("c_rasta", "backEnd", "cortexR", "standard") == 133
    assert p.wcet_of("c_rasta", "backEnd", "cortexM", "eco") is None


def test_problem_without_optional_inputs_has_neutral_defaults() -> None:
    p = load_problem(DATA / "problems" / "jpeg_sdf_mixed.yaml")
    assert p.required_sil("d_jpegEnc1", "DCT") == 0
    assert p.safety.fault_model == "random_hw" and p.safety.allow_promotion
    assert p.cost_profile is not None and p.cost_profile.name == "myklebust2015"  # the model's default
    bare = dataclasses.replace(p, cost_model=None)
    assert bare.cost_profile is None


def test_problem_with_four_applications() -> None:
    p = load_problem(DATA / "problems" / "rosvall_all.yaml")
    assert [g.name for g in p.applications] == ["a_sobel", "b_susan", "c_rasta", "d_jpegEnc1"]
    assert [p.period_bound(g.name) for g in p.applications] == [400, 2050, 550, None]
    assert p.wcet_of("a_sobel", "get_pixel", "default", "performance") == 256
    assert p.wcet_of("a_sobel", "get_pixel", "CS_HWacc", "default") is None   # no such mode entry


def test_qualified_safety_name_overrides_plain_name(tmp_path: Path) -> None:
    safety = write(tmp_path, "s.xml", '<safety><default sil="1"/><actor name="gx" sil="2"/>'
                   '<actor name="a_sobel.gx" sil="4"/></safety>')
    spec = DATA / "problems" / "rosvall_sobel.yaml"
    problem = write(tmp_path, "p.yaml", spec.read_text().replace("../", f"{DATA}/")
                    + f"safety: {safety}\n")
    p = load_problem(problem)
    assert p.required_sil("a_sobel", "gx") == 4 and p.required_sil("a_sobel", "gy") == 1


def test_inputs_are_immutable() -> None:
    p = load_problem(DATA / "problems" / "rasta_mixed.yaml")
    with pytest.raises(dataclasses.FrozenInstanceError):
        p.name = "other"                                             # type: ignore[misc]
    with pytest.raises(dataclasses.FrozenInstanceError):
        p.platform.slots[0].fcr = 3                                  # type: ignore[misc]
    with pytest.raises(TypeError):
        p.wcet.entries[("x", "y", "z")] = 1                          # type: ignore[index]
    with pytest.raises(TypeError):
        p.safety.sil["frontEnd"] = 0                                 # type: ignore[index]
    assert isinstance(p.applications, tuple) and isinstance(p.platform.slots, tuple)


# ---------------------------------------------------------------------------
# malformed inputs: the message names the file and the element
# ---------------------------------------------------------------------------
SDF = """<sdf3 type="sdf" version="1.0"><applicationGraph name="app"><sdf name="app" type="T">
  <actor name="a" type="TA"><port name="o" type="out" rate="1"/></actor>
  <actor name="b" type="TB"><port name="i" type="in" rate="2"/></actor>
  {channels}
</sdf></applicationGraph></sdf3>"""
GOOD_CHANNEL = '<channel name="ch" srcActor="a" srcPort="o" dstActor="b" dstPort="i"/>'


def sdf_with(tmp_path: Path, channels: str, sdf: str = SDF) -> Path:
    return write(tmp_path, "app.xml", sdf.format(channels=channels))


def test_well_formed_test_graph_loads(tmp_path: Path) -> None:
    g = parse_sdf(sdf_with(tmp_path, GOOD_CHANNEL))
    assert g.repetition_vector() == {"a": 2, "b": 1}


@pytest.mark.parametrize("channel, expected", [
    ('<channel name="ch" srcPort="o" dstActor="b" dstPort="i"/>',
     r"<channel name='ch'>: missing attribute 'srcActor'"),
    ('<channel name="ch" srcActor="zzz" srcPort="o" dstActor="b" dstPort="i"/>',
     r"<channel name='ch'>: the source actor 'zzz' is not defined"),
    ('<channel name="ch" srcActor="a" srcPort="x" dstActor="b" dstPort="i"/>',
     r"<channel name='ch'>: srcPort='x': actor 'a' has no such port"),
    ('<channel name="ch" srcActor="b" srcPort="i" dstActor="a" dstPort="o"/>',
     r"<channel name='ch'>: srcPort='i' is an 'in' port of 'b'"),
    ('<channel name="ch" srcActor="a" srcPort="o" dstActor="b" dstPort="i" initialTokens="-1"/>',
     r"<channel name='ch'>: attribute initialTokens='-1' must be at least 0"),
    ('<channel name="ch" srcActor="a" srcPort="o" dstActor="b" dstPort="i" initialTokens="x"/>',
     r"<channel name='ch'>: attribute initialTokens='x' is not a number"),
])
def test_malformed_channel(tmp_path: Path, channel: str, expected: str) -> None:
    path = sdf_with(tmp_path, channel)
    with pytest.raises(InputError, match=expected) as e:
        parse_sdf(path)
    assert str(path) in str(e.value)                                 # and the file


def test_malformed_ports_and_actors(tmp_path: Path) -> None:
    with pytest.raises(InputError, match=r"<port name='o'>: attribute rate='0' must be at least 1"):
        parse_sdf(sdf_with(tmp_path, GOOD_CHANNEL, SDF.replace('type="out" rate="1"', 'type="out" rate="0"')))
    with pytest.raises(InputError, match=r"<port name='o'>: type='sideways'"):
        parse_sdf(sdf_with(tmp_path, GOOD_CHANNEL, SDF.replace('type="out"', 'type="sideways"')))
    with pytest.raises(InputError, match=r"<actor name='a'>: a second actor"):
        parse_sdf(sdf_with(tmp_path, GOOD_CHANNEL, SDF.replace('<actor name="b"', '<actor name="a"')))
    with pytest.raises(InputError, match=r"<port name='o'>: missing attribute 'type'"):
        parse_sdf(sdf_with(tmp_path, GOOD_CHANNEL, SDF.replace('name="o" type="out"', 'name="o"')))
    with pytest.raises(InputError, match=r"<actorProperties actor='zzz'>: actor 'zzz' is not defined"):
        parse_sdf(sdf_with(tmp_path, GOOD_CHANNEL, SDF.replace(
            "</sdf></applicationGraph>",
            '</sdf><sdfProperties><actorProperties actor="zzz"/></sdfProperties></applicationGraph>')))


def test_malformed_files(tmp_path: Path) -> None:
    broken = write(tmp_path, "broken.xml", "<sdf3><sdf>")
    with pytest.raises(InputError, match=r"broken\.xml: not well-formed XML"):
        parse_sdf(broken)
    with pytest.raises(InputError, match=r"file not found"):
        parse_sdf(tmp_path / "missing.xml")
    wrong = write(tmp_path, "wrong.xml", "<platform/>")
    with pytest.raises(InputError, match=r"the root element is <platform>, expected <sdf3>"):
        parse_sdf(wrong)
    fsm = write(tmp_path, "fsm.xml", '<sdf3 type="fsmsadf"/>')
    with pytest.raises(InputError, match=r"type='fsmsadf': only graphs of type 'sdf'"):
        parse_sdf(fsm)


def test_platform_errors(tmp_path: Path) -> None:
    def platform(body: str) -> Path:
        return write(tmp_path, "p.xml", f'<platform name="x">{body}</platform>')

    with pytest.raises(InputError, match=r"<processor model='m'>: attribute max_sil='9' must be at most 4"):
        parse_platform(platform('<processor model="m" max_sil="9"/>'))
    with pytest.raises(InputError, match=r"<processor model='m'>: core type 'm': mode 'fast' has cycle factor 0.0"):
        # a cycle factor of zero would give every execution a time of zero
        parse_platform(platform('<processor model="m"><mode name="fast" cycle="0"/></processor>'))
    with pytest.raises(InputError, match=r"declared before with other attributes"):
        parse_platform(platform('<processor model="m" number="1"/><processor model="m" max_sil="2"/>'))
    with pytest.raises(InputError, match=r"<fcr_template name='t'>: holds no <processor>"):
        parse_platform(platform('<fcr_template name="t"/>'))
    with pytest.raises(InputError, match=r"defines neither <fcr_template> nor <processor>"):
        parse_platform(platform(""))
    with pytest.raises(InputError, match=r"<processor model='m'>: attribute number='0'"):
        parse_platform(platform('<processor model="m" number="0"/>'))
    with pytest.raises(InputError, match=r"core type 'm' has two modes with the same name"):
        parse_platform(platform('<processor model="m"><mode name="a"/><mode name="a"/></processor>'))


def test_wcet_errors(tmp_path: Path) -> None:
    def table(body: str) -> Path:
        return write(tmp_path, "w.xml", f"<WCET_table>{body}</WCET_table>")

    with pytest.raises(InputError, match=r"<wcet>: missing attribute 'wcet'"):
        parse_wcet(table('<mapping task_type="t"><wcet processor="p" mode="m"/></mapping>'))
    with pytest.raises(InputError, match=r"<wcet>: attribute wcet='12.5' must be a whole number"):
        parse_wcet(table('<mapping task_type="t"><wcet wcet="12.5"/></mapping>'))
    with pytest.raises(InputError, match=r"<wcet>: a second entry for task_type='t' processor='p' mode='m'"):
        parse_wcet(table('<mapping task_type="t"><wcet processor="p" mode="m" wcet="1"/>'
                         '<wcet processor="p" mode="m" wcet="2"/></mapping>'))
    with pytest.raises(InputError, match=r"<mapping>: missing attribute 'task_type'"):
        parse_wcet(table('<mapping><wcet wcet="1"/></mapping>'))
    with pytest.raises(InputError, match=r"no <mapping>"):
        parse_wcet(table(""))


def test_safety_cost_and_constraint_errors(tmp_path: Path) -> None:
    with pytest.raises(InputError, match=r"<actor name='x'>: attribute sil='7' must be at most 4"):
        parse_safety(write(tmp_path, "s.xml", '<safety><actor name="x" sil="7"/></safety>'))
    with pytest.raises(InputError, match=r"<safety>: fault_model='sometimes' must be one of"):
        parse_safety(write(tmp_path, "s.xml", '<safety fault_model="sometimes"/>'))
    with pytest.raises(InputError, match=r"<safety>: attribute allow_promotion='maybe' must be 'true' or 'false'"):
        parse_safety(write(tmp_path, "s.xml", '<safety allow_promotion="maybe"/>'))
    with pytest.raises(InputError, match=r"<actor name='x'>: a second entry"):
        parse_safety(write(tmp_path, "s.xml", '<safety><actor name="x" sil="1"/><actor name="x" sil="2"/></safety>'))

    two_levels = '<cost_model><profile name="p"><sil level="0" multiplier="100"/></profile></cost_model>'
    with pytest.raises(InputError, match=r"<profile name='p'>: no multiplier for SIL \[1, 2, 3, 4\]"):
        parse_cost_model(write(tmp_path, "c.xml", two_levels))
    with pytest.raises(InputError, match=r"<sil level='5'>: attribute level='5' must be at most 4"):
        parse_cost_model(write(tmp_path, "c.xml", '<cost_model><profile name="p"><sil level="5" multiplier="1"/>'
                                                  '</profile></cost_model>'))
    with pytest.raises(InputError, match=r"<constraint app_name='x'>: a second constraint"):
        parse_constraints(write(tmp_path, "d.xml", '<designConstraints><constraint app_name="x" period="1"/>'
                                                   '<constraint app_name="x" period="2"/></designConstraints>'))
    with pytest.raises(InputError, match=r"<constraint app_name='x'>: period=0"):
        parse_constraints(write(tmp_path, "d.xml", '<designConstraints><constraint app_name="x" period="0"/>'
                                                   '</designConstraints>'))


def problem_file(tmp_path: Path, **overrides: str | None) -> Path:
    """A problem file for a_sobel on the Rosvall platform, with keys replaced
    (a value of None removes the key)."""
    keys = {
        "applications": f"[{DATA}/rosvall/a_sobel.hsdf.xml]",
        "platform": f"{DATA}/rosvall/platform.xml",
        "wcet": f"{DATA}/rosvall/WCETs.xml",
        "constraints": f"{DATA}/rosvall/desConst.xml",
        "cost_model": f"{DATA}/cost_model.xml",
    }
    keys.update(overrides)
    return write(tmp_path, "problem.yaml",
                 "".join(f"{k}: {v}\n" for k, v in keys.items() if v is not None))


def test_problem_file_errors(tmp_path: Path) -> None:
    assert load_problem(problem_file(tmp_path)).name == "problem"
    with pytest.raises(InputError, match=r"problem\.yaml: missing key 'platform'"):
        load_problem(problem_file(tmp_path, platform=None))
    with pytest.raises(InputError, match=r"unknown key 'wcets'"):
        load_problem(problem_file(tmp_path, wcets="x.xml"))
    with pytest.raises(InputError, match=r"'applications' must be a list of file names"):
        load_problem(problem_file(tmp_path, applications="[]"))
    with pytest.raises(InputError, match=r"file not found"):
        load_problem(problem_file(tmp_path, platform="nowhere.xml"))
    with pytest.raises(InputError, match=r"not valid YAML"):
        load_problem(write(tmp_path, "bad.yaml", "applications: [unclosed\n"))
    with pytest.raises(InputError, match=r"a mapping of keys"):
        load_problem(write(tmp_path, "list.yaml", "- a\n- b\n"))
    with pytest.raises(InputError, match=r"file not found"):
        load_problem(tmp_path / "absent.yaml")
    rel = write(tmp_path, "rel.yaml", "applications: [nowhere/a.xml]\nplatform: p.xml\nwcet: w.xml\n")
    with pytest.raises(InputError, match=r"nowhere/a\.xml: file not found"):
        load_problem(rel)                                            # relative to the problem file


def test_problem_cross_checks(tmp_path: Path) -> None:
    safety = write(tmp_path, "s.xml", '<safety><actor name="no_such_actor" sil="2"/></safety>')
    with pytest.raises(InputError, match=r"names actor 'no_such_actor', which is in no application"):
        load_problem(problem_file(tmp_path, safety=safety))
    profile = write(tmp_path, "s2.xml", '<safety cost_profile="mystery"/>')
    with pytest.raises(InputError, match=r"cost_profile='mystery' is not a profile"):
        load_problem(problem_file(tmp_path, safety=profile))
    other = write(tmp_path, "d.xml", '<designConstraints><constraint app_name="elsewhere" period="9"/>'
                                     '</designConstraints>')
    with pytest.raises(InputError, match=r"none of which is an application of this problem"):
        load_problem(problem_file(tmp_path, constraints=other))
    # a file that also names other applications is fine
    assert load_problem(problem_file(tmp_path, constraints=f"{DATA}/rosvall/desConst.xml"))
    twice = f"[{DATA}/rosvall/a_sobel.hsdf.xml, {DATA}/rosvall/a_sobel.hsdf.xml]"
    with pytest.raises(InputError, match=r"two applications are named 'a_sobel'"):
        load_problem(problem_file(tmp_path, applications=twice))


def test_actor_without_wcet_names_the_element_to_add(tmp_path: Path) -> None:
    wcet = write(tmp_path, "w.xml", '<WCET_table><mapping task_type="get_pixel">'
                 '<wcet processor="default" mode="standard" wcet="1"/></mapping></WCET_table>')
    with pytest.raises(InputError) as e:
        load_problem(problem_file(tmp_path, wcet=wcet))
    message = str(e.value)
    # the table knows the name get_pixel but not gx, so the key of gx is its type GX
    assert "no WCET for actor a_sobel.gx (key 'GX')" in message
    assert '<mapping task_type="GX"><wcet processor="default" mode="eco"' in message


def test_inconsistent_application_is_rejected_at_load(tmp_path: Path) -> None:
    ports = ('<actor name="a" type="A"><port name="o" type="out" rate="1"/><port name="p" type="out" rate="2"/></actor>'
             '<actor name="b" type="B"><port name="i" type="in" rate="1"/><port name="j" type="in" rate="1"/></actor>')
    sdf = ('<sdf3 type="sdf"><applicationGraph name="bad"><sdf name="bad">' + ports +
           '<channel name="c1" srcActor="a" srcPort="o" dstActor="b" dstPort="i"/>'
           '<channel name="c2" srcActor="a" srcPort="p" dstActor="b" dstPort="j"/>'
           '</sdf></applicationGraph></sdf3>')
    app = write(tmp_path, "bad.xml", sdf)
    wcet = write(tmp_path, "w.xml", '<WCET_table><mapping task_type="a"><wcet wcet="1"/></mapping>'
                                    '<mapping task_type="b"><wcet wcet="1"/></mapping></WCET_table>')
    with pytest.raises(InputError, match=r"graph 'bad' is inconsistent at channel 'c2'"):
        load_problem(problem_file(tmp_path, applications=f"[{app}]", wcet=wcet))


def test_problem_can_be_built_in_memory() -> None:
    """Later stages build problems without files (generated graphs, tests)."""
    from safesadf.model import WcetTable
    g = graph(("a", "b", 1, 1), ("b", "c", 1, 1))
    loaded = load_problem(DATA / "problems" / "jpeg_sdf_mixed.yaml")
    wcet = WcetTable({(n, "default", mode): 5 for n in "abc" for mode in ("standard", "eco")})
    p = Problem("mem", (g,), loaded.platform, wcet)
    assert p.wcet_of("g", "a", "cortexR", "standard") == 5
    with pytest.raises(InputError, match=r"no WCET for actor g\.c"):
        Problem("mem", (g,), loaded.platform, WcetTable({("a", "default", "standard"): 1,
                                                          ("b", "default", "standard"): 1}))
