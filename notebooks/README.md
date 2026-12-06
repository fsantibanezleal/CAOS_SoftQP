# Worked optimization lessons

The [English](en/README.md) and [Spanish](es/README.md) trees contain ten mirrored worked lessons. They progress through scalar prices, hard actuator policy, the registered computational hypotheses, matched sparse numerical methods, and learned solver initialization on authored synthetic fixtures.

## Environment and execution

Use Python 3.12 and the exact requirements in `requirements.txt`. The separate native distribution [softqp 0.3.0 is published on PyPI](https://pypi.org/project/softqp/0.3.0/). The ordinary lessons use its public Windows wheel; the directional lesson invokes the separate pinned 0.2.0 runtime through the guarded teaching bridge. The recorded experiment uses the exact historical source revision in its protocol, independently of later packaging metadata.

```bash
python -m pip install -r notebooks/requirements.txt
python scripts/run_notebooks.py
python scripts/check_notebooks.py
python scripts/run_notebooks.py --check
```

The runner selects the ordinary external `.venv-lessons` runtime. Setup also manages `.venv-coupled-lessons` unconditionally as an auxiliary runtime so the directional bridge can keep its exact SDK 0.2.0 pin. Only the ordinary runtime is assigned the notebook kernel role. Set `CAOS_TEMP_ROOT` to the device's external temporary directory before the fresh-kernel check; no repository-local temporary tree or ambient system temp fallback is allowed. The runner alone writes outputs and strips volatile metadata. All figures need labeled axes, units and a prose interpretation in the notebook's language.

### Learned initialization exercises

The two initializer pairs also require a separate Windows AMD64 CPython 3.12 environment named `.venv-notebooks-current`. The [educational CPU wheel lock](educational-cpu.lock) pins the public SoftQP 0.3.0 SDK, the native backends, Torch 2.15.0+cpu, PyTorch Geometric 2.8.1 and their dependencies by exact wheel URL and SHA-256. Installation checks these hashes and the worker independently checks the versions it imports. In this PowerShell example, set `$python312` to the direct executable of your native CPython 3.12 installation. `CAOS_VENVS_ROOT` and `CAOS_TEMP_ROOT` name existing absolute external folders.

```powershell
$teachingRuntime = Join-Path $env:CAOS_VENVS_ROOT 'softqp/.venv-notebooks-current'
& $python312 -m venv $teachingRuntime
$env:SOFTQP_EDUCATIONAL_PYTHON = Join-Path $teachingRuntime 'Scripts/python.exe'
& $env:SOFTQP_EDUCATIONAL_PYTHON -m pip install --require-hashes --no-deps -r notebooks/educational-cpu.lock
& $env:SOFTQP_EDUCATIONAL_PYTHON -m pip check
python scripts/run_notebooks.py --check --tmp $env:CAOS_TEMP_ROOT
```

The launcher exposes only the authored synthetic trajectories and uses one CPU thread for the fit. Each learned lesson runs gradient updates, selects a validation checkpoint by numeric loss and verifies its digest before inference. DAQP also derives its threshold from separate calibration sources. Cold and previous-state paths use the same pinned native solver and the matched lifted inputs. These examples teach iteration behavior and original-space acceptance. The scientific campaign has its own runtime, source admission and model artifacts.

The side-specific lesson includes one deterministic reproduction of the original frozen endpoint from the complete canonical export. The directional lesson reads its separately accepted summary without repeating the raw-trial inference. Both compute fresh educational parameter sweeps through the real numerical methods, explicitly outside either registered timing campaign. Neither selects a favorable evaluation subset or changes the unsuccessful 10% criterion.

## Review boundary

The [notebook guide](../docs/guides/08_notebooks.md) sets the worked-lesson bar and requires review by someone other than the author before release. Static floors and fresh execution are necessary evidence, not independent editorial or scientific review. The source report, package publication and product release have their own acceptance gates.

The original four pairs passed [independent curriculum review](../docs/notebook-review.md) after correcting control-interval timing in two figures and Spanish method display names. The registered timing study retains its negative result.

The first topic's fifth pair teaches directional shared peaks and reciprocal physical row scaling through the public SDK 0.2.0 routes. Install `docs/teaching/coupled/requirements.txt` into a separate external CPython 3.12 environment created from a direct native executable. Set `SOFTQP_COUPLED_PYTHON` to its absolute interpreter and `CAOS_TEMP_ROOT` to an existing external scratch directory. The bridge refuses Windows Store broker bases, starts without site hooks, verifies installed SDK and source identities, and retains unsupported quadratic row-split states. The pair reads the accepted directional summary and identifies the separate raw-trial bootstrap protocol. Its [independent curriculum review](../docs/coupled-notebook-review.md) covers both language versions.

## Coverage and lesson depth

The coverage map in `coverage.json` connects the method ladder, the covered data contracts, the pipeline responsibilities and the public package to the relevant lessons. Each advanced lesson derives its equations, sweeps a meaningful input, explains where the method changes or fails and teaches adaptation to another input. Independent substantive review and fresh-kernel byte comparison are separate release gates.
