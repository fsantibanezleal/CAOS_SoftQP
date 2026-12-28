"""Windows relative creation uses the held parent and exclusive new leaf."""
import os

import pytest

from pipeline.learned_comparison import contracts as c
from pipeline.learned_comparison.generation_storage_windows import GenerationBudget3

pytestmark = pytest.mark.skipif(os.name != "nt", reason="Windows native custody")


def test_direct_file_creation_is_held_and_verified(tmp_path):
    root = tmp_path / "output"
    root.mkdir()
    raw = b"excluded custody fixture"
    target = root / "pack.json"
    frontier = tmp_path / "frontier.json"
    frontier.write_bytes(b"excluded frontier")
    frontier.with_name(frontier.name + ".lease").write_bytes(b"lease")
    budget = GenerationBudget3([root], output=root, protected=[], frontier=frontier,
                               frontier_inplace=True, direct_output=True)
    with budget.scope():
        with budget.transaction(target, len(raw), expected_sha256=c.digest(raw), publication="direct") as tx:
            with tx.create_direct() as file:
                with pytest.raises(OSError):
                    target.write_bytes(b"foreign")
                with pytest.raises(OSError):
                    root.rename(tmp_path / "relocated")
                file.write(raw)
                file.flush()
                os.fsync(file.fileno())
                tx.flushed(file)
            tx.directed()
        budget.check("relative-file-test")
        assert budget.records[target].sha256 == c.digest(raw)
    assert target.read_bytes() == raw
    assert budget.opened_count == budget.closed_count
