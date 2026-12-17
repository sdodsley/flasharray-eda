# Copyright 2026 Everpure, Inc.
# SPDX-License-Identifier: Apache-2.0
"""Tests for the purefa_events source plugin that need no array: the helpers,
the alert transition diff, the audit cursor and its pagination, the capped
volume inclusion, the protection group transfer ordering, the protection
posture, host connectivity, certificates, KMIP, alert watchers and the SDK
client construction, all driven by a fake SDK client."""

import asyncio
import contextlib
import json
import logging
import pathlib
import re
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
import yaml

NOW_MS = int(time.time() * 1000)
HOUR_MS = 3_600_000


class FakeResponse:
    """What py-pure-client returns: .items of model objects with to_dict()."""

    def __init__(self, items, total=None):
        self.status_code = 200
        self.items = [SimpleNamespace(to_dict=lambda d=d: d, **d) for d in items]
        if total is not None:
            self.total_item_count = total


class FakeError:
    """An ErrorResponse: no .items, a list of errors with a message."""

    def __init__(self, message):
        self.status_code = 400
        self.errors = [SimpleNamespace(message=message)]


class FakeClient:
    def __init__(
        self,
        alerts=None,
        audits=None,
        pgroups=None,
        transfers=None,
        volumes_perf=None,
        tags=None,
        pod_tags=None,
        hardware=None,
        volume_groups=None,
        groups=None,
        vg_tags=None,
        volumes=None,
        pg_members=None,
        connections=None,
        pods=None,
        hosts=None,
        certificates=None,
        kmip=None,
        kmip_tests=None,
        watchers=None,
        admin_tokens=None,
    ):
        self.alerts = alerts or []
        self.audits = audits or []
        self.pgroups = pgroups or []
        self.transfers = transfers or []  # in the array's default (name) order
        self.volumes_perf = volumes_perf or []
        self.tags = tags or []  # (volume, key, value)
        self.pod_tags = pod_tags or []  # (pod, key, value)
        self.hardware = hardware or []  # /hardware rows
        self.volume_groups = volume_groups or {}  # volume -> its group
        self.groups = groups or {}  # group -> its qos dict
        self.vg_tags = vg_tags or []  # (group, key, value)
        self.volumes = volumes or []  # /volumes rows for a filtered listing
        self.pg_members = pg_members or []  # (group, volume|host|hgroup, member)
        self.connections = connections or []  # (volume, host, host group or None)
        self.pods = pods or []  # /pods rows
        self.hosts = hosts or []  # /hosts rows
        self.certificates = certificates or []  # /certificates rows
        self.kmip = kmip or []  # /kmip rows
        self.kmip_tests = kmip_tests or {}  # server -> test rows, or a FakeError
        self.watchers = watchers or []  # /alert-watchers rows
        # /admins/api-tokens rows, or a FakeError
        self.admin_tokens = admin_tokens or []
        self.calls = []

    # --- alerts / audits -------------------------------------------------
    def get_alerts(self, **kw):
        self.calls.append(("get_alerts", kw))
        if "names" in kw:
            return FakeResponse([a for a in self.alerts if a["name"] in kw["names"]])
        return FakeResponse([a for a in self.alerts if a["state"] != "closed"])

    def get_audits(self, **kw):
        self.calls.append(("get_audits", kw))
        rows = sorted(
            self.audits, key=lambda r: (r["time"], int(r["name"])), reverse=True
        )
        off = kw.get("offset", 0)
        return FakeResponse(rows[off : off + kw.get("limit", 200)])

    def get_maintenance_windows(self):
        return FakeResponse([])

    def get_admins_api_tokens(self, **kw):
        self.calls.append(("get_admins_api_tokens", kw))
        if isinstance(self.admin_tokens, FakeError):
            return self.admin_tokens
        return FakeResponse(self.admin_tokens)

    # --- replication -----------------------------------------------------
    def get_array_connections_path(self, **kw):
        return FakeResponse([])

    def get_array_connections(self, **kw):
        return FakeResponse([])

    def get_pod_replica_links(self, **kw):
        return FakeResponse([])

    def get_pods(self, **kw):
        self.calls.append(("get_pods", kw))
        rows = list(self.pods)
        if "array_count>1" in (kw.get("filter") or ""):
            rows = [p for p in rows if (p.get("array_count") or 0) > 1]
        return FakeResponse(rows)

    def get_hardware(self, **kw):
        return FakeResponse(self.hardware)

    def get_drives(self, **kw):
        return FakeResponse([])

    def get_controllers(self, **kw):
        return FakeResponse([{"name": "CT0", "mode": "primary", "status": "ready"}])

    def get_support(self, **kw):
        return FakeResponse(
            [{"remote_assist_active": False, "phonehome_enabled": True}]
        )

    def get_arrays(self, **kw):
        return FakeResponse([{"version": "6.10.6"}])

    def get_pods_tags(self, **kw):
        return FakeResponse(
            [
                {"resource": {"name": p}, "namespace": "eda", "key": k, "value": v}
                for p, k, v in self.pod_tags
            ]
        )

    def get_protection_groups(self, **kw):
        self.calls.append(("get_protection_groups", kw))
        return FakeResponse(self.pgroups)

    def get_protection_groups_targets(self, **kw):
        self.calls.append(("get_protection_groups_targets", kw))
        names = set(kw.get("group_names") or [])
        return FakeResponse(
            [
                {"group": {"name": p["name"]}, "member": {"name": "array-b"}}
                for p in self.pgroups
                if p["name"] in names
            ]
        )

    def _pg_members(self, kind, call, kw):
        self.calls.append((call, kw))
        return FakeResponse(
            [
                {"group": {"name": g}, "member": {"name": m}}
                for g, k, m in self.pg_members
                if k == kind
            ]
        )

    def get_protection_groups_volumes(self, **kw):
        return self._pg_members("volume", "get_protection_groups_volumes", kw)

    def get_protection_groups_hosts(self, **kw):
        return self._pg_members("host", "get_protection_groups_hosts", kw)

    def get_protection_groups_host_groups(self, **kw):
        return self._pg_members("hgroup", "get_protection_groups_host_groups", kw)

    def get_connections(self, **kw):
        self.calls.append(("get_connections", kw))
        hosts, groups = kw.get("host_names"), kw.get("host_group_names")
        return FakeResponse(
            [
                {
                    "volume": {"name": v},
                    "host": {"name": h},
                    "host_group": {"name": hg} if hg else None,
                }
                for v, h, hg in self.connections
                if (hosts is None or h in hosts) and (groups is None or hg in groups)
            ]
        )

    def get_protection_group_snapshots_transfer(self, **kw):
        self.calls.append(("get_protection_group_snapshots_transfer", kw))
        rows = list(self.transfers)
        if kw.get("destroyed") is False:
            rows = [r for r in rows if not r.get("destroyed")]
        if kw.get("sort") == ["completed-"]:
            # Purity puts a null `completed` first under a descending sort
            rows.sort(
                key=lambda r: (
                    r.get("completed") is not None,
                    -(r.get("completed") or 0),
                )
            )
        return FakeResponse(rows[: kw.get("limit", len(rows))])

    # --- telemetry -------------------------------------------------------
    def get_arrays_space(self, **kw):
        self.calls.append(("get_arrays_space", kw))
        return FakeResponse(
            [
                {
                    "time": NOW_MS,
                    "capacity": 1000,
                    "space": {
                        "total_physical": 500,
                        "data_reduction": 3.0,
                        "snapshots": 50,
                    },
                }
            ]
        )

    def get_volumes_space(self, **kw):
        self.calls.append(("get_volumes_space", kw))
        return FakeResponse([])

    def get_volume_snapshots(self, **kw):
        return FakeResponse([], total=0)

    def get_arrays_performance(self, **kw):
        return FakeResponse(
            [
                {
                    "time": NOW_MS,
                    "usec_per_read_op": 300,
                    "usec_per_write_op": 400,
                    "reads_per_sec": 1000,
                    "writes_per_sec": 1000,
                    "read_bytes_per_sec": 1,
                    "write_bytes_per_sec": 1,
                    "queue_depth": 1,
                }
            ]
        )

    def get_volumes_performance(self, **kw):
        self.calls.append(("get_volumes_performance", kw))
        rows = list(self.volumes_perf)
        if "names" in kw:
            known = {r["name"] for r in rows}
            if any(n not in known for n in kw["names"]):
                return FakeError("Volume does not exist.")
            return FakeResponse([r for r in rows if r["name"] in kw["names"]])
        key = kw["sort"][0].rstrip("-")
        rows.sort(key=lambda r: r.get(key) or 0, reverse=True)
        return FakeResponse(rows[: kw.get("limit", len(rows))])

    def get_volumes(self, **kw):
        self.calls.append(("get_volumes", kw))
        if "names" not in kw:
            return FakeResponse(self.volumes)
        return FakeResponse(
            [
                {
                    "name": n,
                    "qos": {"iops_limit": 20000, "bandwidth_limit": None},
                    "volume_group": (
                        {"name": self.volume_groups[n]}
                        if n in self.volume_groups
                        else None
                    ),
                }
                for n in kw.get("names", [])
            ]
        )

    def get_volume_groups(self, **kw):
        self.calls.append(("get_volume_groups", kw))
        return FakeResponse(
            [{"name": g, "qos": self.groups.get(g) or {}} for g in kw.get("names", [])]
        )

    def get_volume_groups_tags(self, **kw):
        self.calls.append(("get_volume_groups_tags", kw))
        return FakeResponse(
            [
                {"key": k, "value": v, "namespace": "eda", "resource": {"name": g}}
                for g, k, v in self.vg_tags
            ]
        )

    def get_volumes_tags(self, **kw):
        self.calls.append(("get_volumes_tags", kw))
        return FakeResponse(
            [
                {"key": k, "value": v, "namespace": "eda", "resource": {"name": n}}
                for n, k, v in self.tags
            ]
        )

    # --- health: hosts ---------------------------------------------------
    def get_hosts(self, **kw):
        self.calls.append(("get_hosts", kw))
        return FakeResponse(self.hosts)

    # --- config ----------------------------------------------------------
    def get_dns(self, **kw):
        return FakeResponse([])

    def get_directory_services(self, **kw):
        return FakeResponse([])

    def get_admins_settings(self, **kw):
        return FakeResponse([])

    def get_syslog_servers(self, **kw):
        return FakeResponse([])

    def get_smtp_servers(self, **kw):
        return FakeResponse([])

    def get_alert_watchers(self, **kw):
        self.calls.append(("get_alert_watchers", kw))
        return FakeResponse(self.watchers)

    def get_certificates(self, **kw):
        self.calls.append(("get_certificates", kw))
        return FakeResponse(self.certificates)

    def get_kmip(self, **kw):
        self.calls.append(("get_kmip", kw))
        return FakeResponse(self.kmip)

    def get_kmip_test(self, **kw):
        self.calls.append(("get_kmip_test", kw))
        (name,) = kw["names"]
        result = self.kmip_tests.get(name, [])
        return result if isinstance(result, FakeError) else FakeResponse(result)


class FakeArray:
    def __init__(self, client, name="array-a"):
        self.name = name
        self.client = client


def alert(name, state="open", updated=1, **extra):
    return {
        "name": name,
        "state": state,
        "updated": updated,
        "code": 42,
        "severity": "warning",
        **extra,
    }


# --- helpers ---------------------------------------------------------------
def test_csv_sorts_and_joins(events):
    assert events._csv(["b", "a"]) == "a,b"
    assert events._csv(None) == ""


def test_ratio_and_avg_tolerate_missing_values(events):
    assert events._ratio(300, 100) == 3.0
    assert events._ratio(None, 100) is None
    assert events._ratio(300, 0) is None
    assert events._avg([1, None, 2]) == 1.5
    assert events._avg([]) is None


def test_as_list_and_truthy(events):
    assert events._as_list("a, b") == ["a", "b"]
    assert events._as_list(["x"]) == ["x"]
    assert events._as_list(None) == []
    assert events._truthy("Yes") and events._truthy(1) and not events._truthy("off")
    assert events._truthy(None, True) is True


def test_poll_error_shape(events):
    e = events._poll_error("audits", "array-a", RuntimeError("boom"))
    assert e == {
        "purefa_poll_error": {
            "signal": "audits",
            "array": "array-a",
            "error": "boom",
            "consecutive": 1,
            "escalate": False,
        }
    }


def test_poll_streak_counts_consecutive_failures_per_array_and_signal(events):
    state = {}
    assert events._poll_streak(state, "alerts", "a", True) == 1
    assert events._poll_streak(state, "alerts", "a", True) == 2
    assert events._poll_streak(state, "alerts", "b", True) == 1
    assert events._poll_streak(state, "health", "a", True) == 1
    # a success ends the streak; the next failure starts a new one
    assert events._poll_streak(state, "alerts", "a", False) == 0
    assert events._poll_streak(state, "alerts", "a", True) == 1
    e = events._poll_error("alerts", "a", RuntimeError("x"), 10, True)
    assert e["purefa_poll_error"]["consecutive"] == 10
    assert e["purefa_poll_error"]["escalate"] is True


def test_documentation_block_covers_every_argument(events):
    """DOCUMENTATION parses as YAML and names every argument the code reads
    (the two threshold aliases are read as a fallback only)."""
    doc = yaml.safe_load(events.DOCUMENTATION)
    assert doc["name"] == "purefa_events"
    options = set(doc["options"])
    source = pathlib.Path(events.__file__).read_text()
    read = set(re.findall(r'args\.get\(\s*"([a-z_]+)"', source))
    read -= {"drr_drop_pct", "snapshot_growth_pct"}
    assert read <= options, f"undocumented arguments: {sorted(read - options)}"
    assert doc["options"]["request_timeout"]["default"] == 30
    assert doc["options"]["growth_volumes"]["default"] == 500
    assert yaml.safe_load(events.EXAMPLES)[0]["sources"][0][
        "sdodsley.flasharray_eda.purefa_events"
    ]


# --- SDK client construction -----------------------------------------------
def test_client_is_built_with_timeouts_and_user_agent(events, monkeypatch):
    monkeypatch.setenv("FA_URL_T", "https://192.0.2.1/")
    monkeypatch.setenv("FA_TOKEN_T", "secret")
    events.flasharray.Client.reset_mock()
    arr = events.Array(
        {"name": "a", "fa_url_env": "FA_URL_T", "api_token_env": "FA_TOKEN_T"},
        False,
        request_timeout=12,
    )
    assert arr.host == "192.0.2.1"
    arr.client
    kw = events.flasharray.Client.call_args.kwargs
    assert kw["timeout"] == (events.CONNECT_TIMEOUT, 12.0)
    assert kw["user_agent"] == events.USER_AGENT
    assert kw["api_token"] == "secret" and kw["verify_ssl"] is False
    # the default
    arr = events.Array({"name": "b", "fa_url": "192.0.2.2", "api_token": "t"}, True)
    arr.client
    assert events.flasharray.Client.call_args.kwargs["timeout"] == (10, 30.0)


def test_array_requires_url_and_token(events):
    with pytest.raises(ValueError):
        events.Array({"name": "a", "api_token": "t"}, False)
    with pytest.raises(ValueError):
        events.Array({"name": "a", "fa_url": "x"}, False)


# --- the arrays argument as a string ---------------------------------------
class _NoQueue:
    async def put(self, event):
        raise AssertionError("nothing should be queued")


def test_arrays_argument_accepts_json_and_yaml_strings(events):
    spec = [{"name": "a", "fa_url": "192.0.2.1", "api_token": "t"}]
    assert events._decode_arrays(json.dumps(spec), "purefa_events") == spec
    text = "- name: a\n  fa_url: 192.0.2.1\n  api_token: t\n"
    assert events._decode_arrays(text, "purefa_events") == spec
    assert events._decode_arrays(spec, "purefa_events") is spec
    assert events._decode_arrays("  ", "purefa_events") is None
    assert events._decode_arrays(None, "purefa_events") is None


def test_main_decodes_the_string_before_validating_and_never_logs_the_token(
    events, caplog
):
    token = "s3cret-token-value"
    caplog.set_level(logging.DEBUG)
    # the entries are validated as if they had arrived as a list
    arrays = json.dumps([{"name": "a", "fa_url": "192.0.2.1"}])
    with pytest.raises(ValueError, match="api_token or api_token_env"):
        asyncio.run(events.main(_NoQueue(), {"arrays": arrays}))
    # a complete entry passes that check; the signal check then fails, which
    # shows the string was decoded, and neither the error nor a log record
    # carries the token
    arrays = json.dumps([{"name": "a", "fa_url": "192.0.2.1", "api_token": token}])
    with pytest.raises(ValueError, match="unknown signals") as exc:
        asyncio.run(events.main(_NoQueue(), {"arrays": arrays, "signals": "bogus"}))
    assert token not in str(exc.value) and token not in caplog.text


@pytest.mark.parametrize(
    "text",
    ['[{"name": "a", "api_token": "s3cret"', "just words s3cret", "42"],
)
def test_main_rejects_a_malformed_arrays_string_without_echoing_it(
    events, caplog, text
):
    caplog.set_level(logging.DEBUG)
    with pytest.raises(ValueError, match="JSON") as exc:
        asyncio.run(events.main(_NoQueue(), {"arrays": text}))
    assert "arrays" in str(exc.value)
    assert "s3cret" not in str(exc.value) and "s3cret" not in caplog.text


# --- alert diff ------------------------------------------------------------
def test_alerts_first_poll_emits_initial_then_transitions(events):
    client = FakeClient(alerts=[alert("1"), alert("2")])
    arr = FakeArray(client)
    state = {}
    first = events.poll_alerts(arr, state, {})
    assert sorted(e["purefa_alert"]["transition"] for e in first) == [
        "initial",
        "initial",
    ]

    # nothing changed: no events
    assert events.poll_alerts(arr, state, {}) == []

    # alert 2 moves to closing, alert 3 opens, alert 1 closes
    client.alerts = [
        alert("2", state="closing", updated=2),
        alert("3"),
        alert("1", state="closed", updated=3),
    ]
    third = events.poll_alerts(arr, state, {})
    by_id = {
        e["purefa_alert"]["alert_id"]: e["purefa_alert"]["transition"] for e in third
    }
    assert by_id == {"2": "closing", "3": "opened", "1": "closed"}
    assert all(e["purefa_alert"]["array"] == "array-a" for e in third)
    assert all("maintenance_active" in e["purefa_alert"] for e in third)


def test_alerts_initial_can_be_suppressed(events):
    arr = FakeArray(FakeClient(alerts=[alert("1")]))
    assert events.poll_alerts(arr, {}, {"include_initial_alerts": False}) == []


# --- audit cursor ----------------------------------------------------------
def audit(name, time, command="purevol", user="eda-human"):
    return {
        "name": name,
        "time": time,
        "user": user,
        "command": command,
        "subcommand": "destroy",
        "arguments": "x",
    }


def test_audits_start_at_newest_and_emit_only_new_rows(events):
    client = FakeClient(audits=[audit("1", 100), audit("2", 200)])
    arr = FakeArray(client)
    state = {}
    # first poll with no lookback: the newest record becomes the cursor, nothing emitted
    assert events.poll_audits(arr, state, {}) == []
    client.audits.append(audit("3", 300))
    client.audits.append(audit("4", 300))  # same timestamp as another new row
    out = events.poll_audits(arr, state, {"automation_users": ["svc-eda"]})
    assert [e["purefa_audit"]["audit_id"] for e in out] == ["3", "4"]
    assert out[0]["purefa_audit"]["by_automation"] is False
    # a repeat poll emits nothing, including the rows sharing the cursor timestamp
    assert events.poll_audits(arr, state, {}) == []
    client.audits.append(audit("5", 300, user="svc-eda"))
    again = events.poll_audits(arr, state, {"automation_users": ["svc-eda"]})
    assert [e["purefa_audit"]["audit_id"] for e in again] == ["5"]
    assert again[0]["purefa_audit"]["by_automation"] is True


def test_automation_users_accepts_a_comma_separated_string(events):
    client = FakeClient(audits=[audit("1", 1)])
    arr = FakeArray(client)
    state = {}
    events.poll_audits(arr, state, {})
    client.audits.append(audit("2", 2, user="svc-eda"))
    out = events.poll_audits(arr, state, {"automation_users": "ops, svc-eda"})
    assert out[0]["purefa_audit"]["by_automation"] is True


class TokenArray(FakeArray):
    """A handle that knows its own token, as the plugin's Array does."""

    def owns(self, token):
        return token == "the-token"


def _token_asks(client):
    return [kw for name, kw in client.calls if name == "get_admins_api_tokens"]


def test_the_token_user_counts_as_automation(events, caplog):
    """The array shows one token in clear, the caller's own: its user is
    the automation whether or not automation_users names it."""
    client = FakeClient(
        audits=[audit("1", 1)],
        admin_tokens=[
            {"name": "pureuser", "api_token": {"token": "****"}},
            {"name": "no-token", "api_token": None},
            {"name": "svc-new", "api_token": {"token": "the-token"}},
        ],
    )
    arr = TokenArray(client)
    state = {}
    with caplog.at_level("INFO"):
        events.poll_audits(arr, state, {})
        client.audits.append(audit("2", 2, user="svc-new"))
        client.audits.append(audit("3", 3, user="pureuser"))
        client.audits.append(audit("4", 4, user="svc-eda"))
        out = events.poll_audits(arr, state, {"automation_users": ["svc-eda"]})
    flags = {e["purefa_audit"]["user"]: e["purefa_audit"]["by_automation"] for e in out}
    assert flags == {"svc-new": True, "pureuser": False, "svc-eda": True}
    # read once with the caller's own token exposed, then remembered
    assert _token_asks(client) == [{"expose_api_token": True}]
    assert "the API token belongs to svc-new" in caplog.text
    assert "the-token" not in caplog.text


def test_an_unknown_token_user_leaves_automation_users_in_charge(
    events, caplog, monkeypatch
):
    client = FakeClient(audits=[audit("1", 1)], admin_tokens=FakeError("denied"))
    arr = TokenArray(client)
    state = {}
    events.poll_audits(arr, state, {})
    client.audits.append(audit("2", 2, user="svc-new"))
    client.audits.append(audit("3", 3, user="svc-eda"))
    out = events.poll_audits(arr, state, {"automation_users": ["svc-eda"]})
    assert [e["purefa_audit"]["by_automation"] for e in out] == [False, True]
    # one read inside the retry interval and one warning, naming no token
    assert len(_token_asks(client)) == 1
    warnings = [r for r in caplog.records if "user of the API token" in r.message]
    assert len(warnings) == 1
    assert "the-token" not in caplog.text
    # after the interval the read is repeated, and an answer is kept
    monkeypatch.setattr(events, "TOKEN_USER_RETRY_S", 0)
    client.admin_tokens = [{"name": "svc-new", "api_token": {"token": "the-token"}}]
    client.audits.append(audit("4", 4, user="svc-new"))
    out = events.poll_audits(arr, state, {})
    assert out[0]["purefa_audit"]["by_automation"] is True
    events.poll_audits(arr, state, {})
    assert len(_token_asks(client)) == 2


def test_a_token_no_listed_user_holds_is_not_guessed(events):
    client = FakeClient(
        audits=[audit("1", 1)],
        admin_tokens=[{"name": "pureuser", "api_token": {"token": "****"}}],
    )
    arr = TokenArray(client)
    state = {}
    events.poll_audits(arr, state, {})
    client.audits.append(audit("2", 2, user="pureuser"))
    out = events.poll_audits(arr, state, {})
    assert out[0]["purefa_audit"]["by_automation"] is False


def test_the_array_handle_compares_its_token_without_handing_it_out(events):
    arr = events.Array({"name": "a", "fa_url": "https://a", "api_token": "tok"}, False)
    assert arr.owns("tok") is True
    assert arr.owns("other") is False
    assert arr.owns(None) is False
    assert arr.owns("") is False


def test_audits_lookback_replays_history(events):
    client = FakeClient(audits=[audit("1", 1_000), audit("2", 61_000)])
    arr = FakeArray(client)
    out = events.poll_audits(arr, {}, {"audit_lookback": 120})
    assert [e["purefa_audit"]["audit_id"] for e in out] == ["1", "2"]


def test_system_user_is_marked(events):
    client = FakeClient(audits=[audit("1", 1)])
    arr = FakeArray(client)
    events.poll_audits(arr, state := {}, {})
    client.audits.append(audit("2", 2, user="purity"))
    out = events.poll_audits(arr, state, {})
    assert out[0]["purefa_audit"]["system_user"] is True


def test_audits_page_past_audit_batch(events):
    """More new records than audit_batch: every one is emitted, oldest first,
    across several offset pages, with no overflow report."""
    client = FakeClient(audits=[audit("1", 100)])
    arr = FakeArray(client)
    state = {}
    events.poll_audits(arr, state, {"audit_batch": 3})
    for i in range(2, 7):
        client.audits.append(audit(str(i), 100 * i))
    client.calls.clear()
    out = events.poll_audits(arr, state, {"audit_batch": 3})
    assert [e["purefa_audit"]["audit_id"] for e in out] == ["2", "3", "4", "5", "6"]
    assert all("purefa_audit" in e for e in out)
    # the second page ends on the row at the cursor time (always re-read for
    # ties), so one more, empty page settles it
    offsets = [kw["offset"] for name, kw in client.calls if name == "get_audits"]
    assert offsets == [0, 3, 6]
    assert events.poll_audits(arr, state, {"audit_batch": 3}) == []


def test_audits_overflow_is_reported_not_silent(events):
    client = FakeClient(audits=[audit("1", 100)])
    arr = FakeArray(client)
    state = {}
    events.poll_audits(arr, state, {"audit_batch": 2})
    for i in range(2, 27):  # 25 new rows, 2 per page, 10 pages: 20 read, 5 skipped
        client.audits.append(audit(str(i), 100 * i))
    out = events.poll_audits(arr, state, {"audit_batch": 2})
    audits = [e["purefa_audit"]["audit_id"] for e in out if "purefa_audit" in e]
    assert audits == [str(i) for i in range(7, 27)]
    errors = [e["purefa_poll_error"] for e in out if "purefa_poll_error" in e]
    assert len(errors) == 1
    assert errors[0]["signal"] == "audits" and errors[0]["array"] == "array-a"
    assert "audit_batch overflow" in errors[0]["error"]
    # the cursor still moved to the newest record
    assert events.poll_audits(arr, state, {"audit_batch": 2}) == []


# --- capped volumes are always reported --------------------------------------
def vol_perf(name, latency, iops):
    return {
        "name": name,
        "usec_per_read_op": latency,
        "usec_per_write_op": latency,
        "reads_per_sec": iops,
        "writes_per_sec": 0,
    }


def test_capped_volume_outside_top_n_is_still_reported(events):
    client = FakeClient(
        volumes_perf=[
            vol_perf("busy-1", 5000, 500),
            vol_perf("busy-2", 4000, 400),
            vol_perf("busy-3", 3000, 300),
            vol_perf("capped", 100, 0),  # idle: below min_iops, outside the top 2
        ],
        tags=[
            ("capped", "qos_cap", "2026-11-05T10:00:00Z"),
            ("capped", "qos_prev_iops", ""),
        ],
    )
    arr = FakeArray(client)
    state = {}
    args = {"top_volumes": 2, "min_iops": 1, "baseline": False}
    out = events._performance_events(arr, state, args)
    vols = {
        e["purefa_volume_performance"]["volume"]: e["purefa_volume_performance"]
        for e in out
        if "purefa_volume_performance" in e
    }
    assert set(vols) == {"busy-1", "busy-2", "capped"}
    assert vols["capped"]["eda_capped"] is True
    assert vols["capped"]["eda_cap_since"] == "2026-11-05T10:00:00Z"
    assert vols["capped"]["normal_polls"] == 1
    assert vols["busy-1"]["eda_capped"] is False
    assert vols["busy-1"]["high_latency_polls"] == 1
    # the tag fetch is array-wide and the capped volume alone is fetched by name
    tag_calls = [kw for n, kw in client.calls if n == "get_volumes_tags"]
    assert tag_calls == [{"namespaces": ["eda"]}]
    by_name = [
        kw["names"]
        for n, kw in client.calls
        if n == "get_volumes_performance" and "names" in kw
    ]
    assert by_name == [["capped"]]
    # the counter keeps accumulating poll after poll
    out = events._performance_events(arr, state, args)
    capped = next(
        e["purefa_volume_performance"]
        for e in out
        if e.get("purefa_volume_performance", {}).get("volume") == "capped"
    )
    assert capped["normal_polls"] == 2


def test_volume_group_members_are_stamped_and_a_group_cap_is_read(events):
    """A member of a volume group carries the group's name and whether the
    group has its own limit (then the array refuses a volume limit); a cap
    tagged on the group marks its members capped with scope vgroup and the
    member the tag names is reported like a capped volume."""
    client = FakeClient(
        volumes_perf=[
            vol_perf("db/data", 5000, 500),
            vol_perf("plain", 4000, 400),
            vol_perf("free/one", 3000, 300),
            vol_perf("db/log", 100, 0),  # idle: outside the top 3
        ],
        volume_groups={"db/data": "db", "db/log": "db", "free/one": "free"},
        groups={
            "db": {"iops_limit": 50000, "bandwidth_limit": None},
            "free": {"iops_limit": None, "bandwidth_limit": None},
        },
        vg_tags=[
            ("db", "qos_cap", "2026-11-13T10:00:00Z"),
            ("db", "qos_prev_iops", "50000"),
            ("db", "qos_cap_volume", "db/log"),
        ],
    )
    out = events._performance_events(
        FakeArray(client), {}, {"top_volumes": 3, "min_iops": 1, "baseline": False}
    )
    vols = {
        e["purefa_volume_performance"]["volume"]: e["purefa_volume_performance"]
        for e in out
        if "purefa_volume_performance" in e
    }
    assert set(vols) == {"db/data", "plain", "free/one", "db/log"}
    assert (vols["db/data"]["volume_group"], vols["db/data"]["volume_group_qos"]) == (
        "db",
        True,
    )
    assert (vols["free/one"]["volume_group"], vols["free/one"]["volume_group_qos"]) == (
        "free",
        False,
    )
    assert (vols["plain"]["volume_group"], vols["plain"]["volume_group_qos"]) == (
        "",
        False,
    )
    # the member the group cap names is the capped one (its lift counter is
    # the one the lift rule reads); the other member only knows its group is
    # capped, which keeps it out of both cap rules
    assert vols["db/log"]["eda_capped"] is True
    assert vols["db/log"]["eda_cap_scope"] == "vgroup"
    assert vols["db/log"]["eda_cap_since"] == "2026-11-13T10:00:00Z"
    assert vols["db/data"]["eda_capped"] is False
    assert vols["db/data"]["eda_cap_scope"] == ""
    assert vols["db/data"]["eda_cap_since"] is None
    assert vols["db/data"]["volume_group_capped"] is True
    assert vols["db/log"]["volume_group_capped"] is True
    assert vols["plain"]["eda_capped"] is False and vols["plain"]["eda_cap_scope"] == ""
    assert vols["plain"]["volume_group_capped"] is False
    assert vols["free/one"]["eda_capped"] is False
    assert vols["free/one"]["volume_group_capped"] is False
    # the groups seen are read once, by name; the group's hot member by name
    assert [kw for n, kw in client.calls if n == "get_volume_groups"] == [
        {"names": ["db", "free"]}
    ]
    assert [
        kw["names"]
        for n, kw in client.calls
        if n == "get_volumes_performance" and "names" in kw
    ] == [["db/log"]]


def test_a_quiet_sibling_of_a_capped_group_does_not_become_the_lift(events):
    """A member that was quiet all along keeps its normal_polls but is not
    capped by the group's tag, so the lift rule (eda_capped and normal
    polls) cannot fire for it; the named member's counter restarts at the
    cap."""
    client = FakeClient(
        volumes_perf=[vol_perf("db/hot", 5000, 500), vol_perf("db/quiet", 100, 50)],
        volume_groups={"db/hot": "db", "db/quiet": "db"},
        groups={"db": {"iops_limit": 50000, "bandwidth_limit": None}},
    )
    state = {}
    args = {"top_volumes": 5, "min_iops": 1, "baseline": False}
    for _ in range(3):
        events._performance_events(FakeArray(client), state, args)
    client.vg_tags = [
        ("db", "qos_cap", "2026-11-13T10:00:00Z"),
        ("db", "qos_prev_iops", "50000"),
        ("db", "qos_cap_volume", "db/hot"),
    ]
    out = events._performance_events(FakeArray(client), state, args)
    vols = {
        e["purefa_volume_performance"]["volume"]: e["purefa_volume_performance"]
        for e in out
        if "purefa_volume_performance" in e
    }
    assert vols["db/quiet"]["normal_polls"] == 4
    assert vols["db/quiet"]["eda_capped"] is False
    assert vols["db/quiet"]["volume_group_capped"] is True
    assert vols["db/hot"]["eda_capped"] is True and vols["db/hot"]["normal_polls"] == 0


def test_cap_tag_on_a_missing_volume_does_not_fail_the_poll(events):
    client = FakeClient(
        volumes_perf=[vol_perf("busy-1", 5000, 500), vol_perf("capped", 100, 0)],
        tags=[("capped", "qos_cap", "t"), ("gone", "qos_cap", "t")],
    )
    out = events._performance_events(
        FakeArray(client), {}, {"top_volumes": 1, "baseline": False}
    )
    vols = {
        e["purefa_volume_performance"]["volume"]
        for e in out
        if "purefa_volume_performance" in e
    }
    assert vols == {"busy-1", "capped"}


def test_counters_are_pruned_for_volumes_no_longer_seen(events):
    client = FakeClient(volumes_perf=[vol_perf("a", 5000, 10), vol_perf("b", 10, 10)])
    arr = FakeArray(client)
    state = {}
    events._performance_events(arr, state, {"top_volumes": 5, "baseline": False})
    client.volumes_perf = [vol_perf("a", 5000, 10)]
    events._performance_events(arr, state, {"top_volumes": 5, "baseline": False})
    assert set(state["telemetry"]["array-a"]["high_latency_polls"]) == {"a"}
    assert state["telemetry"]["array-a"]["high_latency_polls"]["a"] == 2


# --- protection group transfers ---------------------------------------------
def transfer(pg, i, completed=None, progress=None, data=None):
    return {
        "name": f"{pg}.{i}",
        "started": None,  # null even on completed rows, as the array reports
        "completed": completed,
        "progress": progress,
        "data_transferred": data,
        "destroyed": False,
    }


def pg_client(transfers):
    return FakeClient(
        pgroups=[
            {
                "name": "pg-prod",
                "target_count": 1,
                "volume_count": 3,
                "replication_schedule": {"enabled": True, "frequency": HOUR_MS},
                "snapshot_schedule": {"enabled": True, "frequency": HOUR_MS},
            }
        ],
        transfers=transfers,
    )


def test_pg_transfers_are_fetched_newest_first(events):
    # 25 retained transfers in name order; 1..24 completed hourly, the 25th
    # in progress. An unsorted page of 20 would end at the 20th: overdue by
    # five hours and no transfer in progress.
    rows = [
        transfer("pg-prod", i, completed=NOW_MS - (25 - i) * HOUR_MS)
        for i in range(1, 25)
    ]
    rows.append(transfer("pg-prod", 25, progress=0.4, data=1024))
    client = pg_client(rows)
    out = events.poll_replication(FakeArray(client), {}, {})
    pg = next(e["purefa_pg_replication"] for e in out if "purefa_pg_replication" in e)
    kw = next(
        kw for n, kw in client.calls if n == "get_protection_group_snapshots_transfer"
    )
    assert kw["sort"] == ["completed-"] and kw["destroyed"] is False
    assert kw["limit"] >= 25
    assert pg["last_completed"] == NOW_MS - HOUR_MS
    assert pg["overdue"] is False
    assert pg["in_progress"]["name"] == "pg-prod.25"
    assert pg["in_progress"]["progress"] == 0.4
    assert pg["targets"] == ["array-b"]
    assert pg["stuck_polls"] == 0 and pg["stuck"] is False


def test_pg_overdue_and_stuck(events):
    rows = [transfer("pg-prod", 1, completed=NOW_MS - 5 * HOUR_MS)]
    rows.append(transfer("pg-prod", 2, progress=0.1, data=10))
    client = pg_client(rows)
    arr = FakeArray(client)
    state = {}
    args = {"stuck_transfer_polls": 3}

    def poll():
        out = events.poll_replication(arr, state, args)
        return next(
            e["purefa_pg_replication"] for e in out if "purefa_pg_replication" in e
        )

    pg = poll()
    assert pg["overdue"] is True and pg["stuck_polls"] == 0
    assert poll()["stuck_polls"] == 1
    assert poll()["stuck_polls"] == 2
    pg = poll()
    assert pg["stuck_polls"] == 3 and pg["stuck"] is True
    # bytes moving with the same progress value resets the counter
    client.transfers[1]["data_transferred"] = 20
    pg = poll()
    assert pg["stuck_polls"] == 0 and pg["stuck"] is False
    # the transfer completes: nothing in progress, no longer overdue
    client.transfers[1].update(completed=NOW_MS, progress=None)
    pg = poll()
    assert pg["in_progress"] is None and pg["overdue"] is False


def test_an_empty_pg_is_never_overdue(events):
    # the last transfer completed five periods ago, as in the test above, but
    # the group's volumes have gone: there is nothing to send
    client = pg_client([transfer("pg-prod", 1, completed=NOW_MS - 5 * HOUR_MS)])
    client.pgroups[0]["volume_count"] = 0
    out = events.poll_replication(FakeArray(client), {}, {})
    pg = next(e["purefa_pg_replication"] for e in out if "purefa_pg_replication" in e)
    assert pg["member_count"] == 0 and pg["since_last_completed_s"] >= 5 * 3600
    assert pg["overdue"] is False
    # a host or a host group is a member too
    client.pgroups[0]["host_count"] = 1
    out = events.poll_replication(FakeArray(client), {}, {})
    pg = next(e["purefa_pg_replication"] for e in out if "purefa_pg_replication" in e)
    assert pg["member_count"] == 1 and pg["overdue"] is True


def test_pg_disabled_schedules_are_flagged_and_local_groups_are_read(events):
    """A replication schedule switched off on a group with a target, and a
    snapshot schedule switched off on a local group with members, each get a
    flag; a replicating group without a snapshot schedule gets neither (its
    copies are the remote ones); overdue stays what it was (it needs an
    enabled schedule); an empty group is flagged for neither; targets and
    transfers are read for the groups with a target only, though every local
    group is listed."""
    client = FakeClient(
        pgroups=[
            {
                "name": "pg-off",
                "target_count": 1,
                "volume_count": 2,
                "replication_schedule": {"enabled": False, "frequency": HOUR_MS},
                "snapshot_schedule": {"enabled": True, "frequency": HOUR_MS},
            },
            {
                "name": "pg-local",
                "target_count": 0,
                "volume_count": 4,
                "host_count": 1,
                "replication_schedule": {"enabled": True, "frequency": HOUR_MS},
                "snapshot_schedule": {"enabled": False, "frequency": HOUR_MS},
            },
            {
                "name": "pg-empty",
                "target_count": 0,
                "volume_count": 0,
                "replication_schedule": {"enabled": False, "frequency": HOUR_MS},
                "snapshot_schedule": {"enabled": False, "frequency": HOUR_MS},
            },
            {
                "name": "pg-remote-only",
                "target_count": 1,
                "volume_count": 2,
                "replication_schedule": {"enabled": True, "frequency": HOUR_MS},
                "snapshot_schedule": {"enabled": False, "frequency": HOUR_MS},
            },
        ],
        transfers=[transfer("pg-off", 1, completed=NOW_MS - 5 * HOUR_MS)],
    )
    out = events.poll_replication(FakeArray(client), {}, {})
    by = {
        e["purefa_pg_replication"]["pgroup"]: e["purefa_pg_replication"]
        for e in out
        if "purefa_pg_replication" in e
    }
    assert set(by) == {"pg-off", "pg-local", "pg-empty", "pg-remote-only"}
    remote = by["pg-remote-only"]
    assert remote["snapshot_schedule_disabled"] is False  # replicating: not a local gap
    assert remote["schedule_disabled_with_targets"] is False
    assert remote["snapshot_schedule_enabled"] is False
    off = by["pg-off"]
    assert off["schedule_disabled_with_targets"] is True
    assert (
        off["overdue"] is False
    )  # five hours since the last transfer, but no enabled schedule
    assert off["targets"] == ["array-b"] and off["target_count"] == 1
    assert off["member_count"] == 2
    assert off["snapshot_schedule_enabled"] is True
    assert off["snapshot_schedule_disabled"] is False
    local = by["pg-local"]
    assert local["snapshot_schedule_disabled"] is True
    assert local["snapshot_frequency_ms"] == HOUR_MS and local["member_count"] == 5
    assert local["schedule_disabled_with_targets"] is False and local["targets"] == []
    assert local["last_completed"] is None and local["in_progress"] is None
    assert local["overdue"] is False and local["stuck"] is False
    empty = by["pg-empty"]
    assert empty["snapshot_schedule_disabled"] is False
    assert empty["schedule_disabled_with_targets"] is False
    listing = next(kw for n, kw in client.calls if n == "get_protection_groups")
    assert "target_count" not in listing["filter"]
    assert "is_local='true'" in listing["filter"]
    targets = next(kw for n, kw in client.calls if n == "get_protection_groups_targets")
    assert targets["group_names"] == ["pg-off", "pg-remote-only"]
    transfer_calls = [
        kw for n, kw in client.calls if n == "get_protection_group_snapshots_transfer"
    ]
    assert len(transfer_calls) == 2
    assert all("pg-local" not in kw["filter"] for kw in transfer_calls)


def test_pg_without_schedule_objects_is_not_taken_for_disabled(events):
    client = FakeClient(
        pgroups=[{"name": "pg-bare", "target_count": 1, "volume_count": 1}],
        transfers=[],
    )
    out = events.poll_replication(FakeArray(client), {}, {})
    pg = next(e["purefa_pg_replication"] for e in out if "purefa_pg_replication" in e)
    assert pg["schedule_disabled_with_targets"] is False
    assert pg["snapshot_schedule_disabled"] is False
    assert pg["schedule_enabled"] is None and pg["snapshot_schedule_enabled"] is None


# --- capacity events across arrays -----------------------------------------
def test_capacity_events_list_the_other_arrays_least_used_first(events):
    rows = [
        {"array": "a", "used_pct": 50.0},
        {"array": "b", "used_pct": 20.0},
        {"array": "c", "used_pct": None},
    ]
    out = events._capacity_events(rows)
    assert [e["purefa_capacity"]["array"] for e in out] == ["a", "b", "c"]
    assert out[0]["purefa_capacity"]["others"] == [
        {"array": "b", "used_pct": 20.0},
        {"array": "c", "used_pct": None},
    ]
    assert out[2]["purefa_capacity"]["others"][0]["array"] == "b"
    assert events._capacity_events([]) == []


def test_growth_volumes_argument_bounds_the_space_query(events):
    client = FakeClient()
    events._capacity_row(FakeArray(client), {}, {"growth_volumes": 50})
    kw = next(kw for n, kw in client.calls if n == "get_volumes_space")
    assert kw["limit"] == 50 and kw["destroyed"] is False
    client.calls.clear()
    events._capacity_row(FakeArray(client), {}, {})
    assert (
        next(kw for n, kw in client.calls if n == "get_volumes_space")["limit"] == 500
    )


def test_threshold_arguments_and_aliases(events):
    arr = FakeArray(FakeClient())
    # drr 3.0 now and in the (single-point) history: drop 0 %, never a drop
    row = events._capacity_row(
        arr, {}, {"drr_drop_threshold_pct": 0, "drr_drop_pct": 99}
    )
    assert row["drr_drop_pct"] == 0.0 and row["drr_drop"] is True  # primary name wins
    row = events._capacity_row(arr, {}, {"drr_drop_pct": 0})
    assert row["drr_drop"] is True  # alias accepted
    row = events._capacity_row(arr, {}, {})
    assert row["drr_drop"] is False and row["time"] == NOW_MS


# --- the asyncio driver: telemetry under the per-array lock -------------------
class LockedArray(FakeArray):
    def __init__(self, client, name):
        super().__init__(client, name)
        self.lock = asyncio.Lock()
        self.resets = 0

    def reset(self):
        self.resets += 1


def test_signal_loop_telemetry_polls_each_array_under_its_lock(events):
    """One cycle of the telemetry signal: both pollers run per array through
    run() (lock held, reset() on failure), the failing array yields one
    purefa_poll_error and no performance events, and the capacity events
    come last, after every array's row is in."""
    good = LockedArray(FakeClient(volumes_perf=[vol_perf("a", 10, 10)]), "array-a")
    bad_client = FakeClient()
    bad_client.get_arrays_space = lambda **kw: FakeError("array down")
    bad = LockedArray(bad_client, "array-b")
    got = []

    async def go():
        done = asyncio.Event()

        class Q:
            async def put(self, event):
                # emitted after run() returned, never while an array lock is held
                assert good.lock.locked() is False and bad.lock.locked() is False
                got.append(event)
                if "purefa_capacity" in event:
                    done.set()

        with ThreadPoolExecutor(max_workers=3) as ex:
            task = asyncio.create_task(
                events._signal_loop(
                    Q(), "telemetry", [good, bad], {}, {"baseline": False}, ex
                )
            )
            await asyncio.wait_for(done.wait(), 10)
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    asyncio.run(go())
    kinds = [next(iter(e)) for e in got]
    assert kinds == [
        "purefa_array_performance",
        "purefa_volume_performance",
        "purefa_poll_error",
        "purefa_capacity",
    ]
    err = got[2]["purefa_poll_error"]
    assert err == {
        "signal": "telemetry",
        "array": "array-b",
        "error": "arrays/space: array down",
        "consecutive": 1,
        "escalate": False,
    }
    assert bad.resets == 1 and good.resets == 0
    cap = got[3]["purefa_capacity"]
    assert cap["array"] == "array-a" and cap["others"] == []
    assert cap["used_pct"] == 50.0


def test_signal_loop_other_signals_report_a_failed_array_and_carry_on(events):
    good = LockedArray(FakeClient(alerts=[alert("1")]), "array-a")
    bad_client = FakeClient()
    bad_client.get_alerts = lambda **kw: FakeError("nope")
    bad = LockedArray(bad_client, "array-b")
    got = []

    async def go():
        done = asyncio.Event()

        class Q:
            async def put(self, event):
                got.append(event)
                if len(got) == 2:
                    done.set()

        with ThreadPoolExecutor(max_workers=3) as ex:
            task = asyncio.create_task(
                events._signal_loop(Q(), "alerts", [bad, good], {}, {}, ex)
            )
            await asyncio.wait_for(done.wait(), 10)
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    asyncio.run(go())
    assert got[0]["purefa_poll_error"]["array"] == "array-b"
    assert got[0]["purefa_poll_error"]["signal"] == "alerts"
    assert got[1]["purefa_alert"]["array"] == "array-a"
    assert bad.resets == 1


def test_signal_loop_emits_every_string_as_plain_text(events):
    """Text from the array and from a REST error is queued with its template
    markers broken, so the rules and the playbooks meet data."""
    good = LockedArray(
        FakeClient(alerts=[alert("1", summary="(fixture): {{ 7 * 7 }} {% x %}")]),
        "array-a",
    )
    bad_client = FakeClient()
    bad_client.get_alerts = lambda **kw: FakeError("#jinja2:x {{ 7 * 7 }}")
    bad = LockedArray(bad_client, "array-b")
    got = []

    async def go():
        done = asyncio.Event()

        class Q:
            async def put(self, event):
                got.append(event)
                if len(got) == 2:
                    done.set()

        with ThreadPoolExecutor(max_workers=3) as ex:
            task = asyncio.create_task(
                events._signal_loop(Q(), "alerts", [bad, good], {}, {}, ex)
            )
            await asyncio.wait_for(done.wait(), 10)
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    asyncio.run(go())
    assert "# jinja2:x { { 7 * 7 }}" in got[0]["purefa_poll_error"]["error"]
    assert got[1]["purefa_alert"]["summary"] == "(fixture): { { 7 * 7 }} { % x %}"
    assert "{{" not in json.dumps(got) and "{%" not in json.dumps(got)


def test_signal_loop_counts_a_streak_and_escalates_at_the_threshold(events):
    # fail, fail, succeed, fail: the streak reaches the threshold on the
    # second failure, the success ends it, and the next failure starts again
    client = FakeClient(alerts=[alert("1")])
    outcomes = iter([False, False, True, False])
    real_get_alerts = client.get_alerts

    def get_alerts(**kw):
        return real_get_alerts(**kw) if next(outcomes, True) else FakeError("nope")

    client.get_alerts = get_alerts
    arr = LockedArray(client, "array-b")
    got = []

    async def go():
        done = asyncio.Event()

        class Q:
            async def put(self, event):
                got.append(event)
                if len(got) >= 4:  # error, error, the initial alert, error
                    done.set()

        args = {"alerts_interval": 1, "poll_error_escalate": 2}
        with ThreadPoolExecutor(max_workers=2) as ex:
            task = asyncio.create_task(
                events._signal_loop(Q(), "alerts", [arr], {}, args, ex)
            )
            await asyncio.wait_for(done.wait(), 20)
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    asyncio.run(go())
    errors = [e["purefa_poll_error"] for e in got if "purefa_poll_error" in e]
    assert [(e["consecutive"], e["escalate"]) for e in errors] == [
        (1, False),
        (2, True),
        (1, False),
    ]
    assert any("purefa_alert" in e for e in got)


def test_replica_link_events_carry_planned_work_from_fresh_pod_tags(events):
    import datetime

    now = events._now_ms()
    fresh = datetime.datetime.fromtimestamp(
        now / 1000 - 120, datetime.timezone.utc
    ).strftime("%Y-%m-%dT%H:%M:%SZ")
    client = FakeClient(
        pod_tags=[
            ("p1", "planned_work", fresh),
            ("p1", "planned_work_note", "switchover a -> b"),
            ("p2", "planned_work", "2026-01-01T00:00:00Z"),  # older than the max age
            ("p3", "planned_work", "whenever"),  # not a time
        ]
    )

    def link(name):
        return {
            "local_pod": {"name": name},
            "remote_pod": {"name": "r"},
            "remotes": [{"name": "array-b"}],
            "status": "quiesced",
            "direction": "outbound",
            "paused": False,
            "lag": 0,
            "recovery_point": now,
        }

    client.get_pod_replica_links = lambda **kw: FakeResponse(
        [link("p1"), link("p2"), link("p3")]
    )
    out = events.poll_replication(FakeArray(client), {}, {})
    links = {
        e["purefa_replica_link"]["local_pod"]: e["purefa_replica_link"]
        for e in out
        if "purefa_replica_link" in e
    }
    assert links["p1"]["planned"] is True
    assert links["p1"]["planned_note"] == "switchover a -> b"
    assert links["p2"]["planned"] is False
    assert links["p3"]["planned"] is False
    # a tag read that fails leaves nothing planned and the poll still runs
    client.get_pods_tags = lambda **kw: FakeError("no tags for you")
    state = {}
    out = events.poll_replication(FakeArray(client), state, {})
    flags = [
        e["purefa_replica_link"]["planned"] for e in out if "purefa_replica_link" in e
    ]
    assert flags == [False, False, False]
    assert state["replication"]["array-a"]["pod_tags_warned"] is True
    # the mark reaches the link's other side through the shared state: array-b
    # polled by the same source sees its inbound link from the tagged pod as planned
    shared = {}
    client.get_pods_tags = lambda **kw: FakeResponse(
        [
            {
                "resource": {"name": "p1"},
                "namespace": "eda",
                "key": "planned_work",
                "value": fresh,
            }
        ]
    )
    events.poll_replication(FakeArray(client), shared, {})
    other = FakeClient()
    other.get_pod_replica_links = lambda **kw: FakeResponse(
        [
            {
                "local_pod": {"name": "p1-target"},
                "remote_pod": {"name": "p1"},
                "remotes": [{"name": "array-a"}],
                "status": "quiesced",
                "direction": "inbound",
                "paused": False,
                "lag": 0,
                "recovery_point": now,
            }
        ]
    )
    out = events.poll_replication(FakeArray(other, "array-b"), shared, {})
    (mirror,) = [e["purefa_replica_link"] for e in out if "purefa_replica_link" in e]
    assert mirror["planned"] is True
    # an array with no replica link never pays for the tag read
    quiet = FakeClient(pod_tags=[("p1", "planned_work", fresh)])
    calls = []
    quiet.get_pods_tags = lambda **kw: calls.append(kw) or FakeResponse([])
    events.poll_replication(FakeArray(quiet), {}, {})
    assert calls == []


def test_normal_polls_count_from_the_cap(events):
    # a volume that has read normal for a while is capped by hand (the day-2
    # route writes the tag): the lift's counter starts again at the cap
    client = FakeClient(volumes_perf=[vol_perf("v", 100, 500)], tags=[])
    arr = FakeArray(client)
    state = {}
    args = {"top_volumes": 5, "min_iops": 1, "baseline": False}

    def volume_event():
        out = events._performance_events(arr, state, args)
        return next(
            e["purefa_volume_performance"]
            for e in out
            if e.get("purefa_volume_performance", {}).get("volume") == "v"
        )

    assert volume_event()["normal_polls"] == 1
    assert volume_event()["normal_polls"] == 2
    client.tags.append(("v", "qos_cap", "2026-11-09T15:48:41"))
    client.tags.append(("v", "qos_prev_iops", "none"))
    capped = volume_event()
    assert capped["eda_capped"] is True
    assert capped["normal_polls"] == 0
    assert volume_event()["normal_polls"] == 1
    assert state["telemetry"]["array-a"]["capped_last_poll"] == ["v"]


# --- protection posture ------------------------------------------------------
def volume(name, pod=None, **extra):
    return {
        "name": name,
        "pod": {"name": pod} if pod else None,
        "subtype": "regular",
        **extra,
    }


def pgroup(name, targets=0, members=1, lock="ratcheted", days=None):
    return {
        "name": name,
        "target_count": targets,
        "volume_count": members,
        "retention_lock": lock,
        "source_retention": {"all_for_sec": 86_400, "per_day": 4, "days": days},
    }


def posture(events, arr, state=None, args=None):
    out = events.poll_protection(arr, state if state is not None else {}, args or {})
    (event,) = [
        e["purefa_protection_posture"] for e in out if "purefa_protection_posture" in e
    ]
    return event


def findings(events, arr, state=None, args=None):
    """The finding events of one protection poll, by finding."""
    out = events.poll_protection(arr, state if state is not None else {}, args or {})
    return {
        e["purefa_protection_finding"]["finding"]: e["purefa_protection_finding"]
        for e in out
        if "purefa_protection_finding" in e
    }


def test_protection_signal_is_registered(events):
    assert "protection" in events.SIGNALS
    assert events.POLLERS["protection"] is events.poll_protection
    doc = yaml.safe_load(events.DOCUMENTATION)
    assert "protection" in doc["options"]["signals"]["choices"]
    assert "protection" in doc["options"]["signals"]["default"]
    assert doc["options"]["protection_interval"]["type"] == "int"
    assert doc["options"]["protection_min_retention_days"]["default"] == 0


def test_protection_posture_classifies_volumes_by_group_connection_and_pod(events):
    """A volume is protected as a direct member, through a connected host
    that is a member, or through a host group that is a member; a volume in
    a replicated pod is protected by the link; a stretched-only pod is not
    protection; protocol endpoints and remote groups' members do not count."""
    client = FakeClient(
        volumes=[
            volume("v-direct"),
            volume("v-host"),
            volume("v-hgroup"),
            volume("v-none"),
            volume("repl::v", pod="repl"),
            volume("repl::w", pod="repl"),
            volume("stretch::v", pod="stretch"),
            volume("pe-1", subtype="protocol_endpoint"),
        ],
        pgroups=[pgroup("pg-remote", targets=1, members=2), pgroup("pg-local")],
        pg_members=[
            ("pg-remote", "volume", "v-direct"),
            ("pg-remote", "host", "h-member"),
            ("pg-local", "hgroup", "hg-member"),
            ("pg-local", "volume", "repl::w"),  # replicated as well: not local only
            (
                "array-b:pg-far",
                "volume",
                "v-none",
            ),  # a remote group: not protection here
        ],
        connections=[
            ("v-host", "h-member", None),
            ("v-hgroup", "h-in-group", "hg-member"),
            ("v-none", "h-plain", None),
        ],
        pods=[
            {
                "name": "repl",
                "array_count": 1,
                "link_source_count": 1,
                "link_target_count": 0,
            },
            {
                "name": "stretch",
                "array_count": 2,
                "link_source_count": 0,
                "link_target_count": 0,
            },
            {
                "name": "both",
                "array_count": 2,
                "link_source_count": 0,
                "link_target_count": 1,
            },
            {
                "name": "gone",
                "array_count": 1,
                "link_source_count": 1,
                "destroyed": True,
            },
        ],
    )
    p = posture(events, FakeArray(client))
    assert p["array"] == "array-a" and p["maintenance_active"] is False
    assert p["volumes_total"] == 7  # the protocol endpoint is not a volume to protect
    assert p["unprotected"] == ["stretch::v", "v-none"]
    assert p["unprotected_count"] == 2
    assert p["unprotected_csv"] == "stretch::v,v-none"
    assert p["local_only"] == ["v-hgroup"] and p["local_only_count"] == 1
    assert p["pods_replicated"] == ["both", "repl"]
    assert p["pods_stretched"] == ["both", "stretch"]
    assert p["groups_total"] == 2
    assert p["members_removed_count"] == 0 and p["members_added_count"] == 0
    assert next(kw for n, kw in client.calls if n == "get_volumes") == {
        "filter": "destroyed='false'"
    }
    listing = next(kw for n, kw in client.calls if n == "get_protection_groups")
    assert "is_local='true'" in listing["filter"]
    assert all(
        any(n == call for n, _ in client.calls)
        for call in (
            "get_protection_groups_volumes",
            "get_protection_groups_hosts",
            "get_protection_groups_host_groups",
            "get_connections",
            "get_pods",
        )
    )


def test_protection_posture_caps_the_name_lists_but_not_the_counts(events):
    client = FakeClient(volumes=[volume(f"v-{i:02d}") for i in range(25)])
    p = posture(events, FakeArray(client))
    assert p["unprotected_count"] == 25 and p["volumes_total"] == 25
    assert len(p["unprotected"]) == events.POSTURE_NAMES
    assert p["unprotected"][0] == "v-00"
    assert p["unprotected_csv"].count(",") == events.POSTURE_NAMES - 1
    # no host or host group is a member: the connections table is not read
    assert not any(n == "get_connections" for n, _ in client.calls)


def test_protection_findings_are_one_event_each(events):
    """Beside the per-array summary the poll emits one purefa_protection_finding
    per finding present, carrying the posture fields plus `finding`, so a
    rulebook that fires one rule per event still notifies every finding."""
    client = FakeClient(
        volumes=[volume("v-01"), volume("v-02"), volume("v-03")],
        pgroups=[pgroup("pg-open", members=1, lock="unlocked", days=3)],
        pg_members=[("pg-open", "volume", "v-03")],
    )
    state = {}
    found = findings(
        events, FakeArray(client), state, {"protection_min_retention_days": 7}
    )
    assert set(found) == {"unprotected", "local_only", "unlocked", "short_retention"}
    assert found["unprotected"]["unprotected_count"] == 2
    assert found["unprotected"]["finding"] == "unprotected"
    assert found["short_retention"]["groups_short_retention"] == ["pg-open"]
    assert found["unlocked"]["groups_total"] == 1  # the posture fields ride along
    # the member leaves: one more finding on the next poll, the others unchanged
    client.pg_members.clear()
    found = findings(
        events, FakeArray(client), state, {"protection_min_retention_days": 7}
    )
    assert "members_removed" in found
    assert found["members_removed"]["members_removed"] == ["pg-open:v-03"]
    assert found["unprotected"]["unprotected_count"] == 3
    assert "local_only" not in found  # nothing is protected by a group any more


def test_protection_posture_flags_unlocked_and_short_retention_groups(events):
    """SafeMode is a ratcheted retention lock; a group with members and any
    other lock is unlocked, an empty one is not worth a page. Retention is
    checked only when a minimum is set, against the days kept."""
    client = FakeClient(
        pgroups=[
            pgroup("pg-safe", members=2, lock="ratcheted", days=7),
            pgroup("pg-open", members=1, lock="unlocked", days=3),
            pgroup("pg-empty", members=0, lock="unlocked", days=1),
            {"name": "pg-bare", "volume_count": 1},  # no lock or retention reported
        ]
    )
    p = posture(events, FakeArray(client))
    assert p["groups_unlocked"] == ["pg-bare", "pg-open"]
    assert p["groups_unlocked_count"] == 2
    assert p["groups_short_retention"] == [] and p["groups_short_retention_count"] == 0
    p = posture(events, FakeArray(client), args={"protection_min_retention_days": 7})
    assert p["groups_short_retention"] == ["pg-empty", "pg-open"]
    assert p["groups_short_retention_count"] == 2
    assert p["groups_total"] == 4


def test_protection_posture_reports_members_that_left_or_joined(events):
    """Membership drift is read against the previous poll, so the first poll
    reports nothing; hosts and host groups are told apart from volumes."""
    client = FakeClient(
        pgroups=[pgroup("pg-a", members=3)],
        pg_members=[
            ("pg-a", "volume", "v1"),
            ("pg-a", "host", "h1"),
            ("pg-a", "hgroup", "hg1"),
        ],
    )
    arr = FakeArray(client)
    state = {}
    first = posture(events, arr, state)
    assert first["members_removed_count"] == 0 and first["members_removed"] == []
    assert first["members_added_count"] == 0 and first["members_added"] == []
    assert state["protection"]["array-a"]["members"] == {
        "pg-a:v1",
        "pg-a:host/h1",
        "pg-a:hgroup/hg1",
    }
    # the connections are read for the member host and host group only
    assert ("get_connections", {"host_names": ["h1"]}) in client.calls
    assert ("get_connections", {"host_group_names": ["hg1"]}) in client.calls
    client.pg_members = [("pg-a", "volume", "v2"), ("pg-a", "hgroup", "hg1")]
    second = posture(events, arr, state)
    assert second["members_removed"] == ["pg-a:host/h1", "pg-a:v1"]
    assert second["members_removed_count"] == 2
    assert second["members_added"] == ["pg-a:v2"] and second["members_added_count"] == 1
    third = posture(events, arr, state)
    assert third["members_removed_count"] == 0 and third["members_added_count"] == 0
    # the state is per array
    other = posture(events, FakeArray(client, "array-b"), state)
    assert other["members_removed_count"] == 0
    assert set(state["protection"]) == {"array-a", "array-b"}


# --- host connectivity --------------------------------------------------------
def host(name, connections, status, details=None, group=None):
    return {
        "name": name,
        "connection_count": connections,
        "port_connectivity": {"status": status, "details": details},
        "host_group": {"name": group} if group else None,
        "personality": "linux",
    }


def test_health_reports_degraded_hosts_with_volumes_and_their_recovery(events):
    """A host with volumes whose ports are not all healthy is an event each
    poll; a host without volumes is not; when the paths are back (or the
    host is gone or has no volumes left) one recovered event follows and
    then nothing."""
    client = FakeClient(
        hosts=[
            host("h-lost", 2, "unhealthy", "Uneven", group="hg-db"),
            host("h-idle", 0, "critical"),  # a volume-less host reads critical
            host("h-ok", 4, "healthy"),
        ]
    )
    arr = FakeArray(client)
    state = {}

    def poll():
        out = events.poll_health(arr, state, {})
        health = next(e["purefa_health"] for e in out if "purefa_health" in e)
        hosts = [
            e["purefa_host_connectivity"]
            for e in out
            if "purefa_host_connectivity" in e
        ]
        return health, hosts

    health, hosts = poll()
    assert (
        health["hosts_degraded_count"] == 1 and health["hosts_degraded_csv"] == "h-lost"
    )
    assert hosts == [
        {
            "array": "array-a",
            "maintenance_active": False,
            "host": "h-lost",
            "status": "unhealthy",
            "details": "Uneven",
            "connection_count": 2,
            "host_group": "hg-db",
            "personality": "linux",
            "recovered": False,
        }
    ]
    assert state["health"]["array-a"]["host_paths"] == {"h-lost": "unhealthy"}
    # still degraded: reported again (the rulebook throttles), no recovery yet
    health, hosts = poll()
    assert [h["recovered"] for h in hosts] == [False]
    # the paths are back: one recovered event, then silence
    client.hosts[0] = host("h-lost", 2, "healthy", group="hg-db")
    health, hosts = poll()
    assert health["hosts_degraded_count"] == 0 and health["hosts_degraded_csv"] == ""
    (recovered,) = hosts
    assert recovered["host"] == "h-lost" and recovered["recovered"] is True
    assert recovered["status"] == "healthy" and recovered["details"] is None
    assert recovered["connection_count"] == 2 and recovered["host_group"] == "hg-db"
    assert state["health"]["array-a"]["host_paths"] == {}
    health, hosts = poll()
    assert hosts == []
    # a degraded host that is deleted counts as recovered as well
    client.hosts.append(host("h-gone", 1, "critical", "Single Controller"))
    health, hosts = poll()
    assert health["hosts_degraded_csv"] == "h-gone" and len(hosts) == 1
    assert (
        hosts[0]["status"] == "critical" and hosts[0]["details"] == "Single Controller"
    )
    client.hosts.pop()
    health, hosts = poll()
    (recovered,) = hosts
    assert recovered["host"] == "h-gone" and recovered["recovered"] is True
    assert recovered["status"] == "healthy" and recovered["connection_count"] == 0
    assert recovered["host_group"] is None and recovered["personality"] is None
    # a degraded host that loses its last volume leaves the set too; the
    # recovered record carries the status the array still reports for it
    client.hosts[0] = host("h-lost", 2, "unhealthy", "Uneven", group="hg-db")
    health, hosts = poll()
    assert health["hosts_degraded_csv"] == "h-lost" and len(hosts) == 1
    client.hosts[0] = host("h-lost", 0, "critical", group="hg-db")
    health, hosts = poll()
    (recovered,) = hosts
    assert recovered["host"] == "h-lost" and recovered["recovered"] is True
    assert recovered["status"] == "critical" and recovered["connection_count"] == 0
    assert state["health"]["array-a"]["host_paths"] == {}


def test_health_without_port_connectivity_pages_nobody(events):
    client = FakeClient(hosts=[{"name": "h-old", "connection_count": 3}])
    out = events.poll_health(FakeArray(client), {}, {})
    assert not any("purefa_host_connectivity" in e for e in out)
    health = next(e["purefa_health"] for e in out if "purefa_health" in e)
    assert health["hosts_degraded_count"] == 0


# --- certificates, KMIP and alert watchers (the config signal) ----------------
def test_config_emits_a_certificate_event_with_whole_days_left(events):
    client = FakeClient(
        certificates=[
            {
                "name": "management",
                "status": "self-signed",
                "certificate_type": "array",
                "issued_to": "array-a",
                "common_name": "array-a",
                "valid_to": NOW_MS + 10 * events.DAY_MS + HOUR_MS,
            },
            {
                "name": "expired",
                "status": "imported",
                "certificate_type": "external",
                "issued_to": "directory",
                "common_name": "directory.example.net",
                "valid_to": NOW_MS - 2 * events.DAY_MS - HOUR_MS,
            },
            {"name": "no-dates", "status": "imported", "certificate_type": "external"},
        ]
    )
    out = events.poll_config(FakeArray(client), {}, {})
    assert next(iter(out[0])) == "purefa_config"
    certs = {
        e["purefa_certificate"]["name"]: e["purefa_certificate"]
        for e in out
        if "purefa_certificate" in e
    }
    assert set(certs) == {"management", "expired", "no-dates"}
    assert certs["management"]["days_left"] == 10
    # two days and an hour ago, floored: three days over
    assert certs["expired"] == {
        "array": "array-a",
        "name": "expired",
        "status": "imported",
        "certificate_type": "external",
        "issued_to": "directory",
        "common_name": "directory.example.net",
        "valid_to": NOW_MS - 2 * events.DAY_MS - HOUR_MS,
        "days_left": -3,
    }
    assert "days_left" not in certs["no-dates"]
    assert certs["no-dates"]["valid_to"] is None
    assert certs["no-dates"]["issued_to"] is None


def test_config_tests_each_kmip_server_and_survives_a_failed_test_call(events):
    client = FakeClient(
        kmip=[
            {"name": "kmip-good", "uris": ["kmip-good.example.net:5696"]},
            {"name": "kmip-bad", "uris": ["kmip-bad.example.net:5696"]},
            {"name": "kmip-untested", "uris": []},
        ],
        kmip_tests={
            "kmip-good": [
                {"success": True, "destination": "kmip-good.example.net:5696"}
            ],
            "kmip-bad": [
                {
                    "success": True,
                    "destination": "kmip-bad.example.net:5696",
                    "description": "resolved",
                },
                {
                    "success": False,
                    "destination": "kmip-bad.example.net:5696",
                    "description": "connection refused",
                },
            ],
            "kmip-untested": FakeError("test not available"),
        },
    )
    out = events.poll_config(FakeArray(client), {}, {})
    kmip = {
        e["purefa_kmip"]["name"]: e["purefa_kmip"] for e in out if "purefa_kmip" in e
    }
    assert kmip["kmip-good"] == {
        "array": "array-a",
        "name": "kmip-good",
        "uris": ["kmip-good.example.net:5696"],
        "tested": True,
        "ok": True,
        "failures": [],
    }
    assert kmip["kmip-bad"]["tested"] is True and kmip["kmip-bad"]["ok"] is False
    assert kmip["kmip-bad"]["failures"] == [
        "kmip-bad.example.net:5696: connection refused"
    ]
    assert kmip["kmip-untested"] == {
        "array": "array-a",
        "name": "kmip-untested",
        "uris": [],
        "tested": False,
        "ok": None,
        "failures": [],
    }
    assert [kw for n, kw in client.calls if n == "get_kmip_test"] == [
        {"names": ["kmip-good"]},
        {"names": ["kmip-bad"]},
        {"names": ["kmip-untested"]},
    ]
    # no server configured: no event
    out = events.poll_config(FakeArray(FakeClient()), {}, {})
    assert [next(iter(e)) for e in out] == ["purefa_config"]


def test_config_carries_alert_watcher_detail_and_counts(events):
    client = FakeClient(
        watchers=[
            {
                "name": "ops@example.com",
                "enabled": True,
                "minimum_notification_severity": "warning",
            },
            {
                "name": "audit@example.com",
                "enabled": False,
                "minimum_notification_severity": "critical",
            },
            {"name": "noc@example.com", "enabled": True},  # before the severity floor
        ]
    )
    out = events.poll_config(FakeArray(client), {}, {})
    cfg = out[0]["purefa_config"]
    assert cfg["alert_watchers"] == [
        {
            "name": "audit@example.com",
            "enabled": False,
            "minimum_notification_severity": "critical",
        },
        {
            "name": "noc@example.com",
            "enabled": True,
            "minimum_notification_severity": None,
        },
        {
            "name": "ops@example.com",
            "enabled": True,
            "minimum_notification_severity": "warning",
        },
    ]
    assert (
        cfg["alert_watchers_csv"] == "audit@example.com,noc@example.com,ops@example.com"
    )
    assert cfg["alert_watcher_count"] == 3
    assert cfg["alert_watchers_enabled_count"] == 2
    assert cfg["alert_watchers_enabled"] == ["ops@example.com", "noc@example.com"]
    assert cfg["alert_watchers_enabled_csv"] == "noc@example.com,ops@example.com"
    # no watcher at all
    cfg = events.poll_config(FakeArray(FakeClient()), {}, {})[0]["purefa_config"]
    assert cfg["alert_watcher_count"] == 0 and cfg["alert_watchers_enabled_count"] == 0
    assert cfg["alert_watchers"] == [] and cfg["alert_watchers_csv"] == ""
