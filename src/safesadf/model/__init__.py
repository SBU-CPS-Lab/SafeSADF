"""Immutable input data and the FSM-SADF model.

Inputs (docs/inputs.md): :mod:`~safesadf.model.sdf` application graphs,
:mod:`~safesadf.model.platform`, :mod:`~safesadf.model.wcet`,
:mod:`~safesadf.model.safety`, :mod:`~safesadf.model.cost`,
:mod:`~safesadf.model.constraints`, :mod:`~safesadf.model.catalogue` (the
pattern catalogue), combined by
:func:`~safesadf.model.problem.load_problem` into a
:class:`~safesadf.model.problem.Problem`. A malformed input raises
:class:`~safesadf.model.errors.InputError`.

Analysis model: :mod:`~safesadf.model.fsmsadf`, and SDF to HSDF unfolding
(:mod:`~safesadf.model.hsdf`), which the decoder and the evaluator share.
"""
from .catalogue import (Catalogue, LocalMode, Pattern, PatternTemplate, Reaction, RoleState,
                        Variant, load_catalogue)
from .constraints import DesignConstraints, parse_constraints
from .cost import CostModel, CostProfile, parse_cost_model
from .errors import InputError
from .platform import Platform, parse_platform
from .problem import Problem, load_problem
from .safety import RiskSpec, SafetySpec, parse_safety
from .sdf import SdfActor, SdfChannel, SdfGraph, parse_sdf
from .wcet import WcetTable, parse_wcet

__all__ = [
    "Catalogue", "CostModel", "CostProfile", "DesignConstraints", "InputError", "LocalMode",
    "Pattern", "PatternTemplate", "Platform", "Problem", "Reaction", "RiskSpec", "RoleState",
    "SafetySpec",
    "SdfActor", "SdfChannel", "SdfGraph", "Variant", "WcetTable",
    "load_catalogue", "load_problem",
    "parse_constraints", "parse_cost_model", "parse_platform", "parse_safety", "parse_sdf",
    "parse_wcet",
]
