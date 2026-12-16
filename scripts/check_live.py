#!/usr/bin/env python3
"""T9: after a deploy, the live site is this build (failure classes 2, 13, 21).

Checks the deployed origin, retrying for a bounded time while the host's cache catches up:
  - build.json names the expected commit (the site serves the build that was pushed, not an older one);
  - every standard route answers 200 with HTML, with and without its trailing slash;
  - a file that does not exist answers 404 (no fallback that would hide a missing artifact);
  - the artifact index answers JSON.
Stdlib only. Usage: python scripts/check_live.py --url https://<site>/ --sha <commit> [--tries 20 --wait 15]
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit
import urllib.error
import urllib.request

ROUTES = ("", "introduction", "app", "methodology", "implementation", "experiments", "benchmark")
ROOT = Path(__file__).resolve().parents[1]
CUSTOM_HOSTNAME = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$")


def same_https_origin(requested: str, final: str) -> bool:
    try:
        a, b = urlsplit(requested), urlsplit(final)
        return (a.scheme == b.scheme == "https" and a.hostname == b.hostname
                and (443 if a.port is None else a.port) == (443 if b.port is None else b.port)
                and b.username is None and b.password is None)
    except ValueError:
        return False


def get(url: str) -> tuple[int, str, bytes]:
    req = urllib.request.Request(url, headers={"Cache-Control": "no-cache", "User-Agent": "caos-check-live"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            if not same_https_origin(url, r.geturl()):
                return 0, "redirect left the configured HTTPS origin", b""
            return r.status, r.headers.get("content-type", ""), r.read()
    except urllib.error.HTTPError as e:
        if not same_https_origin(url, e.geturl()):
            return 0, "redirect left the configured HTTPS origin", b""
        return e.code, e.headers.get("content-type", "") if e.headers else "", e.read() if e.fp else b""
    except urllib.error.URLError as e:
        return 0, str(e.reason), b""


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--url", required=True)
    p.add_argument("--sha", required=True)
    p.add_argument("--tries", type=int, default=20)
    p.add_argument("--wait", type=float, default=15.0)
    a = p.parse_args()
    cname_path = ROOT / "frontend" / "public" / "CNAME"
    if not cname_path.is_file():
        print("live: frontend/public/CNAME is missing; Pages must use the product's own domain")
        return 1
    cname_lines = cname_path.read_text(encoding="utf-8").splitlines()
    if len(cname_lines) != 1 or not cname_lines[0] or cname_lines[0] != cname_lines[0].strip():
        print("live: frontend/public/CNAME must contain exactly one canonical hostname")
        return 1
    cname = cname_lines[0].lower()
    if (
        len(cname) > 253
        or cname_lines[0] != cname
        or not CUSTOM_HOSTNAME.fullmatch(cname)
        or cname == "github.io"
        or cname.endswith(".github.io")
    ):
        print("live: frontend/public/CNAME must name a canonical custom DNS hostname")
        return 1
    parsed = urlsplit(a.url)
    try:
        port = parsed.port
    except ValueError:
        port = -1
    if (
        parsed.scheme != "https"
        or parsed.hostname is None
        or parsed.hostname.lower() != cname
        or parsed.username is not None
        or parsed.password is not None
        or port not in {None, 443}
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
    ):
        print(f"live: URL must be the root HTTPS origin for the configured Pages domain {cname}")
        return 1
    base = f"https://{cname}/"

    for attempt in range(1, a.tries + 1):
        status, _, body = get(f"{base}build.json?t={time.time():.0f}")
        sha = ""
        if status == 200:
            try:
                sha = json.loads(body).get("sha", "")
            except ValueError:
                sha = ""
        if sha == a.sha:
            break
        print(f"live: attempt {attempt}: build.json answered {status} with sha {sha[:12] or 'none'}; waiting")
        time.sleep(a.wait)
    else:
        print(f"live: the site never served build {a.sha[:12]} ({a.tries} attempts)")
        return 1

    errs: list[str] = []
    for route in ROUTES:
        forms = [route] if route == "" else [route, route + "/"]
        for form in forms:
            status, ctype, _ = get(base + form)
            if status != 200 or "text/html" not in ctype:
                errs.append(f"/{form} answered {status} {ctype}")
    status, _, _ = get(base + "__caos_live_missing__.json")
    if status != 404:
        errs.append(f"a missing file answered {status}, not 404")
    status, ctype, _ = get(base + "data/manifests/index.json")
    if status != 200 or "json" not in ctype:
        errs.append(f"the artifact index answered {status} {ctype}")
    for e in errs:
        print(f"live: {e}")
    if not errs:
        print(f"live: OK, {base} serves build {a.sha[:12]}; every route answers, a missing file is a 404")
    return 1 if errs else 0


if __name__ == "__main__":
    sys.exit(main())
