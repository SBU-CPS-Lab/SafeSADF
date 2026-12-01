# Reference designs

Designs in the JSON form of [docs/inputs.md](../../docs/inputs.md#design-file),
converted from total-cost optima that
[SafeDSE](https://github.com/SBU-CPS-Lab/SafeDSE) (BSD-3-Clause) found and
its independent verifier accepted. They are the reference of
`tests/test_static_optima.py`.

| File | SafeDSE instance and solution | Problem file |
|---|---|---|
| `f_both3.design.json` | `out/f_both3.dzn`, `out/f_both3.sol.json` | `data/problems/rasta_fm_both3.yaml` |
| `f_random_hw.design.json` | `out/f_random_hw.dzn`, `out/f_random_hw.sol.json` | `data/problems/rasta_fm_random_hw.yaml` |
| `v_nvp.design.json` | `out/v_nvp.dzn`, `out/v_nvp.sol.json` | `data/problems/rasta_nvp.yaml` |

`tests/safedse_designs.py` did the conversion and documents it. When the
environment variable `SAFEDSE` points to a SafeDSE checkout, the tests run the
conversion again and compare its result with these files.

The period and cost terms that the tests expect are SafeDSE's reported values
(`mu`, `hw_cost`, `dev_cost`, `partition_total`, `pattern_cost`, `total_cost`,
`promotion_cost` of the `.sol.json` files). The execution times and prices
behind them are SafeDSE's example data and are illustrative
([data/README.md](../../data/README.md#provenance-of-the-numbers)).
