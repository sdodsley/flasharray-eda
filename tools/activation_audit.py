#!/usr/bin/env python3
# Copyright 2026 Everpure, Inc.
# SPDX-License-Identifier: Apache-2.0
"""Audit the FlashArray activations on an Ansible Automation Platform EDA
controller against the extra vars they should carry, and recreate the
drifted ones.

    export AAP_TOKEN=...
    python tools/activation_audit.py --url https://aap.example.com --vars vars/local-site.yml
    python tools/activation_audit.py --url ... --vars ... --recreate
    python tools/activation_audit.py --url ... --vars ... --recreate --all

In a platform job the built-in "Red Hat Ansible Automation Platform"
credential type injects the token as AAP_TOKEN, the gateway as AAP_HOSTNAME
and the TLS setting as AAP_VALIDATE_CERTS (CONTROLLER_HOST and
CONTROLLER_VERIFY_SSL as well); --url and --insecure default to those, so
the nightly definitions check (playbooks/definitions_check.yml) runs this
tool with no address on its command line.

An activation keeps the extra vars it was created with. aap/seed.yml renders
them from the site vars file laid over vars/example.yml, minus the keys the
attached credentials inject (purefa_arrays and config_arrays from the fleet
credential, orchestrator_url from the orchestrator credential when it is
attached) and the keys only a standalone rulebook reads (STANDALONE_ONLY
below), plus aap_organization. This tool renders the same thing from the
same files and compares it with each activation named for a platform
rulebook file ("FlashArray rulebook - <file>", one per file in
extensions/eda/rulebooks/platform; --rulebooks names the directory): keys
that differ, are missing or are extra (a standalone-only key an activation
carries is none of these), values
that are still example placeholders (example.com, the documentation IP ranges,
REPLACE_AT_), and activations that are disabled or not running. The exit
status is 1 when anything is wrong, so a schedule can run it. With
--recreate each activation whose vars differ from the expected ones is
deleted and created again with those vars and the same project, rulebook,
decision environment, credentials, policies and enabled flag; a
placeholder-only, disabled or stopped activation is reported, not recreated,
and nothing is recreated while the expected vars themselves carry a
placeholder. With --recreate --all every activation is recreated, whether
its vars differ or not, which is what a rotated credential needs: the EDA
controller copies a credential's values into an activation when the
activation is created, so after aap/seed.yml has stored a new token
(aap_update_secrets) an activation presents the old one, across restarts
too, until it is created again. Every delete and create is printed as it
happens, old id and
new id, because the Rule Audit rows stay under the old id. The token comes
from the environment only and is never printed. Python 3.9+, standard
library plus PyYAML.
"""

import argparse
import http.client
import json
import os
import pathlib
import re
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[1]
PREFIX = "FlashArray rulebook - "
INJECTED = ("purefa_arrays", "config_arrays")
# keys of vars/example.yml that only a standalone rulebook reads: the tick
# intervals, the variables of the tick rulesets and the webhook ports. The
# platform rulebooks leave those rulesets out, so no activation reads the
# keys: aap/seed.yml leaves them out of the extra vars (the same list,
# standalone_only_keys) and an activation that carries one has not
# drifted. tests/unit/test_activation_audit.py holds the list against the
# rulebooks and the seed.
STANDALONE_ONLY = (
    "webhook_port",
    "digest_interval_s",
    "digest_window_minutes",
    "digest_paragraph",
    "explain_alerts",
    "explain_interval_s",
    "dr_drill_interval_s",
    "dr_drills",
    "approval_port",
)
ORCHESTRATOR_CREDENTIAL = "Orchestrator"
PLACEHOLDER_MARKS = (
    "example.com",
    "192.0.2.",
    "198.51.100.",
    "203.0.113.",
    "REPLACE_AT_",
    "changeme",
)
ENV_TOKEN = "AAP_TOKEN"
# the gateway and the TLS setting as the platform's own credential type
# injects them into a job (the first set wins)
ENV_URL = ("AAP_HOSTNAME", "CONTROLLER_HOST")
ENV_VERIFY = ("AAP_VALIDATE_CERTS", "CONTROLLER_VERIFY_SSL")
TIMEOUT_SECONDS = 60
# the gateway answers 500, 502, 503, 504 and also 403 while the platform is
# busy, for minutes at a time; a read is retried for this long before the
# audit gives up (a write is retried on those answers too, a dropped
# connection only on a read, whose repeat is harmless)
RETRY_ATTEMPTS = 24
RETRY_PAUSE_SECONDS = 5
TRANSIENT_STATUS = (403, 500, 502, 503, 504)
# the activation list takes about ten seconds on a platform whatever the
# page size, at the gateway's limit, and a list the gateway times out
# ejects the API for a while; a name= query (a case-insensitive substring
# filter, the only name filter the API declares) answers in a second, so
# activations are read one by one, by the names the rulebook files imply,
# and get_by_name keeps the exact match itself
RULEBOOKS_DIR = ROOT / "extensions" / "eda" / "rulebooks" / "platform"
DELETE_WAIT_SECONDS = 120
NAME_WAIT_SECONDS = 300
NAME_TAKEN = "activation with this name already exists"
BODY_UNREADABLE = "(body unreadable)"


class AuditError(Exception):
    """The platform could not be read or written as asked."""


def env_url():
    """The gateway from the environment, without an /api/... path the
    credential's host may carry; empty when unset."""
    for name in ENV_URL:
        value = os.environ.get(name, "").strip()
        if value:
            return re.sub(r"/api/.*$", "", value.rstrip("/"))
    return ""


def env_insecure():
    """True when the environment says not to verify the certificate."""
    for name in ENV_VERIFY:
        value = os.environ.get(name, "").strip().lower()
        if value:
            return value in ("false", "0", "no", "off")
    return False


# ---------------------------------------------------------------- the maths
def expected_extra_vars(example, site, organization, orchestrator_attached):
    """What the seed renders: the site file over the example, minus the
    credential-injected and the standalone-only keys, plus
    aap_organization."""
    merged = dict(example or {})
    merged.update(site or {})
    for key in INJECTED + STANDALONE_ONLY:
        merged.pop(key, None)
    if orchestrator_attached:
        merged.pop("orchestrator_url", None)
    merged["aap_organization"] = organization
    return merged


def placeholders(variables, allow=()):
    """(key, value) pairs whose value is still an example placeholder. The
    orchestrator URL only counts while the orchestrator route is on."""
    found = []
    enabled = bool(variables.get("orchestrator_enabled", False))
    for key, value in sorted(variables.items()):
        if key in allow:
            continue
        if key == "orchestrator_url" and not enabled:
            continue
        text = json.dumps(value, default=str) if not isinstance(value, str) else value
        if any(mark in text for mark in PLACEHOLDER_MARKS):
            found.append((key, value))
    return found


def diff_vars(expected, live):
    """Keys the live activation lacks, has extra, or carries another value
    for; a standalone-only key it carries is none of these."""
    missing = sorted(k for k in expected if k not in live)
    extra = sorted(k for k in live if k not in expected and k not in STANDALONE_ONLY)
    changed = {
        k: (expected[k], live[k])
        for k in sorted(expected)
        if k in live and live[k] != expected[k]
    }
    return {"missing": missing, "extra": extra, "changed": changed}


def live_vars(detail):
    """The activation's extra vars as a mapping (empty when absent)."""
    live = yaml.safe_load(detail.get("extra_var") or "") or {}
    return live if isinstance(live, dict) else None


def has_drift(detail, expected):
    """True when the activation's vars differ from the expected ones."""
    live = live_vars(detail)
    if live is None:
        return True
    diff = diff_vars(expected, live)
    return bool(diff["missing"] or diff["extra"] or diff["changed"])


def _short(value):
    text = json.dumps(value, default=str) if not isinstance(value, str) else value
    return text if len(text) <= 60 else text[:57] + "..."


def audit_activation(detail, expected, allow=()):
    """One activation's problems as text lines; an empty list is a clean one."""
    live = live_vars(detail)
    if live is None:
        return ["extra vars are not a mapping"]
    problems = []
    diff = diff_vars(expected, live)
    for key in diff["missing"]:
        problems.append(f"missing {key} (expected {_short(expected[key])})")
    for key in diff["extra"]:
        problems.append(f"extra {key}")
    for key, (want, got) in diff["changed"].items():
        problems.append(f"{key} is {_short(got)}, expected {_short(want)}")
    for key, value in placeholders(live, tuple(allow) + STANDALONE_ONLY):
        problems.append(f"placeholder {key}={_short(value)}")
    if not detail.get("is_enabled", True):
        problems.append("disabled")
    status = detail.get("status")
    if status and status != "running":
        problems.append(f"status {status}")
    return problems


# ------------------------------------------------------------ the platform
class Client:
    def __init__(self, url, token, insecure=False, retry_attempts=None):
        self.base = url.rstrip("/")
        self.retry_attempts = (
            RETRY_ATTEMPTS if retry_attempts is None else retry_attempts
        )
        self.token = token
        self.context = ssl.create_default_context()
        if insecure:
            self.context.check_hostname = False
            self.context.verify_mode = ssl.CERT_NONE

    def request(self, method, path, body=None, retries=None):
        retries = self.retry_attempts if retries is None else retries
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(
            self.base + path,
            data=data,
            method=method,
            headers={
                "Authorization": "Bearer " + self.token,
                "Content-Type": "application/json",
            },
        )
        for attempt in range(retries):
            try:
                with urllib.request.urlopen(
                    request, context=self.context, timeout=TIMEOUT_SECONDS
                ) as response:
                    raw = response.read()
                    status = response.status
            except urllib.error.HTTPError as exc:
                if exc.code in TRANSIENT_STATUS and attempt + 1 < retries:
                    time.sleep(RETRY_PAUSE_SECONDS)
                    continue
                try:
                    detail = exc.read()[:300].decode(errors="replace")
                except (OSError, http.client.HTTPException):
                    detail = BODY_UNREADABLE
                raise AuditError(f"{method} {path}: HTTP {exc.code} {detail}") from None
            except (urllib.error.URLError, OSError, http.client.HTTPException) as exc:
                if method == "GET" and attempt + 1 < retries:
                    time.sleep(RETRY_PAUSE_SECONDS)
                    continue
                raise AuditError(f"{method} {path}: {exc}") from None
            if not raw:
                return status, None
            try:
                return status, json.loads(raw)
            except ValueError:
                raise AuditError(
                    f"{method} {path}: HTTP {status} with a body that is not JSON: "
                    f"{raw[:100]!r}"
                ) from None
        raise AuditError(f"{method} {path}: gave up after {retries} attempts")

    def get_by_name(self, name):
        """The activation of exactly that name, or None. The API's name=
        filter is a substring match answered in pages, so every page is read
        and the exact match is kept here."""
        path = "/api/eda/v1/activations/?name=" + urllib.parse.quote(name)
        rows = [a for a in self.list_all(path) if a.get("name") == name]
        return rows[0] if rows else None

    def list_activations(self, names):
        """The activations among `names` that exist, read one by one."""
        found = []
        for name in names:
            activation = self.get_by_name(name)
            if activation is not None:
                found.append(activation)
        return found

    def list_all(self, path):
        items = []
        while path:
            status, page = self.request("GET", path)
            if not isinstance(page, dict):
                raise AuditError(f"GET {path}: the answer is not an object")
            items.extend(page.get("results", []))
            nxt = page.get("next")
            if nxt and nxt.startswith("http"):
                nxt = nxt[nxt.index("/api/") :] if "/api/" in nxt else None
            path = nxt
        return items


def expected_names(rulebooks_dir):
    """The activation the seed creates for each platform rulebook file."""
    return [
        PREFIX + path.stem for path in sorted(pathlib.Path(rulebooks_dir).glob("*.yml"))
    ]


def _ref(detail, key):
    value = detail.get(key)
    return value.get("id") if isinstance(value, dict) else detail.get(key + "_id")


def orchestrator_attached(detail):
    return any(
        ORCHESTRATOR_CREDENTIAL.lower() in str(c.get("name", "")).lower()
        for c in detail.get("eda_credentials", [])
        if isinstance(c, dict)
    )


def recreate(client, detail, extra_var_text, say, wait_seconds=360, enabled=None):
    """Delete the activation and create it again with new extra vars and the
    same everything else (the enabled flag too, unless `enabled` says
    otherwise), saying what happens as it happens; returns the new
    activation's id and status."""
    old_id = detail["id"]
    name = detail["name"]
    body = {
        "name": name,
        "description": detail.get("description") or "",
        "project_id": _ref(detail, "project"),
        "rulebook_id": _ref(detail, "rulebook"),
        "decision_environment_id": _ref(detail, "decision_environment"),
        "organization_id": _ref(detail, "organization"),
        "extra_var": extra_var_text,
        "eda_credentials": [
            c["id"] for c in detail.get("eda_credentials", []) if isinstance(c, dict)
        ],
        "restart_policy": detail.get("restart_policy") or "on-failure",
        "log_level": detail.get("log_level") or "error",
        "is_enabled": (
            bool(detail.get("is_enabled", True)) if enabled is None else bool(enabled)
        ),
    }
    missing = [
        k
        for k in (
            "project_id",
            "rulebook_id",
            "decision_environment_id",
            "organization_id",
        )
        if not body[k]
    ]
    if missing:
        raise AuditError(f"{name}: cannot recreate, the detail lacks {missing}")
    say(f"deleting {name} (id {old_id}); its Rule Audit rows stay under that id")
    client.request("POST", f"/api/eda/v1/activations/{old_id}/disable/", {})
    time.sleep(5)
    delete_note = ""
    try:
        client.request("DELETE", f"/api/eda/v1/activations/{old_id}/")
    except AuditError as exc:
        # a delete the gateway answered with a 5xx may have been carried out, and
        # its retry is then refused (404, or 409 while deleting): the list decides
        delete_note = f" (the delete was answered {str(exc)[-100:]})"
        say(f"the delete of {name} was answered {str(exc)[-100:]}; watching the list")
    # the list decides whether the delete went through; while the gateway
    # cannot be read the wait lasts the name-release window, so a busy
    # platform does not leave the activation deleted and not recreated
    started = time.monotonic()
    list_error = None
    gone = False
    while time.monotonic() - started < (
        NAME_WAIT_SECONDS if list_error else DELETE_WAIT_SECONDS
    ):
        time.sleep(5)
        try:
            current = client.get_by_name(name)
        except AuditError as exc:
            list_error = exc
            say(f"could not read the activations list ({exc}); trying again")
            continue
        list_error = None
        if current is None or current.get("id") != old_id:
            gone = True
            break
    if not gone:
        if list_error is not None:
            raise AuditError(
                f"{name}: the activations list could not be read for "
                f"{NAME_WAIT_SECONDS} s after the delete ({list_error})"
                f"{delete_note}; check whether id {old_id} is gone, then run "
                "aap/seed.yml to create it again"
            )
        raise AuditError(
            f"{name}: id {old_id} still listed {DELETE_WAIT_SECONDS} s after the delete{delete_note}; not recreating"
        )
    expected = yaml.safe_load(extra_var_text) or {}
    status = created = None
    last_error = ""
    deadline = time.monotonic() + NAME_WAIT_SECONDS
    while True:
        try:
            status, created = client.request("POST", "/api/eda/v1/activations/", body)
            if isinstance(created, dict) and created.get("id") is not None:
                break
            last_error = f"POST answered {status} with no activation in the body"
            created = None
        except AuditError as exc:
            last_error = str(exc)
        # The create did not come back whole. Either the controller still holds
        # the name after the delete, or it carried the create out and the
        # gateway lost the answer (a 5xx, a timeout, an empty body, then
        # "already exists" on the retry): look the name up before deciding.
        found = None
        try:
            summary = client.get_by_name(name)
            if summary is not None and summary.get("id") != old_id:
                status, found = client.request(
                    "GET", f"/api/eda/v1/activations/{summary['id']}/"
                )
        except AuditError as exc:
            say(
                f"could not look {name} up after the failed create ({exc}); trying again"
            )
        if isinstance(found, dict) and found.get("id") is not None:
            if has_drift(found, expected):
                raise AuditError(
                    f"{name}: deleted (was id {old_id}) and an activation of that "
                    f"name appeared as id {found['id']} with other extra vars; "
                    "not touching it"
                )
            say(
                f"the create of {name} had gone through as id {found['id']} "
                "although the gateway answered an error; keeping it"
            )
            created = found
            break
        name_held = NAME_TAKEN in last_error
        refused = (
            re.match(r"POST \S+: HTTP 4\d\d ", last_error)
            and not name_held
            and BODY_UNREADABLE not in last_error
        )
        if refused:
            # the controller refused the body; no amount of waiting changes that
            raise AuditError(
                f"{name}: deleted (was id {old_id}) and the controller refused the "
                f"create: {last_error}; fix the cause, then run aap/seed.yml to "
                "create it again"
            )
        if time.monotonic() >= deadline:
            raise AuditError(
                f"{name}: deleted (was id {old_id}) but no create went through in "
                f"{NAME_WAIT_SECONDS} s (last answer: {last_error}); "
                "run aap/seed.yml to create it again"
            )
        if name_held:
            say(f"the controller still holds the name {name}; waiting")
        else:
            say(f"the create of {name} failed ({last_error[-100:]}); trying again")
        time.sleep(5)
    if not isinstance(created, dict) or "id" not in created:
        raise AuditError(
            f"{name}: deleted (was id {old_id}) but the create answered {status} "
            f"{str(created)[:200]}; run aap/seed.yml to create it again"
        )
    new_id = created["id"]
    say(f"created {name} as id {new_id}")
    deadline = time.monotonic() + wait_seconds
    state = created.get("status")
    while time.monotonic() < deadline:
        time.sleep(10)
        try:
            status, current = client.request(
                "GET", f"/api/eda/v1/activations/{new_id}/"
            )
        except AuditError as exc:
            say(f"could not read {name} (id {new_id}) ({exc}); still waiting")
            continue
        state = current.get("status") if isinstance(current, dict) else state
        if state == "running":
            break
    return new_id, state


# -------------------------------------------------------------------- main
def _line(entry):
    if not entry["problems"]:
        return f"{entry['name']}: ok ({entry['status']})"
    return f"{entry['name']} (id {entry['id']}): " + "; ".join(entry["problems"])


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="activation_audit",
        description="Compare the extra vars of each activation named for a platform "
        "rulebook file with what the seed would render; optionally recreate the "
        "drifted ones.",
    )
    parser.add_argument(
        "--url",
        default="",
        help="the platform gateway, e.g. https://aap.example.com (default: "
        "AAP_HOSTNAME or CONTROLLER_HOST in the environment)",
    )
    parser.add_argument(
        "--vars",
        required=True,
        metavar="FILE",
        help="the site vars file the seed uses (FAEDA_VARS)",
    )
    parser.add_argument(
        "--example",
        default=str(ROOT / "vars" / "example.yml"),
        metavar="FILE",
        help="the example vars file the site file is laid over (default vars/example.yml)",
    )
    parser.add_argument(
        "--rulebooks",
        default=str(RULEBOOKS_DIR),
        metavar="DIR",
        help="the platform rulebooks directory; one activation named for each file "
        "is read (default extensions/eda/rulebooks/platform)",
    )
    parser.add_argument(
        "--organization",
        default="FlashArray",
        help="aap_organization (default FlashArray)",
    )
    parser.add_argument(
        "--allow",
        action="append",
        default=[],
        metavar="KEY",
        help="accept a placeholder value for this key (repeatable)",
    )
    parser.add_argument(
        "--recreate",
        action="store_true",
        help="delete and recreate every activation whose vars differ from the expected ones",
    )
    parser.add_argument(
        "--all",
        action="store_true",
        help="with --recreate, recreate every activation, drifted or not: an "
        "activation keeps the credential values it was created with, so a "
        "rotated token reaches it only when it is created again",
    )
    parser.add_argument(
        "--enable",
        action="store_true",
        help="with --recreate, create the new activation enabled whatever flag the "
        "old one carried (after a sweep disabled it)",
    )
    parser.add_argument(
        "--insecure",
        action="store_true",
        help="do not verify the TLS certificate (default: AAP_VALIDATE_CERTS or "
        "CONTROLLER_VERIFY_SSL false in the environment)",
    )
    parser.add_argument(
        "--retry-minutes",
        type=float,
        default=RETRY_ATTEMPTS * RETRY_PAUSE_SECONDS / 60,
        metavar="N",
        help="how long to keep retrying the gateway's transient answers (5xx, 403, a "
        "dropped connection on a read) before giving up (default 2; a nightly "
        "check that must outlast another job's load passes more)",
    )
    parser.add_argument("--json", action="store_true", help="print the report as JSON")
    args = parser.parse_args(argv)
    if args.all and not args.recreate:
        parser.error("--all needs --recreate")

    token = os.environ.get(ENV_TOKEN, "")
    if not token:
        parser.error(f"set {ENV_TOKEN} in the environment")
    url = args.url or env_url()
    if not url:
        parser.error(f"give --url or set {ENV_URL[0]} in the environment")
    insecure = args.insecure or env_insecure()
    try:
        example = yaml.safe_load(pathlib.Path(args.example).read_text()) or {}
        site = yaml.safe_load(pathlib.Path(args.vars).read_text()) or {}
    except (OSError, yaml.YAMLError) as exc:
        parser.error(f"cannot read the vars files: {exc}")
    names = expected_names(args.rulebooks)
    if not names:
        parser.error(f"no *.yml rulebook in {args.rulebooks}; give --rulebooks")
    absent = []

    # progress goes to stdout as it happens, or to stderr when stdout is the JSON report
    def say(text):
        print(text, file=sys.stderr if args.json else sys.stdout)

    client = Client(
        url,
        token,
        insecure=insecure,
        retry_attempts=max(1, round(args.retry_minutes * 60 / RETRY_PAUSE_SECONDS)),
    )
    report = []
    try:
        activations = client.list_activations(names)
        absent[:] = [n for n in names if n not in {a.get("name") for a in activations}]
        if absent:
            print(
                "not created (the seed makes them): " + ", ".join(absent),
                file=sys.stderr,
            )
        if not activations:
            print(
                f"activation_audit: no activation named {PREFIX}* found",
                file=sys.stderr,
            )
            return 1
        for summary in sorted(activations, key=lambda a: a["name"]):
            status, detail = client.request(
                "GET", f"/api/eda/v1/activations/{summary['id']}/"
            )
            if not isinstance(detail, dict):
                raise AuditError(
                    f"GET /api/eda/v1/activations/{summary['id']}/: "
                    "the answer is not an object"
                )
            attached = orchestrator_attached(detail)
            expected = expected_extra_vars(example, site, args.organization, attached)
            problems = audit_activation(detail, expected, args.allow)
            entry = {
                "name": detail["name"],
                "id": detail["id"],
                "status": detail.get("status"),
                "problems": problems,
                "drift": has_drift(detail, expected),
            }
            if (entry["drift"] or args.all) and args.recreate:
                stuck = placeholders(expected, args.allow)
                if stuck:
                    entry["problems"].append(
                        "expected vars still carry placeholder "
                        + ", ".join(k for k, _ in stuck)
                        + "; fix the site file before recreating"
                    )
                    entry["not_recreated"] = True
                else:
                    if not args.json:
                        say(_line(entry))
                    text = yaml.safe_dump(
                        expected, default_flow_style=False, sort_keys=False
                    )
                    new_id, state = recreate(
                        client, detail, text, say, enabled=True if args.enable else None
                    )
                    entry["recreated"] = {
                        "old_id": detail["id"],
                        "new_id": new_id,
                        "status": state,
                    }
                    report.append(entry)
                    continue
            report.append(entry)
            if not args.json:
                say(_line(entry))
    except AuditError as exc:
        # say what was done before the failure, so the old -> new ids survive it
        for entry in report:
            if entry.get("recreated"):
                r = entry["recreated"]
                print(
                    f"{entry['name']}: recreated as id {r['new_id']} ({r['status']}); was id {r['old_id']}",
                    file=sys.stderr,
                )
        print(f"activation_audit: {exc}", file=sys.stderr)
        return 1

    wrong = 0
    for entry in report:
        recreated = entry.get("recreated")
        if recreated:
            if recreated["status"] != "running":
                wrong += 1
            continue
        if entry["problems"]:
            wrong += 1
    if args.json:
        print(json.dumps(report, indent=2, default=str))
    else:
        for entry in report:
            if entry.get("recreated"):
                r = entry["recreated"]
                print(
                    f"    {entry['name']}: recreated as id {r['new_id']} ({r['status']}); "
                    f"the old id {r['old_id']} keeps its Rule Audit rows"
                )
    print(
        f"activation_audit: {len(report)} activation(s), {wrong} wrong"
        + (f", {len(absent)} not created" if absent else "")
        + (
            (", all recreated" if args.all else ", drifted ones recreated")
            if args.recreate
            else ""
        ),
        file=sys.stderr,
    )
    return 1 if wrong else 0


if __name__ == "__main__":
    sys.exit(main())
