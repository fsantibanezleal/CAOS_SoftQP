"""Excluded byte records exercise journal custody without scientific draws."""
import io
import os

import pytest

from pipeline.learned_comparison import campaign_journal as j, contracts as c, packed_sources as p


def sample(source="N01-r0-train-u00"):
    family, regime, split, unit = source.split("-")
    entry = {"slot": dict(family=family, regime=int(regime[1:]), split=split, unit=int(unit[1:])),
             "request_sha256": "a" * 64, "policy_sha256": "b" * 64}
    names = [source + "-source", source + "-f00"]
    records = {f"{source}/{name}.json": name.encode() for name in names}
    pack = p.encode(source, records)
    refs = [dict(kind="learning-stream-source" if i == 0 else "learning-stream-frame",
                 artifact_id=name, path=path, sha256=c.digest(raw))
            for i, (name, (path, raw)) in enumerate(zip(names, records.items(), strict=True))]
    result = dict(**entry, protocol_sha256="d" * 64, registration_sha256="e" * 64,
                  generator_sha256="f" * 64, source=refs[0], frames=refs[1:],
                  problem_hashes={names[1]: "1" * 64}, source_records={names[1]: "2" * 64},
                  pack=dict(path=p.relative(source), sha256=c.digest(pack)))
    row = dict(schema="softqp.r4.generate-campaign-row/1", ordinal=0, plan_sha256="c" * 64,
               predecessor=None, result=result)
    return entry, row, pack


@pytest.mark.skipif(os.name != "nt", reason="Windows exclusive writer")
def test_exclusive_journal_roundtrip_and_torn_tail(tmp_path):
    entry, row, pack = sample()
    path = tmp_path / "campaign.events"
    journal = j.CampaignJournal(path, "c" * 64, entries=[entry])
    try:
        with pytest.raises(OSError):
            path.write_bytes(b"foreign")
        with pytest.raises(OSError):
            path.parent.rename(path.parent.with_name(path.parent.name + "-renamed"))
        journal.intent(entry)
        journal.ready(row, pack)
        receipt = journal.receipt()
    finally:
        journal.close()
    raw = path.read_bytes()
    def read(data):
        return list(j.read_journal(io.BytesIO(data), plan_sha256="c" * 64, entries=[entry], receipt=receipt))
    assert read(raw)[0][2] == (row, pack)
    offset = io.BytesIO(b"x" + raw)
    offset.seek(1)
    with pytest.raises(c.ContractError, match="start at zero"):
        next(j.read_journal(offset, plan_sha256="c" * 64, entries=[entry], receipt=receipt))
    with pytest.raises(c.ContractError, match="terminal receipt"):
        next(j.read_journal(io.BytesIO(raw), plan_sha256="c" * 64, entries=[entry],
                            receipt={**receipt, "sha256": "0" * 64}))
    for damaged in (raw[:-1], raw + b"x", raw[:j._HEADER.size + 2], b"", raw[:raw.find(j._MAGIC, 1)]):
        with pytest.raises(c.ContractError):
            read(damaged)
    with pytest.raises(OSError):
        j.CampaignJournal(path, "c" * 64, entries=[entry])


@pytest.mark.skipif(os.name != "nt", reason="Windows exclusive writer")
def test_unresolved_intent_and_failed_writer_refuse(tmp_path):
    entry, row, pack = sample()
    journal = j.CampaignJournal(tmp_path / "campaign.events", "c" * 64, entries=[entry])
    try:
        journal.intent(entry)
        with pytest.raises(c.ContractError):
            journal.ready({**row, "ordinal": 1}, pack)
        with pytest.raises(c.ContractError):
            journal.ready(row, pack)
        with pytest.raises(c.ContractError):
            journal.receipt()
    finally:
        journal.close()


@pytest.mark.skipif(os.name != "nt", reason="Windows exclusive writer")
def test_foreign_slot_and_limit_fail_closed(tmp_path):
    entry, row, pack = sample()
    other_entry, other_row, other_pack = sample("N02-r0-train-u00")
    journal = j.CampaignJournal(tmp_path / "foreign.events", "c" * 64, entries=[entry])
    try:
        journal.intent(entry)
        with pytest.raises(c.ContractError):
            journal.ready({**row, "result": {**other_row["result"], **entry}}, other_pack)
    finally:
        journal.close()
    journal = j.CampaignJournal(tmp_path / "limited.events", "c" * 64, entries=[entry], byte_limit=10)
    try:
        with pytest.raises(c.ContractError, match="byte limit"):
            journal.intent(entry)
    finally:
        journal.close()
    assert (tmp_path / "limited.events").stat().st_size == 0
    with pytest.raises(c.ContractError):
        j.CampaignJournal(tmp_path / "duplicate.events", "c" * 64, entries=[entry, entry])
