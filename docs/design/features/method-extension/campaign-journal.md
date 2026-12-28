# Campaign journal custody

The framed journal is an experimental storage primitive. It is not an active
scientific campaign authority or evidence of a completed generation run.

Each source has an intent followed by a ready event containing the exact packed
source and frame bytes. Events are bounded, canonical and hash chained. The
writer creates a new Windows file relative to held, verified directory handles,
denies write and delete sharing, flushes each event and checks its readback.
An error poisons the writer. The primitive does not reopen an existing journal
for writing or recover an unresolved intent.

The caller supplies the independently established ordered plan entries and
plan digest. The reader checks the complete terminal count, byte length and
digest against an externally held receipt. Rows yielded before exhaustion are
untrusted. An internally generated receipt alone provides no independent
authority. Full stream semantic validation remains mandatory before acceptance.

Integration must bind the journal and its receipt to the registered runtime,
independent per-source and campaign deadlines, storage accounting and the
existing source invocation state machine. It must support the existing export
and graph validation contracts and preserve all failed populations. The
current scientific dispatch continues to use its registered storage policy
until that integration and independent qualification are complete.
