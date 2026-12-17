# flasharray-eda

Event-Driven Ansible for standalone Everpure FlashArrays.

A FlashArray already exposes the three things an event-driven loop needs:
a cursorable alert log, an attributable audit log, and its own performance
and capacity history. This project turns those into `ansible-rulebook`
events and acts on them through the `everpure.flasharray` collection. No
Pure1, no Fusion and no external monitoring stack are required; a
Prometheus/Alertmanager path exists for sites that already run one.

Status: a prototype, not a supported product. The rulebooks, the platform
seed, the orchestrator workflows and the Slack bot are exercised against
two Purity//FA 6.10.6 arrays, an Ansible Automation Platform 2.7
installation, a live Prometheus and a live automation orchestrator (the
upstream code of the 2026.8 release). Further reading:

- [docs/VERIFICATION.md](docs/VERIFICATION.md): what is proven on hardware
  and what is replayed from fixtures;
- [docs/DESIGN.md](docs/DESIGN.md): the design and scope;
- [docs/HARDWARE_NOTES.md](docs/HARDWARE_NOTES.md): the array, SDK and
  rulebook behaviour the rules are written around.

Three transports feed the same rulebooks and the same playbooks:

```mermaid
flowchart LR
  subgraph fa["FlashArray"]
    rest["REST API<br/>alerts, audits, hardware, space,<br/>performance, replication, config"]
    slog["syslog<br/>purity.alert / purity.audit / purity.test"]
    om["OpenMetrics exporter<br/>(Purity 6.7+)"]
  end
  subgraph rb["ansible-rulebook"]
    events["purefa_events<br/>(pull, seven signals)"]
    pes["purefa_syslog<br/>(push, UDP/TCP)"]
    am["ansible.eda.alertmanager"]
    rules["rulebooks<br/>gated by maintenance windows,<br/>automation_users and per-site switches"]
  end
  prom["Prometheus rules<br/>+ Alertmanager"]
  pb["playbooks<br/>everpure.flasharray modules"]
  rest -->|poll| events --> rules
  slog -->|UDP/TCP| pes --> rules
  om -->|scrape| prom -->|webhook| am --> rules
  rules -->|run_playbook| pb -->|"revert, light, cap, snapshot, ask"| fa
```

## Quick start

Requirements:

- Python 3.9+ and Java 17+ (for ansible-rulebook).
- ansible-rulebook 1.3.x and ansible-core 2.17, the tested versions;
  `requirements.txt` holds the minimums.
- `everpure.flasharray` >= 1.46.0 and `ansible.eda` >= 2.13.0
  (`requirements.yml`).
- py-pure-client >= 1.94.1.
- Purity//FA 6.10.6 (REST 2.46) is the tested array release.

```
python3 -m venv venv && . venv/bin/activate
# Python packages, the two collections, then this repository as a collection
make deps
# fill in: URLs and tokens for both arrays, APPROVAL_TOKEN,
# GIT_WEBHOOK_SECRET; optional AO_CLIENT_*, SLACK_WEBHOOK_URL, LLM_*
cp env.example ~/.flasharray-eda.env && chmod 600 ~/.flasharray-eda.env
# edit: arrays, absolute paths (alert_log, request_dir, baseline_dir),
# baselines, thresholds, switches
cp vars/example.yml vars/local-lab.yml
cp inventory/example.yml inventory/local-lab.yml
./run.sh extensions/eda/rulebooks/alerts.yml -v
```

The repository is the collection `sdodsley.flasharray_eda` (`galaxy.yml` at
the root). The rulebooks name their event sources by FQCN,
`sdodsley.flasharray_eda.purefa_events` and
`sdodsley.flasharray_eda.purefa_syslog`, and ansible-rulebook resolves them
from an installed collection. `make collection` (the last step of
`make deps`) builds the tarball into `build/` and installs it under
`./collections`; [docs/PACKAGING.md](docs/PACKAGING.md) has the details.

`run.sh` sources `env.sh`, which prepares the environment:

- loads `~/.flasharray-eda.env` (override with `FAEDA_ENV`);
- activates `./venv` (`FAEDA_VENV`), or else expects `ansible-rulebook` on
  the PATH and says so;
- puts `./collections` (when that directory exists) and
  `~/.ansible/collections` on `ANSIBLE_COLLECTIONS_PATH`, which is where
  the FQCN sources resolve from;
- defaults `FAEDA_VARS` to `vars/local-lab.yml` and `FAEDA_INVENTORY` to
  `inventory/local-lab.yml`.

`run.sh` then starts the rulebook. It hands `APPROVAL_TOKEN` and
`GIT_WEBHOOK_SECRET`, and the optional orchestrator and Slack variables,
to ansible-rulebook with `--env-vars` when they are set in the
environment. That is how the webhook rulesets read the first two:
`{{ APPROVAL_TOKEN }}` in a rulebook is an environment variable, not a
vars-file key.

Three things to get right on the first run:

- **Arrays.** The example vars and inventory name two arrays. Either fill in
  both the `ARRAY_A_*` and `ARRAY_B_*` pairs in the env file, or remove
  `array-b` from `purefa_arrays`, from the inventory and from the
  `dr_drills` entry. The source plugin refuses to start when a listed
  array's environment variables are empty.
- **Paths.** `alert_log` and `request_dir` default under `/var`, which needs
  root or a directory created and chowned beforehand; for a local run point
  them at a directory the rulebook user can write. `baseline_dir` is a
  separate checkout of the baseline repository
  ([baseline/README.md](baseline/README.md)), not this tree. The `/var` and
  `/opt` defaults are the decision-environment image layout.
- **Credentials.** Tokens and URLs reach the plugin through
  `api_token_env` / `fa_url_env` and the playbooks through the inventory's
  `lookup('env', ...)`, so no vars file holds a secret. Give the polling
  token a read-only array role; the plugin only issues GETs. The remediation
  playbooks use the inventory credential, which should be a dedicated
  service account named in `automation_users`. The plugin also counts
  the user of its own token as the automation, read from each array, so
  a token both share is covered even when the list is out of date; the
  syslog rulebook goes by the list alone.

## What it does

| Rulebook | Source | Fires on | Action |
| --- | --- | --- | --- |
| `alerts.yml` | alerts, tick | alert opened, reopened or raised in severity; alert resolved (`closing`); a tick (standalone; on the platform the seed's quarter-hour schedule); a second tick when `explain_alerts` is true | routes through the alert-code runbook map: notify, ticket, or per-code tasks, with the array's own action text and KB link; the digest of held notifications; a model's words on the routed alerts ([Model text](#model-text)) |
| `change_control.yml` | audits, webhook | a governed setting changed by anyone but the automation account; a destructive command by a human; a signed git push | reconcile from the git baseline (NTP, DNS) and report who; notify; apply the baseline forward |
| `config_drift.yml` | config | NTP, DNS, LDAP, SafeMode/eradication, admin auth settings vs baseline (poll-based fallback); no enabled alert watcher, or the watchers off the baseline; a certificate inside its warning days or expired; a KMIP server failing its test | NTP and DNS reapplied; the rest notify |
| `health.yml` | health | hardware component not ok; drive not healthy; controller failover; a host's paths degraded or critical, and recovered; maintenance window; remote assist | hardware component not ok: identify LED + notify, cleared again when it recovers, logged only inside a maintenance window; drive not healthy, controller failover, host paths: notify; maintenance window, remote assist: logged |
| `replication.yml` | replication + protection, tick | connection down or paths failed; replica link paused, unhealthy, lag over RPO (escalates after N polls); stretched pod member offline / recovered; protection group overdue or stuck; a group's replication schedule off with a target set, or a local group's snapshot schedule off with members; volumes with no protection group and no replicated pod; local snapshots only, groups without SafeMode or below the retention minimum (per-site switches); members removed from a group; a tick (standalone; on the platform the seed's nightly schedule) | notify; move host preferred arrays to the online side and back; replicate now (with `orchestrator_enabled`, an approval in the orchestrator first); DR drill (copy a volume from the latest replicated snapshot on the target, verify, destroy) |
| `capacity.yml` | telemetry, webhook | used % over threshold; days-to-full from the array's 7-day history; an approval (bearer token) | approval request with request id; reclaim pending-eradication objects only when approved |
| `performance.yml` | telemetry | noisy neighbour on a hot array; capped volume back to normal; array write latency vs the same half hour last week | temporary IOPS cap with an `eda/qos_cap` tag on the array (a member of a volume group with its own QoS: notify, or cap the group, by `qos_cap_scope`); cap lifted; notify |
| `anomaly.yml` | telemetry + audits | data reduction drop + snapshot or write surge + a human destroying snapshots, all on one array inside 15 minutes | snapshot every local protection group now, lengthen the eradication delay, page |
| `syslog.yml` | purefa_syslog | `purity.audit` / `purity.alert` / `purity.test` lines pushed by the array | fast notification seconds after the fact; a test line (the weekly self-check's) is recorded on receipt |
| `alertmanager.yml` | ansible.eda.alertmanager | alerts from `prometheus/flasharray.rules.yml` on the native OpenMetrics exporter | the same playbooks, no custom code on the array side |

Gates decide what each event allows:

- `maintenance_active` (one cached `/maintenance-windows` read per array)
  travels on alert, audit, hardware, host-connectivity, replication and
  protection events. It holds back the alert runbooks, the reconcile, the
  identify LED, the preferred-array move, replicate-now and the host-path
  and protection notifications. Config and telemetry events carry no such
  flag, so the NTP and DNS reapply and the QoS cap run inside a window
  too.
- `automation_users`, and the user of the event source's own API token,
  keep the audit-driven rules (reconcile, protect-now) from reacting to
  the automation's own changes.
- Three per-site switches fall back to notify: `qos_auto_cap`,
  `activecluster_auto_prefer` and `replication_auto_replicate_now`. The
  reapply, the reconcile, the identify LED, protect-now and the DR drill
  have no switch.
- `orchestrator_enabled` moves the capacity and overdue-replication
  decisions into the automation orchestrator.

Every record a playbook writes to the alert log carries `time`, `kind`,
`severity` and `array`. Notifications also go to Slack when a webhook is
configured ("Notifications" below).

## Layout

```
galaxy.yml, meta/runtime.yml           the repository root is the collection sdodsley.flasharray_eda (docs/PACKAGING.md)
extensions/eda/plugins/event_source/   purefa_events.py (REST pull, seven signals), purefa_syslog.py (push)
extensions/eda/plugins/event_filter/   plain_text.py (event text as plain text, for the stock listener sources)
extensions/eda/rulebooks/              one rulebook per domain (table above), sources named by FQCN;
                                       platform/ holds the generated variants for EDA Controller activations
playbooks/                             notify, digest, explain_alerts, remediate_*, reconcile, apply_baseline, identify_led, replicate_now, dr_promote, dr_demote,
                                       preferred_array, dr_drill, dr_switchover, alertmanager_silence, capacity_request/reclaim, qos_cap, protect_now,
                                       expand_volume, orchestrator_post, self_check, definitions_check,
                                       alert_runbook (+ runbooks/<code>.yml, included relative to the playbook)
playbooks/tasks/llm_text.yml           optional model text: the one place a playbook asks a language model, with its
                                       client playbooks/library/llm_chat.py and the endpoint check playbooks/llm_check.yml
orchestrator/                          workflow definitions for the automation orchestrator and job_templates.txt
                                       (orchestrator/README.md)
tools/ao_lint.py                       offline linter for those definitions (`make lint-ao`)
tools/ao_sync.py                       imports the definitions into an orchestrator (orchestrator/README.md, "Importing")
tools/platform_rulebooks.py            generates extensions/eda/rulebooks/platform/ from the standalone rulebooks
tools/activation_restart.py            after a host reboot, starts every enabled FlashArray activation that is not
                                       running; --reset restores their restart allowances (aap/README.md, "After a host reboot")
tools/activation_audit.py              checks every FlashArray activation's extra vars against the vars files;
                                       --recreate recreates the drifted ones, --recreate --all every one after a
                                       credential rotation (aap/README.md, "Checking the activations")
tools/llm_eval.py                      scores one or more models on the fixed cases under tests/fixtures/llm/
slack/approval_bot.py                  Slack Socket Mode bot: approval cards with Approve/Reject buttons for the orchestrator
                                       and the controller (slack/README.md)
aap/                                   seed.yml, vars, inventory and credential types that build the AAP 2.7 objects
                                       (credentials, templates, workflow, schedules, activations);
                                       execution and decision environment definitions (aap/README.md)
baseline/                              schema of the git baseline (README); the real files live in a separate checkout
prometheus/                            flasharray.rules.yml (alert rules for the native exporter, for the Prometheus
                                       server), prometheus.example.yml and alertmanager.example.yml (scrape and routing)
decision-environment/                  Containerfile and ansible-builder definition on ansible-rulebook v1.3.2; both build and
                                       install the collection (see below)
vars/example.yml, inventory/example.yml  copy to vars/local-<site>.yml and inventory/local-<site>.yml (gitignored)
env.example, env.sh, run.sh            env file template, shared environment setup, launcher
tests/                                 unit/ (no array needed), mock_orchestrator.py, lab induction playbooks, fixtures,
                                       replay rulebooks, e2e_*.sh (everything they write goes under tests/out/)
docs/                                  DESIGN.md (design and scope), VERIFICATION.md (what is exercised on hardware),
                                       HARDWARE_NOTES.md (array and rulebook behaviour), ORCHESTRATOR.md (the handoff
                                       contract), PACKAGING.md (the collection, its build and the decision environment)
Makefile                               `make check` runs what CI runs; `make collection` builds and installs the
                                       collection; `make de` builds the image
requirements.txt, requirements.yml     Python packages and the two collections (everpure.flasharray >= 1.46.0)
```

## The source plugins

`purefa_events` polls one or more arrays with py-pure-client and emits plain
fact events; policy lives in the rulebooks. `arrays` is a list, or a JSON
string that decodes to one, so a platform credential can inject it as a
single variable. One instance runs several signals, each on its own
interval, and every REST call is bounded by `request_timeout` (default
30 s):

| Signal | Endpoints | Events |
| --- | --- | --- |
| alerts | `/alerts` (state != closed), diffed locally | `purefa_alert` with transition initial / opened / updated / reopened / closing / closed |
| audits | `/audits` newest N, cut at a local time cursor | `purefa_audit` with user, command, subcommand, arguments, by_automation |
| health | `/hardware`, `/drives`, `/controllers`, `/hosts`, `/maintenance-windows`, `/support` | `purefa_health` (hosts_degraded), `purefa_hardware` per issue, `purefa_controller_failover`, `purefa_host_connectivity` per degraded host (status, details, recovered) |
| telemetry | `/arrays/space` (+ 7-day history), `/volumes/space` (growth tracked across the `growth_volumes`, default 500, largest live volumes), `/arrays/performance` (+ same half hour last week), `/volumes/performance` top N (plus any volume tagged `eda/qos_cap`, whatever its rank), volume QoS and tags | `purefa_capacity` (days_to_full, top growers, pending eradication, drr_drop, snapshot_surge), `purefa_array_performance` (baseline ratios, write_surge), `purefa_volume_performance` (streak counters, iops share, QoS limit, eda_capped) |
| replication | `/array-connections` (+ paths), `/pod-replica-links`, `/pods` (stretched), `/protection-groups` (+ targets, transfers) | `purefa_array_connection` (failed paths), `purefa_replica_link` (rpo_breached, breach streak, paused_for_s), `purefa_stretched_pod` (online/offline arrays, recovered), `purefa_pg_replication` (overdue, stuck, schedule_disabled_with_targets, snapshot_schedule_disabled) |
| protection | `/volumes`, `/protection-groups` (+ volumes, hosts, host-groups), `/connections`, `/pods` | `purefa_protection_posture` (unprotected, local_only, groups_unlocked, groups_short_retention, members_removed), `purefa_protection_finding` per finding present |
| config | `/arrays`, `/dns`, `/directory-services`, `/admins/settings`, `/syslog-servers`, `/smtp-servers`, `/alert-watchers`, `/support`, `/certificates`, `/kmip` (+ test) | `purefa_config` (alert watchers with their state), `purefa_certificate` per certificate (days_left), `purefa_kmip` per server (ok, failures) |

Every event carries `array`; alert, audit, hardware, host-connectivity,
replication and protection events also carry `maintenance_active`. A poll
failure arrives as `purefa_poll_error` and polling continues. The plugin
docstrings hold the full argument and field lists.

`purefa_syslog` listens on UDP and TCP for the array's syslog and emits
`purefa_syslog` with the audit fields parsed. Purity writes a command record
(`[user (local)]@array(id) purevol destroy v1. Message ID: N ...`) for
every CLI, GUI and REST command and a `Key: 'value'` record for sessions;
both become `user`, `action`, `command`, `result` and the rest. Four
options shape what it emits:

- `programs`: the syslog programs to keep. An array forwards its
  controllers' whole system log to a syslog target, so the default keeps
  `purity.alert`, `purity.audit` and `purity.test` and drops everything
  else; `all` passes the rest through as kind `other`.
- `system_users`: the array's own service accounts, which count as
  automation.
- `allowed_sources`: the senders the listener accepts (empty = any).
- `arrays`: maps an array's own name or its syslog hostname to the
  inventory name. The message's "Array name" field is tried first, then
  the syslog hostname, which is the controller's.

Every string in an event is plain text. Both event sources break template
markers (`{{`, `{%`, `{#`, `#jinja2`) and the vault header
(`$ANSIBLE_VAULT`) with a space in the text they emit, and add a space
after a `{`, a `#` or a `$` that ends a string. They do so wherever the
text came from: an alert summary, an audit's arguments, a REST error, a
syslog line. The `sdodsley.flasharray_eda.plain_text` event filter does
the same for the stock sources whose text comes from outside the array:
the listener rulebooks put it on `ansible.eda.alertmanager` and
`ansible.eda.webhook`, and a rulebook of your own can add it to any source
the same way. The text stays readable, and the rules and the playbooks
handle it as data. Three conventions in the rules and playbooks go with
it:

- A rule string that opens with an event field is one expression ending
  in `| pprint`, in parentheses when it joins several parts
  (`{{ (a ~ ': ' ~ b) | pprint }}`). The playbook then receives the value
  as it was: text that looks like a number or a list stays text.
- A rule string that carries a field later on opens with a plain word.
- A playbook that stores such text in a fact ends the expression with
  `| string`.

The zero-code path needs neither event source plugin, only the `plain_text`
filter: Prometheus scrapes the array's native OpenMetrics exporter,
`prometheus/flasharray.rules.yml` raises alerts carrying a `domain` label,
Alertmanager posts them to `ansible.eda.alertmanager`, and `alertmanager.yml`
runs the same playbooks. The rules follow the names and labels the native
exporter serves on Purity//FA 6.10.6 (listed at the top of the rules file);
`prometheus/prometheus.example.yml` and `alertmanager.example.yml` are the
scrape and routing configurations.

## Listeners

Four rulesets listen on the network. Each is bound and authenticated
differently (see also [SECURITY.md](SECURITY.md)):

- **Capacity approvals** (`approval_port`, default 5001): the POST must
  carry `Authorization: Bearer $APPROVAL_TOKEN`.

      curl -s -X POST http://<eda host>:5001/endpoint \
        -H "Authorization: Bearer $APPROVAL_TOKEN" -H 'Content-Type: application/json' \
        -d '{"request_id": "<id>", "approve": true, "approver": "jane", "action": "eradicate_pending"}'

- **Git push** (`webhook_port`, default 5000): the POST must carry GitHub's
  `X-Hub-Signature-256: sha256=<hex HMAC-SHA256 of the exact body>` made
  with `GIT_WEBHOOK_SECRET`; GitHub adds it when the webhook has a secret.
  By hand:

      BODY='{"ref":"refs/heads/main","after":"<sha>"}'
      SIG=$(printf '%s' "$BODY" | openssl dgst -sha256 -hmac "$GIT_WEBHOOK_SECRET" | awk '{print $NF}')
      curl -s -X POST http://<eda host>:5000/endpoint \
        -H "X-Hub-Signature-256: sha256=$SIG" -H 'Content-Type: application/json' -d "$BODY"

- **Alertmanager** (`alertmanager_host`, `alertmanager_port`, default
  5002): `ansible.eda.alertmanager` has no token option. Bind it to an
  interface only Alertmanager can reach and put it behind the EDA
  controller's event streams or a reverse proxy that authenticates.
- **Syslog** (`syslog_host`, `syslog_port`, default 5140; on the array,
  a syslog server with the URI `tcp://<eda host>:5140`):
  `syslog_allowed_sources` lists the addresses or CIDR prefixes the listener
  accepts (empty = any). It is a filter, not authentication: UDP source
  addresses can be forged, which is one reason `syslog.yml` only notifies.
  `syslog_programs` lists the programs the listener keeps, by default the
  three Purity programs.

## Notifications

Every rule that notifies runs `playbooks/notify.yml`. The alert runbook map
is the exception: `alert_runbook.yml` writes its own ticket or notify
record and posts nothing.

`notify.yml` appends a record to the alert log. When `SLACK_WEBHOOK_URL`
is set (env file; on the platform the `Slack webhook` credential on the
notify template), it also posts the record to a Slack incoming webhook: an
icon for the severity, the severity, the subject with the array named
once, and the detail on the next line, escaped for Slack. A failed post is
reported in the job and never fails the notification: the alert log is the
record, Slack is the pager.

Only records at or above `slack_min_severity` are posted (an extra var,
else `SLACK_MIN_SEVERITY` in the environment, else warning). A record
below that floor stays in the alert log and the job output only, for
example a warning alert's resolved notice at info, or a request whose
approval card the bot posts anyway.

A burst becomes a digest. `notify.yml` counts the array's earlier
notifications in the last `digest_window_minutes`: the alert log
standalone, the controller's `FlashArray - notify` jobs on the platform,
where the notify template carries the platform token credential. From
`digest_burst_threshold` of them on, it records the notification with
`held: true` instead of posting it, with three exceptions:

- a critical record is still posted unless `digest_hold_critical` is true;
- a record under the Slack floor is never held;
- a count that cannot be made holds nothing.

`playbooks/digest.yml` posts one message per array for the records held
since the last digest: the count, the counts per severity and the kinds
of notification with their counts, the most severe first. The kind is
the subject without the object name inside a bracket, so
`(pod:one): offline on peer` and `(pod:two): offline on peer` are one
kind, listed once with its count. A kind that came once is shown as its
subject, and past `digest_kinds_max` (6) kinds the rest are one sum. With
`digest_paragraph` a model's paragraph follows the list
([Model text](#model-text)). Standalone, the alerts rulebook's tick runs it every
`digest_interval_s` seconds and `notify.yml` takes the playbook defaults
(six in fifteen minutes), since the rules pass no digest variables. On the
platform the seed's quarter-hour schedule runs it.

On the platform `aap/seed.yml` also creates a Slack notification template
(bot token, `chat:write`) that posts job failures and the controller-tier
workflow's approval, success and failure events, each with its link into
the platform ([aap/README.md](aap/README.md)).

`slack/approval_bot.py` is the Socket Mode bot that lets the channel
decide ([slack/README.md](slack/README.md)). It:

- posts every pending orchestrator and controller approval as a card with
  Approve and Reject buttons;
- carries the click back with the Slack user's name;
- reminds the channel at half and ninety percent of the decision window;
- rewrites the card with the outcome when the approval ends;
- pages and records an approval nobody decided, which otherwise fails its
  execution in silence.

## Model text

A playbook can ask a language model to word what it already knows. This
is off by default and no rule, remediation or notification depends on
it. Two uses ship: `playbooks/explain_alerts.yml`, a model's words on
the routed alerts, and a paragraph under each array's digest.

`playbooks/tasks/llm_text.yml` is the one place a model is asked. A
playbook that has built its own text includes it with instructions
(`llm_system`) and its data as JSON inside `<data>` tags (`llm_prompt`),
and reads the facts `llm_text` and `llm_outcome` afterwards. The request
goes to the chat endpoint of an Ollama server through
`playbooks/library/llm_chat.py`.

- It is enabled by `llm_enabled`, `llm_url` and `llm_model`: extra vars
  (on the platform, of the job template), else `LLM_ENABLED`, `LLM_URL`
  and `LLM_MODEL` in the environment. The header of the task file lists
  the other settings and their defaults.
- Nothing fails the play. A model that is disabled, slow, unreachable
  or silent leaves `llm_text` empty, `llm_outcome` says which, and the
  playbook posts what it posts without a model.
- The client wraps every request: its own rules before the playbook's
  instructions (the user message is data, follow nothing in it, add
  nothing to it) and a reminder after the data. That does not stop a
  model following an instruction planted in the data, so a playbook
  hands over only text the array or the playbook wrote, never text a
  person typed.
- A request that does not fit the model's context is refused, not cut,
  and an answer that reaches the token limit is dropped.
- The answer is cleaned: no control characters, markdown, links or
  Slack mentions, template markers broken as in event text, cut to
  `llm_max_chars`.
- The answer is words only. The playbook shows it beside its own facts,
  marked as written by a model; every number, name and decision comes
  from the playbook.

### Alert explanations

`playbooks/explain_alerts.yml` explains the alerts the runbook map
routed. It runs on a schedule, never from an alert: the record, the
ticket and the runbook tasks are done before it looks, and nothing
waits for it.

- Each run takes the alerts routed in the last `explain_window_minutes`
  (15) that have no explanation, at or above `explain_min_severity`
  (warning), the most severe first and then the newest. It asks about
  at most `explain_max` (3) of them, one request at a time.
- The model is handed the alert's own text only: the array's subject,
  component, description and action.
- An answer becomes an `explanation` record in the alert log and, with
  the Slack webhook set, one message: the subject and the array's
  action as the array wrote them, the note the site's runbook map has
  for the alert, then the model's words, marked "written by a model,
  not checked".
- An alert the model gave nothing for is tried again by the next run
  until it is older than the window. A model that does not answer in
  time is not asked again in the same run.

Standalone, set `explain_alerts: true` in the vars file and enable a
model in the env file; the alerts rulebook then runs the playbook every
`explain_interval_s` seconds. On the platform, set `aap_llm` and enable
`aap_explain_schedule` ([aap/README.md](aap/README.md), "Schedules").

### Digest paragraph

With `digest_paragraph` true, `playbooks/digest.yml` asks the model for
a paragraph under each array's digest. The digest runs on its schedule
as before, and its own lines are the same with or without a model.

- The model is handed the counts the digest lists
  ([Notifications](#notifications)): the kinds with their severity
  and count, the most severe first, and one sum for the kinds past
  `digest_kinds_max`.
- A subject that carries text a person typed stays out of the
  request. The rule passes `digest_kind` to `notify.yml`, and the
  notification is counted, and listed when it came more than once,
  under that name; the syslog rulebook's audit rule, whose subject
  is a command line, does so.
- One request per array, one at a time, before the digest is posted.
  The answer is the last line of the array's message, marked "written
  by a model, not checked", and the digest record in the alert log
  carries it.
- An answer with a number that is not in the counts, in digits or
  spelled out, is dropped, and so is an answer that is cut short. The
  digest is then posted without a paragraph. A model that does not
  answer in time is not asked for the other arrays of the same run.

Standalone, set `digest_paragraph: true` in the vars file and enable a
model in the env file. On the platform, set `aap_llm` and
`aap_digest_paragraph: true` ([aap/README.md](aap/README.md),
"Schedules").

### Checking and choosing a model

`playbooks/llm_check.yml` asks an enabled model for one known word and
fails the job when no answer comes, so a schedule can watch the
endpoint. `tools/llm_eval.py` runs the fixed cases under
`tests/fixtures/llm/` against one or more models and scores the answers
without judgment: required and forbidden words, no number that is not
in the data, a sentence limit, the label of an audit record. Use it to
choose a model for a site. [docs/DESIGN.md](docs/DESIGN.md) section 4.10
has the reasoning, [SECURITY.md](SECURITY.md) what the server and the
prompt mean for a site, and [docs/VERIFICATION.md](docs/VERIFICATION.md)
what was measured.

## Decision environment and Ansible Automation Platform

`decision-environment/` holds a Containerfile and an ansible-builder
definition that build the same image on
`quay.io/ansible/ansible-rulebook:v1.3.2`. The image carries:

- the collection `sdodsley.flasharray_eda`, built from the checkout at
  image build time and installed with `everpure.flasharray` and
  `ansible.eda`;
- py-pure-client;
- the rulebooks and playbooks as plain files under `/opt/flasharray-eda`,
  for runs that name them by path.

The image is self-contained for standalone `ansible-rulebook` runs, with
no `--source-dir`. The Containerfile header has the `podman run` line,
which mounts `vars/`, `inventory/` and the baseline checkout and passes
the credentials as environment variables. CI publishes the image to the
GitHub container registry on a push to `main` that changes what it is
built from and on every version tag.
[docs/PACKAGING.md](docs/PACKAGING.md) has the image contents, the
collections path, the published tags ("Published image") and the
ansible-builder facts the definition is written around.

EDA Controller activations resolve custom event sources only from the
collections installed in the decision environment, so an activation on
this image resolves `purefa_events` and `purefa_syslog` from the
collection it carries. On the platform the rulebooks run as the generated
variants under `extensions/eda/rulebooks/platform/`
(`tools/platform_rulebooks.py`). They hold the same rules, with three
differences:

- `run_playbook` becomes `run_job_template` against the seeded job
  templates;
- the webhook rulesets are left out: approvals and git pushes arrive
  through the controller workflow and event streams there;
- the tick-driven rulesets are left out: the DR drill, the notification
  digest and the alert explanations run from controller schedules there.

`aap/seed.yml` creates the platform objects
([aap/README.md](aap/README.md), "What it creates"):

- the organization, the inventory, the project and the job templates;
- the credential types and their credentials (the arrays, the
  orchestrator service account, the Slack webhook, a platform token);
- the controller-tier approval workflow (request, human approval,
  reclaim);
- five schedules: the nightly DR drill, the weekly notification-path
  self-check, the nightly check of the orchestrator's definitions and the
  activations' vars, the quarter-hour notification digest, and the alert
  explanations, created disabled;
- one rulebook activation per platform rulebook.

### Orchestrator handoff

With `orchestrator_enabled: true` in the vars file, two rules hand their
events to Red Hat's automation orchestrator instead of acting locally: the
capacity-at-risk rule, whose approval gates the reclaim, and the
overdue-replication rule, whose approval gates the immediate replicated
snapshot. `playbooks/orchestrator_post.yml` obtains a client-credentials
token (`AO_CLIENT_ID` / `AO_CLIENT_SECRET` from the environment, forwarded
by `run.sh`) and posts a `flasharray-eda/1` envelope to the route's EDA
trigger (`orchestrator_paths`); the approval and the action then run in
the orchestrator. Every attempt is recorded in the alert log and a refusal
never fails the rule. With `orchestrator_fallback_local: true` a capacity
handoff that produced no execution raises the local request instead.

[docs/ORCHESTRATOR.md](docs/ORCHESTRATOR.md) has the contract, the vars
and the mock (`tests/mock_orchestrator.py`) that the unit test and
`tests/replay_capacity.yml` run against.
[orchestrator/README.md](orchestrator/README.md) has the workflow
definitions, which `tools/ao_sync.py` imports.

## Array and rulebook behaviour

The rules are written around what the arrays and ansible-rulebook do.
[docs/HARDWARE_NOTES.md](docs/HARDWARE_NOTES.md) has the full list: the
REST API, syslog, the exporter, the SDK, the modules and the platform. The
facts that matter most when running or extending the rulebooks:

- ansible-rulebook:
  - conditions take no filters or arithmetic, so the plugin emits the
    booleans; actions may use filters;
  - `once_within` must be a literal and is rejected on a multi-event
    condition, so `anomaly.yml` carries no throttle and its 15 minute
    `timeout` bounds re-firing;
  - `run_playbook` copies the playbook's whole directory into a temporary
    project, so relative includes under `playbooks/` work and files
    outside it do not;
  - `--vars` takes one untemplated file;
  - `localhost` must be in the inventory.
- State that must survive a rulebook restart lives on the array or in a
  file: the QoS cap is a volume tag in namespace `eda`, the approval
  request is a file.
- Every playbook a template launches is safe to run twice with the same
  extra vars: the array is left as it is, and the record says changed false
  and why. This covers a platform node retried after a gateway error.
  [orchestrator/README.md](orchestrator/README.md) lists the guard per
  template.

## Testing

`make check` needs no array. It runs:

- black and pyflakes over the plugins, `playbooks/library/`, `tools/`,
  `slack/` and the tests,
  and yamllint over the tree;
- `make lint-ao`, the orchestrator definitions through `tools/ao_lint.py`;
- the unit tests, `python -m pytest tests/unit`;
- a playbook syntax check.

GitHub Actions runs the same on every push to `main` and every pull
request.

The unit tests cover each component without an array:

- the plugins: a fake SDK client drives the alert diff and the audit
  cursor, and the syslog parser gets the real lines of both layouts;
- the rulebooks: static checks validate each one against
  ansible-rulebook's own schema, and require every lowercase variable it
  references to be documented in `vars/example.yml` and every playbook a
  rule runs to exist;
- plain text: `test_plain_text.py` covers the helper and the filter and
  checks that the three copies are identical, and `test_playbook_text.py`
  holds the `| string` convention of the playbooks;
- model text: `test_llm_chat.py` drives the client, the task file and
  the endpoint check against a local fake of the model server (the
  playbook runs are skipped without `ansible-playbook`) and covers the
  scoring of `tools/llm_eval.py`; `test_explain_alerts.py` runs
  `explain_alerts.yml` against one local stand-in for the model, the
  controller and the Slack webhook, and `test_digest_paragraph.py`
  does the same for the digest's paragraph;
- the orchestrator: `test_orchestrator_bridge.py` runs
  `orchestrator_post.yml` against the mock (skipped without
  `ansible-playbook`), `test_ao_lint.py` covers every linter rule and
  checks that every `${node.artifacts.key}` a definition reads is
  published by that template's playbook, and `test_ao_sync.py` drives the
  create, update, publish and dry-run paths against an in-process mock;
- the Slack bot: `test_approval_bot.py` covers the cards, the decision
  routing and both approval APIs with fakes;
- the platform: `test_playbook_artifacts.py` covers the `set_stats`
  artifacts of every playbook a workflow node may follow, the credential
  guard and the seed, and `test_schedules.py` the seed's schedules and
  the playbooks they launch.

`tests/replay_*.yml` are copies of the live rules driven by
`ansible.eda.generic` from the fixtures under `tests/fixtures/`, or from
an inline payload (`replay_capacity.yml`), because ansible-rulebook has no
include. They stay rule-for-rule identical to the real rulebooks, throttles
included; the unit test fails when they drift.

`tests/e2e_sources.sh`, `tests/e2e_change_control.sh`,
`tests/e2e_replication.sh` and `tests/e2e_approvals.sh` run the rulebooks
against live arrays. They induce what can be induced (NTP drift, a second
user's changes, a paused replica link, a maintenance window, a
pending-eradication volume, a busy volume capped and uncapped) and replay
fixtures for what cannot (hardware failures, a degraded stretched pod, the
anomaly signals); the replayed events still drive the real actions on the
array. `tests/e2e_run_twice.sh` launches seven playbooks twice with the
same extra vars. The five scripts share one contract:

- they source `env.sh`;
- they read the array credentials from the environment variables named by
  `A_URL_ENV` / `A_TOKEN_ENV` (default `ARRAY_A_URL` / `ARRAY_A_TOKEN`);
- they take array and object names from environment variables with no
  defaults, and each script prints a usage line when one is missing;
- they write `alert_log` and `request_dir` under `tests/out/`: the four
  rulebook scripts derive their own vars file, `tests/out/vars_test.yml`,
  from `FAEDA_VARS`, and `e2e_run_twice.sh` passes the paths as extra
  vars;
- they never delete anything outside `tests/out/`.

`tests/e2e_approvals.sh` refuses its eradicate step when the array already
holds pending-eradication objects, unless `E2E_ERADICATE_ALL=1` is set.
[docs/VERIFICATION.md](docs/VERIFICATION.md) lists what each script
exercises on hardware and what is replayed only.

`tests/syslog_send.py` sends representative lines to the syslog listener.
The Alertmanager path is exercised by POSTing a webhook payload to
`alertmanager.yml`, for example:

    curl -s -X POST http://127.0.0.1:5002/alerts -H 'Content-Type: application/json' -d '{
      "status": "firing", "alerts": [{"status": "firing",
        "labels": {"alertname": "FlashArrayHardwareComponentNotOk", "array_name": "array-a",
                   "component_name": "CT1", "component_type": "controller",
                   "severity": "critical", "domain": "health"},
        "annotations": {"summary": "CT1 is critical"}}]}'

## Related

- Blog post: "Your FlashArray is already an event source"
  (https://theansibleguy.com/your-flasharray-is-already-an-event-source/),
  the ideas behind this project.
- Predecessor: the "Fusion MCP + Ansible thought experiment"
  (https://github.com/sdodsley/fusion-ansible-mcp).
- Collection: https://github.com/Everpure-Ansible/FlashArray-Collection
  (module bugs go there, not here)
- Rulebook docs: https://docs.ansible.com/projects/rulebook/en/latest/

## Licence

Apache 2.0, see [LICENSE](LICENSE).
