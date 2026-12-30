# Development

For everyone who changes SafeSADF: where to start, how to extend it, and the
rules that keep results reproducible and the code checkable by someone who did
not write it.

## Where to start

1. Install and run the tests ([usage.md](usage.md)).
2. Run the two hand-built examples in `examples/`; their docstrings derive the
   periods by hand. They show what a scenario graph of a mapped design is.
3. Read the pipeline and the module table in
   [architecture.md](architecture.md), then the modelling approach in
   [design.md](design.md#modelling-approach).
4. Follow one design through the code: `safesadf analyse` on the case study
   (`data/case_study/README.md`) goes through `cli.py`, `evaluate/analysis.py`,
   `evaluate/timing.py`, `patterns/modes.py`, `evaluate/bag.py` and the back end.
5. For the search, read `search/run.py`, then `search/problem.py`, which joins
   `decode/decoder.py` to the evaluator.

## Extending the tool

| Change | Where | Also |
|---|---|---|
| a pattern that the existing mode constructs can express | a record in a catalogue file ([inputs.md](inputs.md#pattern-template-with-modes)); the library is `data/patterns_modes.yaml` | its source in [patterns.md](patterns.md), its WCET keys, a case in `tests/test_library.py` |
| a new field or rule of an input | the reader in `model/` | the checker's own reader in `check/`, [inputs.md](inputs.md), a test of the rejected input |
| a new figure or constraint | `evaluate/`, then `search/objectives.py` (`METRICS` or `CONSTRAINTS`) | the evaluation file, and its recomputation in `check/` |
| a new decision for the search | a gene block in `decode/layout.py` and `decode/decoder.py`, its operators in `search/operators.py` | the design file if the decision is not already in it, `search/exhaustive.py`, the decoder tests |
| another algorithm | `search/algorithms.py` | [usage.md](usage.md#searching) |
| another analysis back end | an `AnalysisBackend` (`evaluate/backend.py`) | agreement with `check/maxplus.py` as in `tests/test_oracle.py`; it must not share code with the checker |

The checker is written separately on purpose. Implement a rule there from its
description in [design.md](design.md), not by calling or copying the code it
checks.

## Structure

- Follow the package layout and the import rule in
  [architecture.md](architecture.md). `safesadf.check` imports nothing from the
  other subpackages; it has its own parsers and its own analysis.
- SDF3 is reached only through `AnalysisBackend`. No other module runs SDF3
  or writes its files.
- Input data are immutable (frozen dataclasses); a decoded design is plain
  data with a JSON form.
- Update [architecture.md](architecture.md) (status column),
  [design.md](design.md) (a decision and its reason) and
  [inputs.md](inputs.md) (a format) in the same change as the code they
  describe.

## Data

- Every execution time, cost, rate or probability in an example, a test or a
  data file names its source (publication, data sheet, measurement, or the
  SafeDSE file it comes from) or is marked as illustrative.
- Files copied or derived from SafeDSE keep their source notes; data derived
  from DeSyDe keeps its license notice in `NOTICE`.
- Nothing from SDF3 (code, test models) is copied into this repository: SDF3
  is GPL-3.0. Tests that need an SDF3 model read it from the local SDF3
  checkout in `third_party/sdf3/src`.

## Code

- Python 3.12 or later, type hints on public functions.
- Docstrings say what a function guarantees and why it exists; design reasons
  live in `docs/design.md`, and comments link to them
  (`docs/design.md#<section>`).
- No absolute paths. Temporary files go to `tempfile` directories, one per
  call, so parallel evaluations cannot collide.
- Fail early with a message that names the input element to fix, rather than
  return a plausible number. A deadlock or an inconsistent model is an
  exception, never a throughput of 0.
- External tools run under a time limit.

## Tests

- Every behaviour has a test; a change is finished when the full suite
  passes: `.venv/bin/pytest`.
- Mark tests that call SDF3 with `pytest.mark.sdf3`.
- Compare analysis results with `math.isclose(..., rel_tol=evaluator.rel_tol)`;
  SDF3 prints six significant digits.
- Prefer tests that state a property (one core: period equals the sum of the
  execution times) over tests that freeze an output.

## Commits

- One logical change per commit, with a short imperative title
  ("Add HSDF unfolding with provenance"); add a body only when the reason is
  not obvious from the change.
- The repository is public: commit messages, code, comments and data contain
  no internal identifiers or references to unpublished documents. Explain a
  reason in plain words or link to `docs/design.md`.

## Long runs

Run the SDF3 build and long searches in the background with their output in
a log file. A search writes its result files when its run ends and cannot be
resumed; with several seeds, the finished seeds are kept.
