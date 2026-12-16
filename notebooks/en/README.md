# Notebooks, English

Ten worked lessons move from a scalar policy to control integrity, matched sparse backends and solver initialization. Their Spanish companions use identical paths under [the Spanish tree](../es/README.md). Each notebook executes the product methods, shows intermediate results and answers its own question with computed numbers.

## Topics

| Topic | Needs | Level 3 |
|---|---|---|
| [01-soft-constraint-decisions](01-soft-constraint-decisions/) | Python arrays, elementary calculus | [Matched methods](01-soft-constraint-decisions/03-matching-published-methods.ipynb) |
| [02-matching-solver-initialization](02-matching-solver-initialization/) | The first topic's signed prices and hard versus soft rows | [Shared overload with PIQP](02-matching-solver-initialization/03-matching-piqp-backends.ipynb), [Learned start for OSQP](02-matching-solver-initialization/04-learning-osqp-initialization.ipynb), [Graph working sets](02-matching-solver-initialization/05-predicting-daqp-working-sets.ipynb) |

## Notebooks

| Notebook | Level | Question |
|---|---|---|
| [01-pricing-a-violation](01-soft-constraint-decisions/01-pricing-a-violation.ipynb) | 1 | How do lower and upper prices move a scalar optimum? |
| [02-preserving-control-integrity](01-soft-constraint-decisions/02-preserving-control-integrity.ipynb) | 2 | Can bounded control recover from a soft state conflict? |
| [03-matching-published-methods](01-soft-constraint-decisions/03-matching-published-methods.ipynb) | 3 | Which published methods solve each matched objective? |
| [04-testing-the-computational-claim](01-soft-constraint-decisions/04-testing-the-computational-claim.ipynb) | 4 | How do side-specific prices affect computation and the registered paired finding? |
| [05-directional-group-peaks](01-soft-constraint-decisions/05-directional-group-peaks.ipynb) | 4 | How does a shared directional peak preserve hard integrity and row-unit covariance? |
| [01-signed-conic-multipliers](02-matching-solver-initialization/01-signed-conic-multipliers.ipynb) | 1 | Why does the price change sign when the battery hits the opposite cap? |
| [02-proximal-dispatch-prices](02-matching-solver-initialization/02-proximal-dispatch-prices.ipynb) | 2 | When does a preferred cap hold dispatch at its kink? |
| [03-matching-piqp-backends](02-matching-solver-initialization/03-matching-piqp-backends.ipynb) | 3 | Do sparse backends agree when two converters pay for one alarm? |
| [04-learning-osqp-initialization](02-matching-solver-initialization/04-learning-osqp-initialization.ipynb) | 3 | Does a fitted first iterate reduce native OSQP work as active caps change? |
| [05-predicting-daqp-working-sets](02-matching-solver-initialization/05-predicting-daqp-working-sets.ipynb) | 3 | Which predictions enter DAQP, and when can the solver discard them? |

Execution and environment: [notebook workflow](../README.md). The first topic retains the negative registered findings. The second topic uses authored synthetic examples, including its two independently partitioned teaching fits.

Coverage: [the whole-tool map](../coverage.json). Each method lesson includes sensitivity and own-data guidance; newly computed examples remain separate from the frozen studies.
