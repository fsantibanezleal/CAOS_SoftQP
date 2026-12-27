# Supervisor deadline observation

The scientific worker checks the absolute ACK deadline after staging,
publication, frontier advancement and cleanup. It writes its terminal marker
only after that check. The marker contains the worker duration, ordinal,
request identity and process identity. It does not contain an absolute
completion timestamp and does not establish when the marker was published.

The recovery supervisor validates a present terminal and performs the full
supervisor audit even if its observation was delayed. An absent terminal still
expires at the 30-second deadline. An invalid terminal is refused. The
campaign wall limit remains in force. Supervisor observation and auditing can
therefore finish after the worker deadline. No new scientific draw is
authorized by this change.

The recovery entry point checks the committed supervisor source and historical
profile hashes. It applies one exact, fail-closed source replacement to the
supervisor only. The worker executes the unchanged historical verifier.
