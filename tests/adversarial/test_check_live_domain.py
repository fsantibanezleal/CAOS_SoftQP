from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import sys

import pytest


SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "check_live.py"
SPEC = importlib.util.spec_from_file_location("check_live_domain", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
check_live = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(check_live)


def setup_check(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, url: str) -> None:
    cname = tmp_path / "frontend" / "public" / "CNAME"
    cname.parent.mkdir(parents=True)
    cname.write_text("product.example.org\n", encoding="utf-8")
    monkeypatch.setattr(check_live, "ROOT", tmp_path)
    monkeypatch.setattr(sys, "argv", [str(SCRIPT), "--url", url, "--sha", "abc123", "--tries", "1", "--wait", "0"])


@pytest.mark.parametrize("url", [
    "http://product.example.org/",
    "https://fsantibanezleal.github.io/CAOS_PRODUCT_TEMPLATE/",
    "https://other.example.org/",
    "https://product.example.org/app/",
    "https://user@product.example.org/",
    "https://product.example.org:444/",
    "https://product.example.org:bad/",
])
def test_live_check_refuses_noncanonical_pages_origins(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, url: str) -> None:
    setup_check(tmp_path, monkeypatch, url)
    monkeypatch.setattr(check_live, "get", lambda _: pytest.fail("network must not be opened for an invalid URL"))
    assert check_live.main() == 1


def test_live_check_accepts_only_the_configured_https_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    setup_check(tmp_path, monkeypatch, "https://product.example.org/")

    def response(url: str) -> tuple[int, str, bytes]:
        if "build.json" in url:
            return 200, "application/json", json.dumps({"sha": "abc123"}).encode()
        if "__caos_live_missing__" in url:
            return 404, "application/json", b"{}"
        if url.endswith("data/manifests/index.json"):
            return 200, "application/json", b"{}"
        return 200, "text/html", b"<html></html>"

    monkeypatch.setattr(check_live, "get", response)
    assert check_live.main() == 0


@pytest.mark.parametrize("cname", ["Product.example.org", "user.github.io", "bad host.example.org"])
def test_live_check_refuses_noncanonical_cname_before_network(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cname: str
) -> None:
    setup_check(tmp_path, monkeypatch, "https://product.example.org/")
    (tmp_path / "frontend" / "public" / "CNAME").write_text(cname + "\n", encoding="utf-8")
    monkeypatch.setattr(check_live, "get", lambda _: pytest.fail("network must not be opened for invalid CNAME"))
    assert check_live.main() == 1


@pytest.mark.parametrize(("final", "allowed"), [
    ("https://product.example.org:443/app/", True),
    ("https://user.github.io/app/", False),
    ("http://product.example.org/app/", False),
    ("https://product.example.org:444/app/", False),
    ("https://user@product.example.org/app/", False),
    ("https://product.example.org:bad/app/", False),
])
def test_live_response_must_remain_on_the_configured_https_origin(monkeypatch, final, allowed):
    class Response:
        status = 200
        headers = {"content-type": "text/html"}

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def geturl(self):
            return final

        def read(self):
            return b"<html/>"

    monkeypatch.setattr(check_live.urllib.request, "urlopen", lambda *args, **kwargs: Response())
    status, _, _ = check_live.get("https://product.example.org/app")
    assert (status == 200) is allowed
