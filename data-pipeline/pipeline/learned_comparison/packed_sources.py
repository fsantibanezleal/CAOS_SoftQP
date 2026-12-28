"""Bounded, byte-exact source packs for scientific generation and export."""
from __future__ import annotations

import base64
from contextlib import contextmanager
from contextvars import ContextVar
import re

from . import contracts as c

MAX_PACK = 64 * 2**20
_ACTIVE = ContextVar("softqp_source_pack", default=None)
_SCHEMA = "softqp.r4.source-pack/1"


def relative(source_id):
    c.ensure(type(source_id) is str and re.fullmatch(
        r"N(?:0[1-9]|1[0-5])-r[0-5]-(?:train|validation|calibration|test)-u[0-9]{2}", source_id),
        "invalid source pack owner")
    return f".packs/{source_id.rsplit('-u', 1)[0]}/{source_id}.json"


@contextmanager
def active(root, records):
    token = _ACTIVE.set((root, records))
    try:
        yield
    finally:
        _ACTIVE.reset(token)


def lookup(root, relative):
    state = _ACTIVE.get()
    if state is None or state[0] != root:
        return None
    c._relative_parts(relative)
    return state[1].get(relative)


def encode(source_id, records):
    rows = [{"path": path, "sha256": c.digest(raw), "data": base64.b64encode(raw).decode("ascii")}
            for path, raw in records.items()]
    raw = c.canonical_bytes({"schema": _SCHEMA, "source_id": source_id, "records": rows})
    c.ensure(len(raw) <= MAX_PACK, "source pack exceeds bound")
    decode(raw, source_id)
    return raw


def decode(raw, source_id):
    c.ensure(type(raw) is bytes and 0 < len(raw) <= MAX_PACK, "invalid source pack size")
    doc = c.strict_loads(raw)
    c.ensure(type(doc) is dict and set(doc) == {"schema", "source_id", "records"}
             and doc["schema"] == _SCHEMA and doc["source_id"] == source_id
             and raw == c.canonical_bytes(doc), "invalid source pack identity")
    c.ensure(type(doc["records"]) is list and 2 <= len(doc["records"]) <= 33, "invalid source pack count")
    records = {}
    for row in doc["records"]:
        c.ensure(type(row) is dict and set(row) == {"path", "sha256", "data"}, "invalid source pack record")
        parts = c._relative_parts(row["path"])
        c.ensure(len(parts) == 2 and parts[0] == source_id and parts[1].endswith(".json")
                 and row["path"] not in records and type(row["data"]) is str,
                 "invalid source pack path")
        try:
            value = base64.b64decode(row["data"], validate=True)
        except (ValueError, TypeError) as error:
            raise c.ContractError("invalid source pack encoding") from error
        c.ensure(base64.b64encode(value).decode("ascii") == row["data"] and c.digest(value) == row["sha256"],
                 "source pack record identity differs")
        records[row["path"]] = value
    return records


def load(root, source_id, descriptor, refs):
    from . import phase_inputs as phase

    c.ensure(type(descriptor) is dict and set(descriptor) == {"path", "sha256"}
             and descriptor["path"] == relative(source_id)
             and type(descriptor["sha256"]) is str and re.fullmatch(r"[0-9a-f]{64}", descriptor["sha256"]),
             "invalid source pack reference")
    path = c.safe_path(root, descriptor["path"], must_exist=True)
    c.ensure(path.stat().st_size <= MAX_PACK, "source pack exceeds bound")
    raw = phase._open_bytes(root, descriptor["path"], single_link=True)
    c.ensure(c.digest(raw) == descriptor["sha256"], "source pack byte identity differs")
    records = decode(raw, source_id)
    c.ensure(list(records) == [ref["path"] for ref in refs]
             and all(c.digest(records[ref["path"]]) == ref["sha256"] for ref in refs),
             "source pack logical inventory differs")
    return records
