"""Deterministic physical export of an independently completed source campaign."""
from pathlib import Path
import json
from time import monotonic

from . import contracts as c, generator as g, packed_sources as packs


def verify_slot_observations(campaign, count):
    """Verify ordered supervisor timing evidence against the terminal inventory."""
    import re
    rows = campaign.get("slot_observations")
    c.ensure(type(rows) is list and len(rows) == count, "campaign slot observations incomplete")
    previous = 0
    terminals = []
    for row in rows:
        c.ensure(type(row) is list and len(row) == 3, "invalid campaign slot observation")
        started, observed, terminal = row
        c.ensure(type(started) is int and type(observed) is int and previous <= started <= observed
                 and started > 0 and observed - started < 30 * 10**9
                 and type(terminal) is str and re.fullmatch(r"[0-9a-f]{64}", terminal),
                 "campaign slot observation deadline or identity differs")
        previous = observed
        terminals.append(terminal)
    c.ensure(c.digest(json.dumps(terminals, separators=(",", ":")).encode()) ==
             campaign.get("terminal_inventory_sha256"), "campaign terminal inventory differs")


def verify_export(context, payload, expected_terminal_sha256):
    c.ensure(type(expected_terminal_sha256) is str and len(expected_terminal_sha256) == 64,
             "independently pinned pack export terminal required")
    terminal = g._json(g.i1._read(context.root, "pack-export-terminal.json", expected_terminal_sha256))
    c.ensure(terminal["schema"] == "softqp.r4.pack-export-terminal/1"
             and terminal["source_root"] == str(context.root) and terminal["cleanup"] == "owned-process-tree-closed"
             and 0 < terminal["campaign_seconds"] and 0 < terminal["export_seconds"]
             and terminal["campaign_seconds"] + terminal["export_seconds"] <= 86400,
             "pack export terminal differs")
    supervisor = json.loads(g.i1._read(Path(terminal["export_supervisor_root"]), "receipt.json",
                                      terminal["export_supervisor_sha256"]))
    binding = supervisor.get("pack_export", {})
    c.ensure(supervisor["status"] == "registered-dispatch-observed"
             and supervisor.get("cleanup") == terminal["cleanup"]
             and supervisor["total_seconds"] == terminal["export_seconds"]
             and supervisor["profile_sha256"] == terminal["profile_sha256"]
             and supervisor["source_head"] == terminal["source_head"]
             and terminal["source_head"] == c.strict_loads(context.source_lock_bytes)["product_commit"]
             and all(binding.get(key) == terminal[key] for key in (
                 "source_root", "policy_sha256", "frontier_sha256", "supervisor_sha256", "inventory_sha256")),
             "pack export supervisor binding differs")
    inventory = g._json(g.i1._read(context.root, "pack-export-inventory.json", terminal["inventory_sha256"]))
    c.ensure(inventory["schema"] == "softqp.r4.pack-export/1" and inventory["source_root"] == str(context.root)
             and all(inventory[key] == terminal[key] for key in
                     ("policy_sha256", "frontier_sha256", "supervisor_sha256"))
             and inventory["inventory_sha256"] == c.digest(c.canonical_bytes(inventory["inventory"])),
             "pack export inventory binding differs")
    expected = {(ref["path"], ref["sha256"]) for ref in (*payload["sources"], *payload["frames"])}
    actual = [(ref["path"], ref["sha256"]) for ref in inventory["inventory"]]
    c.ensure(len(actual) == len(set(actual)) == len(expected) == inventory["artifact_count"]
             and set(actual) == expected and inventory["source_count"] == len(payload["sources"]),
             "pack export does not cover the exact stream population")


def export(policy_path, *, policy_sha256, frontier_sha256, supervisor_sha256):
    import sys
    guardian = sys.modules.get("softqp_pack_export_custody")
    c.ensure(guardian is not None and hasattr(guardian, "verify_live"), "verified export worker required")
    guardian.verify_live()
    policy_path = Path(policy_path)
    policy = g._json(g.i1._read(policy_path.parent, policy_path.name, policy_sha256))
    c.ensure(policy["schema"] == g._CAMPAIGN_POLICY, "unknown pack export policy")
    shared = {key: policy[key] for key in g._SHARED_POLICY}
    trust, context, protocol = g._dispatch_context(shared)
    g.i1._sources(c.strict_loads(context.source_lock_bytes), trust, verify_committed=True)
    index = policy["approval"]["index"]
    g.i1._read(trust.governance_root, index["path"], index["sha256"])
    supervisor_root = Path(policy["supervisor_root"])
    receipt = json.loads(g.i1._read(supervisor_root, "receipt.json", supervisor_sha256))
    c.ensure(receipt["status"] == "registered-dispatch-observed"
             and receipt.get("cleanup") == "owned-process-tree-closed", "campaign supervisor did not complete")
    plan_ref = policy["plan"]
    plan = g._json(g.i1._read(trust.governance_root, plan_ref["path"], plan_ref["sha256"]))
    c.ensure(receipt["profile_sha256"] == plan["profile_sha256"]
             and receipt["source_head"] == c.strict_loads(context.source_lock_bytes)["product_commit"],
             "campaign supervisor source/profile differs")
    slots = tuple(g.source_slots(context.authority))
    campaign = receipt.get("campaign", {})
    expected_request = c.digest(c.canonical_bytes({"schema": g._CAMPAIGN_REQUEST,
                                                  "plan_sha256": plan_ref["sha256"]}))
    c.ensure(campaign.get("request_sha256") == expected_request
             and campaign.get("policy_sha256") == policy_sha256
             and campaign.get("plan_sha256") == plan_ref["sha256"]
             and campaign.get("output_root") == str(context.root)
             and campaign.get("supervisor_root") == str(supervisor_root)
             and campaign.get("frontier_sha256") == frontier_sha256
             and campaign.get("first") == 0 and campaign.get("end") == len(slots)
             and type(campaign.get("terminal_inventory_sha256")) is str
             and len(campaign["terminal_inventory_sha256"]) == 64
             and 0 < receipt["total_seconds"] < policy["max_wall_seconds"],
             "campaign supervisor receipt does not bind the complete timed projection")
    verify_slot_observations(campaign, len(slots))
    entries = [g._campaign_entry(shared, slot)[0] for slot in slots]
    c.ensure(plan["entries"] == entries and policy["end"] == len(slots), "export plan differs")
    frontier = c.safe_path(trust.governance_root, policy["frontier"]["path"], must_exist=True)
    budget = g._storage_budget(policy, context, frontier)
    deadline = monotonic() + policy["max_wall_seconds"] - receipt["total_seconds"]

    def check_time():
        c.ensure(monotonic() < deadline, "campaign and export wall-time budget exhausted")

    with (g._campaign_lease(frontier.with_name(frontier.name + ".lease")) as fl,
          g._campaign_lease(context.root / ".generation.lease") as ol,
          budget.scope(leases=(fl, ol), scientific=True)):
        _, count, last, attempt = g._campaign_frontier(frontier, frontier_sha256, plan_ref["sha256"], len(slots))
        c.ensure(count == len(slots) and attempt is None, "source campaign is incomplete")
        predecessor = None
        inventory = []
        for ordinal, (slot, entry) in enumerate(zip(slots, entries, strict=True)):
            guardian.verify_live()
            check_time()
            journal = context.root / ".generation"
            row_path = g._campaign_row(journal, ordinal)
            g._check_sharded_intent(journal, plan_ref["sha256"], predecessor, ordinal, entry)
            raw = g._campaign_file(row_path)
            row = g._shape(g._json(raw), {"schema", "plan_sha256", "ordinal", "predecessor", "result"},
                           "invalid export row")
            c.ensure((row["schema"], row["plan_sha256"], row["ordinal"], row["predecessor"])
                     == (g._CAMPAIGN_ROW, plan_ref["sha256"], ordinal, predecessor), "export row chain differs")
            result = row["result"]
            refs = g._campaign_result_refs(context, slot, entry, result)
            records = packs.load(context.root, slot.source_id, result["pack"], refs)
            directory = context.root / slot.source_id
            if not directory.exists():
                g._durable_directory(directory)
            c._refuse_reparse(directory)
            c.ensure(all(p.name in {Path(r["path"]).name for r in refs} for p in directory.iterdir()),
                     "export destination contains an unexpected file")
            for ref in refs:
                check_time()
                target = c.safe_path(context.root, ref["path"], must_exist=False)
                data = records[ref["path"]]
                if target.exists():
                    c.ensure(g.i1._read(context.root, ref["path"], ref["sha256"]) == data,
                             "existing export differs from the committed pack")
                else:
                    with g.storage.writing(target, len(data), expected_sha256=ref["sha256"],
                                           publication="direct") as transaction:
                        with target.open("x+b") as handle:
                            transaction.created(target, handle)
                            c.ensure(handle.write(data) == len(data), "partial source export")
                            handle.flush()
                            g.os.fsync(handle.fileno())
                            transaction.flushed(handle)
                        transaction.directed()
                inventory.append({"path": ref["path"], "sha256": ref["sha256"]})
            predecessor = c.digest(raw)
        c.ensure(predecessor == last, "export chain does not reach the pinned frontier")
        check_time()
        receipt = c.canonical_bytes({"schema": "softqp.r4.pack-export/1", "source_root": str(context.root),
                                     "plan_sha256": plan_ref["sha256"], "policy_sha256": policy_sha256,
                                     "frontier_sha256": frontier_sha256, "supervisor_sha256": supervisor_sha256,
                                     "source_count": count, "artifact_count": len(inventory), "inventory": inventory,
                                     "inventory_sha256": c.digest(c.canonical_bytes(inventory))})
        target = context.root / "pack-export-inventory.json"
        if target.exists():
            c.ensure(g._campaign_file(target) == receipt, "existing export receipt differs")
        else:
            g._durable_write(target, receipt)
        budget.check("export-complete")
        guardian.verify_live()
        return c.digest(receipt)
