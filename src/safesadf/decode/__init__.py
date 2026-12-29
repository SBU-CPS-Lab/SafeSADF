"""Genome layout and decoder.

A fixed-length genome of random keys with pattern, binding, priority,
core-mode and recovery blocks (:mod:`~safesadf.decode.layout`) is decoded
(:mod:`~safesadf.decode.decoder`) into a design. Placement relations, SIL
limits, WCET entries and deadlock-free static orders hold by construction;
the choice between SIL promotion and partitioning is made per core
(:mod:`~safesadf.decode.provision`). See docs/design.md#genome-and-decoder.
"""
from .decoder import SCENARIO, Decoded, Decoder, decode
from .layout import Layout, ModeGene, NodeSlot, PatternGene, build_layout, key_index
from .provision import provision

__all__ = [
    "SCENARIO", "Decoded", "Decoder", "Layout", "ModeGene", "NodeSlot", "PatternGene",
    "build_layout", "decode", "key_index", "provision",
]
