# Design

Why a standalone FlashArray is an event source, what it emits, how events
reach ansible-rulebook, and the ideas each rulebook implements.

Versions this design assumes: py-pure-client 1.94.1 (REST 2.57 API ceiling;
the verified arrays speak REST 2.46), ansible-rulebook 1.3.x, ansible.eda
2.13, the Ansible Automation Platform 2.5 automation decisions
documentation, and platform 2.7 for the deployment
([VERIFICATION.md](VERIFICATION.md)).

## 1. Why the array is the event source

A standalone FlashArray is a complete event source on its own. No control
plane, cloud service or monitoring stack is needed. The array already has:

- an alert log (`/alerts`: every alert with its code, severity, component,
  action text and knowledge base link),
- an attributable change log (`/audits`: user, interface, command,
  subcommand, arguments),
- its own time series (`/arrays/performance` and `/arrays/space` accept a
  resolution and a start time, so the last week is queryable),
- native push paths (syslog `purity.alert` / `purity.audit` / `purity.test`,
  SNMP trap/inform v2c/v3) and, on Purity 6.7+, a native OpenMetrics exporter.

The leverage is not drift polling. It is three ideas:

1. treat the audit stream as the drift trigger (react to the change, with the
   user attached, seconds later),
2. let the array do its own thresholding (`/alerts/rules`) and baselining (its
   own history), so rules compare against something meaningful,
3. make the remediation cross-domain: hosts, QoS, tickets, replication,
   Cinder, not just email.

## 2. What the array can emit

| Signal | Endpoint(s) | Event fields | Min REST |
| --- | --- | --- | --- |
| Alerts | `/alerts` with `state != closed`, diffed locally into opened / updated / reopened / closing / closed transitions (`/alerts/events` wants alert ids, see [Traps](#6-traps)) | code, severity, state, component_type/name, actual, expected, issue, summary, action, knowledge_base_url | 2.0 |
| Config changes | `/audits` (cursor on `time`) | user, user_interface, origin, command, subcommand, arguments, system_event | 2.0 |
| Hardware | `/hardware`, `/drives`, `/controllers` | status != ok, temperature, voltage, speed, identify_enabled, controller mode/mode_since | 2.0 |
| Capacity | `/arrays/space` (history), `/volumes/space` | used, data_reduction, snapshot space, per-volume delta | 2.0 |
| Performance | `/arrays/performance` (resolution, start_time), `/volumes/performance` (sort, limit) | latency, IOPS, bandwidth, queue depth; top-N volumes without paginating everything | 2.0 |
| Replication | `/array-connections` (+ `/path`), `/pod-replica-links` (+ `/lag`), `/protection-group-snapshots/transfer`, `/pods/performance/replication` | connection status, replication_transport, throttle; link status, lag, recovery_point, paused, direction; transfer progress, started, completed | 2.0 - 2.52 |
| Suppression | `/maintenance-windows` | created, expires | 2.2 |
| Self-checks | `/alert-watchers/test`, `/log-targets/syslog/test`, `/snmp-managers/test`, `/support/test` | pass/fail per destination | various |

Alert payloads carry the recommended `action` text and a `knowledge_base_url`.
Forward both into tickets.

## 3. Transports

| Transport | How | Latency | Customer needs |
| --- | --- | --- | --- |
| Pull | `purefa_events`: one asyncio source plugin polling N arrays, seven signals each on its own interval, one asyncio task per signal, SDK calls in a thread pool, one py-pure-client client per array rebuilt after a failure, every REST call bounded by `request_timeout` | poll interval | a read-only API token per array |
| Push | `purefa_syslog`: UDP and TCP on one port (default 5140; 514 needs root or a capability), RFC 3164 headers with or without a priority and RFC 5424 headers. It keeps the `purity.audit`, `purity.alert` and `purity.test` programs and drops the controllers' other system log, which the array also forwards. It counts the array's own service accounts as automation (`system_users`) and parses audit lines into fields in both layouts Purity writes. `syslog.yml` raises the fast notification for a human's action and for alerts; the REST plugin owns the full record | sub-second | a syslog target on the array |
| Zero custom code | native OpenMetrics exporter (Purity//FA 6.7+) -> `prometheus/flasharray.rules.yml` -> Alertmanager -> `ansible.eda.alertmanager` with the `plain_text` filter -> `alertmanager.yml` | scrape + rule eval | an existing Prometheus |

The Prometheus rules cover hardware and drive status, capacity and
days-to-full, data reduction drop, read and write latency against last
week, replica link lag and state, stretched-pod mediator state and scrape
failure. Each rule carries a `domain` label. `alertmanager.yml` maps them to
the same playbooks by alert name:

- `FlashArrayHardwareComponentNotOk` drives the identify-LED playbook,
- `FlashArrayCapacityHigh` raises the approval request,
- every other firing alert (drive health and days-to-full among them)
  notifies with the `domain` label in the detail,
- resolved alerts are recorded at info.

`ansible.eda` ships alertmanager, webhook, kafka, journald, file_watch,
url_check, tick, generic, pg_listener and cloud queue sources. There is no
syslog or SNMP source, so the push path needs a plugin of its own
(`purefa_syslog`). SNMP adds nothing over syslog here because syslog also
carries audits.

All three transports feed the same rulebooks and playbooks. The diagram at
the top of [README.md](../README.md) shows the paths, and
[The source plugins](../README.md#the-source-plugins) lists the arguments
and event fields.

## 4. Ideas by domain

Each bullet names the rulebook or playbook that implements it, or is marked
design intent.

### 4.1 Drift control becomes change control

- The rule fires on the audit record itself, not on the next poll
  (`change_control.yml`, audits signal).
- Governed objects and an automation service account: a governed command by
  any identity not in `automation_users` is reconciled from the git baseline
  (`playbooks/reconcile.yml`; schema in `baseline/README.md`) and reported
  with user, interface and command. Destructive commands by humans are
  reported. The automation's own changes are logged.
- Git webhook source: a signed push applies the baseline forward to every
  array (`playbooks/apply_baseline.yml`); the audit stream reconciles
  backward. Together they are a Kubernetes-style reconciler with the
  collection as actuator.
- Security posture: `config_drift.yml` ships the poll-based form for NTP,
  DNS, LDAP, SafeMode/eradication and admin auth settings. NTP and DNS are
  reapplied; the rest notify. It also checks the alert watchers against the
  baseline, every certificate's days to expiry and each KMIP server's test.
  A wider posture score in the baseline (management access, network access
  and TLS policies, SSO/SAML, lockout, eradication config and SafeMode
  retention, scored against secure-by-default) is design intent.
- Scheduled full reconcile: `tick` -> collection playbook in check/diff mode
  against desired state, changed tasks becoming drift events. Design intent.

### 4.2 Let the array hold the thresholds and the baseline

- Performance abnormality = the current sample against the same half hour
  last week from `/arrays/performance` (`performance.yml`, array write
  latency). No TSDB needed.
- Top-N volumes via REST `sort` and `limit`, not pagination (the telemetry
  signal's `/volumes/performance` top N; a volume tagged `eda/qos_cap` is
  always included whatever its rank).
- Capacity: days-to-full from the array's own 7-day space history and top
  growers from per-volume space deltas (telemetry signal); `capacity.yml`
  compares used % with a per-site threshold.
- `/alerts/rules` setting capacity warning levels on the array, so EDA
  receives a clean alert rather than comparing numbers: design intent; the
  shipped thresholds live in the vars file.

### 4.3 Hardware events get hands

- A hardware component not ok: identify LED on (`purefa_hardware`, via
  `identify_led.yml`) and notify, logged only inside a maintenance window. A
  drive not healthy: notify.
- Opened alerts (`alerts.yml`) route through the alert-code runbook map
  (`alert_runbooks`, `alert_runbook.yml`) to notify, ticket, or ticket plus
  per-code tasks under `playbooks/runbooks/<code>.yml`, carrying the array's
  own action text and knowledge base link. The map falls through from code
  to component type to default. Code 13 (NTP) reapplies the baseline
  servers through a per-code runbook.
- The alert lifecycle is read from the array. `closing` is the resolved
  signal (a resolved alert sits in `closing` for a day before `closed`), and
  the rulebook notifies once, at one severity below the alert's, with the
  time it was open. An alert whose severity rises, or that the array
  reopens, is routed again.
- A hardware component that leaves the issue set clears the identify LED the
  loop lit. One that comes back is a new episode with an hourly window of its
  own, lit and recorded at once; a component flapping every poll is reported
  every poll.
- The pairing of a lit LED with its fault lives in the plugin's memory: a
  component that recovers while the activation is down keeps its LED until
  the next recovered event, or until someone clears it by hand. A ledger of
  the LEDs the loop lit, held on the array, is design intent.
- Time-boxed remote assist (`purefa_ra`): design intent; `health.yml` logs
  remote-assist events.
- Controller failover: `health.yml` notifies. It also notifies
  on a host's path state as the array sees it (`port_connectivity`:
  degraded, critical, recovered) for hosts with volumes connected.
  Host-side checks on Linux multipath, vSphere paths and Cinder backends,
  and switch-side checks via network collections, are design intent.

### 4.4 Replication becomes an RPO contract

Every action sits behind a per-site switch (`replication_auto_replicate_now`,
`activecluster_auto_prefer`) that falls back to notify.

- Pod replica link lag over the RPO: escalation after N breached polls; the
  recovery point, the breach streak and the pause duration travel on the
  event.
- A replicating protection group that is overdue, or whose transfer is stuck
  (progress unchanged over N polls): replicate now (`replicate_now.yml`,
  `purefa_pgsnap` with `remote: true`, the immediate replicated snapshot).
  With `orchestrator_enabled` the event goes to the automation orchestrator
  instead and an approval with a one-hour window gates the snapshot
  (`orchestrator/replication_overdue_approval.json`). The group's schedule
  is never touched; one extra snapshot is sent. A group with no members is
  never overdue, and a stuck transfer of one is only notified. The playbook
  reads the group before it snapshots: a group with no volumes (its own or
  those of its hosts and host groups) gets no request, only a record saying
  so.
- A protection group whose replication schedule is off while it has a
  target, or a local group (no target) whose snapshot schedule is off while
  it has members: a notification (critical and hourly for the first,
  warning and daily for the second), silent inside a maintenance window.
  `overdue` cannot see either, since it needs an enabled schedule. The
  schedule is never touched. `purepgroup` is among the example governed
  commands, so a human's schedule change is reported by change control.
- Protection posture: the `protection` signal lists every volume with no
  protection group (directly, through a host or through a host group) and
  no replicated pod, the volumes with local snapshots only, the groups with
  members but no SafeMode, the groups below the retention minimum, and the
  members removed since the last poll. `replication.yml` notifies daily per
  array for the standing conditions and hourly for removed members. The
  SafeMode and local-snapshots-only rules are off until a site sets
  `protection_require_safemode` and `protection_require_replication`. A
  stretched pod is availability, not protection, and does not count. The
  signal emits one event per finding beside the per-array summary, so each
  rule fires on its own event.
- Array connection `partially_connected`: the replication signal reads
  `/array-connections/path` and the failed paths are notified; paused or
  unhealthy links likewise.
- ActiveCluster: a stretched pod losing a member moves host `preferred_array`
  to the online side and back on recovery (`preferred_array.yml`). Hosts are
  discovered from the pod's volume connections and changed with
  `purefa_host`; hosts with an existing preference are left alone and
  reported; the peer array's hosts (listed as `<array>:<host>`) are skipped.
- Tick-driven DR drill (`dr_drill.yml`, `dr_drill_one.yml`): copy one member
  volume out of the latest fully transferred snapshot on the target, verify
  its size against the snapshot, destroy and eradicate the copy. Mounting the
  copy from a test host is design intent.
- ActiveDR failover test (`dr_promote.yml`, `dr_demote.yml`, driven by
  `orchestrator/dr_failover_test.json`): behind an approval, promote the
  replica link's target pod on the DR array, run the application test
  outside the workflow, then behind a second approval demote it again. The
  demote eradicates the undo-demote pod a previous demotion left, so the
  test can be repeated inside the eradication delay. Writes made during the
  test are discarded and the source pod is never touched.
- Planned failover and failback (`dr_switchover.yml`, driven by
  `orchestrator/dr_failover_failback.json`): behind one approval, demote
  the link's source pod with quiesce and promote the target pod once the
  link reports the copy complete, so the link reverses and the target
  serves production. Behind a second approval the same move runs the other
  way. Hosts are moved outside the workflow.
- Planned work does not page. Before it demotes, the switchover tags the
  source pod `eda/planned_work`; the plugin reads the tag as planned work
  on the link's events from both arrays, and the replication rulebook logs
  instead of paging. The workflow also holds an Alertmanager silence on the
  replica-link rules for both arrays, expired once the switchover's notify
  has gone out.
- A demotion leaves the pod's prior state in a destroyed
  `<pod>.undo-demote.<n>` pod, and the module refuses to demote the pod
  again while one exists. The switchover job eradicates that pod first when
  `eradicate_undo_demote` is true (the workflow sets it, a run by hand
  chooses).
- An unplanned failover, with the source array unreachable, is the promote
  alone (`dr_promote.yml`).

### 4.5 Capacity turns into trend and approval

- The trend is the array's own (4.2): days-to-full and top growers. The
  reclaim candidates are what is pending eradication.
- Snapshot sprawl against policy: design intent.
- Every destructive action sits behind an approval. Standalone, a capacity
  breach writes a request file (`capacity_request.yml`: request id
  `<array>-<timestamp>`, the days-to-full estimate, the top growers, what is
  pending eradication, the arrays with headroom) and a webhook ruleset takes
  `{request_id, approve, approver, action}` under a bearer token. Only an
  approved request whose action was proposed runs; `eradicate_pending`
  (`capacity_reclaim.yml`) eradicates destroyed volumes and snapshots and
  reports anything the array refuses.
- On Ansible Automation Platform the webhook ruleset gives way to a
  controller workflow that `aap/seed.yml` creates (request job, manual
  approval node, reclaim) and that is launched by hand. The platform
  capacity rulebook runs the request job template on its own. With
  `orchestrator_enabled` the event goes to the automation orchestrator
  instead ([ORCHESTRATOR.md](ORCHESTRATOR.md)); `orchestrator_fallback_local`
  raises the local request when a handoff produced no execution.
  [VERIFICATION.md](VERIFICATION.md) records both platform paths.

### 4.6 Performance gets a safe actuator with hysteresis

- An array latency breach with one volume holding a large share of its IOPS
  for N polls: a temporary IOPS cap (`qos_cap.yml`, `purefa_volume`), behind
  `qos_auto_cap`.
- A second rule lifts the cap after M normal polls (`qos_lift_normal_polls`)
  and restores the previous limit.
- State lives on the array, not in rulebook facts: the cap writes volume tags
  in namespace `eda` (`qos_cap` = when it was applied, `qos_prev_iops` = the
  limit before), the telemetry signal reads them back as `eda_capped`, and
  the lift removes them, so a rulebook restart loses nothing.
- A member of a volume group that carries its own limit cannot take one: the
  array keeps volume and group QoS exclusive, and such groups are where
  sites put the workloads that matter (database, VMware, Cinder groups). The
  telemetry signal stamps `volume_group` and `volume_group_qos` on the event,
  so the rulebook routes before launching anything. `qos_cap_scope` says
  what happens:
  - `notify` (the default): a warning, nothing capped;
  - `vgroup`: cap the group instead. The group takes the same tags plus
    the hot member's name, and the lift follows that member's quiet polls.
    The other members only learn that their group is capped;
  - `volume`: try the volume and record the array's refusal.
- Cinder-backed volumes: retype to another backend instead. Design intent.

### 4.7 Composite rule for the bad day

`anomaly.yml`: one ruleset, two signals (telemetry and audits), an `all`
condition with a 15 minute `timeout` joining a data reduction drop, a snapshot
or write surge and a human's destructive snapshot command on the same array.
Response (`protect_now.yml`): an immediate protection snapshot across every
local protection group, a longer enabled eradication delay (ratchet-safe
direction) and a page, which is a critical record in the alert log. Nothing is
shortened. The rule carries no throttle: ansible-rulebook rejects
`once_within` on a multi-event condition, so the timeout bounds re-firing
([HARDWARE_NOTES.md](HARDWARE_NOTES.md)).

### 4.8 Suppression and a dead man's switch

- An active maintenance window is stamped on the events as
  `maintenance_active` ([Gates](#5-gates)), so a remediation rule gates on
  it without cross-signal facts.
- A maintenance window created (seen in the audit stream) silencing
  Alertmanager or ServiceNow: design intent.
- Poll failures arrive as `purefa_poll_error` and polling continues; a
  management VIP `url_check` to tell a dead network from a dead array is
  design intent.
- The pager paths are tested, not assumed. Once a week every array tests its
  own (`playbooks/self_check.yml`, a controller schedule on the platform): a
  test e-mail to its alert watchers, a `purity.test` line to its syslog
  servers, which the syslog rulebook records on receipt, and its phone-home
  test. Each destination gets one record, and a broken path fails the job.
  Every night `playbooks/definitions_check.yml` checks the automation
  itself: the orchestrator's published definitions and the activations'
  extra vars against the repository.

### 4.9 The record, the pager and the approver

- The alert log is the record: every playbook appends one JSON line with
  `time`, `kind`, `severity` and `array`, whatever else happens.
- Slack is the pager. `notify.yml` posts the same record to an incoming
  webhook when `SLACK_WEBHOOK_URL` is set (the env file standalone, the
  `Slack webhook` credential on the platform); a failed post never fails the
  notification. On the platform the seed also creates a Slack notification
  template that reports job failures and the controller-tier workflow's
  approval events with their links into the platform.
- A burst is a digest. Past `digest_burst_threshold` notifications from one
  array inside `digest_window_minutes`, `notify.yml` records and holds
  instead of posting (critical ones still post unless
  `digest_hold_critical`). `digest.yml` posts one message per array for
  what was held, on a tick standalone and on the seed's quarter-hour
  schedule on the platform. The log keeps every record; the pager gets one
  page.
- A pager is not an approver. The two approval queues (the orchestrator's
  approvals and the controller's workflow approvals) are decided in their
  UIs or from the channel through `slack/approval_bot.py`, a Socket Mode bot
  (`slack/README.md`). The bot posts every pending approval as a card with
  Approve and Reject buttons and carries the click back under its own
  orchestrator or controller identity. An allow-list says who may click
  ([SECURITY.md](../SECURITY.md)). The Slack user goes into the
  orchestrator's decision notes; the controller's approval call has no
  notes field, so the bot's log records the user.
- The bot keeps an approval from dying quietly: it reminds the channel
  before the window closes, rewrites the card with the outcome, and pages
  and records an approval nobody decided. Its cards survive a restart.
- Mail and ServiceNow are design intent; the notify playbook is where they
  go.

### 4.10 Words from a model

- A model words, it does not decide. The rules stay deterministic, the
  approvals stay with people, and a playbook reads a model's answer as
  text to show and nothing else.
- One door. `playbooks/tasks/llm_text.yml` is the only place a model is
  asked, so the limits, the cleaning and the fallback exist once.
- The playbook's own text is the fallback. Disabled, slow, unreachable
  and silent all end the same way: the playbook posts what it posts
  without a model, and the job says which it was.
- Numbers and names come from code. A model handed counted groups words
  them; asked to add them up it gets totals wrong. The caller counts and
  the instructions forbid arithmetic.
- A model follows instructions it finds in its data. The caller wraps
  its data as JSON in `<data>` tags, the client breaks any data tag
  inside them, puts its rules before the caller's instructions and a
  reminder after the data, and models still follow a planted sentence
  ([VERIFICATION.md](VERIFICATION.md), "Model text"). The defence is
  therefore not the wording. A playbook hands over only text the array
  or the playbook wrote, never text a person typed, and the answer is
  cleaned, cut and shown beside the facts it was written from, never
  in their place.
- A model is asked on a schedule, never by an event. The alert
  explanations (`explain_alerts.yml`) look at what the runbook map
  routed after the fact, a few alerts per run and one request at a
  time, so a storm of alerts is a short queue for the model and no
  record, ticket or remediation waits behind an answer.
- The digest's paragraph is worded from counts, and the counts stay.
  `digest.yml` counts the held notifications per severity and kind
  itself, lists the kinds in its own lines whatever the model says,
  hands the model the same counts and drops an
  answer that states a number the counts lack. A subject that is a
  command line a person typed is counted under the name its rule
  gives and is never sent.
- A request that does not fit is refused. A server left to cut a long
  request drops its start, which is where the instructions are.
- The endpoint is the site's own: an Ollama server on its network, so
  array text stays on the site. `tools/llm_eval.py` scores candidate
  models on fixed cases, because a model that reads well on one sample
  names the wrong array on the next.

## 5. Gates

Each remediation passes the gates its event allows; the table in
[What it does](../README.md#what-it-does) shows them per rulebook.

- `maintenance_active` on the event, from one cached `/maintenance-windows`
  read per array. Alert, audit, hardware, host-connectivity, replication
  and protection events carry it. Config and telemetry events do not, so
  the NTP and DNS reapply and the QoS cap run inside a window.
- `automation_users` and the user of the source's own API token, so the
  audit-driven rules never react to the automation's own changes.
- Per-site switches `qos_auto_cap`, `activecluster_auto_prefer` and
  `replication_auto_replicate_now` that fall back to notify, and
  `orchestrator_enabled` that moves a decision into the orchestrator. The
  reapply, the reconcile, the identify LED, protect-now and the DR drill
  have no switch.
- State that must survive a restart lives on the array or in a file, never
  in a rulebook fact.
- Run twice: every playbook behind a template reads before it writes. An
  array already in the wanted state is left alone, and the job reports
  changed false and the reason. An orchestrator retries a node whose launch
  the gateway answered with an error, so duplicates are a fact of the
  platform, not a corner case. Names minted per run (snapshot suffixes,
  request ids, drill copies) are keyed on the launch or guarded by a
  cooldown. The bridge (`playbooks/orchestrator_post.yml`) asks the
  orchestrator for an execution already handling the event before it posts.

## 6. Traps

- ansible-rulebook's own limits on conditions, `once_within`, `--vars`,
  `run_playbook` and the inventory are listed in
  [HARDWARE_NOTES.md](HARDWARE_NOTES.md).
- `/alerts/events` is not an event log: it wants alert ids on REST 2.46 and
  2.59 alike, so the alerts signal diffs `/alerts` and derives the
  transitions itself ([HARDWARE_NOTES.md](HARDWARE_NOTES.md)).
- Per-array tokens: a read-only role for the source plugin, a write role only
  for the remediation credential, both in the platform's credential store
  ([SECURITY.md](../SECURITY.md)).
- Whether a Controller workflow approval node pauses a workflow launched from
  a rulebook exactly as a manual launch does is not stated in the AAP 2.5
  documentation. The manual launch is verified, and the rulebooks hand the
  event to the orchestrator rather than launch the controller workflow
  ([VERIFICATION.md](VERIFICATION.md)).
- Scale: one plugin instance polls N arrays with one REST client per array.
  Two arrays are verified; larger fleets are untested.
- Event text is plain text. The event sources break template markers and
  the vault header in every string they emit, and the `plain_text` filter
  does the same on the stock listener sources. An alert summary, an audit's
  arguments or a webhook body therefore reaches a rule or a playbook as
  plain text. A rule string that opens with a field is one `| pprint`
  expression and a playbook keeps stored text with `| string`, so a field
  reaches the playbook as the value it was and the record as its text
  ([SECURITY.md](../SECURITY.md)).

## 7. Deployment

`decision-environment/` holds a Containerfile and an `ansible-builder` v3
definition, both on `quay.io/ansible/ansible-rulebook:v1.3.2`, that produce
the same tree: the collection `sdodsley.flasharray_eda` built from the
checkout and installed with its dependencies, py-pure-client, and the
rulebooks and playbooks as plain files. The base image ships
ansible-rulebook, ansible-core and aiohttp.

EDA Controller activations resolve custom event sources from the collections
in the image, so the rulebooks name theirs by FQCN. On the platform the
rulebooks run as the generated variants under
`extensions/eda/rulebooks/platform/`, where `run_playbook` becomes
`run_job_template`. The tick-driven DR drill gives way to a controller
schedule the seed creates, beside the weekly self-check and the nightly
definitions check (`aap/README.md`, [PACKAGING.md](PACKAGING.md)).

The Slack approval bot runs as one more container beside the listeners
(`slack/README.md`). Socket Mode means it opens an outbound websocket and
needs no inbound port.

## 8. References

- Rulebook conditions: https://docs.ansible.com/projects/rulebook/en/latest/conditions.html
- ansible.eda sources: https://github.com/ansible/event-driven-ansible/tree/main/extensions/eda/plugins/event_source
- AAP 2.5 automation decisions: https://docs.redhat.com/en/documentation/red_hat_ansible_automation_platform/2.5/html-single/using_automation_decisions/index
- EDA certified content: https://www.redhat.com/en/blog/event-driven-ansible-partner-ecosystem
- FlashArray OpenMetrics spec: https://github.com/PureStorage-OpenConnect/pure-fa-openmetrics-exporter/blob/master/specification/metrics/purefa-metrics.md
- Purity syslog message types: https://docs.cyderes.cloud/parser-knowledge-base/pure_storage/
