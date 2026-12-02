"""Evaluation of mapped designs.

Implemented: binding-aware scenario graphs (:mod:`~safesadf.evaluate.bag`)
on unfolded graphs (:mod:`safesadf.model.hsdf`),
the analysis interface (:mod:`~safesadf.evaluate.backend`), its SDF3
implementation (:mod:`~safesadf.evaluate.sdf3_backend`,
:mod:`~safesadf.evaluate.sdf3_xml`), cost terms and implemented SILs
(:mod:`~safesadf.evaluate.cost`) and the evaluator of static designs with its
evaluation file (:mod:`~safesadf.evaluate.evaluator`), and the per-mode
timing of designs with health scenarios, with the takeover latency against
the process safety time (:mod:`~safesadf.evaluate.timing`), and the risk
figure, a Markov chain over the health modes (:mod:`~safesadf.evaluate.risk`).
"""
