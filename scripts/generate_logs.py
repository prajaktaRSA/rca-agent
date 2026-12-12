#!/usr/bin/env python3
"""Generate the synthetic incident inc-1 (deterministic, seed 42).

Writes incidents/inc-1/{alert,deploys,flags,metrics}.json, logs.jsonl and
eval/inc-1.expected.json. Story:
  13:59  flag new_tax_engine -> 10% of merchants      (decoy)
  14:01  billing-service v1.4.0 deployed              (trigger)
  14:02  KeyError 'billing_address' for merchants with no billing address,
         in BOTH flag cohorts; webhook backlog grows
  14:05+ webhook-consumer timeouts                    (victim)
  14:10  alert fires
"""
from __future__ import annotations

import json
import random
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
from build_target_repo import BAD_TAG, BUG_FILE, BUG_LINE, GOOD_TAG  # noqa: E402

INC = "inc-1"
OUT = ROOT / "incidents" / INC
DAY = datetime(2026, 11, 18, tzinfo=timezone.utc)
START = DAY.replace(hour=13, minute=45)
END = DAY.replace(hour=14, minute=20)
DEPLOY = DAY.replace(hour=14, minute=1)
FIRST_ERR = DAY.replace(hour=14, minute=2)

rng = random.Random(42)


def ts(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


# 40 merchants. ~25% have no billing address; 10% (4) in the flag cohort,
# and the cohort deliberately contains merchants with and without addresses.
MERCHANTS = []
for i in range(40):
    mid = f"m-{1001 + i}"
    has_addr = (i % 4) != 1                 # 10 merchants without address
    flag = i in (0, 1, 9, 22)               # 1001(addr) 1002(no) 1010(no) 1023(addr)
    MERCHANTS.append({"id": mid, "has_addr": has_addr, "flag": flag})

HOSTS = ["billing-1", "billing-2", "billing-3"]
HOST_DEPLOY = {"billing-1": DEPLOY + timedelta(seconds=5),
               "billing-2": DEPLOY + timedelta(seconds=40),
               "billing-3": DEPLOY + timedelta(seconds=75)}

STACK = ("Traceback (most recent call last): "
         'File "billing/checkout.py", line 16, in checkout | '
         f'File "{BUG_FILE}", line {BUG_LINE}, in build_payload | '
         "KeyError: 'billing_address'")


def release_for(host: str, t: datetime) -> str:
    return "1.4.0" if t >= HOST_DEPLOY[host] else "1.3.0"


def make_logs() -> list[dict]:
    logs: list[dict] = []
    t = START
    n = 0
    while t < END:
        t += timedelta(seconds=rng.randint(4, 9))
        m = rng.choice(MERCHANTS)
        host = rng.choice(HOSTS)
        if FIRST_ERR <= t < FIRST_ERR + timedelta(seconds=10):
            m, host = MERCHANTS[1], "billing-1"   # pin the first error at 14:02
        rel = release_for(host, t)
        n += 1
        base = {"ts": ts(t), "service": "billing-service", "host": host, "release": rel,
                "merchant_id": m["id"], "flag_new_tax_engine": m["flag"],
                "has_billing_address": m["has_addr"], "event_id": f"evt_{n:05d}",
                "exception": None, "file": None, "line": None}
        if rel == "1.4.0" and not m["has_addr"] and t >= FIRST_ERR:
            logs.append({**base, "level": "ERROR",
                         "msg": "webhook payload build failed; event left in retry queue | " + STACK,
                         "exception": "KeyError", "file": BUG_FILE, "line": BUG_LINE})
        else:
            msg = "checkout ok; webhook enqueued"
            if m["flag"] and t >= DAY.replace(hour=13, minute=59):
                msg = "checkout ok (tax_engine=v2); webhook enqueued"
            logs.append({**base, "level": "INFO", "msg": msg})

    # flag + deploy events as log lines too
    logs.append({"ts": ts(DAY.replace(hour=13, minute=59, second=2)), "level": "INFO",
                 "service": "flag-service", "host": "flags-1", "release": "7.2.1",
                 "merchant_id": None, "flag_new_tax_engine": None, "has_billing_address": None,
                 "event_id": None, "msg": "flag new_tax_engine rollout set to 10%",
                 "exception": None, "file": None, "line": None})
    for h, dt in HOST_DEPLOY.items():
        logs.append({"ts": ts(dt), "level": "INFO", "service": "billing-service", "host": h,
                     "release": "1.4.0", "merchant_id": None, "flag_new_tax_engine": None,
                     "has_billing_address": None, "event_id": None,
                     "msg": "service started release=1.4.0", "exception": None,
                     "file": None, "line": None})

    # victim: downstream consumer timing out on the growing backlog, from 14:05
    t = DAY.replace(hour=14, minute=5)
    while t < END:
        t += timedelta(seconds=rng.randint(25, 50))
        logs.append({"ts": ts(t), "level": "WARN", "service": "webhook-consumer",
                     "host": rng.choice(["consumer-1", "consumer-2"]), "release": "2.8.0",
                     "merchant_id": None, "flag_new_tax_engine": None,
                     "has_billing_address": None, "event_id": None,
                     "msg": "Timeout after 5000ms waiting for batch from webhook queue "
                            "(backlog high); retrying",
                     "exception": "TimeoutError", "file": "consumer/worker.py", "line": 88})
    # pre-incident noise: one unrelated warn
    logs.append({"ts": ts(DAY.replace(hour=13, minute=52, second=11)), "level": "WARN",
                 "service": "billing-service", "host": "billing-2", "release": "1.3.0",
                 "merchant_id": "m-1017", "flag_new_tax_engine": False,
                 "has_billing_address": True, "event_id": None,
                 "msg": "slow DB query 812ms (orders.lookup)", "exception": None,
                 "file": None, "line": None})
    logs.sort(key=lambda r: r["ts"])
    return logs


def make_metrics(logs: list[dict]) -> dict:
    points = []
    queue = 40
    t = START
    while t < END:
        nxt = t + timedelta(minutes=1)
        window = [r for r in logs if r["service"] == "billing-service" and r["event_id"]
                  and ts(t) <= r["ts"] < ts(nxt)]
        errs = sum(r["level"] == "ERROR" for r in window)
        # aggregate over real traffic (logs are a sample): flat baseline, then a
        # plateau near the share of merchants without a billing address
        rate = round(rng.uniform(0.002, 0.006), 4)
        if t >= FIRST_ERR:
            rate = round(0.09 if t == FIRST_ERR else rng.uniform(0.2, 0.26), 4)
        if t >= FIRST_ERR:
            queue += 180 + rng.randint(0, 60)
        else:
            queue = 40 + rng.randint(-5, 5)
        points.append({"minute": t.strftime("%H:%M"), "error_rate": rate, "queue_depth": queue,
                       "sampled_log_errors": errs})
        t = nxt
    return {"service": "billing-service", "date": DAY.strftime("%Y-%m-%d"),
            "metrics": ["error_rate", "queue_depth"], "points": points}


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    logs = make_logs()
    with open(OUT / "logs.jsonl", "w") as f:
        for r in logs:
            f.write(json.dumps(r) + "\n")
    (OUT / "metrics.json").write_text(json.dumps(make_metrics(logs), indent=1) + "\n")
    (OUT / "alert.json").write_text(json.dumps({
        "id": "ALERT-7731", "title": "Webhook delivery failures and growing backlog",
        "service": "billing-service", "severity": "SEV2", "fired_at": ts(DAY.replace(hour=14, minute=10)),
        "condition": "webhook_queue_depth > 1000 for 5m AND error_rate > 5%",
        "description": "Merchant webhooks (order.paid) are not being delivered. The webhook "
                       "queue is growing and the downstream webhook-consumer reports timeouts.",
        "dashboard": "billing-service / webhooks",
    }, indent=2) + "\n")
    (OUT / "deploys.json").write_text(json.dumps({"deploys": [
        {"ts": "2026-11-17T09:12:00Z", "service": "webhook-consumer", "version": "2.8.0",
         "git_ref": "v2.8.0", "repo": "webhook-consumer", "author": "ci-bot", "status": "succeeded"},
        {"ts": "2026-11-18T11:30:00Z", "service": "flag-service", "version": "7.2.1",
         "git_ref": "v7.2.1", "repo": "flag-service", "author": "ci-bot", "status": "succeeded"},
        {"ts": ts(DEPLOY), "service": "billing-service", "version": "1.4.0", "git_ref": BAD_TAG,
         "previous_version": "1.3.0", "previous_git_ref": GOOD_TAG,
         "repo": "workspace/mini-billing", "author": "ci-bot", "status": "succeeded",
         "strategy": "rolling (3 hosts)"},
    ]}, indent=2) + "\n")
    (OUT / "flags.json").write_text(json.dumps({"changes": [
        {"ts": "2026-11-16T10:00:00Z", "flag": "dark_mode_dashboard", "from": "0%", "to": "100%",
         "scope": "internal users", "actor": "web-team"},
        {"ts": ts(DAY.replace(hour=13, minute=59)), "flag": "new_tax_engine", "from": "0%",
         "to": "10%", "scope": "merchants (random 10%)", "actor": "tax-team",
         "services": ["billing-service"]},
    ]}, indent=2) + "\n")
    evald = ROOT / "eval"
    evald.mkdir(exist_ok=True)
    (evald / f"{INC}.expected.json").write_text(json.dumps({
        "incident": INC,
        "root_cause_file": BUG_FILE, "root_cause_line": BUG_LINE,
        "bad_release": BAD_TAG, "good_release": GOOD_TAG,
        "root_cause": "missing null check on customer['billing_address'] in build_payload",
        "rejected_decoy": "new_tax_engine",
        "expected_mitigation": "rollback",
    }, indent=2) + "\n")
    errs = sum(r["level"] == "ERROR" for r in logs)
    print(f"wrote {len(logs)} log lines ({errs} ERROR) to {OUT}; bug {BUG_FILE}:{BUG_LINE}")


if __name__ == "__main__":
    main()
