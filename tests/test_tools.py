import asyncio
from pathlib import Path

import pytest

from rca.tools import MAX_CHARS, Incident, build_server, cap, detect_change_point

ROOT = Path(__file__).resolve().parent.parent
INC = ROOT / "incidents" / "inc-1"


@pytest.fixture(scope="module")
def inc():
    return Incident(INC)


def test_cap():
    assert cap("x" * 10) == "x" * 10
    out = cap("x" * 5000)
    assert len(out) == MAX_CHARS and out.endswith("[truncated]")


def test_norm_ts(inc):
    assert inc.norm_ts("14:02", "") == "2026-11-18T14:02:00Z"
    assert inc.norm_ts("14:02:30", "") == "2026-11-18T14:02:30Z"
    assert inc.norm_ts("2026-11-18T14:02:30Z", "") == "2026-11-18T14:02:30Z"
    assert inc.norm_ts(None, "23:59:59") == "2026-11-18T23:59:59Z"
    with pytest.raises(ValueError):
        inc.norm_ts("noon", "")


def test_alert(inc):
    assert "Webhook delivery failures" in inc.get_alert()


def test_metrics_change_point(inc):
    out = inc.get_metrics("13:50", "14:10")
    assert "change_point: 14:02" in out
    assert "13:50" in out and "14:11" not in out
    assert len(out) <= MAX_CHARS


def test_detect_change_point_flat():
    pts = [{"minute": f"10:{i:02d}", "error_rate": 0.004, "queue_depth": 40} for i in range(20)]
    assert detect_change_point(pts) is None


def test_deploys_and_flags_window(inc):
    d = inc.list_deploys("13:30", "14:10")
    assert "v1.4.0" in d and "webhook-consumer" not in d
    assert "no deploys" in inc.list_deploys("15:00", "16:00")
    f = inc.get_flag_history("13:30", "14:10")
    assert "new_tax_engine" in f and "dark_mode" not in f


def test_search_logs_filters_and_group(inc):
    out = inc.search_logs(level="ERROR", group_by="exception")
    assert "by exception: KeyError=" in out
    assert "earliest=2026-11-18T14:02:" in out
    by_flag = inc.search_logs(level="ERROR", exception="KeyError", group_by="flag_new_tax_engine")
    assert "True=" in by_flag and "False=" in by_flag      # both flag cohorts fail
    by_addr = inc.search_logs(level="ERROR", group_by="has_billing_address")
    assert "False=" in by_addr and "True=" not in by_addr   # only merchants without address
    warn = inc.search_logs(level="WARN", service="webhook-consumer")
    assert "earliest=2026-11-18T14:0" in warn
    assert inc.search_logs(level="ERROR", end="14:00").splitlines()[1] == "total=0"


def test_search_logs_caps(inc):
    out = inc.search_logs(group_by="merchant_id")
    assert len(out) <= MAX_CHARS
    assert out.count('{"ts"') <= 5


def test_search_logs_bad_group(inc):
    assert "invalid group_by" in inc.search_logs(group_by="password")


def test_server_builds():
    srv = build_server(INC)
    assert srv["type"] == "sdk" and srv["name"] == "rca"
