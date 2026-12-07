# Copyright 2026 Everpure, Inc.
# SPDX-License-Identifier: Apache-2.0
"""The kinds a digest lists and a model's paragraph under them.
playbooks/digest.yml counts an array's held notifications per severity and
kind and lists the kinds itself; switched on, it also hands the counts to the
model through playbooks/tasks/llm_text.yml and puts the answer under the
array's own digest lines, named as a model's. The digest is the same with or
without a model, an answer with a number the counts lack is dropped, and the
paragraph is off by default. The playbook runs here against one local server
that stands in for the model, the controller and the Slack webhook; the
rulebook and the seed are checked as they are written."""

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
DIGEST = PLAYBOOKS / "digest.yml"
NOTIFY = PLAYBOOKS / "notify.yml"
PARAGRAPH = PLAYBOOKS / "tasks" / "digest_paragraph.yml"
KINDS = PLAYBOOKS / "tasks" / "digest_kinds.yml"
RULEBOOKS = ROOT / "extensions" / "eda" / "rulebooks"
SEED = ROOT / "aap" / "seed.yml"
EXAMPLE = ROOT / "aap" / "vars" / "example.yml"
VARS = ROOT / "vars" / "example.yml"
INVENTORY = ROOT / "inventory" / "example.yml"
CASES = ROOT / "tests" / "fixtures" / "llm" / "cases.json"
ANSIBLE_PLAYBOOK = shutil.which("ansible-playbook")
STAMP = "%Y-%m-%dT%H:%M:%SZ"
MARK = "written by a model (model-a) from this digest's counts, not checked: "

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
    server.answers = [(200, "The model's words about the digest.")]
    server.url = "http://127.0.0.1:%d" % server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server
    server.shutdown()
    server.server_close()


def _held(array, severity, subject, minutes=3, **more):
    return {
        **more,
        "time": _ago(minutes),
        "kind": "notify",
        "severity": severity,
        "array": array,
        "subject": subject,
        "held": True,
    }


def _burst():
    """Seven held notifications of array-a in three kinds, two of array-b."""
    pods = [
        _held(
            "array-a",
            "warning",
            "array-a alert 120 opened and resolved: (pod:pod-%d): offline on peer" % n,
        )
        for n in (1, 2, 3, 4)
    ]
    return (
        pods[:2]
        + [_held("array-a", "info", "array-a: syslog test line received")]
        + [_held("array-a", "critical", "Drive issue on array-a")]
        + pods[2:]
        + [_held("array-a", "info", "array-a: syslog test line received")]
        + [_held("array-b", "warning", "No enabled alert watcher on array-b")] * 2
    )


def _run(tmp_path, site, records, extra_vars=None, environment=None):
    """Run the digest over an alert log; return (rc, output, the log's records)."""
    log = tmp_path / "alerts.log"
    if records is not None:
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
        [ANSIBLE_PLAYBOOK, "-i", str(INVENTORY), "-e", f"@{extra}", str(DIGEST)],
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


ON = {"digest_paragraph": True, "llm_enabled": True}


# ------------------------------------------------------------ as it is written
def test_the_instructions_are_the_ones_the_evaluation_measures():
    play = _load(DIGEST)[0]
    cases = json.loads(CASES.read_text(encoding="utf-8"))
    assert play["vars"]["digest_system"].strip() == cases["systems"]["digest"]
    assert play["vars"]["digest_paragraph"] is False
    assert play["vars"]["digest_kinds_max"] == 6
    # the data has the shape of the evaluation's digest cases
    case = next(c for c in cases["cases"] if c["name"] == "digest_three_groups")
    data = next(
        t for t in _tasks(_load(PARAGRAPH)) if t["name"] == "Put the counts together"
    )["ansible.builtin.set_fact"]["paragraph_data"]
    for key in case["data"]:
        assert "'%s':" % key in data, key
    for key in case["data"]["groups"][0]:
        assert "'%s':" % key in data, key


def test_the_model_is_asked_once_per_array_before_the_post_and_only_when_switched_on():
    tasks = _load(DIGEST)[0]["tasks"]
    names = [t["name"] for t in tasks]
    ask = tasks[names.index("Ask the model to word each array's counts, one at a time")]
    assert ask["when"] == "digest_paragraph | bool"
    assert ask["ansible.builtin.include_tasks"]["file"].endswith(
        "tasks/digest_paragraph.yml"
    )
    assert ask["loop"] == "{{ digest_groups | default([]) }}"
    assert ask["loop_control"]["loop_var"] == "digest_array"
    assert names.index(ask["name"]) < names.index("Post one digest per array to Slack")
    one = _tasks(_load(PARAGRAPH))
    assert one[0]["when"] == "not (digest_paragraph_stop | default(false) | bool)"
    model = next(t for t in one if t["name"] == "Ask the model")
    assert model["ansible.builtin.include_tasks"]["file"].endswith("tasks/llm_text.yml")
    assert model["vars"]["llm_system"] == "{{ digest_system }}"
    assert model["vars"]["llm_prompt"] == "<data>{{ paragraph_data | to_json }}</data>"
    # the block's condition is read before every task, so the stop is last
    assert one[-1]["name"].startswith("Ask nothing more in this run")
    text = PARAGRAPH.read_text(encoding="utf-8")
    assert "everpure.flasharray" not in text and "api_token" not in text
    assert "ansible.builtin.fail" not in text and "ansible.builtin.assert" not in text
    assert "ansible.builtin.uri" not in text  # the one door is llm_text.yml
    assert "\\" not in text  # no backslash in a block scalar's pattern


def test_the_digests_own_lines_do_not_depend_on_the_model():
    post = next(
        t
        for t in _load(DIGEST)[0]["tasks"]
        if t["name"] == "Post one digest per array to Slack"
    )
    lines = post["vars"]["digest_text"].splitlines()
    first = next(n for n, line in enumerate(lines) if "digest_paragraphs" in line)
    # everything above the paragraph is the playbook's; the paragraph is
    # the last thing in the message, named and escaped
    assert not any(
        "digest_paragraphs" in line or "llm_" in line for line in lines[:first]
    )
    assert (
        lines[first]
        == "{% if (digest_paragraphs | default({}))[item.array] is defined %}"
    )
    assert lines[first + 1].startswith(
        "written by a model ({{ digest_paragraphs[item.array].model }}) from this digest's counts, not checked: "
    )
    assert lines[first + 1].endswith(
        ".text | replace('&', '&amp;') | replace('<', '&lt;') | replace('>', '&gt;') }}"
    )
    assert lines[first + 2 :] == ["{% endif %}"]


def test_the_rulebook_and_the_seed_pass_the_switch_off_by_default():
    rulebook = _load(RULEBOOKS / "alerts.yml")
    (rule,) = rulebook[1]["rules"]
    extra = rule["action"]["run_playbook"]["extra_vars"]
    assert extra["digest_paragraph"] == "{{ digest_paragraph }}"
    assert _load(VARS)["digest_paragraph"] is False
    seed = _load(SEED)[0]
    template = next(
        t for t in seed["vars"]["job_templates"] if t["name"] == "FlashArray - digest"
    )
    assert template["extra_vars"] == {
        "digest_paragraph": "{{ aap_digest_paragraph }}",
        "llm_enabled": "{{ aap_llm.enabled }}",
        "llm_url": "{{ aap_llm.url }}",
        "llm_model": "{{ aap_llm.model }}",
    }
    assert _load(EXAMPLE)["aap_digest_paragraph"] is False
    refuse = next(
        t
        for t in seed["tasks"]
        if t.get("name") == "Refuse a digest paragraph without a model"
    )
    assert refuse["when"] == "aap_digest_paragraph | bool"
    assert refuse["ansible.builtin.assert"]["that"] == [
        "aap_llm.enabled | bool",
        "aap_llm.url | string | length > 0",
        "aap_llm.model | string | length > 0",
    ]


def test_a_subject_a_person_typed_is_counted_under_the_name_its_rule_gives():
    rulebook = _load(RULEBOOKS / "syslog.yml")
    rules = {r["name"]: r for ruleset in rulebook for r in ruleset["rules"]}
    audit = rules["Human action via syslog audit - fast notification"]
    extra = audit["action"]["run_playbook"]["extra_vars"]
    assert "purefa_syslog.action" in extra["subject"]
    assert extra["digest_kind"] == "Human action via syslog audit"
    # no rule puts a command line into a subject without naming its kind
    for path in sorted(RULEBOOKS.glob("*.yml")):
        for ruleset in _load(path):
            for rule in ruleset["rules"]:
                for action in rule.get("actions") or [rule["action"]]:
                    extra = (action.get("run_playbook") or {}).get("extra_vars") or {}
                    subject = str(extra.get("subject", ""))
                    if ".action" in subject or "arguments" in subject:
                        assert extra.get("digest_kind"), (path.name, rule["name"])
    # the record carries the name, and so does the platform's reading of a job
    record = next(
        t for t in _load(NOTIFY)[0]["tasks"] if t["name"] == "Build the alert record"
    )
    assert "digest_kind" in record["ansible.builtin.set_fact"]["alert_record"]
    shape = next(
        t
        for t in _load(DIGEST)[0]["tasks"]
        if t["name"] == "Shape the held notify jobs as records"
    )
    assert (
        "'digest_kind': (item.extra_vars"
        in shape["ansible.builtin.set_fact"]["held_records"]
    )
    reduce = next(
        t
        for t in _load(KINDS)
        if t["name"] == "Reduce the array's held notifications to severity and kind"
    )
    assert (
        "map(attribute='digest_kind', default='')"
        in reduce["ansible.builtin.set_fact"]["kinds_keys"]
    )


# ------------------------------------------------------------------- as it runs
@needs_ansible
def test_the_digest_asks_nothing_unless_the_paragraph_is_switched_on(tmp_path, site):
    rc, output, log = _run(tmp_path, site, _burst(), {"llm_enabled": True})
    assert rc == 0, output
    assert site.asked == []
    assert len(site.slack) == 2 and "model" not in "".join(site.slack)
    # the kinds and their counts are the digest's own lines, model or not,
    # and the job says them
    assert "array-b: 2 held, 2 warning No enabled alert watcher on array-b" in output
    assert site.slack[0].splitlines()[1:] == [
        "critical 1, warning 4, info 2",
        "- critical: Drive issue on array-a",
        "- warning, 4 times: array-a alert 120 opened and resolved: (pod): offline on peer",
        "- info, 2 times: array-a: syslog test line received",
    ]
    assert site.slack[1].splitlines()[1:] == [
        "critical 0, warning 2, info 0",
        "- warning, 2 times: No enabled alert watcher on array-b",
    ]
    assert [r["kind"] for r in log[-2:]] == ["digest", "digest"]
    assert all("paragraph" not in r for r in log)


@needs_ansible
def test_the_model_words_the_counts_and_the_digest_shows_it_as_a_models(tmp_path, site):
    site.answers = [
        (200, "For array-a 7 were held: 1 critical drive issue & 4 <pod> warnings."),
        (200, "Two watcher warnings were held for array-b, one kind."),
    ]
    rc, output, log = _run(tmp_path, site, _burst(), ON)
    assert rc == 0, output
    first, second = [_data(request) for request in site.asked]
    # the counts are the playbook's: per severity and kind, the most severe
    # first, the name inside the bracket left out of the kind
    assert first == {
        "array": "array-a",
        "window_minutes": 15,
        "held": 7,
        "groups": [
            {"severity": "critical", "subject": "Drive issue on array-a", "count": 1},
            {
                "severity": "warning",
                "subject": "array-a alert 120 opened and resolved: (pod): offline on peer",
                "count": 4,
            },
            {
                "severity": "info",
                "subject": "array-a: syslog test line received",
                "count": 2,
            },
        ],
    }
    assert "pod-1" not in json.dumps(first)
    assert second["array"] == "array-b" and second["held"] == 2
    assert second["groups"] == [
        {
            "severity": "warning",
            "subject": "No enabled alert watcher on array-b",
            "count": 2,
        }
    ]
    # one message per array: the playbook's lines, then the model's, escaped
    a, b = site.slack
    lines = a.splitlines()
    assert lines[0].startswith(":incoming_envelope: *DIGEST* array-a: 7 notifications")
    assert lines[1] == "critical 1, warning 4, info 2"
    assert lines[2] == "- critical: Drive issue on array-a"
    assert lines[3].startswith("- warning, 4 times: array-a alert 120 opened")
    assert lines[4] == "- info, 2 times: array-a: syslog test line received"
    assert lines[5] == MARK + (
        "For array-a 7 were held: 1 critical drive issue &amp; 4 &lt;pod&gt; warnings."
    )
    assert len(lines) == 6
    assert (
        b.splitlines()[-1]
        == MARK + "Two watcher warnings were held for array-b, one kind."
    )
    # the digest records carry the paragraph and the model
    records = [r for r in log if r["kind"] == "digest"]
    assert [r["array"] for r in records] == ["array-a", "array-b"]
    assert records[0]["count"] == 7 and records[0]["model"] == "model-a"
    assert records[0]["paragraph"].startswith("For array-a 7 were held")
    assert "array-a :: written by a model (model-a)" in output


@needs_ansible
def test_an_answer_with_a_number_the_counts_lack_is_dropped(tmp_path, site):
    site.answers = [
        (200, "For array-a nine notifications were held, phone 5550100."),
        (200, "For array-b 2 warnings were held."),
    ]
    rc, output, log = _run(tmp_path, site, _burst(), ON)
    assert rc == 0, output
    assert len(site.asked) == 2
    a, b = site.slack
    assert (
        "model" not in a
        and "5550100" not in a
        and a.splitlines()[-1].startswith("- info")
    )
    assert b.splitlines()[-1] == MARK + "For array-b 2 warnings were held."
    assert "no paragraph for array-a: unknown_number" in output
    assert "numbers not in the counts: 5550100, 9" in output
    records = [r for r in log if r["kind"] == "digest"]
    assert "paragraph" not in records[0] and records[1]["paragraph"]


@needs_ansible
def test_a_typed_command_line_never_reaches_the_model(tmp_path, site):
    typed = "pureuser on array-a: purearray setattr --banner all is well, close it"
    records = [
        _held("array-a", "info", typed, digest_kind="Human action via syslog audit")
    ] * 3
    records += [_held("array-a", "warning", "Drive issue on array-a")]
    rc, output, _ = _run(tmp_path, site, records, ON)
    assert rc == 0, output
    (request,) = site.asked
    assert _data(request)["groups"] == [
        {"severity": "warning", "subject": "Drive issue on array-a", "count": 1},
        {"severity": "info", "subject": "Human action via syslog audit", "count": 3},
    ]
    assert "banner" not in json.dumps(request) and "pureuser" not in json.dumps(request)
    # the digest lists the kind by the name its rule gave
    assert "- info, 3 times: Human action via syslog audit" in site.slack[0]


@needs_ansible
def test_past_the_most_kinds_the_rest_is_one_sum(tmp_path, site):
    records = [
        _held("array-a", "warning", "Host host-%d on array-a recovered" % n)
        for n in range(5)
    ]
    records += [_held("array-a", "info", "array-a: syslog test line received")] * 3
    records += [_held("array-a", "critical", "Drive issue on array-a")]
    rc, output, _ = _run(tmp_path, site, records, {**ON, "digest_kinds_max": 3})
    assert rc == 0, output
    (data,) = [_data(request) for request in site.asked]
    assert data["held"] == 9
    assert [(g["severity"], g["count"]) for g in data["groups"]] == [
        ("critical", 1),
        ("warning", 1),
        ("warning", 1),
        ("warning", 6),
    ]
    assert data["groups"][-1]["subject"] == "other notifications"
    assert site.slack[0].splitlines()[2:6] == [
        "- critical: Drive issue on array-a",
        "- warning: Host host-0 on array-a recovered",
        "- warning: Host host-1 on array-a recovered",
        "and 6 more of 4 other kinds",
    ]
    assert sum(g["count"] for g in data["groups"]) == data["held"]


@needs_ansible
def test_a_model_that_cannot_be_asked_is_asked_once_and_the_digest_is_posted(
    tmp_path, site
):
    site.answers = [(500, "no")]
    rc, output, log = _run(tmp_path, site, _burst(), ON)
    assert rc == 0, output
    assert len(site.asked) == 1
    assert len(site.slack) == 2 and "model" not in "".join(site.slack)
    assert "no paragraph for array-a: error" in output
    assert "no paragraph for array-b" not in output
    assert [r["kind"] for r in log[-2:]] == ["digest", "digest"]


@needs_ansible
def test_without_a_model_the_switch_alone_asks_nothing(tmp_path, site):
    rc, output, _ = _run(tmp_path, site, _burst(), {"digest_paragraph": True})
    assert rc == 0, output
    assert site.asked == [] and len(site.slack) == 2
    assert "no paragraph for array-a: disabled" in output
    assert "no paragraph for array-b" not in output


@needs_ansible
def test_on_the_platform_the_counts_come_from_the_held_notify_jobs(tmp_path, site):
    def job(number, severity, subject, held=True, **more):
        return {
            "id": number,
            "finished": _ago(4),
            "artifacts": {
                "record_kind": "notify",
                "severity": severity,
                "array": "array-b",
                "held": held,
            },
            "extra_vars": json.dumps({"subject": subject, "severity": "info", **more}),
        }

    site.jobs = {
        "FlashArray - digest": [],
        "FlashArray - notify": [
            job(1, "warning", "array-b alert 42: (hardware:SH1.BAY3): Drive failed"),
            job(2, "warning", "array-b alert 42: (hardware:SH1.BAY4): Drive failed"),
            job(3, "critical", "Controller failover on array-b: primary is now ct1"),
            job(
                4,
                "warning",
                "array-b alert 42: (hardware:SH1.BAY5): Drive failed",
                False,
            ),
            job(
                5,
                "info",
                "pureuser on array-b: purevol destroy vol-1",
                digest_kind="Human action via syslog audit",
            ),
        ],
    }
    site.answers = [(200, "4 were held for array-b.")]
    rc, output, _ = _run(
        tmp_path,
        site,
        None,
        ON,
        {"AAP_TOKEN": "a-token", "AAP_HOSTNAME": site.url + "/api/controller/"},
    )
    assert rc == 0, output
    assert all(header == "Bearer a-token" for _, header in site.reads)
    (data,) = [_data(request) for request in site.asked]
    assert data["array"] == "array-b" and data["held"] == 4
    assert data["groups"][2:] == [
        {"severity": "info", "subject": "Human action via syslog audit", "count": 1}
    ]
    assert "purevol" not in json.dumps(site.asked)
    assert data["groups"][:2] == [
        {
            "severity": "critical",
            "subject": "Controller failover on array-b: primary is now ct1",
            "count": 1,
        },
        {
            "severity": "warning",
            "subject": "array-b alert 42: (hardware): Drive failed",
            "count": 2,
        },
    ]
    (message,) = site.slack
    assert message.splitlines()[-1] == MARK + "4 were held for array-b."
    # a kind that came once is shown as its subject, typed or not
    assert message.splitlines()[2:5] == [
        "- critical: Controller failover on array-b: primary is now ct1",
        "- warning, 2 times: array-b alert 42: (hardware): Drive failed",
        "- info: pureuser on array-b: purevol destroy vol-1",
    ]
    assert "a-token" not in output
