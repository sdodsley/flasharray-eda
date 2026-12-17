# Changelog

## 0.6.2 (2026-12-17)

The event source knows the automation by its own token. `purefa_events`
reads the user of the API token it presents and counts that user's
audit records as the automation's, so a token rotated to another user
no longer makes the playbooks' own commands look like a person's. The
release also carries the tools for a rotated token and for an
orchestrator workflow a site keeps unpublished.

Upgrading from 0.6.1: sync both platform projects and update the tree
the tools run from. The plugin changed, so rebuild or pull the decision
environment image and recreate the activations with
`tools/activation_audit.py --recreate --all`. No variable changed, and
an activation left on the old image keeps working by
`automation_users`. A Prometheus that scrapes an array with managed
directories takes `scrape_timeout: 30s` from the example file.

- `prometheus/prometheus.example.yml` sets `scrape_timeout: 30s`. On an
  array with managed directories the exporter's directories part takes
  over ten seconds, and Prometheus's default timeout failed every scrape
  of it. The `FlashArrayScrapeFailed` summary names a slow scrape among
  its causes.
- `tools/activation_audit.py --recreate --all` recreates every
  activation, drifted or not. A rotated array token needs it: the EDA
  controller copies a credential's values into an activation when the
  activation is created, so after the seed has stored the new token
  (`aap_update_secrets`) an activation presents the old one until it is
  recreated. `aap/README.md` describes the two steps.
- `purefa_events` counts the user of its own API token as the
  automation, read from each array, beside `automation_users`. A token
  rotated to another user no longer turns the playbooks' own commands
  into a person's. The syslog source holds no token and still goes by
  the list.
- `tools/ao_sync.py --skip FILE` leaves a definition alone, and
  `aap_orchestrator_skip_definitions` hands the nightly definitions
  check the same list. A site that drills from the controller's schedule
  can unpublish the orchestrator's drill workflow without the check
  calling it drift.

## 0.6.1 (2026-12-08)

Standalone-only variables stay out of the platform activations. Nine
variables of `vars/example.yml` are read by a standalone rulebook only,
and every activation carried them, so 0.6.0, which added three, failed
the nightly definitions check until the activations were recreated. The
seed and the activation audit leave them out.

Upgrading from 0.6.0: sync both platform projects and update the tree
`tools/activation_audit.py` runs from; nothing changes in the variables,
the seeded objects, the decision environment or the running activations.
A site that came to 0.6.0 without recreating its activations need not
recreate them: the three variables that release added are among the
nine. From 0.5.1, follow the 0.6.0 steps and restart the alerts and
syslog activations in place of recreating them all.

- The seed leaves the variables only a standalone rulebook reads out of
  an activation's extra vars, and `tools/activation_audit.py` does not
  report an activation that carries one. A release that adds such a
  variable to `vars/example.yml` no longer fails the nightly
  `FlashArray - definitions check` or needs the activations recreated.
- The 0.6.0 section's upgrade paragraph says to recreate the
  activations. As released it said to restart two of them, which left
  the nightly check failing.

## 0.6.0 (2026-12-07)

A model's words beside the playbooks' facts, and a digest that counts
kinds. A playbook can ask a language model on an Ollama server to word
what it already knows: the alerts the runbook map routed and each array's
digest. The model decides nothing: every number, name and action comes
from the playbooks, and its answer is shown as a model's words. The digest
lists the kinds of held notification with their counts, with or without a
model.

Upgrading from 0.5.1, in this order: sync both platform projects; add the
new variables to the site files, from `vars/example.yml`
(`digest_paragraph`, `explain_alerts`, `explain_interval_s`) and from
`aap/vars/example.yml` (`aap_llm`, `aap_explain_schedule`,
`aap_digest_paragraph`); rename `digest_subjects_max` to
`digest_kinds_max` where a site sets it; run `aap/seed.yml` again for the
template `FlashArray - explain alerts`, its disabled schedule and the
digest template's variables; recreate the activations with
`tools/activation_audit.py --recreate`, which gives them the new
variables and the synced rulebooks (the nightly
`FlashArray - definitions check` fails until then). The event sources and
the filter are unchanged, so an activation needs no new decision
environment. Model text stays off until a site names a model (README.md,
"Model text").

- A playbook can ask a language model to word what it already knows.
  `playbooks/tasks/llm_text.yml` sends instructions and data to an Ollama
  server and returns cleaned plain text, or nothing when the model is
  disabled, slow or down; it never fails the play. It is off unless
  `llm_enabled` (or `LLM_ENABLED`) is true. `playbooks/llm_check.yml`
  checks the endpoint and `tools/llm_eval.py` scores models on fixed
  cases.
- Alert explanations: `playbooks/explain_alerts.yml` asks the model to
  word the alerts the runbook map routed, a few per run and one at a
  time, and posts each answer beside the array's own text as a model's
  words. It runs on a schedule, never from an alert: standalone when
  `explain_alerts` is true, on the platform from the schedule
  `FlashArray - explain alerts (every five minutes)`, which the seed
  creates disabled (`aap_llm`, `aap_explain_schedule`).
- The digest lists the kinds of held notification with their counts,
  the most severe first, in place of the first five subjects. Subjects
  that differ only in an object name inside a bracket are one kind, and
  a rule may name the kind (`digest_kind`), as the syslog audit rule
  does. `digest_kinds_max` (6) replaces `digest_subjects_max`.
- Digest paragraph: with `digest_paragraph` (on the platform
  `aap_digest_paragraph`) `playbooks/digest.yml` asks the model to word
  each array's held notifications from counts the playbook makes and
  puts the answer under the digest's own lines as a model's words. An
  answer with a number the counts lack is dropped. Off by default. The
  explanation schedule now starts two minutes past the digest's.
- The alerts rulebook passes the alert's description to
  `alert_runbook.yml`, whose record carries it and whose job publishes
  the ticket key as an artifact.

## 0.5.1 (2026-12-06)

The platform after a boot, and documentation checked against the tree. The
post-boot tool gives an activation its restart allowance back when it
starts it, aap/README.md describes the two platform changes that let every
activation hold its first start after a boot, the documentation was
reviewed against the code, and the verification ledger records results
only.

Upgrading from 0.5.0: sync both platform projects and update the tree the
post-boot unit runs `tools/activation_restart.py` from; nothing changes in
the variables, the seed or the decision environment. Run
`tools/ao_sync.py` to publish the seven definitions whose rejection notice
changed as their next version. The worker drop-in and the websocket
handshake timeout (aap/README.md, "After a host reboot") are changes to
the platform host, made by hand.

- `tools/activation_restart.py` starts an activation by disabling and
  enabling it, which gives it back the failed starts the platform's
  restart ceiling counts. It leaves a disabled activation alone and
  reports one that came up without its help as running. `--reset` does the
  same for every enabled activation.
- `aap/README.md` describes a drop-in that makes the activation workers
  wait for the websocket server after a boot, the websocket handshake
  timeout that lets every activation hold its first start, and the memory
  limit of an activation container on a host with many cores.
- The documentation was reviewed against the tree: long passages are
  split, repeated ones point to the file that owns the fact, and statements
  the code had outgrown are corrected.
- The orchestrator definitions' rejection notices no longer say "or
  expired": an expired approval ends the execution without reaching them.

## 0.5.0 (2026-12-01)

What is not protected, hosts losing paths, certificates and a digest. The
arrays are read for volumes and groups outside the protection a site
expects, for hosts whose paths degrade, for certificates near expiry,
failing KMIP servers and missing alert watchers, and a burst of
notifications becomes one digest per array. Event text is plain text from
the source to the record, and GitHub Actions publishes the
decision-environment image.

Upgrading from 0.4.2, in this order: sync both platform projects; rebuild
the decision environment and load it, or set `aap_eda_de_registry` to pull
the published image (aap/README.md); add the new variables from
`vars/example.yml` to the site file (`protection_*`, `certificate_*`,
`alert_watchers_required`, `baseline_alert_watchers_csv`, `digest_*`); run
`aap/seed.yml` again for the digest template, its schedule and the
platform token credential; recreate the activations with
`tools/activation_audit.py --recreate`; standalone, run `make collection`
before any rulebook restarts.

- `replicate_now.yml` reads the protection group before it snapshots and
  requests nothing for a group with no volumes, which the array refuses to
  snapshot; the job publishes an `outcome` sentence that the orchestrator's
  closing notification carries. A group with no members is no longer
  `overdue`, and the rules only notify when its transfer is stuck.
- The `protection` signal lists every volume with no protection group and
  no replicated pod, the volumes with local snapshots only, the groups with
  members but no SafeMode or below the retention minimum, and the members
  removed since the last poll (`purefa_protection_posture`, and one
  `purefa_protection_finding` event per finding present). The replication
  rulebook notifies on each, daily per array for the standing conditions and
  hourly for removed members, behind `protection_require_safemode` and
  `protection_require_replication` where a site may not want the rule.
- The health signal reads the hosts and emits `purefa_host_connectivity`
  for a host with volumes whose paths the array reports degraded or
  critical, and once more when they recover; `health.yml` notifies, critical
  for critical, warning for degraded, six hours apart per host.
- The config signal emits `purefa_certificate` per certificate with its days
  to expiry and `purefa_kmip` per KMIP server with its test result, and
  `purefa_config` carries every alert watcher with its state.
  `config_drift.yml` notifies on a certificate inside
  `certificate_warn_days` (critical inside `certificate_critical_days` or
  expired), a failing KMIP test, no enabled alert watcher, and watchers off
  `baseline_alert_watchers_csv`.
- A burst becomes a digest: with `digest_burst_threshold` earlier
  notifications from one array inside `digest_window_minutes`, `notify.yml`
  records the next ones with `held: true` instead of posting them (critical
  ones still post unless `digest_hold_critical` is true; a record under the
  Slack floor is never held). `playbooks/digest.yml` posts one message per
  array with the count, the counts per severity and the first subjects, on
  the alerts rulebook's tick standalone and on the seed's `FlashArray -
  digest (every quarter hour)` schedule on the platform. On the platform
  the notify and digest templates carry the platform token credential for
  the count.
- GitHub Actions builds the decision-environment image
  (`.github/workflows/de-image.yml`) on a push to `main` that changes its
  inputs, on a `v*` tag and on pull requests, and checks that
  `ansible-rulebook` starts and the collections resolve inside it. It
  publishes the image as `ghcr.io/sdodsley/flasharray-eda-de` tagged with
  the commit sha, `latest` from `main` and the release tag;
  `aap_eda_de_registry: ghcr.io/sdodsley` makes a site pull it instead of
  loading an image by hand.
- The replication signal reads every local protection group and flags a
  replication schedule switched off on a group with a target
  (`schedule_disabled_with_targets`) and a snapshot schedule switched off on
  a local group with members (`snapshot_schedule_disabled`), which `overdue`
  cannot see because it needs an enabled schedule. The replication rulebook
  notifies on each (critical hourly, warning daily, silent in a maintenance
  window) and never touches the schedule; `purepgroup` joins the example
  governed commands so a human's schedule change is reported.
- Every string in an event is plain text: both event sources break
  template markers and the vault header in the text they emit, and the new
  `sdodsley.flasharray_eda.plain_text` event filter, which the listener
  rulebooks now carry, does the same for the stock Alertmanager and webhook
  sources. A rule string that opens with an event field is one `| pprint`
  expression and the playbooks keep stored text with `| string`, so text
  that looks like a number or a list stays text, a capacity request records
  its figures as text and a null field is recorded as empty text. A
  carriage return in a notification's detail reaches Slack as a space, and
  the capacity playbooks' name guards match the whole name.
- `tools/activation_restart.py` keeps watching the activations for ten
  minutes after the EDA API answers (`--watch-minutes`) and restarts
  whatever is not running, with `--passes` bounding the restarts tried per
  activation. The activation worker reconciles the instances that did not
  survive the boot on its own schedule, seconds or minutes later, and until
  then they read as running.

## 0.4.2 (2026-11-17)

The platform after a reboot. The audit and the seed ride out a busy
gateway and read activations by name instead of listing them, the
nightly definitions check has a retry budget, and
`tools/activation_restart.py` with its user unit brings the FlashArray
activations back after a host reboot, which the platform's own restart
logic does not.

Upgrading from 0.4.1: sync the controller project and run `aap/seed.yml`
again so the definitions check carries `--retry-minutes`; install the
post-boot unit from aap/README.md on the platform host if the activations
should come back from a reboot without a hand.

- `tools/activation_audit.py` rides out a busy gateway: transient answers
  (5xx, 403, a dropped connection on a read) are retried within a budget
  (`--retry-minutes`, two minutes by default), the wait for the list after
  a delete lasts the name-release window, and `--recreate --enable`
  creates the new activation enabled whatever flag the old one carried.
  The nightly definitions check passes ten minutes
  (`definitions_check_retry_minutes`), so another job's load on the
  platform at the same hour does not fail it.
- The seed, the audit and the restart tool read each expected activation
  by its full name, one per platform rulebook file, instead of listing
  every activation. The list takes ten seconds on a busy platform and a
  timed-out list ejects the API for a while; the API's `name=` filter is a
  substring match, so the reader keeps the exact name. An activation whose
  rulebook file is gone is neither audited nor has its enabled flag set;
  delete it by hand.
- `tools/activation_restart.py` waits for the EDA API after a host reboot
  and restarts, one at a time, every FlashArray activation that is not
  running, since the platform leaves an instance at its restart ceiling
  failed and its early restarts race the websocket proxy; aap/README.md
  shows the user unit that runs it at boot.
- slack/README.md says how a rootless host applies the bot container's
  restart policy after a reboot (`podman-restart.service`); without it the
  bot, and anything else run the same way, stays exited.

## 0.4.1 (2026-11-14)

A maintenance release. The seed's enabled-flag enforcement acts on
FlashArray activations only, which matters on a platform shared with
another project. The documentation describes the tree as it stands instead
of the order it was built in, and the changelog is contracted to match.

Upgrading from 0.4.0: sync the controller project and run `aap/seed.yml`
again; nothing else changes.

- The seed enforces the enabled flag on FlashArray activations only. The
  EDA API ignores the name filter on its activation list, so the seed picks
  ours out by name and leaves another project's activations alone.
- The documentation describes the tree as it stands rather than the order
  it was built in; CONTRIBUTING.md carries the writing rules, and the
  changelog is contracted to match.

## 0.4.0 (2026-11-14)

Housekeeping runs on controller schedules, the Slack approval bot survives
restarts and reports outcomes, planned work does not page, the loop watches
its own polls and activations, the alert lifecycle is modelled, every
template playbook can be run twice, and the QoS cap understands volume
groups. Verified on Purity//FA 6.10.6 and Ansible Automation Platform 2.7
with the automation orchestrator; docs/VERIFICATION.md has the ledger.

Upgrading from 0.3.1, in this order: sync both platform projects, the
controller one before the seed and the EDA one before any activation is
recreated; rebuild the decision environment and load it into the store the
activation workers use (aap/README.md), as the platform rulebooks need
fields only the rebuilt image emits; run the seed again, with the three
orchestrator names in the vars file or the definitions-check schedule
disabled on a site that seeds the orchestrator credential; publish the
changed orchestrator definitions with `tools/ao_sync.py`; recreate every
activation with `tools/activation_audit.py --recreate`; recreate the bot
container with a writable `STATE_DIR` volume (slack/README.md) and a
platform token whose user may execute the notify template.

- The QoS cap understands volume groups. The array refuses a volume limit
  on a member of a group with its own, so the telemetry signal reports the
  group and `qos_cap_scope` chooses a warning (the default), a cap on the
  whole group or an attempt on the volume with the refusal recorded.
- The Slack approval bot keeps its cards on disk, so a restart edits them
  instead of posting again, and rewrites each card with its outcome and who
  decided. It reminds in the thread at half and ninety percent of the
  decision window, posts a critical message for an undecided approval, and
  can route a second project's cards to its own channel.
- The seed creates three controller schedules: the nightly DR drill, the
  weekly self check, in which every array tests its alert e-mail, syslog
  and phone-home paths, and the nightly definitions check, which runs the
  orchestrator sync in check mode and the activation audit. A site that
  seeds the orchestrator credential names the three orchestrator
  identities in its vars file or disables the definitions-check schedule,
  or the seed refuses to run.
- The playbooks that span every array write the shared alert log one array
  at a time, so parallel writers cannot lose a record.
- Every template playbook honours the run-twice contract: a second launch
  with the same extra vars leaves the array as it is and says so. Each
  playbook recognises work already done or in flight, and the orchestrator
  handoff records pending when an execution is handling the same event
  (`orchestrator_dedupe: false` turns that off).
- The alert lifecycle is modelled. A resolved alert is notified once, one
  severity below its own; an alert whose severity rises or which the array
  reopens is routed again; the health rulebook clears the identify LED it
  lit when the component recovers; and the runbook map falls through from
  alert code to component type (`alert_runbooks_by_type`) to default.
- Planned work does not page: the switchover tags the source pod before
  demoting, the plugin marks both sides' replica-link events as planned
  while the tag is fresh, and the replication rulebook logs them instead
  of notifying. The failover-and-failback workflow also silences the
  replica-link rules in Alertmanager around each switchover, a recorded
  no-op without `aap_alertmanager_url`.
- The loop watches itself: the plugin counts consecutive failed polls per
  array and signal, the health rulebook pages at warning on the first
  failure of a streak and every rulebook at critical once the streak
  reaches the threshold (10 by default). `tools/activation_audit.py`
  compares every FlashArray activation's extra vars with what the seed
  would render and recreates the drifted ones on request.
- The orchestrator sync tool ignores the canvas position the UI saves on a
  node, so a dragged box does not publish a new version, and its check mode
  exits 1 when any definition would change.
- Notifications reach Slack only at or above `slack_min_severity` (warning
  by default); every record still reaches the alert log, and the job says
  when a record stayed out of the channel.
- The demote playbook eradicates the undo-demote pod an earlier demotion
  left when `eradicate_undo_demote` is true, as the switchover does;
  without the flag the play refuses and names the pods.

## 0.3.1 (2026-11-09)

The QoS cap holds up under a real load: it caps only when it tightens,
changes nothing when run twice, and a lift leaves the volume as the cap
found it; the pod guards report the array's message for a missing pod.
Verified on Purity//FA 6.10.6 and Ansible Automation Platform 2.7;
docs/VERIFICATION.md has the ledger.

- The pod guards of the DR playbooks report the array's message for a
  missing pod instead of an undefined-variable error.
- A lifted cap leaves the volume without a limit: the lift clears it
  through the API, because the collection module writes the array's
  maximum for a zero limit; a real previous limit is restored through the
  module.
- The lift's normal-poll count starts from the cap, so a day-2 cap on a
  volume whose latency was normal lasts the configured polls.
- The cap is idempotent and never loosens a limit: a repeated cap or lift
  changes nothing, and a volume whose own limit is at or below the
  requested cap keeps it, so a lift restores the same value.
- The undo-demote refusal is the collection module's, not the array's; the
  switchover's own eradicate step stays until a collection release carries
  the module's option.

## 0.3.0 (2026-11-09)

The syslog path runs on the platform from both arrays, with the audit and
alert layouts parsed into fields. Notifications reach Slack and approvals
come back through a bot. A planned ActiveDR failover and failback runbook
joins the orchestrator workflows, and a sync tool imports the definitions
into a live orchestrator. Verified on Purity//FA 6.10.6, Ansible Automation
Platform 2.7 and a live orchestrator; docs/VERIFICATION.md has the ledger.

- Every approval node names the group `approvers` beside the admins, so the
  people who decide and the bot's orchestrator user can sit in a group of
  their own; an undecided approval expires and fails its execution whatever
  the fallback decision says.
- A planned ActiveDR failover and failback runbook: the switchover playbook
  demotes the source pod, waits for the target's copy and promotes the
  target pod; with the sides swapped it fails back. With
  `eradicate_undo_demote` true it first eradicates the undo-demote pods of
  earlier demotions, otherwise it refuses and names them; an orchestrator
  definition runs it behind two approvals.
- `tools/ao_sync.py` imports the orchestrator definitions: it creates the
  workflows the project lacks, updates the existing ones by name,
  validates, publishes a changed definition as the next version and never
  deletes; a dry run writes nothing.
- The orchestrator linter knows loop nodes, their ports and the one allowed
  back edge.
- A second orchestrator route hands over a protection group whose
  replication is overdue or stuck and gates the immediate replicated
  snapshot behind an approval; `orchestrator_fallback_local` raises the
  local capacity request when a handoff produced no execution.
- The syslog source parses what Purity//FA 6.10.6 sends: the audit and
  alert layouts become fields, and an alert is graded by its severity
  word. By default only the alert, audit and test programs are emitted
  (`syslog_programs`) and the rest of the controllers' system log is
  dropped and counted; the array's own service accounts count as
  automation, so the human-action rule stays quiet for the array's
  scheduled work.
- The notify playbook posts every notification to an incoming webhook when
  `SLACK_WEBHOOK_URL` is set, and the seed creates a Slack notification
  template for job failures and controller-tier approval events when a bot
  token and channel are set.
- A Slack Socket Mode bot posts pending orchestrator and controller
  approvals as cards with Approve and Reject buttons and carries the
  decision back with the Slack user's name; `SLACK_APPROVERS` limits who
  may click.
- The immediate replication playbook publishes job artifacts, and a unit
  test checks that every artifact a definition reads is published.
- The ansible-builder definitions build on the supported base, and the
  decision environment builds on a vfs image store (docs/PACKAGING.md has
  the rootless-overlay caveat).
- The seed sets the platform's base URL for notification links
  (`aap_url_base`, the gateway URL by default).

## 0.2.0 (2026-11-07)

The project runs on Ansible Automation Platform 2.7 and drives the
automation orchestrator: ten rulebook activations, eighteen job templates,
the controller-tier approval workflow and seven orchestrator workflows.
Verified on Purity//FA 6.10.6, a 2.7 installation and a live orchestrator;
docs/VERIFICATION.md has the ledger.

- The repository is the collection `sdodsley.flasharray_eda`; the rulebooks
  name their sources by FQCN, and CI builds and installs the collection
  before the unit tests.
- The decision environment installs the collection at image build time, so
  activations resolve the sources without a source directory
  (docs/PACKAGING.md).
- A fleet credential type carries every array as a JSON list for controller
  jobs and EDA activations; every array-facing playbook picks the target
  array's URL and token from it.
- Platform rulebooks, generated from the local ones and checked by a unit
  test: every run-playbook action becomes a job template launch and the
  webhook rulesets are left out.
- The seed creates one job template per playbook (eighteen), a platform
  user credential for the launches, and one activation per platform
  rulebook with the fleet credential and the site vars, enabled when
  `aap_eda_activations_enabled` is true.
- Four more orchestrator definitions: the day-2 QoS cap, immediate
  protection and identify LED, and an ActiveDR failover test behind two
  approvals. All seven follow the contract of the 2026.8 orchestrator
  release, and the linter checks the parameter keys of every trigger and
  node type.
- The Prometheus rules follow the names and labels of the array's native
  OpenMetrics exporter; example scrape and Alertmanager routing
  configurations sit beside them.

## 0.1.0 (2026-11-06)

First release of flasharray-eda: Event-Driven Ansible for standalone
FlashArrays, a prototype. Validated on Purity//FA 6.10.6 (REST 2.46); the
syslog listener and the Prometheus rules are tested with replayed input.
docs/VERIFICATION.md lists what was exercised on hardware,
docs/HARDWARE_NOTES.md the array, SDK and collection facts, and
docs/DESIGN.md the design.

- The events source polls the REST API for alerts, audits, health,
  telemetry, replication and config signals, reading each array's URL and
  token from named environment variables.
- The syslog source receives the arrays' syslog stream, filters senders by
  an allow list, takes the array name from the message and emits one event
  shape for every line.
- Ten rulebooks: alerts, change control, config drift, health, replication
  (with the DR drill), capacity (with the approval gate), performance (QoS
  cap with hysteresis), anomaly, syslog and alertmanager.
- Listener hardening: the approvals webhook requires a bearer token, the
  git-push webhook an HMAC signature, and the syslog and Alertmanager
  listeners bind a configured host.
- The playbooks act on the arrays through everpure.flasharray 1.46.0 or
  later: per-code alert runbooks, an identify LED and a day-2 expand
  volume behind size and name guards.
- Every playbook a workflow or orchestrator node may follow publishes job
  artifacts, and the capacity reclaim rebuilds its request from them when
  `rebuild_from_artifacts` is set, so an approved request completes as a
  later job.
- `orchestrator_enabled` (default false) routes the capacity-at-risk rule
  to a handoff playbook that posts the event to the orchestrator workflow's
  EDA trigger; a failed post is recorded as a warning and never fails the
  rule, and with the switch off the approvals webhook handles the approval
  locally.
- The orchestrator directory holds three workflow definitions (capacity
  reclaim with approval, day-2 expand volume, nightly DR drill) with
  placeholders for per-environment ids; a linter checks them offline in CI
  (orchestrator/README.md).
- The seed playbook seeds AAP 2.7 with the organization, credentials,
  inventory, project, execution environment, eleven job templates, the
  controller-tier capacity workflow and the EDA objects, activations
  disabled (aap/README.md).
- The array API credential type carries the array's inventory name, and
  every array-facing playbook refuses to run against another array.
- The launcher runs one rulebook, loads the environment file
  (`env.example` is the template) and forwards the secrets to
  ansible-rulebook; the example vars file documents every variable the
  rulebooks reference.
- Prometheus rules for the array's native OpenMetrics exporter, consumed by
  the alertmanager rulebook.
- A decision environment on the ansible-rulebook 1.3.2 image;
  docs/PACKAGING.md lists the steps to move the content into the
  everpure.flasharray collection.
- Unit tests for the plugins and static checks over the rulebooks run under
  make check and GitHub Actions.
- The end-to-end scripts run against real arrays, write only under the
  tests output directory and refuse the eradicate step on an array with
  pending-eradication objects unless `E2E_ERADICATE_ALL=1`.
- Apache-2.0; SPDX headers on every Python and shell file.
