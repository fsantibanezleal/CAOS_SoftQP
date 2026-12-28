# Registration amendment 904

The original R4 source campaign used entropy prefix `[20261105, 903]`.
Its preserved operational attempts stopped at 36 and 29 committed sources
respectively, before any calibration or test source was generated. The latter
attempt lacked a successful timed closure for source 28. Its supervisor
refused the run. Neither partial campaign establishes scientific qualification.
The first attempt and its receipts are recorded in partial manifest
`partial-run-63d3826.json`. The second attempt and its full source and
supervisor evidence remain preserved in partial manifest
`partial-run-3695ea4.json`.

The canonical JSON SHA-256 values of the two CAOS_MANAGE partial manifests,
including their final frontiers, are
`1acfb7f859bc0f1a6fd8960384f9fd4076302425e8d1a1a96cddcdd6455f0687`
for `partial-run-63d3826.json` and
`dab054185ae033ec92443e1a9835ab062b2fa66f6ef4518e9c3849d0cbc8a470`
for `partial-run-3695ea4.json`. Canonical JSON uses sorted keys, compact
separators, ASCII escaping and one trailing newline. The manifests bind the
original row, artifact and supervisor receipt hashes.

The replacement registration uses `[20261105, 904]` for source generation.
This disjoint SeedSequence prefix is selected before generating the replacement
population. It prevents a failed source from being redrawn as an independent
observation. The earlier samples are excluded from all fitted models,
calibration, held-out estimates and intervals. No earlier test split was opened.
The generator distributions, family and regime roster, split sizes, method
comparisons, model seeds, estimand, uncertainty procedure, numeric tolerances,
resource limits and acceptance thresholds remain unchanged. The registered
protocol and source lock must bind this amendment and the new generator.

The supervisor performs a full namespace and byte audit at each slot handoff
and phase completion, and initiates another audit after ten seconds have elapsed
since the previous audit completed while polling continues. These observations
do not detect files created and removed between audits.
Per-poll full scans multiplied with the number of markers and competed with
the worker. The periodic audit retains the fixed reservation, strict marker
validation, continuous resource sampling and monotonic deadlines. A failed
audit or missing timed completion remains a refusal.

An excluded Windows census of 15,120 synthetic marker files took 2.704 seconds
on the qualification host. It checked the full marker namespace at the maximum
slot count. This is a local operational measurement, not a scientific timing
result or a guarantee under concurrent load. The fixed ten-second ACK wait and
thirty-second source deadline remain in force.
