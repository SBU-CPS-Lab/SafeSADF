"""Independent checker (planned; its exact timing analysis,
:mod:`~safesadf.check.maxplus`, is implemented).

Re-validates every reported design from the input files and the design file
alone. It shares no code with the decoder and the evaluator and must not
import from any other subpackage of safesadf, so that agreement between the
two is evidence and not a shared mistake. See
docs/design.md#independent-checker.
"""
