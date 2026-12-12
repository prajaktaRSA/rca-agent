#!/usr/bin/env python3
"""Build workspace/mini-billing: a tiny billing service as a real git repo.

Idempotent: deletes and rebuilds. Deterministic: fixed author, dates and content.

History:
  v1.3.0 (good)  webhook payload builder + checkout, unit tests.
  v1.4.0 (bad)   - refactor: tax rounding helper renamed      (noise)
                 - deps: requests 2.32.2 -> 2.32.3             (noise)
                 - feat: billing_country in webhook payload    (BUG: no null check)
The missing-address case is not covered by tests (process gap).
"""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REPO = ROOT / "workspace" / "mini-billing"

GOOD_TAG = "v1.3.0"
BAD_TAG = "v1.4.0"
BUG_FILE = "billing/webhook.py"

# ---------------------------------------------------------------- file contents

README = """# mini-billing

Tiny billing service: checkout + webhook delivery to merchants.
"""

REQUIREMENTS_GOOD = "requests==2.32.2\npytest==8.3.3\n"
REQUIREMENTS_BAD = "requests==2.32.3\npytest==8.3.3\n"

INIT = '"""mini-billing service."""\n__version__ = "{version}"\n'

TAX_GOOD = '''"""Tax helpers."""
from decimal import ROUND_HALF_UP, Decimal


def _round(amount: Decimal) -> Decimal:
    return amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def compute_tax(amount_cents: int, rate: str) -> int:
    """Return tax in cents for an amount in cents."""
    tax = _round(Decimal(amount_cents) * Decimal(rate) / 100)
    return int(tax * 100) // 100
'''

TAX_BAD = '''"""Tax helpers."""
from decimal import ROUND_HALF_UP, Decimal

CENT = Decimal("0.01")


def round_money(amount: Decimal) -> Decimal:
    """Round to whole cents, half up."""
    return amount.quantize(CENT, rounding=ROUND_HALF_UP)


def compute_tax(amount_cents: int, rate: str) -> int:
    """Return tax in cents for an amount in cents."""
    tax = round_money(Decimal(amount_cents) * Decimal(rate) / 100)
    return int(tax * 100) // 100
'''

WEBHOOK_GOOD = '''"""Build webhook payloads sent to merchants after checkout."""
from __future__ import annotations

import json
import time


def build_payload(event_id: str, order: dict, customer: dict) -> dict:
    """Return the JSON-serialisable payload for an order.paid webhook."""
    payload = {
        "event_id": event_id,
        "type": "order.paid",
        "created": int(time.time()),
        "order": {
            "id": order["id"],
            "amount_cents": order["amount_cents"],
            "currency": order.get("currency", "USD"),
        },
        "customer": {
            "id": customer["id"],
            "email": customer.get("email"),
        },
    }
    return payload


def serialize(payload: dict) -> bytes:
    return json.dumps(payload, sort_keys=True).encode()
'''

WEBHOOK_BAD = '''"""Build webhook payloads sent to merchants after checkout."""
from __future__ import annotations

import json
import time


def build_payload(event_id: str, order: dict, customer: dict) -> dict:
    """Return the JSON-serialisable payload for an order.paid webhook."""
    payload = {
        "event_id": event_id,
        "type": "order.paid",
        "created": int(time.time()),
        "order": {
            "id": order["id"],
            "amount_cents": order["amount_cents"],
            "currency": order.get("currency", "USD"),
        },
        "customer": {
            "id": customer["id"],
            "email": customer.get("email"),
        },
    }
    # Merchants need the billing country for tax reporting (BILL-412).
    payload["customer"]["billing_country"] = customer["billing_address"]["country"]
    return payload


def serialize(payload: dict) -> bytes:
    return json.dumps(payload, sort_keys=True).encode()
'''

BUG_SNIPPET = 'customer["billing_address"]["country"]'
BUG_LINE = next(i for i, l in enumerate(WEBHOOK_BAD.splitlines(), 1) if BUG_SNIPPET in l)

CHECKOUT = '''"""Checkout: charge, then enqueue the merchant webhook."""
from __future__ import annotations

import uuid

from billing.tax import compute_tax
from billing.webhook import build_payload, serialize

QUEUE: list[bytes] = []


def checkout(order: dict, customer: dict, tax_rate: str = "0") -> dict:
    tax = compute_tax(order["amount_cents"], tax_rate)
    total = order["amount_cents"] + tax
    event_id = "evt_" + uuid.uuid4().hex[:12]
    payload = build_payload(event_id, {**order, "amount_cents": total}, customer)
    QUEUE.append(serialize(payload))
    return {"status": "paid", "total_cents": total, "event_id": event_id}
'''

TEST_WEBHOOK = '''from billing.webhook import build_payload, serialize

CUSTOMER = {
    "id": "cus_1",
    "email": "a@example.com",
    "billing_address": {"country": "DE", "city": "Berlin"},
}
ORDER = {"id": "ord_1", "amount_cents": 1000, "currency": "EUR"}


def test_payload_has_order_and_customer():
    p = build_payload("evt_1", ORDER, CUSTOMER)
    assert p["type"] == "order.paid"
    assert p["order"]["amount_cents"] == 1000
    assert p["customer"]["id"] == "cus_1"


def test_serialize_is_bytes():
    assert serialize(build_payload("evt_1", ORDER, CUSTOMER)).startswith(b"{")
'''

TEST_CHECKOUT = '''from billing.checkout import QUEUE, checkout
from billing.tax import compute_tax

CUSTOMER = {"id": "cus_1", "billing_address": {"country": "US"}}


def test_compute_tax():
    assert compute_tax(1000, "10") == 100


def test_checkout_enqueues_webhook():
    before = len(QUEUE)
    res = checkout({"id": "ord_1", "amount_cents": 1000}, CUSTOMER, "10")
    assert res["status"] == "paid"
    assert res["total_cents"] == 1100
    assert len(QUEUE) == before + 1
'''

CONFTEST = '''import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
'''

CONFIG_GOOD = "WEBHOOK_TIMEOUT_S=5\nWEBHOOK_MAX_RETRIES=3\n"

# ---------------------------------------------------------------- git helpers

_DATE = ["2026-11-02T10:00:00", "2026-11-04T11:30:00", "2026-11-06T09:15:00",
         "2026-11-12T15:20:00", "2026-11-14T10:05:00", "2026-11-17T16:40:00",
         "2026-11-18T13:20:00"]


def _git(*args: str, date: str | None = None) -> str:
    env = {**os.environ,
           "GIT_AUTHOR_NAME": "Billing Team", "GIT_AUTHOR_EMAIL": "billing-team@example.com",
           "GIT_COMMITTER_NAME": "Billing Team", "GIT_COMMITTER_EMAIL": "billing-team@example.com",
           "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null"}
    if date:
        env["GIT_AUTHOR_DATE"] = env["GIT_COMMITTER_DATE"] = date + "+00:00"
    return subprocess.run(["git", "-C", str(REPO), *args], check=True, env=env,
                          capture_output=True, text=True).stdout


def _write(files: dict[str, str]) -> None:
    for rel, content in files.items():
        p = REPO / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content)


def _commit(msg: str, files: dict[str, str], i: int) -> None:
    _write(files)
    _git("add", "-A")
    _git("commit", "-q", "-m", msg, date=_DATE[i])


def build() -> Path:
    if REPO.exists():
        shutil.rmtree(REPO)
    REPO.mkdir(parents=True)
    _git("init", "-q", "-b", "main")

    _commit("Initial skeleton: checkout and tax", {
        "README.md": README, "requirements.txt": REQUIREMENTS_GOOD,
        "billing/__init__.py": INIT.format(version="1.2.0"),
        "billing/tax.py": TAX_GOOD, "billing/checkout.py": CHECKOUT,
        "billing/webhook.py": WEBHOOK_GOOD, "config/billing.env": CONFIG_GOOD,
        "tests/conftest.py": CONFTEST, "tests/test_checkout.py": TEST_CHECKOUT,
    }, 0)
    _commit("Add webhook payload tests", {"tests/test_webhook.py": TEST_WEBHOOK}, 1)
    _commit("Release 1.3.0", {"billing/__init__.py": INIT.format(version="1.3.0")}, 2)
    _git("tag", "-a", GOOD_TAG, "-m", "Release 1.3.0", date=_DATE[2])

    _commit("Refactor: rename tax rounding helper to round_money", {"billing/tax.py": TAX_BAD}, 3)
    _commit("Bump requests 2.32.2 -> 2.32.3", {"requirements.txt": REQUIREMENTS_BAD}, 4)
    _commit("Webhook: include customer billing_country for tax reporting (BILL-412)",
            {"billing/webhook.py": WEBHOOK_BAD}, 5)
    _commit("Release 1.4.0", {"billing/__init__.py": INIT.format(version="1.4.0")}, 6)
    _git("tag", "-a", BAD_TAG, "-m", "Release 1.4.0", date=_DATE[6])
    return REPO


if __name__ == "__main__":
    repo = build()
    print(f"built {repo}")
    print(_git("log", "--oneline", "--decorate"))
    print(f"bug: {BAD_TAG} {BUG_FILE}:{BUG_LINE}")
