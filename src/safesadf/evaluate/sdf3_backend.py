"""Analysis back end that calls the SDF3 command-line tools.

Every call writes the model to a fresh temporary directory, runs
``sdf3analyze-fsmsadf`` (``--algo throughput-mpautomaton`` for throughput,
``--algo latency-regex`` for latency) under a time limit and parses its
output. Three properties of the tool shape this module (see
docs/design.md#analysis-kernel):

* it prints six significant digits, so results carry a relative error of at
  most 5e-6 (``rel_tol`` allows for that error in a value and its inverse);
* it reports a deadlocked model as throughput 0, which is raised here as
  :class:`Deadlock`;
* it reports an inconsistent model on standard output with exit status 0,
  which is raised here as :class:`InconsistentModel`.

The latency analysis prints one value per initial token of the sequence's
first scenario, ``-mp_inf`` where no output depends on the token; the result
is the largest finite value, which is the latency when every initial token is
available at time 0 (docs/design.md#takeover-latency). A period below the
cycle time of a repeated scenario is raised as :class:`LatencyUndefined`.

The tools are looked up in this order: the ``bin_dir`` argument, the
environment variable ``SAFESADF_SDF3_BIN``, ``third_party/sdf3/bin`` in the
source tree (where ``tools/build_sdf3.sh`` puts them), and the ``PATH``.
"""
from __future__ import annotations

import math
import os
import re
import shutil
import subprocess
import tempfile
import time
import uuid
from pathlib import Path

from safesadf.evaluate.backend import (AnalysisError, AnalysisTimeout, Deadlock,
                                       InconsistentModel, LatencyUndefined, ScenarioSequence,
                                       ToolNotFound)
from safesadf.evaluate.sdf3_xml import to_xml
from safesadf.model.fsmsadf import FsmSadf

TOOL = "sdf3analyze-fsmsadf"
ENV_BIN = "SAFESADF_SDF3_BIN"
_SOURCE_TREE_BIN = Path(__file__).resolve().parents[3] / "third_party" / "sdf3" / "bin"

_THROUGHPUT = re.compile(r"^Throughput \(max-plus automaton\):\s*(\S+)\s*$", re.M)
_LATENCY = re.compile(r"^The latency vector is :(.*?)with respect to initial tokens(.*)$", re.M)
_UNDEFINED = "The latency is not defined"
MINUS_INFINITY = "-mp_inf"


def find_bin_dir(bin_dir: str | os.PathLike | None = None) -> Path:
    """Directory that holds the SDF3 tools; raises :class:`ToolNotFound`."""
    candidates: list[tuple[str, Path]] = []
    if bin_dir is not None:
        candidates.append(("argument", Path(bin_dir)))
    if os.environ.get(ENV_BIN):
        candidates.append((ENV_BIN, Path(os.environ[ENV_BIN])))
    candidates.append(("source tree", _SOURCE_TREE_BIN))
    on_path = shutil.which(TOOL)
    if on_path:
        candidates.append(("PATH", Path(on_path).parent))
    for _, d in candidates:
        if (d / TOOL).is_file() and os.access(d / TOOL, os.X_OK):
            return d
    looked = "; ".join(f"{how}: {d}" for how, d in candidates)
    raise ToolNotFound(f"{TOOL} not found (looked in {looked}). Build it with "
                       f"tools/build_sdf3.sh, or set {ENV_BIN} to the directory "
                       f"that holds it.")


def parse_throughput(output: str) -> float:
    """Throughput from the output of ``--algo throughput-mpautomaton``."""
    m = _THROUGHPUT.search(output)
    if m is None:
        if "not consistent" in output:
            raise InconsistentModel(output.strip())
        raise AnalysisError(f"no throughput in the output of {TOOL}:\n{output.strip()}")
    try:
        value = float(m.group(1))
    except ValueError:
        raise AnalysisError(f"unreadable throughput {m.group(1)!r}") from None
    if value == 0.0:
        raise Deadlock("throughput 0: the model deadlocks (check the static orders "
                       "against the data dependencies)")
    if value < 0.0 or value != value:
        raise AnalysisError(f"invalid throughput {m.group(1)!r}")
    return value


def parse_latency(output: str) -> float:
    """Latency from the output of ``--algo latency-regex``: the largest finite
    entry of the latency vector."""
    if _UNDEFINED in output:
        raise LatencyUndefined(output.strip())
    m = _LATENCY.search(output)
    if m is None:
        if "not consistent" in output:
            raise InconsistentModel(output.strip())
        raise AnalysisError(f"no latency in the output of {TOOL}:\n{output.strip()}")
    values, tokens = m.group(1).split(), m.group(2).split()
    if not values or len(values) != len(tokens):
        raise AnalysisError(f"a latency vector of {len(values)} values for {len(tokens)} "
                            f"initial tokens:\n{output.strip()}")
    finite: list[float] = []
    for v in values:
        if v == MINUS_INFINITY:
            continue
        try:
            x = float(v)
        except ValueError:
            raise AnalysisError(f"unreadable latency {v!r}") from None
        if not math.isfinite(x):
            raise AnalysisError(f"invalid latency {v!r}")
        finite.append(x)
    if not finite:
        raise AnalysisError("no output firing depends on an initial token: the latency is "
                            "not defined (is the output actor in the sequence's scenarios?)")
    return max(finite)


class Sdf3Backend:
    """:class:`~safesadf.evaluate.backend.AnalysisBackend` on the SDF3 tools.

    ``timeout`` is the limit per tool call in seconds. With ``keep_dir`` set,
    every generated model is also written there, for inspection.
    ``tool_seconds`` adds up the time spent in the tool's processes, without
    the writing of the model files.
    """

    rel_tol = 1e-5

    def __init__(self, bin_dir: str | os.PathLike | None = None, timeout: float = 60.0,
                 keep_dir: str | os.PathLike | None = None) -> None:
        self.bin_dir = find_bin_dir(bin_dir)
        self.timeout = timeout
        self.keep_dir = Path(keep_dir) if keep_dir is not None else None
        self.tool_seconds = 0.0

    def throughput(self, model: FsmSadf) -> float:
        return parse_throughput(self._run(model, "throughput-mpautomaton"))

    def latency(self, model: FsmSadf, sequence: ScenarioSequence, period: float,
                output: str) -> float:
        if not (isinstance(period, (int, float)) and math.isfinite(period) and period > 0):
            raise ValueError(f"the reference period must be a positive number, got {period!r}")
        names = {s.name for s in model.scenarios}
        unknown = [s for s in sequence.scenarios if s not in names]
        if unknown:
            raise ValueError(f"the sequence names scenarios {unknown} that model "
                             f"{model.name!r} does not have")
        if not any(output in model.scenario(s).exec_time for s in sequence.scenarios):
            raise ValueError(f"output actor {output!r} is in no scenario of the sequence")
        return parse_latency(self._run(model, "latency-regex", ["--period", repr(float(period))],
                                       outputs=(output,), regex=sequence.regex(),
                                       accept=(_UNDEFINED,)))

    def _run(self, model: FsmSadf, algo: str, extra: list[str] | None = None,
             outputs: tuple[str, ...] = (), regex: str | None = None,
             accept: tuple[str, ...] = ()) -> str:
        """Run the tool; a non-zero exit status is an error unless the output
        holds one of the messages in ``accept``, which the caller parses."""
        xml = to_xml(model, outputs, regex)
        if self.keep_dir is not None:
            self.keep_dir.mkdir(parents=True, exist_ok=True)
            (self.keep_dir / f"{model.name}-{uuid.uuid4().hex[:8]}.xml").write_text(xml)
        with tempfile.TemporaryDirectory(prefix="safesadf-") as tmp:
            path = Path(tmp) / "model.xml"
            path.write_text(xml)
            cmd = [str(self.bin_dir / TOOL), "--graph", str(path), "--algo", algo,
                   *(extra or [])]
            start = time.perf_counter()
            try:
                done = subprocess.run(cmd, capture_output=True, text=True,
                                      timeout=self.timeout, cwd=tmp)
            except subprocess.TimeoutExpired:
                raise AnalysisTimeout(f"{TOOL} --algo {algo} on {model.name!r} did not "
                                      f"finish within {self.timeout} s") from None
            finally:
                self.tool_seconds += time.perf_counter() - start
        output = done.stdout + done.stderr
        if done.returncode != 0 and not any(a in output for a in accept):
            raise AnalysisError(f"{TOOL} --algo {algo} on {model.name!r} exited with "
                                f"status {done.returncode}:\n{output.strip()}")
        return output
