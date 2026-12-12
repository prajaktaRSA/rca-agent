"""Verify the synthetic target repo (run `make setup` first)."""
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
from build_target_repo import BAD_TAG, BUG_FILE, BUG_LINE, BUG_SNIPPET, GOOD_TAG  # noqa: E402

REPO = ROOT / "workspace" / "mini-billing"
pytestmark = pytest.mark.skipif(not (REPO / ".git").exists(), reason="run make setup first")

MISSING_ADDR_TEST = '''
from billing.webhook import build_payload

def test_customer_without_billing_address():
    build_payload("evt_1", {"id": "o1", "amount_cents": 100}, {"id": "c1"})
'''


def git(*a):
    return subprocess.run(["git", "-C", str(REPO), *a], check=True, capture_output=True,
                          text=True).stdout


@pytest.fixture(scope="module")
def exported(tmp_path_factory):
    out = {}
    for tag in (GOOD_TAG, BAD_TAG):
        d = tmp_path_factory.mktemp(tag)
        subprocess.run(f"git -C {REPO} archive {tag} | tar -x -C {d}", shell=True, check=True)
        (d / "tests" / "test_missing_addr.py").write_text(MISSING_ADDR_TEST)
        out[tag] = d
    return out


def pytest_run(d, target):
    return subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", target],
                          cwd=d, capture_output=True, text=True)


def test_tags_exist():
    assert set(git("tag").split()) >= {GOOD_TAG, BAD_TAG}


def test_bug_only_in_bad_release():
    assert BUG_SNIPPET not in git("show", f"{GOOD_TAG}:{BUG_FILE}")
    bad = git("show", f"{BAD_TAG}:{BUG_FILE}").splitlines()
    assert BUG_SNIPPET in bad[BUG_LINE - 1]


def test_noise_in_diff():
    stat = git("diff", "--stat", f"{GOOD_TAG}..{BAD_TAG}")
    assert "requirements.txt" in stat and "billing/tax.py" in stat


@pytest.mark.parametrize("tag", [GOOD_TAG, BAD_TAG])
def test_existing_suite_passes(exported, tag):
    r = pytest_run(exported[tag], "tests/test_webhook.py")
    assert r.returncode == 0, r.stdout
    r = pytest_run(exported[tag], "tests/test_checkout.py")
    assert r.returncode == 0, r.stdout


def test_missing_address_fails_only_on_bad(exported):
    assert pytest_run(exported[GOOD_TAG], "tests/test_missing_addr.py").returncode == 0
    r = pytest_run(exported[BAD_TAG], "tests/test_missing_addr.py")
    assert r.returncode != 0 and "KeyError" in r.stdout
