"""Variation operators that respect the blocks of the genome.

The genome is a vector of random keys in [0, 1] (docs/design.md#genome). The
pattern, binding, mode and recovery genes pick an entry from a list; the
priority genes only matter through their order. The operators treat the blocks
accordingly (docs/design.md#operators):

- :class:`BlockCrossover` exchanges *units* between two parents with
  probability one half each: an actor's pattern gene together with the
  binding and recovery genes of all its nodes, every priority gene on its
  own, every mode gene on its own;
- :class:`BlockMutation` draws a new key for a pattern, binding, mode or
  recovery gene, and moves a priority key by a normal step, each gene with the
  probability of its block;
- :class:`DesignDuplicates` treats two genomes as duplicates when they decode
  to the same design;
- :class:`GenomeRepair`, used with the constraint handling ``repair`` only,
  writes the repaired genes into the genomes before they are evaluated.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence

import numpy as np
from pymoo.core.crossover import Crossover
from pymoo.core.duplicate import DuplicateElimination
from pymoo.core.mutation import Mutation
from pymoo.core.repair import Repair

from safesadf.decode.layout import BLOCKS, Layout

__all__ = ["BlockCrossover", "BlockMutation", "DEFAULT_MUTATION", "DesignDuplicates",
           "GenomeRepair", "crossover_units"]

#: Expected number of mutated genes per block and offspring; the per-gene
#: probability is this number divided by the block's length (at most 1).
DEFAULT_MUTATION: Mapping[str, float] = {"pattern": 1.0, "binding": 1.0, "priority": 1.0,
                                         "mode": 1.0, "recovery": 1.0}


def crossover_units(layout: Layout) -> list[list[int]]:
    """The gene indices that crossover keeps together: per actor, its pattern
    gene (if any) and the binding and recovery genes of its nodes (its firing
    copies and their component slots); then every priority and every mode
    gene alone.

    An actor's pattern decides which of its nodes fire and which placement
    relations hold between them, and the binding gene of a node picks from
    candidates that depend on the nodes of its group placed before it
    (docs/design.md#placement); a binding gene taken without the rest of its
    actor would pick from a different list. The recovery gene of a node picks
    from candidates that depend on where the node was placed at home."""
    blocks = layout.blocks
    pattern_of = {g.actor: blocks["pattern"].start + i for i, g in enumerate(layout.patterns)}
    units: dict[str, list[int]] = {a: ([pattern_of[a]] if a in pattern_of else [])
                                   for a in layout.actors}
    for i, n in enumerate(layout.nodes):
        units[n.owner].append(blocks["binding"].start + i)
    for i, node in enumerate(layout.recovery):
        units[layout.nodes[node].owner].append(blocks["recovery"].start + i)
    out = [u for u in units.values() if u]
    out += [[k] for k in range(blocks["priority"].start, blocks["priority"].stop)]
    out += [[k] for k in range(blocks["mode"].start, blocks["mode"].stop)]
    assert sorted(k for u in out for k in u) == list(range(layout.size))
    return out


class BlockCrossover(Crossover):
    """Uniform crossover over the units of :func:`crossover_units`; two
    parents give two complementary offspring."""

    def __init__(self, layout: Layout, prob: float = 0.9, swap: float = 0.5) -> None:
        super().__init__(2, 2, prob=prob)
        if not 0.0 <= swap <= 1.0:
            raise ValueError(f"swap probability {swap} outside [0, 1]")
        units = crossover_units(layout)
        self.units = np.zeros((len(units), layout.size), dtype=np.int64)
        for u, genes in enumerate(units):
            self.units[u, genes] = 1
        self.swap = swap

    def _do(self, problem, X, *args, random_state=None, **kwargs):
        _, n_matings, _ = X.shape
        swapped = random_state.random((n_matings, self.units.shape[0])) < self.swap
        mask = (swapped.astype(np.int64) @ self.units) > 0
        a, b = X[0], X[1]
        return np.stack([np.where(mask, b, a), np.where(mask, a, b)])


class BlockMutation(Mutation):
    """Per-block mutation; ``rates`` gives the expected number of mutated
    genes per block (missing blocks: :data:`DEFAULT_MUTATION`), ``sigma`` the
    standard deviation of the step of a priority key, which is then clipped
    to [0, 1].

    A mutated binding gene copies, with probability ``join``, the key of
    another binding gene of the same genome instead of drawing a new one. Two
    nodes with the same candidate list and the same key are bound to the same
    core, so a join moves a node onto a core that another node uses: the step
    by which a cheaper design shares cores (docs/design.md#operators). A
    recovery gene is mutated like a binding gene, within its own block."""

    def __init__(self, layout: Layout, rates: Mapping[str, float] | None = None,
                 sigma: float = 0.1, join: float = 0.5) -> None:
        super().__init__(prob=1.0)
        rates = {**DEFAULT_MUTATION, **(rates or {})}
        unknown = set(rates) - set(BLOCKS)
        if unknown:
            raise ValueError(f"unknown block(s) {sorted(unknown)}; blocks: {list(BLOCKS)}")
        if any(r < 0 for r in rates.values()) or sigma <= 0 or not 0.0 <= join <= 1.0:
            raise ValueError("mutation rates must be non-negative, sigma positive and join "
                             "in [0, 1]")
        self.rates = rates
        self.sigma = sigma
        self.join = join
        self.joining = [layout.blocks[b] for b in ("binding", "recovery")]
        self.prob_gene = np.zeros(layout.size)
        self.redraw = np.zeros(layout.size, dtype=bool)
        for name, sl in layout.blocks.items():
            n = sl.stop - sl.start
            if n:
                self.prob_gene[sl] = min(1.0, rates[name] / n)
            self.redraw[sl] = name != "priority"

    def _do(self, problem, X, *args, random_state=None, **kwargs):
        X = np.array(X, dtype=float, copy=True)
        hit = random_state.random(X.shape) < self.prob_gene
        joined = np.zeros_like(hit)
        for b in self.joining:
            n = b.stop - b.start
            if n < 2:
                continue
            joined[:, b] = hit[:, b] & (random_state.random((X.shape[0], n)) < self.join)
            rows, cols = np.nonzero(joined[:, b])
            if len(rows):
                # another gene of the block: shift by 1 .. n-1 positions, cyclically
                other = (cols + random_state.integers(1, n, len(rows))) % n
                # sources read before any change below
                X[rows, b.start + cols] = X[rows, b.start + other]
        redraw = hit & self.redraw & ~joined
        step = hit & ~self.redraw
        X[redraw] = random_state.random(int(redraw.sum()))
        X[step] = np.clip(X[step] + random_state.normal(0.0, self.sigma, int(step.sum())),
                          0.0, 1.0)
        return X


class DesignDuplicates(DuplicateElimination):
    """Genomes are duplicates when their keys (the digests of the decoded
    designs) are equal. Different genomes often decode to the same design:
    keys of nodes that do not fire, or keys that pick the same entry.
    ``keys`` maps a matrix of genomes (one per row) to their keys."""

    def __init__(self, keys: Callable[[np.ndarray], Sequence[str]]) -> None:
        super().__init__()
        self.keys = keys

    def _do(self, pop, other, is_duplicate):
        seen: set[str] = set()
        if other is not None and len(other):
            seen.update(self.keys(other.get("X")))
        for i, k in enumerate(self.keys(pop.get("X"))):
            if k in seen:
                is_duplicate[i] = True
            else:
                seen.add(k)
        return is_duplicate


class GenomeRepair(Repair):
    """Replaces each genome by its repaired form, so that offspring inherit the
    slots their parents used and not the ones their genes picked
    (docs/design.md#other-constraint-handling). ``repaired`` maps a matrix of
    genomes to the matrix of their repaired forms."""

    def __init__(self, repaired: Callable[[np.ndarray], np.ndarray]) -> None:
        super().__init__()
        self.repaired = repaired

    def _do(self, problem, X, **kwargs):
        return self.repaired(X)
