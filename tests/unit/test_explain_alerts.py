# Copyright 2026 Everpure, Inc.
# SPDX-License-Identifier: Apache-2.0
"""A model's words on the routed alerts. playbooks/explain_alerts.yml runs on
a schedule, picks the routed alerts of the window that have no explanation
(the alert log standalone, the controller's alert runbook jobs with the
platform token), asks the model about a few of them one at a time and keeps
and posts each answer beside the alert's own text. The playbook runs here
against one local server that stands in for the model, the controller and
the Slack webhook; the rulebook, the seed and the artifacts are checked as
they are written."""

import datetime
import http.server
import json
import os
import pathlib
import shutil
import subprocess
import threading
import urllib.parse

import pytest
import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
PLAYBOOKS = ROOT / "playbooks"
EXPLAIN = PLAYBOOKS / "explain_alerts.yml"
EXPLAIN_ONE = PLAYBOOKS / "tasks" / "explain_one.yml"
RUNBOOK = PLAYBOOKS / "alert_runbook.yml"
RULEBOOKS = ROOT / "extensions" / "eda" / "rulebooks"
SEED = ROOT / "aap" / "seed.yml"
EXAMPLE = ROOT / "aap" / "vars" / "example.yml"
VARS = ROOT / "vars" / "example.yml"
INVENTORY = ROOT / "inventory" / "example.yml"
CASES = ROOT / "tests" / "fixtures" / "llm" / "cases.json"
ANSIBLE_PLAYBOOK = shutil.which("ansible-playbook")
STAMP = "%Y-%m-%dT%H:%M:%SZ"

needs_ansible = pytest.mark.skipif(
    ANSIBLE_PLAYBOOK is None, reason="ansible-playbook is not on PATH"
)


class _Loader(yaml.SafeLoader):
    """SafeLoader that accepts Ansible's !unsafe tag."""


_Loader.add_constructor("!unsafe", lambda loader, node: loader.construct_scalar(node))


def _load(path):
    return yaml.load(path.read_text(encoding="utf-8"), Loader=_Loader)


def _tasks(tasks):
    """Every task in run order, blocks flattened."""
    out = []
    for task in tasks:
        out.append(task)
        for key in ("block", "rescue", "always"):
            out.extend(_tasks(task.get(key, [])))
    return out


def _ago(minutes):
    then = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(
        minutes=minutes
    )
    return then.strftime(STAMP)


class _Site(http.server.BaseHTTPRequestHandler):
    """The model (/api/chat), the controller (/api/controller/v2/jobs/) and
    the Slack webhook (/slack) of one test."""

    def _send(self, status, payload):
        body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length))
        if self.path == "/slack":
            self.server.slack.append(body["text"])
            return self._send(200, b"ok")
        self.server.asked.append(body)
        index = len(self.server.asked) - 1
        status, content = self.server.answers[min(index, len(self.server.answers) - 1)]
        reply = {
            "model": "model-a",
            "message": {"role": "assistant", "content": content},
            "done": True,
            "done_reason": "stop",
            "prompt_eval_count": 120,
            "eval_count": 30,
        }
        return self._send(status, reply)

    def do_GET(self):
        query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        self.server.reads.append((query, self.headers.get("Authorization")))
        name = query.get("name", [""])[0]
        return self._send(200, {"results": self.server.jobs.get(name, [])})

    def log_message(self, *args):
        pass


@pytest.fixture
def site():
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Site)
    server.daemon_threads = True
    server.asked, server.slack, server.reads, server.jobs = [], [], [], {}
    server.answers = [(200, "The model's words about the alert.")]
    server.url = "http://127.0.0.1:%d" % server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server
    server.shutdown()
    server.server_close()


def _record(alert_id, severity, minutes, **more):
    record = {
        "time": _ago(minutes),
        "kind": "ticket",
        "ticket_key": "array-a:%s:opened" % alert_id,
        "severity": severity,
        "array": "array-a",
        "alert_id": str(alert_id),
        "alert_code": "13",
        "transition": "opened",
        "subject": "array-a alert 13: Array time is not synchronised (%s)" % alert_id,
        "component": "controller:ct0",
        "description": "The controller cannot reach any of its NTP servers.",
        "array_action": "Check that the NTP servers are reachable <now> & here.",
        "knowledge_base_url": "",
        "runbook_note": "a note of the site",
        "route": "ticket",
    }
    record.update(more)
    return record


def _run(tmp_path, site, records, extra_vars=None, environment=None):
    """Run the playbook over an alert log; return (rc, output, the log's records)."""
    log = tmp_path / "alerts.log"
    if records is not None and not log.exists():
        log.write_text("".join(json.dumps(record) + "\n" for record in records))
    extra = tmp_path / "extra_vars.json"
    extra.write_text(
        json.dumps(
            {
                "alert_log": str(log),
                "llm_url": site.url,
                "llm_model": "model-a",
                "llm_timeout_s": 10,
                **(extra_vars or {}),
            }
        )
    )
    env = dict(os.environ)
    for name in (
        "ANSIBLE_CONFIG",
        "LLM_ENABLED",
        "LLM_URL",
        "LLM_MODEL",
        "AAP_TOKEN",
        "AAP_HOSTNAME",
        "CONTROLLER_HOST",
        "SLACK_WEBHOOK_URL",
    ):
        env.pop(name, None)
    env.update(
        {
            "ANSIBLE_LOCALHOST_WARNING": "False",
            "ANSIBLE_NOCOLOR": "1",
            "ANSIBLE_FORCE_COLOR": "0",
            "PYTHONWARNINGS": "ignore",
            "SLACK_WEBHOOK_URL": site.url + "/slack",
        }
    )
    env.update(environment or {})
    proc = subprocess.run(
        [ANSIBLE_PLAYBOOK, "-i", str(INVENTORY), "-e", f"@{extra}", str(EXPLAIN)],
        cwd=str(ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
    )
    lines = log.read_text().splitlines() if log.exists() else []
    return proc.returncode, proc.stdout + proc.stderr, [json.loads(x) for x in lines]


def _data(request):
    """The data of one request to the model, as the playbook handed it over."""
    prompt = request["messages"][-1]["content"]
    return json.loads(prompt[prompt.index("<data>") + 6 : prompt.index("</data>")])


# ------------------------------------------------------------ as it is written
def test_the_instructions_are_the_ones_the_evaluation_measures():
    play = _load(EXPLAIN)[0]
    cases = json.loads(CASES.read_text(encoding="utf-8"))
    assert play["vars"]["explain_system"].strip() == cases["systems"]["explain"]
    assert play["vars"]["explain_max"] == 3
    assert play["vars"]["explain_window_minutes"] == 15
    assert play["vars"]["explain_min_severity"] == "warning"


def test_the_model_is_handed_the_alerts_own_text_and_nothing_a_person_typed():
    tasks = _tasks(_load(EXPLAIN_ONE))
    data = next(t for t in tasks if t["name"] == "Put the alert's own text together")
    expression = data["ansible.builtin.set_fact"]["explain_data"]
    keys = sorted(
        part.split("'")[1] for part in expression.split("explain_alert.")[0:1]
    )
    assert keys == ["array"]
    for field in (
        "array",
        "alert_code",
        "severity",
        "component",
        "subject",
        "description",
        "array_action",
    ):
        assert "'%s': explain_alert.%s" % (field, field) in expression
    assert expression.count("explain_alert.") == 7
    assert "runbook_note" not in expression and "knowledge_base" not in expression
    ask = next(t for t in tasks if t["name"] == "Ask the model")
    assert ask["ansible.builtin.include_tasks"]["file"].endswith("tasks/llm_text.yml")
    assert ask["vars"]["llm_prompt"] == "<data>{{ explain_data | to_json }}</data>"
    assert ask["vars"]["llm_system"] == "{{ explain_system }}"


def test_nothing_in_the_playbook_reaches_an_array_or_fails_on_the_model():
    text = EXPLAIN.read_text() + EXPLAIN_ONE.read_text()
    assert "everpure.flasharray" not in text and "api_token" not in text
    assert "ansible.builtin.fail" not in text and "ansible.builtin.assert" not in text
    play = _load(EXPLAIN)[0]
    assert play["hosts"] == "localhost"
    last = play["tasks"][-1]
    assert "ansible.builtin.set_stats" in last
    for key in ("record_kind", "candidates", "asked", "explained"):
        assert "'%s'" % key in last["ansible.builtin.set_stats"]["data"]
    block = next(t for t in play["tasks"] if "block" in t)
    assert block["when"] == "explain_on | bool"
    for task in _tasks(block["block"]):
        if "ansible.builtin.uri" in task:
            assert task["failed_when"] is False and task["no_log"] is True


def test_the_alert_runbook_carries_the_description_and_publishes_the_key():
    play = _load(RUNBOOK)[0]
    record = next(t for t in play["tasks"] if t["name"] == "Build the record")
    assert "description" in record["ansible.builtin.set_fact"]["alert_record"]
    last = play["tasks"][-1]
    data = last["ansible.builtin.set_stats"]["data"]
    for key in (
        "record_kind",
        "severity",
        "array",
        "ticket_key",
        "route",
        "runbook_note",
    ):
        assert "'%s'" % key in data
    # the alert's text stays out of the artifacts; a later node gets none of it
    for field in ("subject", "description", "array_action"):
        assert field not in data


def test_the_rulebook_ticks_the_explanations_only_when_switched_on():
    rulesets = _load(RULEBOOKS / "alerts.yml")
    ruleset = next(r for r in rulesets if r["name"] == "FlashArray alert explanations")
    assert ruleset["sources"] == [
        {"ansible.eda.tick": {"delay": "{{ explain_interval_s }}"}}
    ]
    (rule,) = ruleset["rules"]
    assert rule["condition"] == "event.i is defined and vars.explain_alerts == true"
    action = rule["action"]["run_playbook"]
    assert action["name"] == "playbooks/explain_alerts.yml"
    assert action["extra_vars"] == {"alert_log": "{{ alert_log }}"}
    # no alert launches the playbook
    for other in rulesets:
        if other is ruleset:
            continue
        assert "explain_alerts" not in json.dumps(other)
    example = _load(VARS)
    assert example["explain_alerts"] is False
    assert example["explain_interval_s"] == 300
    # the routed alerts carry the array's description to the record
    routed = [
        r
        for r in rulesets[0]["rules"]
        if r.get("action", {}).get("run_playbook", {}).get("name")
        == "playbooks/alert_runbook.yml"
    ]
    assert len(routed) == 3
    for rule in routed:
        extra = rule["action"]["run_playbook"]["extra_vars"]
        assert extra["description"] == "{{ event.purefa_alert.description | pprint }}"
    platform = (RULEBOOKS / "platform" / "alerts.yml").read_text()
    assert "explain" not in platform and platform.count("description:") == 3


def test_the_seed_schedules_the_explanations_off_by_default():
    seed = _load(SEED)[0]
    example = _load(EXAMPLE)
    template = next(
        t
        for t in seed["vars"]["job_templates"]
        if t["name"] == "FlashArray - explain alerts"
    )
    assert template["playbook"] == "playbooks/explain_alerts.yml"
    assert "platform_token_credential_name" in template["credentials"]
    assert "slack_credential_name" in template["credentials"]
    assert "fleet_credential_name" not in template["credentials"]
    assert template["extra_vars"] == {
        "llm_enabled": "{{ aap_llm.enabled }}",
        "llm_url": "{{ aap_llm.url }}",
        "llm_model": "{{ aap_llm.model }}",
    }
    schedule = next(
        s
        for s in seed["vars"]["schedules"]
        if s["name"] == "FlashArray - explain alerts (every five minutes)"
    )
    assert schedule["template"] == "FlashArray - explain alerts"
    assert schedule["rrule"].endswith(
        "RRULE:FREQ=MINUTELY;INTERVAL={{ aap_explain_schedule.every_minutes }}"
    )
    assert schedule["enabled"] == "{{ aap_explain_schedule.enabled }}"
    # two minutes past the digest, which may ask the same model
    assert schedule["rrule"].startswith("{{ schedule_dtstart }}000200 ")
    digest = next(
        s
        for s in seed["vars"]["schedules"]
        if s["name"] == "FlashArray - digest (every quarter hour)"
    )
    assert digest["rrule"].startswith("{{ schedule_dtstart }}000000 ")
    assert example["aap_explain_schedule"] == {"enabled": False, "every_minutes": 5}
    assert example["aap_llm"] == {"enabled": False, "url": "", "model": ""}
    # a run asks at most explain_max times and each answer has its timeout,
    # so the interval is longer than a run that waits for every answer
    play = _load(EXPLAIN)[0]
    assert play["vars"]["explain_max"] * 90 <= 5 * 60


# ------------------------------------------------------------------- as it runs
@needs_ansible
def test_nothing_is_read_or_asked_without_a_model(tmp_path, site):
    records = [_record(1, "critical", 2)]
    rc, output, log = _run(tmp_path, site, records)
    assert rc == 0, output
    assert "no model is enabled, nothing is explained" in output
    assert site.asked == [] and site.slack == [] and site.reads == []
    assert log == records


@needs_ansible
def test_the_most_severe_and_newest_alerts_are_explained_one_at_a_time(tmp_path, site):
    site.answers = [(200, "**First** answer, see https://example.com/x."), (200, "B.")]
    records = [
        _record(1, "warning", 9),
        _record(2, "critical", 8),
        _record(3, "info", 7),
        _record(
            4, "warning", 3, description="ntpd is not synchronised Expected: , Actual: "
        ),
        _record(5, "critical", 2, description="", component=""),
        _record(6, "critical", 40),
        _record(7, "critical", 1),
        {
            "time": _ago(1),
            "kind": "explanation",
            "ticket_key": "array-a:7:opened",
            "severity": "critical",
            "array": "array-a",
            "text": "explained before",
        },
        {"time": _ago(1), "kind": "notify", "severity": "critical", "array": "array-a"},
    ]
    rc, output, log = _run(tmp_path, site, records, {"llm_enabled": True})
    assert rc == 0, output
    # 5 and 2 are critical (the newest first), then the newest warning; 3 is
    # under the floor, 6 outside the window, 7 explained already
    asked = [_data(request) for request in site.asked]
    assert [d["subject"][-2] for d in asked] == ["5", "2", "4"]
    assert asked[1] == {
        "array": "array-a",
        "alert_code": "13",
        "severity": "critical",
        "component": "controller:ct0",
        "subject": "array-a alert 13: Array time is not synchronised (2)",
        "description": "The controller cannot reach any of its NTP servers.",
        "array_action": "Check that the NTP servers are reachable <now> & here.",
    }
    # an empty field is left out, and the site's note is not handed over
    assert "description" not in asked[0] and "component" not in asked[0]
    # the array's empty expected and actual values are not handed over
    assert asked[2]["description"] == "ntpd is not synchronised"
    assert all("note" not in json.dumps(d) for d in asked)
    system = site.asked[0]["messages"][0]["content"]
    assert "Explain the alert in at most three short sentences: what is" in system
    assert site.asked[0]["model"] == "model-a" and site.asked[0]["stream"] is False
    assert "3 of 4 routed alerts without an explanation" in output
    written = log[len(records) :]
    assert [r["ticket_key"] for r in written] == [
        "array-a:5:opened",
        "array-a:2:opened",
        "array-a:4:opened",
    ]
    first = written[0]
    assert first["kind"] == "explanation" and first["severity"] == "critical"
    assert first["array"] == "array-a" and first["alert_code"] == "13"
    assert first["text"] == "First answer, see [link removed]."
    assert first["model"] == "model-a" and first["time"] >= records[4]["time"]
    assert len(site.slack) == 3
    lines = site.slack[0].splitlines()
    assert lines[0] == (
        ":speech_balloon: *CRITICAL* array-a alert 13: "
        "Array time is not synchronised (5)"
    )
    assert lines[1] == (
        "array's action: Check that the NTP servers are reachable &lt;now&gt; &amp; here."
    )
    assert lines[2] == "site's note: a note of the site"
    assert lines[3] == (
        "written by a model (model-a) from the alert's own text, not checked: "
        "First answer, see [link removed]."
    )


@needs_ansible
def test_a_second_run_explains_what_is_left_and_nothing_twice(tmp_path, site):
    records = [_record(n, "warning", n) for n in range(1, 6)]
    rc, output, log = _run(tmp_path, site, records, {"llm_enabled": True})
    assert rc == 0, output
    assert len(site.asked) == 3
    rc, output, log = _run(tmp_path, site, None, {"llm_enabled": True})
    assert rc == 0, output
    assert len(site.asked) == 5
    keys = [r["ticket_key"] for r in log if r["kind"] == "explanation"]
    assert sorted(keys) == sorted(r["ticket_key"] for r in records)
    rc, output, log = _run(tmp_path, site, None, {"llm_enabled": True})
    assert rc == 0, output
    assert len(site.asked) == 5 and "0 of 0 routed alerts" in output


@needs_ansible
def test_a_model_that_cannot_be_asked_is_asked_once_and_fails_nothing(tmp_path, site):
    site.answers = [(500, "")]
    records = [_record(1, "critical", 2), _record(2, "critical", 3)]
    rc, output, log = _run(tmp_path, site, records, {"llm_enabled": True})
    assert rc == 0, output
    assert len(site.asked) == 1 and site.slack == [] and log == records
    assert "not explained: array-a:1:opened: error" in output
    assert "0 of 2 routed alerts without an explanation" in output
    assert "1 asked: error" in output


@needs_ansible
def test_an_alert_the_model_says_nothing_about_is_left_for_the_next_run(tmp_path, site):
    site.answers = [(200, "   "), (200, "Words about the second alert.")]
    records = [_record(1, "critical", 2), _record(2, "warning", 3)]
    rc, output, log = _run(tmp_path, site, records, {"llm_enabled": True})
    assert rc == 0, output
    assert len(site.asked) == 2
    assert "not explained: array-a:1:opened: empty" in output
    assert [r["ticket_key"] for r in log[2:]] == ["array-a:2:opened"]
    assert len(site.slack) == 1 and "*WARNING*" in site.slack[0]


@needs_ansible
def test_on_the_platform_the_routed_alerts_are_the_alert_runbook_jobs(tmp_path, site):
    def job(alert_id, severity, minutes, **artifacts):
        return {
            "id": alert_id,
            "finished": _ago(minutes),
            "artifacts": {
                "record_kind": "ticket",
                "severity": severity,
                "array": "array-b",
                "ticket_key": "array-b:%d:opened" % alert_id,
                "route": "ticket",
                "runbook_note": "the note of the map",
                **artifacts,
            },
            "extra_vars": json.dumps(
                {
                    "severity": "info",
                    "subject": "array-b alert 42: Drive failed (%d)" % alert_id,
                    "component": "hardware:SH1.BAY3",
                    "description": "The drive in bay 3 of shelf 1 has failed.",
                    "array_action": "Replace the drive.",
                    "alert_id": alert_id,
                    "alert_code": 42,
                    "target_array": "array-b",
                    "alert_runbooks": {"default": {"route": "notify", "note": "n"}},
                }
            ),
        }

    failed = job(9, "critical", 1)
    failed["artifacts"] = {}
    site.jobs = {
        "FlashArray - alert runbook": [
            job(1, "warning", 6),
            job(2, "critical", 5),
            job(3, "critical", 4),
            failed,
        ],
        "FlashArray - explain alerts": [
            {"id": 50, "artifacts": {"explained": ["array-b:3:opened"]}},
            {"id": 51, "artifacts": {}},
            {"id": 52, "artifacts": {"explained": []}},
        ],
    }
    rc, output, log = _run(
        tmp_path,
        site,
        None,
        {"llm_enabled": True},
        {"AAP_TOKEN": "a-token", "AAP_HOSTNAME": site.url + "/api/controller/"},
    )
    assert rc == 0, output
    names = [query["name"][0] for query, _ in site.reads]
    assert names == ["FlashArray - alert runbook", "FlashArray - explain alerts"]
    assert all(header == "Bearer a-token" for _, header in site.reads)
    runbook_query = site.reads[0][0]
    assert runbook_query["finished__gt"][0] <= _ago(14)
    assert runbook_query["finished__isnull"] == ["false"]
    assert site.reads[1][0]["created__gte"] == runbook_query["finished__gt"]
    asked = [_data(request) for request in site.asked]
    # the severity is the one the runbook map settled (the artifact), the text
    # is the job's extra vars; 3 is explained already, 9 left no artifacts
    assert [(d["subject"][-2], d["severity"]) for d in asked] == [
        ("2", "critical"),
        ("1", "warning"),
    ]
    assert asked[0]["alert_code"] == "42" and asked[0]["array"] == "array-b"
    assert asked[0]["description"] == "The drive in bay 3 of shelf 1 has failed."
    assert "the note of the map" not in json.dumps(asked)
    assert "site's note: the note of the map" in site.slack[0]
    assert "a-token" not in output
    assert "2 of 2 routed alerts without an explanation" in output
    assert [r["ticket_key"] for r in log] == ["array-b:2:opened", "array-b:1:opened"]
    assert len(site.slack) == 2 and "(array-b)" not in site.slack[0]
