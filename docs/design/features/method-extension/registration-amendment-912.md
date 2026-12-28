# Registration amendment 912

The 911 campaign stopped at ordinal 2071 without a timed terminal.
Its durable intent and partial population are retained in the failed
manifest with SHA-256
`7960a545bd75def276d7b8471ef5dd8238b5861b4ec195888acec2d3dbb7f1b5`.
Exclude the whole population and never redraw its interrupted source.
The successful slots had a median of 3.67 seconds and a maximum of
27.844 seconds. Diagnostic stacks showed filesystem operations, including
flush and rename. The precise cause of the stalls remains unproven.

The prospective namespace is [20261105, 912]. Scientific distributions,
splits, methods, seeds, metrics and resource limits remain unchanged.
The full operation still has a 30-second limit and the campaign a
24-hour limit. Earlier failed populations remain excluded.

## Policy 6 journal

Partition the journal by ordinal in groups of 64. The independently held
frontier still requires intent, ready and completion transitions. The
canonical completion row also serves as the ready record. Its digest is
anchored before publication, and its predecessor is the previous committed
row digest. The full artifact graph is checked before readiness and again
as required by publication or recovery. No separate publication marker is
needed for direct output under the held intent and frontier.

Create directories directly with exclusive ownership checks and verify
their physical identity. Reject unexpected buckets, paths, changed
identities, incomplete records and ambiguous attempts. Recovery must never
redraw an interrupted source. The journal reduces directory enumeration
and durable writes. It cannot guarantee bounded filesystem latency or
power-loss persistence of directory entries. Require independent review,
an excluded representative native control and the unchanged scientific
acceptance gates before publication.
