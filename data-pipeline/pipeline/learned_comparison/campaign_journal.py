"""Exclusive, framed campaign journal. A partial tail never grants draw authority."""

from __future__ import annotations

import ctypes
import hashlib
import os
from pathlib import Path
import struct

from . import contracts as c, packed_sources as packs
from .generation_storage_windows import Native, UnicodeString, ObjectAttributes, IoStatus, W

_HEADER = struct.Struct(">8sQ32s")
_MAGIC = b"SQPJ0001"
_MAX_EVENT = 96 * 2**20
_MAX_BYTES = 8 * 2**30


def _exclusive_writer(native, parent, name):
    """Create a new leaf relative to a held, verified directory."""
    import msvcrt
    c.ensure(name not in ("", ".", "..") and not any(ch in name for ch in "\\/:"),
             "invalid campaign journal leaf")
    label = ctypes.create_unicode_buffer(name)
    length = len(name.encode("utf-16-le"))
    string = UnicodeString(length, length + 2, ctypes.cast(label, W.LPWSTR))
    attrs = ObjectAttributes(ctypes.sizeof(ObjectAttributes), parent, ctypes.pointer(string), 0x40, None, None)
    status, handle = IoStatus(), W.HANDLE()
    result = native.nt.NtCreateFile(ctypes.byref(handle), 0xC0100000, ctypes.byref(attrs),
        ctypes.byref(status), None, 0x80, 1, 2, 0x200060, None, 0)
    if result < 0:
        raise ctypes.WinError(native.nt.RtlNtStatusToDosError(result))
    try:
        c.ensure(status.information == 2, "campaign journal was not newly created")
        fd = msvcrt.open_osfhandle(handle.value, os.O_RDWR | os.O_BINARY)
    except BaseException:
        native.close(handle.value)
        raise
    return os.fdopen(fd, "r+b", buffering=0)


def _sha(value):
    return type(value) is str and len(value) == 64 and all(ch in "0123456789abcdef" for ch in value)


def _record(kind, ordinal, previous, payload):
    return c.canonical_bytes(dict(schema="softqp.campaign-journal-event/1", kind=kind,
                                  ordinal=ordinal, previous=previous, payload=payload))


def _decode(raw, previous, ordinal, pending, plan, row_previous, entries):
    event = c.strict_loads(raw)
    c.ensure(raw == c.canonical_bytes(event) and type(event) is dict
             and set(event) == {"schema", "kind", "ordinal", "previous", "payload"}
             and event["schema"] == "softqp.campaign-journal-event/1"
             and type(event["ordinal"]) is int and event["ordinal"] == ordinal < len(entries)
             and event["previous"] == previous, "campaign journal chain differs")
    payload = event["payload"]
    if pending is None:
        c.ensure(event["kind"] == "intent" and type(payload) is dict
                 and set(payload) == {"plan_sha256", "entry"} and payload["plan_sha256"] == plan,
                 "campaign journal requires a bound intent")
        entry = payload["entry"]
        c.ensure(entry == entries[ordinal] and type(entry) is dict and set(entry) == {"slot", "request_sha256", "policy_sha256"}
                 and _sha(entry.get("request_sha256"))
                 and _sha(entry.get("policy_sha256")), "invalid campaign journal entry")
        from .generator import SourceSlot
        try:
            SourceSlot(**entry["slot"])
        except (TypeError, ValueError) as error:
            raise c.ContractError("invalid campaign journal slot") from error
        return payload, None
    c.ensure(event["kind"] == "ready" and type(payload) is dict
             and set(payload) == {"intent_sha256", "row", "pack"}
             and payload["intent_sha256"] == previous, "campaign journal requires its exact intent")
    row, encoded = payload["row"], payload["pack"]
    c.ensure(type(row) is dict and set(row) == {"schema", "ordinal", "plan_sha256", "predecessor", "result"}
             and row["schema"] == "softqp.r4.generate-campaign-row/1" and type(row["ordinal"]) is int
             and row["ordinal"] == ordinal and row["plan_sha256"] == plan and row["predecessor"] == row_previous
             and type(encoded) is str, "campaign journal ready owner differs")
    import base64
    try:
        pack = base64.b64decode(encoded, validate=True)
    except (ValueError, TypeError) as error:
        raise c.ContractError("invalid journal pack encoding") from error
    c.ensure(base64.b64encode(pack).decode("ascii") == encoded, "noncanonical journal pack")
    result = row["result"]
    entry = pending["entry"]
    c.ensure(type(result) is dict and set(result) == {*entry, "protocol_sha256", "registration_sha256",
             "generator_sha256", "source", "frames", "problem_hashes", "source_records", "pack"}
             and all(result[k] == v for k, v in entry.items())
             and all(_sha(result[k]) for k in ("protocol_sha256", "registration_sha256", "generator_sha256")),
             "campaign journal result owner differs")
    from .generator import SourceSlot
    slot = SourceSlot(**entry["slot"])
    source_id = slot.source_id
    ref = result["pack"]
    c.ensure(type(ref) is dict and set(ref) == {"path", "sha256"} and ref["path"] == packs.relative(source_id),
             "journal pack owner differs")
    c.ensure(ref.get("sha256") == c.digest(pack), "journal pack hash differs")
    records = packs.decode(pack, source_id)
    ids = [source_id + "-source", *(f"{source_id}-f{i:02d}" for i in range(slot.frame_count))]
    refs = (result["source"], *result["frames"])
    c.ensure(len(refs) == len(ids) and all(type(r) is dict and set(r) == {"kind", "artifact_id", "path", "sha256"}
             and r["kind"] == ("learning-stream-source" if i == 0 else "learning-stream-frame") and _sha(r["sha256"])
             and r["artifact_id"] == name and r["path"] == f"{source_id}/{name}.json"
             for i, (r, name) in enumerate(zip(refs, ids, strict=True))), "journal artifact owner differs")
    frame_ids = set(ids[1:])
    c.ensure(all(type(result[k]) is dict and set(result[k]) == frame_ids
                 and all(_sha(v) for v in result[k].values()) for k in ("problem_hashes", "source_records")),
             "journal frame provenance differs")
    c.ensure(list(records) == [r["path"] for r in refs]
             and all(c.digest(records[r["path"]]) == r["sha256"] for r in refs),
             "journal logical inventory differs")
    return None, (row, pack)


def _entries(entries):
    c.ensure(type(entries) in (tuple, list) and 0 < len(entries) <= 5040, "invalid campaign journal plan")
    frozen = tuple(c.strict_loads(c.canonical_bytes(e)) for e in entries)
    c.ensure(len({c.canonical_bytes(e["slot"]) for e in frozen}) == len(frozen), "duplicate campaign journal slot")
    return frozen


def _identity(handle, path, native):
    import msvcrt
    held = msvcrt.get_osfhandle(handle.fileno())
    row = native.inspect(path, held, False)
    c.ensure(os.path.normcase(str(native.held_path(held))) == os.path.normcase(str(path)),
             "campaign journal identity changed")
    return *row.identity, row.size


class CampaignJournal:
    """One-use writer. Any error permanently poisons the live instance."""

    def __init__(self, path: Path, plan_sha256: str, *, entries, byte_limit: int = _MAX_BYTES):
        c.ensure(os.name == "nt" and path.is_absolute() and path.parent.resolve(strict=True) == path.parent
                 and _sha(plan_sha256) and type(byte_limit) is int and 0 < byte_limit <= _MAX_BYTES,
                 "invalid campaign journal scope")
        self.path, self.plan, self.limit = path, plan_sha256, byte_limit
        self.entries = _entries(entries)
        self.native, self.parents, self.handle = Native(), [], None
        try:
            for part in reversed((path.parent, *path.parent.parents)):
                handle = self.native.opened(part, True)
                self.parents.append(handle)
                self.native.inspect(part, handle, True)
                c.ensure(os.path.normcase(str(self.native.held_path(handle))) == os.path.normcase(str(part)),
                         "campaign journal ancestor identity differs")
            self.handle = _exclusive_writer(self.native, self.parents[-1], path.name)
            self.identity = _identity(self.handle, path, self.native)
        except BaseException:
            self.close()
            raise
        self.previous, self.row_previous, self.ordinal, self.pending, self.failed = None, None, 0, None, False
        self.digest = hashlib.sha256()

    def close(self):
        if self.handle is not None:
            self.handle.close()
        while self.parents:
            self.native.close(self.parents.pop())

    def _append(self, kind, payload):
        c.ensure(not self.failed and not self.handle.closed, "campaign journal is closed or failed")
        try:
            before = _identity(self.handle, self.path, self.native)
            c.ensure(before == self.identity, "campaign journal length changed")
            raw = _record(kind, self.ordinal, self.previous, payload)
            pending, result = _decode(raw, self.previous, self.ordinal, self.pending, self.plan, self.row_previous, self.entries)
            frame = _HEADER.pack(_MAGIC, len(raw), bytes.fromhex(c.digest(raw))) + raw
            c.ensure(len(raw) <= _MAX_EVENT and before[2] + len(frame) <= self.limit,
                     "campaign journal byte limit exceeded")
            self.handle.seek(before[2])
            c.ensure(self.handle.write(frame) == len(frame), "partial campaign journal append")
            self.handle.flush()
            os.fsync(self.handle.fileno())
            self.handle.seek(before[2])
            c.ensure(self.handle.read(len(frame)) == frame, "campaign journal readback differs")
            after = _identity(self.handle, self.path, self.native)
            c.ensure(after[:2] == before[:2] and after[2] == before[2] + len(frame),
                     "campaign journal append identity differs")
            self.identity = after
            self.digest.update(frame)
            self.previous = c.digest(raw)
            self.pending = pending
            if result is not None:
                self.row_previous = c.digest(c.canonical_bytes(result[0]))
                self.ordinal += 1
            return self.previous
        except BaseException:
            self.failed = True
            raise

    def intent(self, entry):
        return self._append("intent", {"plan_sha256": self.plan, "entry": entry})

    def ready(self, row, pack):
        import base64
        try:
            c.ensure(type(pack) is bytes and 0 < len(pack) <= packs.MAX_PACK, "invalid campaign journal pack")
            return self._append("ready", {"intent_sha256": self.previous, "row": row,
                                          "pack": base64.b64encode(pack).decode("ascii")})
        except BaseException:
            self.failed = True
            raise

    def receipt(self):
        c.ensure(not self.failed and self.pending is None and self.ordinal == len(self.entries), "campaign journal is incomplete")
        return dict(count=self.ordinal, bytes=self.identity[2], sha256=self.digest.hexdigest())


def read_journal(handle, *, plan_sha256, entries, receipt, byte_limit=_MAX_BYTES):
    """Read an immutable, separately held stream against its external receipt."""
    c.ensure(_sha(plan_sha256) and type(byte_limit) is int and 0 < byte_limit <= _MAX_BYTES,
             "invalid campaign journal read scope")
    entries = _entries(entries)
    c.ensure(type(receipt) is dict and set(receipt) == {"count", "bytes", "sha256"}
             and type(receipt["count"]) is int and receipt["count"] == len(entries)
             and type(receipt["bytes"]) is int and 0 < receipt["bytes"] <= byte_limit
             and _sha(receipt["sha256"]), "invalid campaign journal terminal receipt")
    c.ensure(handle.tell() == 0, "campaign journal must start at zero")
    digest = hashlib.sha256()
    size = 0
    while chunk := handle.read(1024 * 1024):
        size += len(chunk)
        c.ensure(size <= receipt["bytes"], "campaign journal exceeds terminal length")
        digest.update(chunk)
    c.ensure((size, digest.hexdigest()) == (receipt["bytes"], receipt["sha256"]),
             "campaign journal terminal receipt differs")
    handle.seek(0)
    previous = pending = row_previous = None
    digest = hashlib.sha256()
    ordinal = total = 0
    while True:
        header = handle.read(_HEADER.size)
        if not header:
            break
        c.ensure(len(header) == _HEADER.size, "partial campaign journal header")
        magic, size, expected = _HEADER.unpack(header)
        total += _HEADER.size + size
        c.ensure(magic == _MAGIC and 0 < size <= _MAX_EVENT and total <= byte_limit,
                 "invalid campaign journal frame")
        raw = handle.read(size)
        digest.update(header)
        digest.update(raw)
        c.ensure(len(raw) == size and bytes.fromhex(c.digest(raw)) == expected,
                 "partial or changed campaign journal frame")
        pending, result = _decode(raw, previous, ordinal, pending, plan_sha256, row_previous, entries)
        previous = c.digest(raw)
        if result is not None:
            row_previous = c.digest(c.canonical_bytes(result[0]))
            yield ordinal, previous, result
            ordinal += 1
    c.ensure(pending is None, "unresolved campaign journal intent")
    c.ensure((ordinal, total, digest.hexdigest()) == (receipt["count"], receipt["bytes"], receipt["sha256"]),
             "campaign journal terminal receipt differs")
