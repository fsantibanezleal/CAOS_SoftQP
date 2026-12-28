"""Resume a pinned campaign with bounded retries for transient Windows job snapshots.

The original profile still authenticates and runs the scientific worker. This
supervisor-only entry point never changes its source, policy or draw authority.
"""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import time


def retry_inventory(query, job, *, clock=time.monotonic, sleep=time.sleep):
    deadline = clock() + 0.1
    while True:
        try:
            return query(job)
        except ValueError as error:
            if str(error) != "incomplete owned process inventory" or clock() >= deadline:
                raise
            sleep(0.005)


def digest(raw):
    return hashlib.sha256(raw).hexdigest()




# The historical worker checks the absolute ACK deadline before publishing done.
OLD_SLOT_BLOCK = """\
                        if slot_started is not None:
                            require(time.monotonic() - slot_started < LIMITS["generate"], "source slot deadline exceeded")
                            if done.is_file():
                                ended = read_marker(done, tick=sample_stage)
                                require(ended["ordinal"] == slot and ended["pid"] in result["owned_pids"] and
                                        ended["request_sha256"] == expected_request and
                                        0 <= ended["worker_seconds"] < LIMITS["generate"],
                                        "source slot terminal marker differs")
                                supervisor_audit.check(imports_verified=True, force=True)
                                require(time.monotonic() - slot_started < LIMITS["generate"],
                                        "source slot deadline exceeded")
                                slot += 1
                                slot_started = None
"""
NEW_SLOT_BLOCK = """\
                        if slot_started is not None:
                            if done.is_file():
                                ended = read_marker(done, tick=sample_stage)
                                require(ended["ordinal"] == slot and ended["pid"] in result["owned_pids"] and
                                        ended["request_sha256"] == expected_request and
                                        0 <= ended["worker_seconds"] < LIMITS["generate"],
                                        "source slot terminal marker differs")
                                supervisor_audit.check(imports_verified=True, force=True)
                                slot += 1
                                slot_started = None
                            else:
                                require(time.monotonic() - slot_started < LIMITS["generate"],
                                        "source slot deadline exceeded")
"""

def supervisor_source(raw):
    source = raw.decode("utf-8").replace("\r\n", "\n")
    if source.count(OLD_SLOT_BLOCK) != 1:
        raise ValueError("historical supervisor deadline block differs")
    return source.replace(OLD_SLOT_BLOCK, NEW_SLOT_BLOCK)

def load_supervisor(profile, expected_profile):
    provenance = (profile / "provenance.json").read_bytes()
    if digest(provenance) != expected_profile:
        raise ValueError("historical profile differs")
    verifier = profile / "verify.py"
    raw = verifier.read_bytes()
    if digest(raw) != json.loads(provenance)["scientific_runtime"]["verifier_sha256"]:
        raise ValueError("historical verifier differs")
    scope = {"__name__": "softqp_historical_supervisor", "__file__": str(verifier)}
    exec(compile(supervisor_source(raw), str(verifier), "exec", optimize=0), scope)
    return scope["supervise"]

def worker_arguments(arguments):
    forwarded = []
    iterator = iter(arguments)
    for item in iterator:
        if item in ("--expected-supervisor-source-sha256", "--expected-supervisor-commit"):
            next(iterator)
        elif item.startswith(("--expected-supervisor-source-sha256=", "--expected-supervisor-commit=")):
            continue
        else:
            forwarded.append(item)
    return forwarded

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--campaign", action="store_true", required=True)
    for name in ("python", "base-python", "profile", "source", "run", "tools", "request", "policy"):
        parser.add_argument("--" + name, type=lambda value: Path(value).resolve(), required=True)
    for name in ("expected-profile-sha256", "expected-request-sha256", "expected-policy-sha256",
                 "expected-supervisor-source-sha256", "expected-supervisor-commit"):
        parser.add_argument("--" + name, required=True)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[2]
    relative = Path(__file__).resolve().relative_to(root).as_posix()
    def git(*command):
        return subprocess.check_output(["git", "--no-replace-objects", "-C", str(root), *command])
    if (git("rev-parse", "HEAD^{commit}").decode().strip() != args.expected_supervisor_commit
            or digest(Path(__file__).read_bytes()) != args.expected_supervisor_source_sha256
            or digest(git("show", "HEAD:" + relative)) != args.expected_supervisor_source_sha256):
        raise ValueError("supervisor source is not the pinned committed implementation")
    verifier = args.profile / "verify.py"
    supervisor = load_supervisor(args.profile, args.expected_profile_sha256)
    namespace = supervisor.__globals__
    original = namespace["owned_job_pids"]
    namespace["owned_job_pids"] = lambda job: retry_inventory(original, job)
    for name in ("worker", "learning", "learning_child", "heldout", "heldout_fixture", "heldout_child",
                 "candidate", "candidate_recover", "candidate_child", "native", "native_fixture", "native_child"):
        setattr(args, name, False)
    for name in ("recovery", "expected_recovery_sha256", "expected_candidate_launch_sha256",
                 "bake", "expected_bake_sha256", "owning_job", "expected_learning_launch_sha256",
                 "expected_native_launch_sha256"):
        setattr(args, name, None)
    # The historical worker accepts only its original CLI.
    sys.argv[:] = [str(verifier), *worker_arguments(sys.argv[1:])]
    supervisor(args)


if __name__ == "__main__":
    main()
