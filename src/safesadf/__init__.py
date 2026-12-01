"""SafeSADF: safety architecture patterns as scenarios of scenario-aware
dataflow (FSM-SADF), with timing, cost and risk analysis of mapped designs and
evolutionary design-space exploration.

Subpackages, in the direction of their imports:

``model``     immutable input data and the FSM-SADF model
``patterns``  pattern templates with modes, superposition, health scenarios
``decode``    genome layout and decoder from genome to design
``evaluate``  binding-aware scenario graphs, analysis back ends, objectives
``search``    the evolutionary search
``check``     independent checker of reported designs; it imports nothing
              from the other subpackages

See docs/architecture.md.
"""

__version__ = "0.1.0.dev0"
