# Copyright 2026 Everpure, Inc.
# SPDX-License-Identifier: Apache-2.0
"""tools/activation_audit.py renders the extra vars the seed would, compares
them with every FlashArray activation, flags placeholders and disabled
activations, and recreates only what drifted; the keys only a standalone
rulebook reads stay out of both. Every name here is an example
(no lab host or person)."""

import importlib.util
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
TOOL = ROOT / "tools" / "activation_audit.py"
RESTART_TOOL = ROOT / "tools" / "activation_restart.py"
SEED = ROOT / "aap" / "seed.yml"
SEED_TASK = "Credentials and extra vars every activation carries"
ANSIBLE_PLAYBOOK = shutil.which("ansible-playbook")


@pytest.fixture(scope="module")
def audit():
    spec = importlib.util.spec_from_file_location("activation_audit", TOOL)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def restart_tool():
    """tools/activation_restart.py imports activation_audit from its own
    directory; both modules share one `time`, which the tests patch."""
    spec = importlib.util.spec_from_file_location("activation_restart", RESTART_TOOL)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


EXAMPLE = {
    "purefa_arrays": [{"name": "array-a"}],
    "config_arrays": [{"name": "array-a"}],
    "alerts_interval": 30,
    "capacity_risk_pct": 85,
    "orchestrator_enabled": False,
    "orchestrator_url": "https://orchestrator.example.com",
    "baseline_dns_domain": "example.com",
}
SITE = {
    "purefa_arrays": [{"name": "a"}, {"name": "b"}],
    "alerts_interval": 60,
    "orchestrator_enabled": True,
    "orchestrator_url": "https://ao.site:18000",
    "baseline_dns_domain": "site.example",
}


def test_expected_vars_follow_the_seed_recipe(audit):
    got = audit.expected_extra_vars(
        EXAMPLE, SITE, "FlashArray", orchestrator_attached=False
    )
    assert "purefa_arrays" not in got and "config_arrays" not in got
    assert got["alerts_interval"] == 60  # the site file wins
    assert got["capacity_risk_pct"] == 85  # a key the site lacks keeps its default
    assert got["orchestrator_url"] == "https://ao.site:18000"
    assert got["aap_organization"] == "FlashArray"
    attached = audit.expected_extra_vars(
        EXAMPLE, SITE, "FlashArray", orchestrator_attached=True
    )
    assert "orchestrator_url" not in attached  # the credential injects it


def test_placeholders_count_only_where_they_would_act(audit):
    live = dict(EXAMPLE, orchestrator_enabled=True)
    found = dict(audit.placeholders(live))
    assert "orchestrator_url" in found and "baseline_dns_domain" in found
    # the orchestrator URL is harmless while the route is off
    assert "orchestrator_url" not in dict(audit.placeholders(EXAMPLE))
    # a site that means example.com says so
    assert "baseline_dns_domain" not in dict(
        audit.placeholders(live, allow=["baseline_dns_domain"])
    )
    assert audit.placeholders({"dns": "192.0.2.53,192.0.2.54"}) == [
        ("dns", "192.0.2.53,192.0.2.54")
    ]
    assert audit.placeholders({"url": "https://ao.site:18000", "n": 5}) == []


def test_audit_names_every_difference_and_drift_is_vars_only(audit):
    expected = audit.expected_extra_vars(EXAMPLE, SITE, "FlashArray", False)
    live = dict(expected)
    live["alerts_interval"] = 30
    live["orchestrator_url"] = "https://orchestrator.example.com"
    del live["capacity_risk_pct"]
    live["stale_key"] = 1
    detail = {
        "extra_var": yaml.safe_dump(live),
        "is_enabled": False,
        "status": "stopped",
    }
    problems = audit.audit_activation(detail, expected)
    joined = "\n".join(problems)
    assert "missing capacity_risk_pct" in joined
    assert "extra stale_key" in joined
    assert "alerts_interval is 30, expected 60" in joined
    assert "orchestrator_url is" in joined and "placeholder orchestrator_url" in joined
    assert "disabled" in problems and "status stopped" in problems
    assert audit.has_drift(detail, expected) is True
    # disabled or stopped alone is reported but is not drift, so --recreate leaves it
    quiet = {
        "extra_var": yaml.safe_dump(expected),
        "is_enabled": False,
        "status": "stopped",
    }
    assert audit.audit_activation(quiet, expected) == ["disabled", "status stopped"]
    assert audit.has_drift(quiet, expected) is False
    clean = {
        "extra_var": yaml.safe_dump(expected),
        "is_enabled": True,
        "status": "running",
    }
    assert audit.audit_activation(clean, expected) == []


# --- a tiny EDA controller -------------------------------------------------
def test_standalone_only_keys_stay_out_of_an_activation(audit):
    example = dict(EXAMPLE, explain_interval_s=300, webhook_port=5000)
    site = dict(SITE, webhook_port=5010)
    expected = audit.expected_extra_vars(example, site, "FlashArray", False)
    assert "explain_interval_s" not in expected and "webhook_port" not in expected
    assert expected["alerts_interval"] == 60
    # an activation created with such keys is neither drifted nor reported,
    # whatever their values
    live = dict(
        expected,
        explain_interval_s=60,
        webhook_port=5000,
        dr_drills=[{"target_array": "array-b.example.com"}],
    )
    detail = {
        "extra_var": yaml.safe_dump(live),
        "is_enabled": True,
        "status": "running",
    }
    assert audit.audit_activation(detail, expected) == []
    assert audit.has_drift(detail, expected) is False
    # every other extra key still counts
    detail["extra_var"] = yaml.safe_dump(dict(live, stale_key=1))
    assert audit.audit_activation(detail, expected) == ["extra stale_key"]
    assert audit.has_drift(detail, expected) is True


def _named(key, text):
    """True when the text names the key as a whole word."""
    pattern = "(?<![A-Za-z0-9_])" + re.escape(key) + "(?![A-Za-z0-9_])"
    return re.search(pattern, text) is not None


class _Loader(yaml.SafeLoader):
    """SafeLoader that accepts Ansible's !unsafe tag."""


_Loader.add_constructor("!unsafe", lambda loader, node: loader.construct_scalar(node))


def _seed_task(name):
    """The seed's task of that name, wherever a block nests it."""

    def walk(tasks):
        for task in tasks or []:
            if task.get("name") == name:
                return task
            for nested in ("block", "rescue", "always"):
                found = walk(task.get(nested))
                if found:
                    return found
        return None

    for play in yaml.load(SEED.read_text(), Loader=_Loader):
        found = walk(play.get("tasks"))
        if found:
            return found
    raise AssertionError(f"aap/seed.yml has no task named {name!r}")


def test_standalone_only_list_is_what_no_platform_rulebook_names(audit):
    rulebooks = ROOT / "extensions" / "eda" / "rulebooks"
    platform = "\n".join(
        path.read_text() for path in sorted((rulebooks / "platform").glob("*.yml"))
    )
    standalone = "\n".join(path.read_text() for path in sorted(rulebooks.glob("*.yml")))
    example = yaml.safe_load((ROOT / "vars" / "example.yml").read_text())
    unnamed = sorted(key for key in example if not _named(key, platform))
    # a key of vars/example.yml that no platform rulebook names belongs on
    # STANDALONE_ONLY (and on the seed's standalone_only_keys): left off, it
    # reaches every activation's extra vars and a release that adds it fails
    # the nightly definitions check until the activations are recreated
    assert sorted(audit.STANDALONE_ONLY) == unnamed
    assert len(set(audit.STANDALONE_ONLY)) == len(audit.STANDALONE_ONLY)
    for key in audit.STANDALONE_ONLY:
        assert _named(key, standalone), f"{key} is in no standalone rulebook either"


def test_the_seed_leaves_out_the_keys_the_audit_leaves_out(audit):
    task = _seed_task(SEED_TASK)
    assert task["vars"]["standalone_only_keys"] == list(audit.STANDALONE_ONLY)
    facts = task["ansible.builtin.set_fact"]
    assert "+ standalone_only_keys" in facts["activation_extra_vars"]
    # the definitions check template takes the whole site vars and the audit
    # leaves the keys out itself
    assert "standalone_only_keys" not in facts["activation_site_vars"]


@pytest.mark.skipif(ANSIBLE_PLAYBOOK is None, reason="ansible-playbook is not on PATH")
@pytest.mark.parametrize("seeded", [False, True])
def test_the_seed_renders_the_extra_vars_the_audit_expects(audit, tmp_path, seeded):
    task = _seed_task(SEED_TASK)
    site = {
        "alerts_interval": 60,
        "webhook_port": 5010,
        "orchestrator_url": "https://ao.site:18000",
    }
    (tmp_path / "vars").mkdir()
    (tmp_path / "aap").mkdir()
    shutil.copy(ROOT / "vars" / "example.yml", tmp_path / "vars" / "example.yml")
    site_file = tmp_path / "site.yml"
    site_file.write_text(yaml.safe_dump(site))
    rendered = tmp_path / "rendered.yml"
    play = {
        "hosts": "localhost",
        "connection": "local",
        "gather_facts": False,
        "vars": {
            "aap_eda_vars_file": str(site_file),
            "aap_organization": "FlashArray",
            "orchestrator_seeded": seeded,
            "fleet_credential_name": "fleet",
            "platform_credential_name": "platform",
            "orchestrator_credential_name": "orchestrator",
        },
        "tasks": [
            {
                "name": task["name"],
                "vars": task["vars"],
                "ansible.builtin.set_fact": task["ansible.builtin.set_fact"],
            },
            {
                "name": "Write the extra vars",
                "ansible.builtin.copy": {
                    "dest": str(rendered),
                    "content": "{{ activation_extra_vars }}",
                },
            },
        ],
    }
    playbook = tmp_path / "aap" / "render.yml"
    playbook.write_text(yaml.safe_dump([play], sort_keys=False))
    env = dict(os.environ)
    env.pop("ANSIBLE_CONFIG", None)
    env.update(
        {
            "ANSIBLE_LOCALHOST_WARNING": "False",
            "ANSIBLE_NOCOLOR": "1",
            "ANSIBLE_FORCE_COLOR": "0",
            "PYTHONWARNINGS": "ignore",
        }
    )
    proc = subprocess.run(
        [ANSIBLE_PLAYBOOK, "-i", "localhost,", str(playbook)],
        cwd=str(tmp_path),
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    example = yaml.safe_load((ROOT / "vars" / "example.yml").read_text())
    got = yaml.safe_load(rendered.read_text())
    assert got == audit.expected_extra_vars(example, site, "FlashArray", seeded)
    assert not set(got) & set(audit.STANDALONE_ONLY)
    assert ("orchestrator_url" in got) is (not seeded)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _send(self, code, body):
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _send_empty(self, code):
        self.send_response(code)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _send_truncated(self, code, head=b'{"id": 10'):
        # the connection drops after a few body bytes
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", "500")
        self.end_headers()
        self.wfile.write(head)
        self.close_connection = True

    def _send_raw(self, code, body, ctype):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _body(self):
        length = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(length) or b"{}") if length else {}

    def do_GET(self):
        store = self.server.store
        store.calls.append(("GET", self.path))
        if self.headers.get("Authorization") != "Bearer tok":
            return self._send(401, {"detail": "no"})
        if self.path == "/api/eda/v1/status/":
            if store.status_503:
                store.status_503 -= 1
                return self._send(503, {"detail": "starting"})
            return self._send(200, {"status": "good"})
        if self.path.startswith("/api/eda/v1/activations/?"):
            if store.list_503:
                store.list_503 -= 1
                return self._send(503, {"detail": "gateway"})
            if store.list_403:
                store.list_403 -= 1
                return self._send(403, {"detail": "forbidden"})
            if store.list_drop:
                # the gateway closes the connection without an answer
                store.list_drop -= 1
                self.close_connection = True
                return
            query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            wanted = query.get("name", [None])[0]
            for a in store.activations:
                _tick_death(a)
            rows = [
                {
                    "id": a["id"],
                    "name": a["name"],
                    "status": a.get("status"),
                    "is_enabled": a.get("is_enabled"),
                }
                for a in store.activations
                if wanted is None or wanted.lower() in a["name"].lower()  # icontains
            ]
            # the boot-time race: the worker marks the instance failed a
            # moment after this read showed its pre-boot state
            for a in store.activations:
                if (
                    a["id"] in store.flip_after_list
                    and a.get("status") != store.flip_after_list[a["id"]]
                    and any(r["id"] == a["id"] for r in rows)
                ):
                    a["status"] = store.flip_after_list.pop(a["id"])
                # the worker's late reconciliation: the status changes once
                # the activation has been listed n times
                if any(r["id"] == a["id"] for r in rows):
                    store.list_reads[a["id"]] = store.list_reads.get(a["id"], 0) + 1
                    flip = store.flip_after_reads.get(a["id"])
                    if flip and store.list_reads[a["id"]] >= flip[0]:
                        store.flip_after_reads.pop(a["id"])
                        a["status"] = flip[1]
            return self._send(200, {"results": rows, "next": None})
        for a in store.activations:
            if self.path == f"/api/eda/v1/activations/{a['id']}/":
                _tick_death(a)
                pending = a.get("_pending")
                if pending:
                    outcome, lag = pending
                    if lag > 0:
                        a["_pending"] = (outcome, lag - 1)
                    else:
                        a.pop("_pending")
                        a["status"] = outcome
                        a["restart_count"] = a.get("restart_count", 0) + 1
                        if outcome == "running" and a["id"] in store.restart_then_die:
                            a["_dies_after_reads"] = 1
                        if outcome == "failed":
                            a["status_message"] = (
                                "server rejected WebSocket connection: HTTP 502"
                            )
                if a.get("_starting_polls"):
                    a["_starting_polls"] -= 1
                    if a["_starting_polls"] == 0:
                        a["status"] = "running"
                if store.detail_503:
                    store.detail_503 -= 1
                    return self._send(503, {"detail": "gateway"})
                if a["id"] in store.detail_empty_ids:
                    store.detail_empty_ids.discard(a["id"])
                    return self._send_empty(200)
                return self._send(200, a)
        self._send(404, {"detail": "not found"})

    def do_POST(self):
        store = self.server.store
        store.calls.append(("POST", self.path))
        body = self._body()
        if self.path == "/api/eda/v1/activations/":
            if store.refuse_vars:
                return self._send(
                    400,
                    {
                        "extra_var": [
                            "Key: orchestrator_url already exists in extra vars."
                        ]
                    },
                )
            if store.truncate_400:
                store.truncate_400 -= 1
                return self._send_truncated(400, b'{"name": ["activation')
            if store.answer_503:
                store.answer_503 -= 1
                return self._send(503, {"detail": "gateway"})
            if store.answer_empty:
                store.answer_empty -= 1
                return self._send_empty(201)
            taken = any(a["name"] == body.get("name") for a in store.activations)
            if store.name_held or taken:
                store.name_held = max(0, store.name_held - 1)
                return self._send(
                    400, {"name": ["activation with this name already exists."]}
                )
            store.next_id += 1
            created = dict(body, id=store.next_id, status="running")
            # the controller hands extra_var back re-serialised, keys sorted
            created["extra_var"] = yaml.safe_dump(yaml.safe_load(body["extra_var"]))
            created["eda_credentials"] = [
                {"id": i, "name": f"cred-{i}"} for i in body.get("eda_credentials", [])
            ]
            for key in ("project", "rulebook", "decision_environment", "organization"):
                created[key] = {"id": body.get(key + "_id")}
            store.activations.append(created)
            store.created.append(body)
            if store.ghost_create:
                # the controller carried the create out; the gateway lost the answer
                store.ghost_create -= 1
                return self._send(503, {"detail": "gateway"})
            if store.ghost_empty:
                store.ghost_empty -= 1
                return self._send_empty(201)
            if store.ghost_truncate:
                store.ghost_truncate -= 1
                return self._send_truncated(201)
            if store.ghost_html:
                store.ghost_html -= 1
                return self._send_raw(
                    201, b"<html>Service restarting</html>", "text/html"
                )
            if store.detail_503_after_create:
                store.detail_503 = store.detail_503_after_create
                store.detail_503_after_create = 0
            return self._send(201, created)
        if self.path.endswith("/disable/"):
            aid = int(self.path.rsplit("/", 3)[-3])
            store.disables.append(aid)
            for a in store.activations:
                if a["id"] == aid:
                    a["is_enabled"] = False
                    a["status"] = "stopped"
            return self._send(204, {})
        if self.path.endswith("/enable/"):
            aid = int(self.path.rsplit("/", 3)[-3])
            for a in store.activations:
                if a["id"] == aid:
                    store.restarts.append(aid)
                    if (
                        store.restart_fail_first
                        and aid not in store.restart_failed_once
                    ):
                        store.restart_failed_once.add(aid)
                        outcome = "failed"
                    elif aid in store.restart_never:
                        outcome = "failed"
                    elif (
                        aid in store.restart_never_after_first
                        and store.restarts.count(aid) > 1
                    ):
                        outcome = "failed"
                    else:
                        outcome = "running"
                    # the worker picks the start up a little later: the next
                    # `restart_lag` reads still show the old state and count
                    a["is_enabled"] = True
                    a["_pending"] = (outcome, store.restart_lag)
                    return self._send(204, {})
            return self._send(404, {"detail": "not found"})
        self._send(404, {"detail": "not found"})

    def do_DELETE(self):
        store = self.server.store
        store.calls.append(("DELETE", self.path))
        before = len(store.activations)
        store.activations = [
            a
            for a in store.activations
            if self.path != f"/api/eda/v1/activations/{a['id']}/"
        ]
        if store.list_503_after_delete and len(store.activations) < before:
            store.list_503 = store.list_503_after_delete
            store.list_503_after_delete = 0
        if store.delete_503 and len(store.activations) < before:
            # carried out, but the gateway lost the answer
            store.delete_503 -= 1
            return self._send(503, {"detail": "gateway"})
        self._send(204 if len(store.activations) < before else 404, {})


def _tick_death(a):
    """A restarted activation that dies again: it reads as running for the
    reads counted down here, then as failed at its restart ceiling."""
    if a.get("_dies_after_reads"):
        a["_dies_after_reads"] -= 1
        if a["_dies_after_reads"] == 0:
            a.pop("_dies_after_reads")
            a["status"] = "failed"
            a["status_message"] = (
                "exited with code 143. Has reached the maximum number of restarts"
            )


class Store:
    def __init__(self):
        self.calls = []
        self.activations = []
        self.created = []
        self.next_id = 100
        self.name_held = 0  # creates refused with 'already exists' before one succeeds
        self.ghost_create = 0  # creates carried out but answered 503
        self.answer_503 = 0  # creates answered 503 and not carried out
        self.answer_empty = 0  # creates answered 201 with no body, not carried out
        self.ghost_empty = 0  # creates carried out but answered 201 with no body
        self.ghost_truncate = 0  # creates carried out but the answer cut short
        self.refuse_vars = False  # every create refused 400 over the extra vars
        self.delete_503 = 0  # deletes carried out but answered 503
        self.truncate_400 = 0  # creates refused 400 with the body cut short
        self.ghost_html = 0  # creates carried out but answered with an HTML page
        self.list_503 = 0  # activations lists answered 503
        self.list_403 = 0  # activations lists answered 403 (the gateway under load)
        self.list_drop = 0  # activations lists whose connection is dropped
        self.list_503_after_delete = 0  # ... armed by the next delete
        self.detail_503 = 0  # activation details answered 503
        self.detail_503_after_create = 0  # ... armed by the next create
        self.detail_empty_ids = set()  # details answered 200 with no body, once
        self.status_503 = 0  # /status/ answered 503 (the API still starting)
        self.restarts = []  # ids whose /enable/ was posted (a start by the tool)
        self.disables = []  # ids whose /disable/ was posted
        self.restart_fail_first = False  # a restart leaves the activation failed once
        self.restart_failed_once = set()
        self.restart_never = set()  # ids whose restart never comes up
        self.restart_lag = 0  # reads after a restart that still show the old state
        self.flip_after_list = {}  # id -> status set right after a list read of it
        self.flip_after_reads = {}  # id -> (n, status): the status once listed n times
        self.list_reads = {}  # id -> how many list answers carried it
        self.restart_then_die = (
            set()
        )  # ids whose restart runs, then dies at the next read
        self.restart_never_after_first = (
            set()
        )  # ids whose second and later restarts fail
        self.url = None


@pytest.fixture
def store():
    store = Store()
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    httpd.daemon_threads = True
    httpd.store = store
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    store.url = f"http://127.0.0.1:{httpd.server_address[1]}"
    yield store
    httpd.shutdown()
    httpd.server_close()
    thread.join(timeout=5)


def _activation(aid, name, variables, enabled=True, status="running", credentials=()):
    return {
        "id": aid,
        "name": name,
        "description": "d",
        "extra_var": yaml.safe_dump(variables),
        "is_enabled": enabled,
        "status": status,
        "restart_policy": "on-failure",
        "log_level": "error",
        "eda_credentials": [{"id": i, "name": n} for i, n in credentials],
        "project": {"id": 1},
        "rulebook": {"id": 2},
        "decision_environment": {"id": 3},
        "organization": {"id": 4},
    }


@pytest.fixture
def files(tmp_path):
    example = tmp_path / "example.yml"
    site = tmp_path / "site.yml"
    example.write_text(yaml.safe_dump(EXAMPLE))
    site.write_text(yaml.safe_dump(SITE))
    return ["--example", str(example), "--vars", str(site)]


def test_cli_reports_drift_and_exits_one(audit, store, files, capsys, monkeypatch):
    good = audit.expected_extra_vars(EXAMPLE, SITE, "FlashArray", False)
    stale = dict(good, orchestrator_url="https://orchestrator.example.com")
    store.activations = [
        _activation(7, "FlashArray rulebook - alerts", good),
        _activation(8, "FlashArray rulebook - capacity", stale),
        _activation(9, "Something else", {}),
        # the API's name= filter is a substring match: this one comes back
        # from the alerts query and must be ignored
        _activation(10, "FlashArray rulebook - alerts copy", stale),
    ]
    monkeypatch.setenv("AAP_TOKEN", "tok")
    code = audit.main(["--url", store.url, *files])
    out = capsys.readouterr()
    assert code == 1
    lines = out.out.splitlines()
    assert lines[0] == "FlashArray rulebook - alerts: ok (running)"
    assert lines[1].startswith("FlashArray rulebook - capacity (id 8): ")
    assert "placeholder orchestrator_url" in lines[1]
    assert "Something else" not in out.out
    assert "alerts copy" not in out.out
    assert "2 activation(s), 1 wrong, 8 not created" in out.err
    assert (
        "not created (the seed makes them): FlashArray rulebook - alertmanager"
        in out.err
    )
    assert "tok" not in out.out + out.err
    # a clean fleet exits 0 and the JSON form carries the same report
    store.activations[1] = _activation(8, "FlashArray rulebook - capacity", good)
    code = audit.main(["--url", store.url, *files, "--json"])
    out = capsys.readouterr()
    assert code == 0
    assert [e["problems"] for e in json.loads(out.out)] == [[], []]


def test_recreate_touches_only_the_drifted_and_keeps_the_enabled_flag(
    audit, store, files, capsys, monkeypatch
):
    good = audit.expected_extra_vars(EXAMPLE, SITE, "FlashArray", False)
    stale = dict(good, alerts_interval=30)
    store.activations = [
        _activation(7, "FlashArray rulebook - alerts", good),
        _activation(
            8,
            "FlashArray rulebook - capacity",
            stale,
            enabled=False,
            credentials=[(5, "fleet")],
        ),
        _activation(9, "FlashArray rulebook - health", good, status="stopped"),
    ]
    store.name_held = 1  # the controller still holds the name right after the delete
    monkeypatch.setenv("AAP_TOKEN", "tok")
    monkeypatch.setattr(audit.time, "sleep", lambda s: None)
    code = audit.main(["--url", store.url, *files, "--recreate"])
    out = capsys.readouterr()
    # only the capacity activation drifted; the stopped one is reported, not recreated
    deletes = [c for c in store.calls if c[0] == "DELETE"]
    assert deletes == [("DELETE", "/api/eda/v1/activations/8/")]
    assert len(store.created) == 1
    created = store.created[0]
    assert created["name"] == "FlashArray rulebook - capacity"
    assert created["is_enabled"] is False  # the site's choice survives
    assert created["eda_credentials"] == [5]
    assert created["project_id"] == 1 and created["rulebook_id"] == 2
    assert yaml.safe_load(created["extra_var"]) == good
    assert "deleting FlashArray rulebook - capacity (id 8)" in out.out
    assert "created FlashArray rulebook - capacity as id 101" in out.out
    assert "still holds the name FlashArray rulebook - capacity" in out.out
    # the stopped health activation still counts as wrong
    assert code == 1
    assert "3 activation(s), 1 wrong" in out.err


def test_recreate_all_recreates_what_has_not_drifted(
    audit, store, files, capsys, monkeypatch
):
    good = audit.expected_extra_vars(EXAMPLE, SITE, "FlashArray", False)
    store.activations = [
        _activation(
            7, "FlashArray rulebook - alerts", good, credentials=[(5, "fleet")]
        ),
        _activation(8, "FlashArray rulebook - capacity", good, enabled=False),
    ]
    monkeypatch.setenv("AAP_TOKEN", "tok")
    monkeypatch.setattr(audit.time, "sleep", lambda s: None)
    # nothing drifted, so --recreate alone deletes nothing
    audit.main(["--url", store.url, *files, "--recreate"])
    out = capsys.readouterr()
    assert [c for c in store.calls if c[0] == "DELETE"] == []
    assert "drifted ones recreated" in out.err
    # a rotated credential reaches an activation only when it is created again
    audit.main(["--url", store.url, *files, "--recreate", "--all"])
    out = capsys.readouterr()
    assert [c for c in store.calls if c[0] == "DELETE"] == [
        ("DELETE", "/api/eda/v1/activations/7/"),
        ("DELETE", "/api/eda/v1/activations/8/"),
    ]
    assert [c["name"] for c in store.created] == [
        "FlashArray rulebook - alerts",
        "FlashArray rulebook - capacity",
    ]
    assert store.created[0]["eda_credentials"] == [5]
    assert store.created[0]["is_enabled"] is True
    assert store.created[1]["is_enabled"] is False  # the site's choice survives
    for created in store.created:
        assert yaml.safe_load(created["extra_var"]) == good
    assert "all recreated" in out.err


def test_recreate_all_keeps_the_placeholder_guard(
    audit, store, tmp_path, capsys, monkeypatch
):
    broken_site = dict(SITE, baseline_dns_domain="example.com")
    example = tmp_path / "example.yml"
    site = tmp_path / "site.yml"
    example.write_text(yaml.safe_dump(EXAMPLE))
    site.write_text(yaml.safe_dump(broken_site))
    expected = audit.expected_extra_vars(EXAMPLE, broken_site, "FlashArray", False)
    store.activations = [_activation(7, "FlashArray rulebook - alerts", expected)]
    monkeypatch.setenv("AAP_TOKEN", "tok")
    monkeypatch.setattr(audit.time, "sleep", lambda s: None)
    code = audit.main(
        [
            "--url",
            store.url,
            "--example",
            str(example),
            "--vars",
            str(site),
            "--recreate",
            "--all",
        ]
    )
    capsys.readouterr()
    assert code == 1
    assert [c for c in store.calls if c[0] == "DELETE"] == []
    assert store.created == []


def test_all_needs_recreate(audit, store, files, capsys, monkeypatch):
    monkeypatch.setenv("AAP_TOKEN", "tok")
    with pytest.raises(SystemExit) as stopped:
        audit.main(["--url", store.url, *files, "--all"])
    assert stopped.value.code == 2
    assert "--all needs --recreate" in capsys.readouterr().err
    assert store.calls == []


def test_list_rides_out_a_long_gateway_outage(audit, store, files, capsys, monkeypatch):
    """The gateway answers 5xx and 403 for minutes while the platform is busy
    and sometimes drops the connection; a read is retried for two minutes
    rather than the handful of seconds a nightly check cannot afford to
    fail on."""
    good = audit.expected_extra_vars(EXAMPLE, SITE, "FlashArray", False)
    store.activations = [_activation(7, "FlashArray rulebook - alerts", good)]
    store.list_503 = 9
    store.list_403 = 3
    store.list_drop = 2
    monkeypatch.setenv("AAP_TOKEN", "tok")
    monkeypatch.setattr(audit.time, "sleep", lambda s: None)
    code = audit.main(["--url", store.url, *files])
    out = capsys.readouterr()
    assert code == 0
    assert "1 activation(s), 0 wrong" in out.err
    lists = [c for c in store.calls if c[0] == "GET" and "activations/?" in c[1]]
    names = len(audit.expected_names(audit.RULEBOOKS_DIR))
    assert len(lists) == 14 + names  # 14 transient answers, then one read per name
    assert all("?name=FlashArray" in c[1] for c in lists)


def test_list_gives_up_after_the_retry_budget(audit, store, files, capsys, monkeypatch):
    good = audit.expected_extra_vars(EXAMPLE, SITE, "FlashArray", False)
    store.activations = [_activation(7, "FlashArray rulebook - alerts", good)]
    store.list_503 = 1000
    monkeypatch.setenv("AAP_TOKEN", "tok")
    monkeypatch.setattr(audit.time, "sleep", lambda s: None)
    code = audit.main(["--url", store.url, *files])
    out = capsys.readouterr()
    assert code == 1
    assert "HTTP 503" in out.err
    lists = [c for c in store.calls if c[0] == "GET" and "activations/?" in c[1]]
    assert len(lists) == audit.RETRY_ATTEMPTS


def test_retry_minutes_sets_the_budget(audit, store, files, capsys, monkeypatch):
    """The nightly check passes a longer budget than the default two minutes,
    because another job's load can keep the gateway down for longer."""
    good = audit.expected_extra_vars(EXAMPLE, SITE, "FlashArray", False)
    store.activations = [_activation(7, "FlashArray rulebook - alerts", good)]
    store.list_503 = 1000
    monkeypatch.setenv("AAP_TOKEN", "tok")
    monkeypatch.setattr(audit.time, "sleep", lambda s: None)
    code = audit.main(["--url", store.url, *files, "--retry-minutes", "1"])
    assert code == 1
    lists = [c for c in store.calls if c[0] == "GET" and "activations/?" in c[1]]
    assert len(lists) == round(60 / audit.RETRY_PAUSE_SECONDS)


def test_recreate_enable_creates_the_new_activation_enabled(
    audit, store, files, capsys, monkeypatch
):
    """After another project's sweep disabled the activations, --recreate
    alone would faithfully recreate them disabled; --enable says the new one
    runs."""
    good = audit.expected_extra_vars(EXAMPLE, SITE, "FlashArray", False)
    store.activations = [
        _activation(
            8,
            "FlashArray rulebook - capacity",
            dict(good, alerts_interval=30),
            enabled=False,
        ),
    ]
    monkeypatch.setenv("AAP_TOKEN", "tok")
    monkeypatch.setattr(audit.time, "sleep", lambda s: None)
    code = audit.main(["--url", store.url, *files, "--recreate", "--enable"])
    assert code == 0
    assert len(store.created) == 1 and store.created[0]["is_enabled"] is True


def _run_recreate(audit, store, files, monkeypatch):
    # a clock that only sleeps move, so every deadline in the tool is reached
    # in one pass and a loop that should have stopped fails fast
    clock = {"now": 1000.0}
    monkeypatch.setenv("AAP_TOKEN", "tok")
    monkeypatch.setattr(
        audit.time, "sleep", lambda s: clock.update(now=clock["now"] + s)
    )
    monkeypatch.setattr(audit.time, "monotonic", lambda: clock["now"])
    return audit.main(["--url", store.url, *files, "--recreate"])


def _posts(store):
    return [c for c in store.calls if c == ("POST", "/api/eda/v1/activations/")]


def test_recreate_keeps_a_create_that_went_through_behind_a_gateway_error(
    audit, store, files, capsys, monkeypatch
):
    good = audit.expected_extra_vars(EXAMPLE, SITE, "FlashArray", False)
    store.activations = [
        _activation(7, "FlashArray rulebook - alerts", good),
        _activation(
            8, "FlashArray rulebook - capacity", dict(good, alerts_interval=30)
        ),
    ]
    store.ghost_create = 1  # the controller creates it, the gateway answers 503
    code = _run_recreate(audit, store, files, monkeypatch)
    out = capsys.readouterr()
    # one create reached the controller; the retry's "already exists" was it,
    # recognised although the controller hands the vars back in another key order
    assert len(store.created) == 1
    names = [a["name"] for a in store.activations]
    assert names.count("FlashArray rulebook - capacity") == 1
    assert (
        "the create of FlashArray rulebook - capacity had gone through as id 101 "
        "although the gateway answered an error; keeping it"
    ) in out.out
    assert code == 0


def test_recreate_finds_the_create_the_gateway_kept_answering_errors_to(
    audit, store, files, capsys, monkeypatch
):
    good = audit.expected_extra_vars(EXAMPLE, SITE, "FlashArray", False)
    store.activations = [
        _activation(
            8, "FlashArray rulebook - capacity", dict(good, alerts_interval=30)
        ),
    ]
    # the client's attempts but the last are answered 503 and do nothing; the
    # last is carried out and answered 503 as well, so the client gives up
    store.answer_503 = audit.RETRY_ATTEMPTS - 1
    store.ghost_create = 1
    code = _run_recreate(audit, store, files, monkeypatch)
    out = capsys.readouterr()
    assert len(_posts(store)) == audit.RETRY_ATTEMPTS  # then looked up by name
    assert len(store.created) == 1
    assert "had gone through as id 101" in out.out
    assert code == 0


def test_recreate_keeps_a_create_answered_with_an_empty_body(
    audit, store, files, capsys, monkeypatch
):
    good = audit.expected_extra_vars(EXAMPLE, SITE, "FlashArray", False)
    store.activations = [
        _activation(
            8, "FlashArray rulebook - capacity", dict(good, alerts_interval=30)
        ),
    ]
    store.ghost_empty = 1
    code = _run_recreate(audit, store, files, monkeypatch)
    out = capsys.readouterr()
    assert len(_posts(store)) == 1
    assert len(store.created) == 1
    assert "had gone through as id 101" in out.out
    assert code == 0


def test_recreate_keeps_a_create_whose_answer_was_cut_short(
    audit, store, files, capsys, monkeypatch
):
    good = audit.expected_extra_vars(EXAMPLE, SITE, "FlashArray", False)
    store.activations = [
        _activation(
            8, "FlashArray rulebook - capacity", dict(good, alerts_interval=30)
        ),
    ]
    store.ghost_truncate = 1
    code = _run_recreate(audit, store, files, monkeypatch)
    out = capsys.readouterr()
    # a truncated answer is an audit error, not a traceback, and the lookup follows
    assert len(_posts(store)) == 1
    assert "had gone through as id 101" in out.out
    assert code == 0


def test_recreate_looks_an_empty_answer_up_and_tries_again(
    audit, store, files, capsys, monkeypatch
):
    good = audit.expected_extra_vars(EXAMPLE, SITE, "FlashArray", False)
    store.activations = [
        _activation(
            8, "FlashArray rulebook - capacity", dict(good, alerts_interval=30)
        ),
    ]
    store.answer_empty = 1  # nothing was created behind that answer
    code = _run_recreate(audit, store, files, monkeypatch)
    out = capsys.readouterr()
    assert len(_posts(store)) == 2
    assert len(store.created) == 1
    assert "answered 201 with no activation in the body); trying again" in out.out
    assert "created FlashArray rulebook - capacity as id 101" in out.out
    assert code == 0


def test_recreate_stops_at_once_when_the_controller_refuses_the_vars(
    audit, store, files, capsys, monkeypatch
):
    good = audit.expected_extra_vars(EXAMPLE, SITE, "FlashArray", False)
    store.activations = [
        _activation(
            8, "FlashArray rulebook - capacity", dict(good, alerts_interval=30)
        ),
    ]
    store.refuse_vars = True
    code = _run_recreate(audit, store, files, monkeypatch)
    out = capsys.readouterr()
    assert len(_posts(store)) == 1  # "already exists in extra vars" is not the name
    assert store.created == []
    assert "the controller refused the create" in out.out + out.err
    assert "already exists in extra vars" in out.out + out.err
    assert "run aap/seed.yml" in out.out + out.err
    assert code == 1


def test_recreate_survives_a_delete_whose_answer_the_gateway_lost(
    audit, store, files, capsys, monkeypatch
):
    good = audit.expected_extra_vars(EXAMPLE, SITE, "FlashArray", False)
    store.activations = [
        _activation(
            8, "FlashArray rulebook - capacity", dict(good, alerts_interval=30)
        ),
    ]
    store.delete_503 = 1  # the retry of the delete then meets a 404
    code = _run_recreate(audit, store, files, monkeypatch)
    out = capsys.readouterr()
    assert "the delete of FlashArray rulebook - capacity was answered" in out.out
    assert "HTTP 404" in out.out
    assert "created FlashArray rulebook - capacity as id 101" in out.out
    assert code == 0


def test_recreate_keeps_a_create_answered_with_an_html_page(
    audit, store, files, capsys, monkeypatch
):
    good = audit.expected_extra_vars(EXAMPLE, SITE, "FlashArray", False)
    store.activations = [
        _activation(
            8, "FlashArray rulebook - capacity", dict(good, alerts_interval=30)
        ),
    ]
    store.ghost_html = 1
    code = _run_recreate(audit, store, files, monkeypatch)
    out = capsys.readouterr()
    # the non-JSON answer became an audit error (not a traceback) and the
    # lookup that follows found the activation
    assert len(_posts(store)) == 1
    assert "had gone through as id 101" in out.out
    assert code == 0


def test_recreate_treats_a_cut_short_refusal_as_unknown_and_tries_again(
    audit, store, files, capsys, monkeypatch
):
    good = audit.expected_extra_vars(EXAMPLE, SITE, "FlashArray", False)
    store.activations = [
        _activation(
            8, "FlashArray rulebook - capacity", dict(good, alerts_interval=30)
        ),
    ]
    store.truncate_400 = 1  # a 400 whose body (the name conflict?) never arrived
    code = _run_recreate(audit, store, files, monkeypatch)
    out = capsys.readouterr()
    assert "HTTP 400 (body unreadable)); trying again" in out.out
    assert len(_posts(store)) == 2
    assert len(store.created) == 1
    assert code == 0


def test_recreate_waits_out_a_list_error_after_the_delete(
    audit, store, files, capsys, monkeypatch
):
    good = audit.expected_extra_vars(EXAMPLE, SITE, "FlashArray", False)
    store.activations = [
        _activation(
            8, "FlashArray rulebook - capacity", dict(good, alerts_interval=30)
        ),
        _activation(9, "FlashArray rulebook - health", dict(good, alerts_interval=31)),
    ]
    store.list_503_after_delete = (
        audit.RETRY_ATTEMPTS + 2
    )  # one whole read fails, the next read rides out the rest
    code = _run_recreate(audit, store, files, monkeypatch)
    out = capsys.readouterr()
    assert "could not read the activations list" in out.out
    assert "created FlashArray rulebook - capacity as id 101" in out.out
    assert "created FlashArray rulebook - health as id 102" in out.out
    assert code == 0


def test_recreate_says_so_when_the_list_stays_unreadable_after_the_delete(
    audit, store, files, capsys, monkeypatch
):
    good = audit.expected_extra_vars(EXAMPLE, SITE, "FlashArray", False)
    store.activations = [
        _activation(
            8, "FlashArray rulebook - capacity", dict(good, alerts_interval=30)
        ),
    ]
    store.list_503_after_delete = 1000  # outlasts the delete wait
    code = _run_recreate(audit, store, files, monkeypatch)
    out = capsys.readouterr()
    assert store.created == []
    assert "the activations list could not be read for 300 s" in out.err
    assert "still listed" not in out.err
    assert "check whether id 8 is gone, then run aap/seed.yml" in out.err
    assert code == 1


def test_audit_reports_a_bodiless_detail_answer_and_keeps_the_ids_done(
    audit, store, files, capsys, monkeypatch
):
    good = audit.expected_extra_vars(EXAMPLE, SITE, "FlashArray", False)
    store.activations = [
        _activation(
            8, "FlashArray rulebook - capacity", dict(good, alerts_interval=30)
        ),
        _activation(9, "FlashArray rulebook - health", dict(good, alerts_interval=31)),
    ]
    store.detail_empty_ids = {9}
    code = _run_recreate(audit, store, files, monkeypatch)
    out = capsys.readouterr()
    assert "GET /api/eda/v1/activations/9/: the answer is not an object" in out.err
    # the first recreation is still reported, beside the error
    assert "recreated as id 101 (running); was id 8" in out.err
    assert code == 1


def test_recreate_waits_out_a_detail_error_after_the_create(
    audit, store, files, capsys, monkeypatch
):
    good = audit.expected_extra_vars(EXAMPLE, SITE, "FlashArray", False)
    store.activations = [
        _activation(
            8, "FlashArray rulebook - capacity", dict(good, alerts_interval=30)
        ),
        _activation(9, "FlashArray rulebook - health", dict(good, alerts_interval=31)),
    ]
    store.detail_503_after_create = audit.RETRY_ATTEMPTS + 2  # one whole read fails
    code = _run_recreate(audit, store, files, monkeypatch)
    out = capsys.readouterr()
    assert "could not read FlashArray rulebook - capacity (id 101)" in out.out
    assert "recreated as id 101 (running)" in out.out
    assert "recreated as id 102 (running)" in out.out
    assert code == 0


def test_recreate_gives_up_when_the_controller_keeps_the_name(
    audit, store, files, capsys, monkeypatch
):
    good = audit.expected_extra_vars(EXAMPLE, SITE, "FlashArray", False)
    store.activations = [
        _activation(
            8, "FlashArray rulebook - capacity", dict(good, alerts_interval=30)
        ),
    ]
    store.name_held = 50
    monkeypatch.setattr(audit, "NAME_WAIT_SECONDS", 0)
    code = _run_recreate(audit, store, files, monkeypatch)
    out = capsys.readouterr()
    assert store.created == []
    assert "no create went through in 0 s" in out.out + out.err
    assert "already exists" in out.out + out.err  # the last answer is quoted
    assert "run aap/seed.yml" in out.out + out.err
    assert code == 1


def test_recreate_keeps_waiting_when_the_lookup_itself_fails(
    audit, store, files, capsys, monkeypatch
):
    good = audit.expected_extra_vars(EXAMPLE, SITE, "FlashArray", False)
    store.activations = [
        _activation(
            8, "FlashArray rulebook - capacity", dict(good, alerts_interval=30)
        ),
    ]
    store.name_held = 1
    real_get_by_name = audit.Client.get_by_name
    state = {"failed": False}

    def flaky_get_by_name(self, name):
        # the lookup answers 5xx once, right after the create was refused (the
        # fake server has consumed name_held by then)
        if store.name_held == 0 and not state["failed"]:
            state["failed"] = True
            raise audit.AuditError(
                "GET /api/eda/v1/activations/?name=...: gave up after 24 attempts"
            )
        return real_get_by_name(self, name)

    monkeypatch.setattr(audit.Client, "get_by_name", flaky_get_by_name)
    code = _run_recreate(audit, store, files, monkeypatch)
    out = capsys.readouterr()
    assert "could not look FlashArray rulebook - capacity up" in out.out
    assert "created FlashArray rulebook - capacity as id 101" in out.out
    assert code == 0


def test_recreate_leaves_a_same_named_activation_with_other_vars_alone(
    audit, store, files, capsys, monkeypatch
):
    good = audit.expected_extra_vars(EXAMPLE, SITE, "FlashArray", False)
    store.activations = [
        _activation(
            8, "FlashArray rulebook - capacity", dict(good, alerts_interval=30)
        ),
        _activation(
            9, "FlashArray rulebook - capacity", dict(good, alerts_interval=99)
        ),
    ]
    code = _run_recreate(audit, store, files, monkeypatch)
    out = capsys.readouterr()
    assert store.created == []
    assert [a["id"] for a in store.activations] == [9]
    assert (
        "appeared as id 9 with other extra vars; not touching it" in out.out + out.err
    )
    assert code == 1


def test_recreate_refuses_while_the_expected_vars_carry_a_placeholder(
    audit, store, tmp_path, capsys, monkeypatch
):
    broken_site = dict(SITE)
    del broken_site[
        "orchestrator_url"
    ]  # the site file lost the key: the example URL comes through
    example = tmp_path / "example.yml"
    site = tmp_path / "site.yml"
    example.write_text(yaml.safe_dump(EXAMPLE))
    site.write_text(yaml.safe_dump(broken_site))
    expected = audit.expected_extra_vars(EXAMPLE, broken_site, "FlashArray", False)
    live = dict(expected, alerts_interval=30)
    store.activations = [_activation(8, "FlashArray rulebook - capacity", live)]
    monkeypatch.setenv("AAP_TOKEN", "tok")
    monkeypatch.setattr(audit.time, "sleep", lambda s: None)
    code = audit.main(
        [
            "--url",
            store.url,
            "--example",
            str(example),
            "--vars",
            str(site),
            "--recreate",
        ]
    )
    out = capsys.readouterr()
    assert code == 1
    assert [c for c in store.calls if c[0] in ("DELETE", "POST")] == []
    assert "expected vars still carry placeholder orchestrator_url" in out.out


def _restart_env(restart_tool, store, monkeypatch):
    monkeypatch.setenv("AAP_TOKEN", "tok")
    monkeypatch.setattr(restart_tool.time, "sleep", lambda s: None)
    monkeypatch.setattr(sys.modules["activation_audit"].time, "sleep", lambda s: None)
    return [
        "--url",
        store.url,
        "--wait-minutes",
        "1",
        "--restart-minutes",
        "1",
        "--watch-minutes",
        "0",
    ]


def test_restart_waits_for_the_api_then_restarts_only_what_is_down(
    restart_tool, store, capsys, monkeypatch
):
    """After a reboot the API is not there yet and some activations stay
    failed at their restart ceiling; the tool waits, then restarts those and
    only those, one at a time."""
    good = {"alerts_interval": 60}
    store.activations = [
        _activation(7, "FlashArray rulebook - alerts", good),
        _activation(8, "FlashArray rulebook - capacity", good, status="failed"),
        _activation(9, "FlashArray rulebook - health", good, status="stopped"),
    ]
    store.status_503 = 3
    code = restart_tool.main(_restart_env(restart_tool, store, monkeypatch))
    out = capsys.readouterr()
    assert code == 0
    assert store.restarts == [8, 9]
    assert "1 running, 2 restarted, 0 failed, 7 not created" in out.err
    # the three 503s were absorbed by the client's own retries inside one read
    assert len([c for c in store.calls if c[1] == "/api/eda/v1/status/"]) == 4


def test_restart_tries_again_when_the_start_meets_the_proxy_too_early(
    restart_tool, store, capsys, monkeypatch
):
    store.activations = [
        _activation(8, "FlashArray rulebook - capacity", {}, status="failed"),
    ]
    store.restart_fail_first = True
    code = restart_tool.main(_restart_env(restart_tool, store, monkeypatch))
    out = capsys.readouterr()
    assert code == 0
    assert store.restarts == [8, 8]
    assert "WebSocket" in out.out
    assert "0 running, 1 restarted, 0 failed" in out.err


def test_restart_is_not_fooled_by_a_stale_read_after_the_post(
    restart_tool, store, capsys, monkeypatch
):
    """Right after the POST the activation can still read as failed with the
    old restart count; the attempt is judged only once the count moves."""
    store.activations = [
        _activation(8, "FlashArray rulebook - capacity", {}, status="failed"),
    ]
    store.activations[0]["restart_count"] = 5
    store.restart_lag = 3
    code = restart_tool.main(_restart_env(restart_tool, store, monkeypatch))
    out = capsys.readouterr()
    assert code == 0
    assert store.restarts == [8]  # one POST, not one per stale read
    assert "0 running, 1 restarted, 0 failed" in out.err


def test_restart_waits_for_an_activation_already_starting(
    restart_tool, store, capsys, monkeypatch
):
    store.activations = [
        _activation(8, "FlashArray rulebook - capacity", {}, status="starting"),
    ]
    store.activations[0]["_starting_polls"] = 2
    code = restart_tool.main(_restart_env(restart_tool, store, monkeypatch))
    out = capsys.readouterr()
    assert code == 0
    assert store.restarts == []  # waited, never posted
    assert "is starting; waiting for it" in out.out
    # it came up without a start from the tool: running, not restarted
    assert "1 running, 0 restarted, 0 failed" in out.err


def test_restart_starts_by_disabling_then_enabling(
    restart_tool, store, capsys, monkeypatch
):
    """The enable of a disabled activation is what gives it its allowance of
    failed starts back; the restart action is never used."""
    store.activations = [
        _activation(8, "FlashArray rulebook - capacity", {}, status="failed"),
    ]
    code = restart_tool.main(_restart_env(restart_tool, store, monkeypatch))
    assert code == 0
    posts = [path for method, path in store.calls if method == "POST"]
    assert posts == [
        "/api/eda/v1/activations/8/disable/",
        "/api/eda/v1/activations/8/enable/",
    ]
    assert store.activations[0]["is_enabled"] is True
    assert "0 running, 1 restarted, 0 failed" in capsys.readouterr().err


def test_restart_leaves_a_disabled_activation_alone(
    restart_tool, store, capsys, monkeypatch
):
    store.activations = [
        _activation(7, "FlashArray rulebook - alerts", {}),
        _activation(
            8, "FlashArray rulebook - capacity", {}, enabled=False, status="stopped"
        ),
    ]
    code = restart_tool.main(_restart_env(restart_tool, store, monkeypatch))
    out = capsys.readouterr()
    assert code == 0
    assert store.restarts == [] and store.disables == []
    assert "disabled, left alone: FlashArray rulebook - capacity" in out.out
    assert "1 running, 0 restarted, 0 failed, 1 disabled" in out.err


def test_reset_cycles_every_enabled_activation_and_only_those(
    restart_tool, store, capsys, monkeypatch
):
    store.activations = [
        _activation(7, "FlashArray rulebook - alerts", {}),
        _activation(8, "FlashArray rulebook - capacity", {}, status="failed"),
        _activation(
            9, "FlashArray rulebook - health", {}, enabled=False, status="stopped"
        ),
    ]
    code = restart_tool.main(
        _restart_env(restart_tool, store, monkeypatch) + ["--reset"]
    )
    out = capsys.readouterr()
    assert code == 0
    assert store.disables == [7, 8] and store.restarts == [7, 8]
    assert [a["status"] for a in store.activations] == ["running", "running", "stopped"]
    assert "2 reset, 0 failed, 1 disabled, 7 not created" in out.err


def test_reset_reports_what_would_not_come_back(
    restart_tool, store, capsys, monkeypatch
):
    store.activations = [
        _activation(8, "FlashArray rulebook - capacity", {}),
    ]
    store.restart_never = {8}
    code = restart_tool.main(
        _restart_env(restart_tool, store, monkeypatch) + ["--reset"]
    )
    out = capsys.readouterr()
    assert code == 1
    assert (
        "0 reset, 1 failed" in out.err and ": FlashArray rulebook - capacity" in out.err
    )


def test_restart_second_pass_catches_what_the_worker_failed_after_the_first_read(
    restart_tool, store, capsys, monkeypatch
):
    """As the API comes up the worker is still marking the instances that did
    not survive the boot failed: an activation read as running a moment
    before is failed a moment later. The second pass restarts it."""
    store.activations = [
        _activation(7, "FlashArray rulebook - alerts", {}, status="failed"),
        _activation(8, "FlashArray rulebook - capacity", {}),  # running, stale
    ]
    store.flip_after_list = {8: "failed"}
    code = restart_tool.main(_restart_env(restart_tool, store, monkeypatch))
    out = capsys.readouterr()
    assert code == 0
    assert sorted(store.restarts) == [7, 8]
    assert "pass 2: 1 activation(s) not running" in out.out
    assert "0 running, 2 restarted, 0 failed" in out.err


def test_restart_single_pass_trusts_the_first_read(
    restart_tool, store, capsys, monkeypatch
):
    store.activations = [_activation(8, "FlashArray rulebook - capacity", {})]
    store.flip_after_list = {8: "failed"}
    code = restart_tool.main(
        _restart_env(restart_tool, store, monkeypatch) + ["--passes", "1"]
    )
    assert code == 0 and store.restarts == []
    assert "1 running, 0 restarted, 0 failed" in capsys.readouterr().err


def test_restart_leaves_alone_what_the_platform_brought_up_before_its_turn(
    restart_tool, store, capsys, monkeypatch
):
    """The pass's reads are minutes old by the time a later activation's turn
    comes; one the platform's own restart logic brought up meanwhile is read
    again and left alone, and counted as running."""
    store.activations = [
        _activation(7, "FlashArray rulebook - alerts", {}, status="failed"),
        _activation(8, "FlashArray rulebook - capacity", {}, status="failed"),
    ]
    store.flip_after_list = {8: "running"}  # comes up right after the pass read it
    code = restart_tool.main(_restart_env(restart_tool, store, monkeypatch))
    out = capsys.readouterr()
    assert code == 0
    assert store.restarts == [7]
    assert "1 running, 1 restarted, 0 failed" in out.err


def test_restart_counts_a_second_pass_failure_once(
    restart_tool, store, capsys, monkeypatch
):
    """Restarted in pass 1, dead again by pass 2 and not restartable: counted
    as failed, not as restarted and failed."""
    store.activations = [
        _activation(8, "FlashArray rulebook - capacity", {}, status="failed"),
    ]
    store.restart_then_die = {8}
    store.restart_never_after_first = {8}
    code = restart_tool.main(
        _restart_env(restart_tool, store, monkeypatch) + ["--attempts", "2"]
    )
    out = capsys.readouterr()
    assert code == 1
    assert store.restarts == [8, 8, 8]  # pass 1 once, pass 2 twice
    # the fake holds one of the ten expected activations, hence "9 not created"
    assert (
        "0 running, 0 restarted, 1 failed, 9 not created: FlashArray rulebook - capacity"
        in out.err
    )


def test_restart_refuses_fewer_than_one_pass_or_attempt(
    restart_tool, store, monkeypatch
):
    store.activations = [_activation(8, "FlashArray rulebook - capacity", {})]
    for flag in ("--passes", "--attempts"):
        with pytest.raises(SystemExit) as exc:
            restart_tool.main(
                _restart_env(restart_tool, store, monkeypatch) + [flag, "0"]
            )
        assert exc.value.code == 2
    assert store.calls == []


def test_restart_pauses_once_the_api_answers(restart_tool, store, monkeypatch):
    """The settle pause comes after the API has answered, once."""
    store.activations = [_activation(8, "FlashArray rulebook - capacity", {})]
    store.status_503 = 2
    argv = _restart_env(restart_tool, store, monkeypatch)
    sleeps = []
    monkeypatch.setattr(restart_tool.time, "sleep", sleeps.append)
    assert restart_tool.main(argv) == 0
    assert sleeps.count(restart_tool.SETTLE_SECONDS) == 1
    assert sleeps.index(restart_tool.SETTLE_SECONDS) >= 2  # after the two 503 waits


def _ticking_clock(restart_tool, monkeypatch):
    """time.monotonic that only sleeps move (one time module serves the tool
    and the audit module); a run still going after four fake hours or ten
    thousand clock reads has not stopped."""
    clock = {"now": 1000.0, "reads": 0}

    def monotonic():
        clock["reads"] += 1
        if clock["now"] > 1000.0 + 4 * 3600 or clock["reads"] > 10_000:
            pytest.fail("the tool never stopped")
        return clock["now"]

    def sleep(seconds):
        clock["now"] += seconds

    for mod in (restart_tool, sys.modules["activation_audit"]):
        monkeypatch.setattr(mod.time, "monotonic", monotonic)
        monkeypatch.setattr(mod.time, "sleep", sleep)
    return clock


def test_restart_keeps_watching_until_the_worker_has_reconciled(
    restart_tool, store, capsys, monkeypatch
):
    """The worker reconciled the stale instances two minutes after the API
    answered on one boot: an activation that read as running for the first
    passes turns failed later, inside the watch window, and is restarted."""
    store.activations = [_activation(8, "FlashArray rulebook - capacity", {})]
    store.flip_after_reads = {
        8: (4, "failed")
    }  # listed running four times, then failed
    argv = _restart_env(restart_tool, store, monkeypatch)
    argv[argv.index("--watch-minutes") + 1] = "3"
    _ticking_clock(restart_tool, monkeypatch)
    code = restart_tool.main(argv)
    out = capsys.readouterr()
    assert code == 0
    assert store.restarts == [8]
    assert "activation(s) not running after the last pass" in out.out
    assert "0 running, 1 restarted, 0 failed" in out.err


def test_restart_without_a_watch_window_trusts_a_clean_first_pass(
    restart_tool, store, capsys, monkeypatch
):
    store.activations = [_activation(8, "FlashArray rulebook - capacity", {})]
    store.flip_after_reads = {8: (4, "failed")}
    _ticking_clock(restart_tool, monkeypatch)
    code = restart_tool.main(_restart_env(restart_tool, store, monkeypatch))
    assert code == 0 and store.restarts == []
    assert "1 running, 0 restarted, 0 failed" in capsys.readouterr().err


def test_restart_gives_up_a_flapping_activation_after_the_passes(
    restart_tool, store, capsys, monkeypatch
):
    """Restarted twice and dead again each time: given up as failed rather
    than restarted for ever, while the watch goes on."""
    store.activations = [
        _activation(8, "FlashArray rulebook - capacity", {}, status="failed"),
    ]
    store.restart_then_die = {8}
    argv = _restart_env(restart_tool, store, monkeypatch)
    argv[argv.index("--watch-minutes") + 1] = "60"
    _ticking_clock(restart_tool, monkeypatch)
    code = restart_tool.main(argv)
    out = capsys.readouterr()
    assert code == 1
    assert store.restarts == [8, 8]  # the two restarts allowed
    assert "giving up on FlashArray rulebook - capacity after 2 restart(s)" in out.out
    assert (
        "0 running, 0 restarted, 1 failed, 9 not created: FlashArray rulebook - capacity"
        in out.err
    )


def test_restart_rides_out_a_gateway_streak_inside_the_window(
    restart_tool, store, capsys, monkeypatch
):
    """The gateway answers 503 for longer than one read's retry budget while
    the platform settles; inside the watch window that is a pass to try
    again, not the end of the run."""
    store.activations = [_activation(8, "FlashArray rulebook - capacity", {})]
    store.list_503 = 30  # one read's budget is 24 attempts
    argv = _restart_env(restart_tool, store, monkeypatch)
    argv[argv.index("--watch-minutes") + 1] = "10"
    _ticking_clock(restart_tool, monkeypatch)
    code = restart_tool.main(argv)
    out = capsys.readouterr()
    assert code == 0
    assert "could not read the activations" in out.out
    assert "1 running, 0 restarted, 0 failed" in out.err


def test_restart_reports_what_it_could_not_start(
    restart_tool, store, capsys, monkeypatch
):
    store.activations = [
        _activation(8, "FlashArray rulebook - capacity", {}, status="failed"),
    ]
    store.restart_never = {8}
    code = restart_tool.main(
        _restart_env(restart_tool, store, monkeypatch) + ["--attempts", "2"]
    )
    out = capsys.readouterr()
    assert code == 1
    assert store.restarts == [8, 8]
    assert "1 failed" in out.err and ": FlashArray rulebook - capacity" in out.err


def test_restart_gives_up_when_the_api_never_answers(
    restart_tool, store, capsys, monkeypatch
):
    store.status_503 = 100000
    monkeypatch.setattr(restart_tool.time, "monotonic", _FakeClock().monotonic)
    code = restart_tool.main(_restart_env(restart_tool, store, monkeypatch))
    assert code == 1
    assert "did not answer within 1.0 minutes" in capsys.readouterr().err
    assert store.restarts == []


class _FakeClock:
    """A clock that jumps a minute per reading, so a budget runs out fast."""

    def __init__(self):
        self.now = 1000.0

    def monotonic(self):
        self.now += 60.0
        return self.now


def test_cli_refuses_a_rulebooks_dir_without_files(
    audit, store, files, capsys, monkeypatch, tmp_path
):
    monkeypatch.setenv("AAP_TOKEN", "tok")
    empty = tmp_path / "no-rulebooks"
    empty.mkdir()
    with pytest.raises(SystemExit) as stop:
        audit.main(["--url", store.url, *files, "--rulebooks", str(empty)])
    assert stop.value.code == 2
    assert "no *.yml rulebook" in capsys.readouterr().err
    assert store.calls == []  # the platform was never asked


def test_cli_needs_the_token_in_the_environment(tmp_path):
    env = {k: v for k, v in os.environ.items() if k != "AAP_TOKEN"}
    result = subprocess.run(
        [
            sys.executable,
            "-I",
            str(TOOL),
            "--url",
            "http://127.0.0.1:9",
            "--vars",
            str(tmp_path / "x.yml"),
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )
    assert result.returncode == 2
    assert "AAP_TOKEN" in result.stderr


def test_cli_takes_the_gateway_and_tls_from_the_credentials_environment(
    audit, store, files, capsys, monkeypatch
):
    """In a platform job the "Red Hat Ansible Automation Platform" credential
    injects AAP_HOSTNAME (possibly with an /api/... path) and
    AAP_VALIDATE_CERTS; --url and --insecure default to them."""
    good = audit.expected_extra_vars(EXAMPLE, SITE, "FlashArray", False)
    store.activations = [_activation(7, "FlashArray rulebook - alerts", good)]
    monkeypatch.setenv("AAP_TOKEN", "tok")
    monkeypatch.setenv("AAP_HOSTNAME", store.url + "/api/controller/")
    monkeypatch.setenv("AAP_VALIDATE_CERTS", "False")
    code = audit.main([*files])
    out = capsys.readouterr()
    assert code == 0
    assert out.out.splitlines()[0] == "FlashArray rulebook - alerts: ok (running)"


def test_env_defaults_for_the_gateway_and_tls(audit, monkeypatch):
    for name in ("AAP_HOSTNAME", "CONTROLLER_HOST", "AAP_VALIDATE_CERTS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv("CONTROLLER_VERIFY_SSL", raising=False)
    assert audit.env_url() == ""
    assert audit.env_insecure() is False
    monkeypatch.setenv("CONTROLLER_HOST", "https://gw.example.com/api/controller/")
    assert audit.env_url() == "https://gw.example.com"
    monkeypatch.setenv("AAP_HOSTNAME", "https://aap.example.com/")
    assert audit.env_url() == "https://aap.example.com"  # AAP_HOSTNAME first
    monkeypatch.setenv("CONTROLLER_VERIFY_SSL", "False")
    assert audit.env_insecure() is True
    monkeypatch.setenv("AAP_VALIDATE_CERTS", "True")
    assert audit.env_insecure() is False  # AAP_VALIDATE_CERTS first


def test_cli_needs_a_gateway(tmp_path):
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in ("AAP_HOSTNAME", "CONTROLLER_HOST")
    }
    env["AAP_TOKEN"] = "tok"
    result = subprocess.run(
        [sys.executable, "-I", str(TOOL), "--vars", str(tmp_path / "x.yml")],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )
    assert result.returncode == 2
    assert "AAP_HOSTNAME" in result.stderr
