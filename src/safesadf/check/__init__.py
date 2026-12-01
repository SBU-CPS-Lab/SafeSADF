"""Independent checker of reported designs.

Re-validates a design from the input files, the design file and, optionally,
the evaluation file in which the tool reports the design's figures
(:mod:`~safesadf.check.checker`; command line ``python -m safesadf.check``).
It has its own readers (:mod:`~safesadf.check.inputs`,
:mod:`~safesadf.check.files`), its own derivation of what fires and where
(:mod:`~safesadf.check.structure`) and its own exact timing analysis
(:mod:`~safesadf.check.maxplus`). It must not import from any other subpackage
of safesadf, so that agreement between checker and evaluator is evidence and
not a shared mistake. Static designs (one health scenario) only, for now.
See docs/design.md#independent-checker.
"""
