"""Independent checker of reported designs.

Re-validates a design from the input files, the design file and, optionally,
the evaluation file in which the tool reports the design's figures
(:mod:`~safesadf.check.checker`; command line ``python -m safesadf.check``).
It has its own readers (:mod:`~safesadf.check.inputs`,
:mod:`~safesadf.check.files`), its own derivation of what fires and where
(:mod:`~safesadf.check.structure`), its own composition of health scenarios
(:mod:`~safesadf.check.modes`), its own exact timing analysis
(:mod:`~safesadf.check.maxplus`) and its own risk figure
(:mod:`~safesadf.check.risk`). It must not import from any other subpackage
of safesadf, so that agreement between checker and evaluator is evidence and
not a shared mistake. Health scenarios are composed under the
single-fault hypothesis only. See docs/design.md#independent-checker.
"""
