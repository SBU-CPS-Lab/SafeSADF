"""Immutable input data and the FSM-SADF model.

Inputs (docs/inputs.md): :mod:`~safesadf.model.sdf` application graphs,
:mod:`~safesadf.model.platform`, :mod:`~safesadf.model.wcet`,
:mod:`~safesadf.model.safety`, :mod:`~safesadf.model.cost`,
:mod:`~safesadf.model.constraints`, :mod:`~safesadf.model.catalogue` (the
pattern catalogue), combined by
:func:`~safesadf.model.problem.load_problem` into a
:class:`~safesadf.model.problem.Problem`. A malformed input raises
:class:`~safesadf.model.errors.InputError`.

Applications with scenarios of their own and SDF3's FSM-SADF files:
:mod:`~safesadf.model.fsmsadf_input`.

Analysis model: :mod:`~safesadf.model.fsmsadf`, and SDF to HSDF unfolding
(:mod:`~safesadf.model.hsdf`), which the decoder and the evaluator share.
"""
from .catalogue import (Catalogue, LocalMode, Pattern, PatternTemplate, Reaction, RoleState,
                        Variant, load_catalogue)
from .constraints import DesignConstraints, parse_constraints
from .cost import CostModel, CostProfile, parse_cost_model
from .errors import InputError
from .fsmsadf_input import FsmSadfFile, ScenarioApplication, parse_scenario_app, read_fsmsadf
from .platform import Platform, parse_platform
from .problem import Problem, load_problem
from .safety import ApplicationSpec, RecoverySpec, RiskSpec, SafetySpec, parse_safety
from .sdf import SdfActor, SdfChannel, SdfGraph, parse_sdf
from .wcet import WcetTable, parse_wcet

__all__ = [
    "ApplicationSpec", "Catalogue", "CostModel", "CostProfile", "DesignConstraints", "FsmSadfFile", "InputError",
    "LocalMode",
    "Pattern", "PatternTemplate", "Platform", "Problem", "Reaction", "RecoverySpec", "RiskSpec",
    "RoleState",
    "SafetySpec", "ScenarioApplication",
    "SdfActor", "SdfChannel", "SdfGraph", "Variant", "WcetTable",
    "load_catalogue", "load_problem",
    "parse_constraints", "parse_cost_model", "parse_platform", "parse_safety",
    "parse_scenario_app", "parse_sdf", "parse_wcet", "read_fsmsadf",
]
