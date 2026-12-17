# Ansible Automation Platform seed

`seed.yml` builds, from an empty Ansible Automation Platform 2.7, the
objects this project needs: job templates for its playbooks, a workflow
approval that hands the capacity reclaim to a human, and Event-Driven
Ansible activations that host the rulebooks. It is idempotent: every
object is addressed by name, so a re-run applies only what changed.

It creates nothing on an array and nothing in the automation orchestrator
(see "What it cannot seed").

## Prerequisites

- An Ansible Automation Platform 2.7 installation reachable at one gateway
  URL, with automation controller and the Event-Driven Ansible controller
  enabled.
- `AAP_HOST` (the gateway URL) and `AAP_TOKEN` in the environment. The
  first run creates the organization, which needs a platform
  administrator's token; later runs need an organization administrator's
  token. The seed reads the token from the environment and never writes it
  to a file.
- `AAP_USERNAME` and `AAP_PASSWORD` for the same account.
  `ansible.controller` 4.8.0, the build shipped with the 2.7 installer,
  declares `aap_token` but authenticates with HTTP basic auth only; the
  gateway and Event-Driven Ansible modules use the token.
- The `ARRAY_*_URL` / `ARRAY_*_TOKEN` pairs for every array in `aap_arrays`
  (the same names `env.example` uses). The seed refuses to run with an
  array's pair empty.
- For the orchestrator credential, `AO_URL`, `AO_CLIENT_ID` and
  `AO_CLIENT_SECRET`. The seed skips the orchestrator credentials when
  `AO_CLIENT_ID` is empty. With `AO_CLIENT_ID` set and
  `aap_definitions_check_schedule` enabled (the default), the seed refuses
  to run unless the vars file also names
  `aap_orchestrator_aap_credential`, `aap_orchestrator_aap_integration`
  and `aap_orchestrator_service_account`, the names `tools/ao_sync.py`
  resolves the definitions' placeholders with ("Schedules").
- For Slack, optionally `SLACK_WEBHOOK_URL` (an incoming webhook, stored as
  a credential on the notify template) and `SLACK_BOT_TOKEN` with
  `SLACK_CHANNEL` (a bot token with `chat:write`, invited to the channel,
  for the platform's own Slack notification template).
- The certified collections `ansible.platform`, `ansible.controller` and
  `ansible.eda` on the machine that runs the seed. The first two are
  published on Red Hat Automation Hub only, so they live in
  `aap/requirements.yml` rather than the top-level file that CI installs
  from Galaxy:

      ansible-galaxy collection install -r aap/requirements.yml   # Hub configured in ansible.cfg

- An execution environment image the platform can pull that contains
  py-pure-client and the `everpure.flasharray` collection. The default is
  the supported `ee-supported-rhel9` name with no registry; it lacks both.
  `aap/execution-environment.yml` is an ansible-builder definition that
  adds them on top of the supported base. `aap/decision-environment.yml`
  does the same for the Event-Driven Ansible side, where the
  `sdodsley.flasharray_eda` collection that carries the event sources is
  needed as well. `aap/Containerfile.ee` builds the same content with
  `podman build` when ansible-builder is not available. Build one of them,
  then set `aap_ee_image` (and `aap_ee_registry` if it is pushed
  somewhere) to the result; otherwise the job templates fail on the first
  SDK call. The controller does not install Python packages for a project.

## Run

    cp aap/vars/example.yml vars/local-aap.yml      # gitignored with the other local files; edit
    export AAP_HOST=https://<gateway> AAP_TOKEN=<token>
    export ARRAY_A_URL=... ARRAY_A_TOKEN=... ARRAY_B_URL=... ARRAY_B_TOKEN=...
    export AO_URL=... AO_CLIENT_ID=... AO_CLIENT_SECRET=...              # optional: the orchestrator credential
    export SLACK_WEBHOOK_URL=... SLACK_BOT_TOKEN=... SLACK_CHANNEL=...   # optional: Slack
    ansible-playbook -i aap/inventory/example.yml aap/seed.yml -e @vars/local-aap.yml

`aap/vars/example.yml` is loaded as the defaults; the `-e @file` overrides
them. `aap/inventory/example.yml` is localhost only: the seed talks to the
platform API from where it runs.

## What it creates

| Object | Name | Notes |
| --- | --- | --- |
| Organization | `FlashArray` | gateway object (`ansible.platform.organization`) |
| Setting | `TOWER_URL_BASE` | the base URL the platform writes into the links of its notifications; `aap_url_base`, by default the gateway URL (a platform reachable by address only puts the address there) |
| Credential type | `FlashArray fleet` | one input, `arrays`: a JSON list of `{name, fa_url, api_token}`, one entry per array, name as in the inventory; injected as the extra_var `purefa_fleet_json`, from which `playbooks/tasks/resolve_array.yml` picks the array a launch names |
| Credential type | `FlashArray API` | inputs `fa_url`, `api_token` (secret), `array_name`; injected as the extra_vars `fa_url`, `api_token` and `credential_array`; the playbooks refuse to act on an array other than `credential_array` |
| Credential type | `Orchestrator service account` | inputs `orchestrator_url`, `client_id`, `client_secret` (secret); injected as the environment variables `AO_CLIENT_ID`, `AO_CLIENT_SECRET` and the extra_var `orchestrator_url` |
| Credential | `FlashArray fleet - <organization>` | every entry of `aap_arrays`, values from the named environment variables; attached to every job template that reaches an array |
| Credentials | `FlashArray - <array>` | one per entry in `aap_arrays`; for launches that pin one array (`credential_names` on an orchestrator node, or the credential prompt) |
| Credential | `Orchestrator service account - flasharray-eda` | only when `AO_CLIENT_ID` is set |
| Credential type | `Slack webhook` | one secret input, `webhook_url`; injected as the environment variable `SLACK_WEBHOOK_URL`, which `playbooks/notify.yml` posts to |
| Credential | `Slack webhook - flasharray-eda` | only when `SLACK_WEBHOOK_URL` is set; attached to `FlashArray - notify` |
| Credential | `Platform token - flasharray-eda` | the built-in `Red Hat Ansible Automation Platform` type, holding the gateway and the token the variable `aap_platform_token_env` names (the seeding token by default; a user with read on the Event-Driven Ansible controller is the right owner); injected as `AAP_HOSTNAME`, `AAP_TOKEN` and `AAP_VALIDATE_CERTS` into `FlashArray - definitions check`, `FlashArray - notify` (the burst count) and `FlashArray - digest`; for the last two the token also needs read on the controller's jobs |
| Inventory | `FlashArrays` | `localhost` plus one host per array, named as in `purefa_arrays`; `ansible_connection: local` |
| Project | `FlashArray EDA` | git, `aap_project_url` on `aap_project_branch`; synced once by the seed |
| Execution environment | `FlashArray EDA EE` | image from `aap_ee_image` |
| Job templates | `FlashArray - capacity request`, `FlashArray - capacity reclaim`, `FlashArray - notify`, `FlashArray - digest`, `FlashArray - explain alerts`, `FlashArray - expand volume`, `FlashArray - DR drill`, `FlashArray - identify LED`, `FlashArray - reconcile`, `FlashArray - apply baseline`, `FlashArray - protect now`, `FlashArray - QoS cap`, `FlashArray - remediate DNS`, `FlashArray - remediate NTP`, `FlashArray - replicate now`, `FlashArray - preferred array`, `FlashArray - alert runbook`, `FlashArray - orchestrator post`, `FlashArray - DR promote`, `FlashArray - DR demote`, `FlashArray - DR switchover`, `FlashArray - Alertmanager silence`, `FlashArray - self check`, `FlashArray - definitions check` | one per playbook; the fleet credential attached (except the definitions check and the digest, which reach no array); prompt for extra vars, credentials and a limit; `alert_log`, `request_dir`, `baseline_dir` and the three `digest_*` settings from `aap_job_extra_vars`; the notify template also carries the platform token credential, which counts the array's notify jobs in the burst window, and the digest carries it with the Slack webhook credential ("Schedules"); the DR drill carries `aap_dr_drills`; apply baseline is limited to `localhost` plus `aap_default_array` (one launch applies one array's baseline); the orchestrator post also carries the service account credential; the Alertmanager silence carries `aap_alertmanager_url` as `alertmanager_url`; the self check carries `aap_self_check_tests` and `aap_self_check_alert_watchers`; the definitions check carries the platform token credential, the orchestrator credential when it exists, the site vars the seed read (`expected_activation_vars`) and the `aap_orchestrator_*` names ("Schedules") |
| Workflow job template | `FlashArray - capacity reclaim (controller tier)` | request -> approval -> reclaim; notify on failure or denial |
| Notification template | `Slack - flasharray-eda` | only when `SLACK_BOT_TOKEN` and `SLACK_CHANNEL` are set: type Slack, posts every job template's failures and the workflow's success, failure and approval events (pending, approved, denied, timed out) to the channel, each with its link into the platform |
| Schedules | `FlashArray - DR drill (nightly)`, `FlashArray - self check (weekly)`, `FlashArray - definitions check (nightly)`, `FlashArray - digest (every quarter hour)`, `FlashArray - explain alerts (every five minutes)` | iCal rules from `aap_dr_drill_schedule`, `aap_self_check_schedule`, `aap_definitions_check_schedule`, `aap_digest_schedule` and `aap_explain_schedule` in `aap_schedule_timezone`; the drill schedule passes `dr_drill_fail_job: true` so a failed drill fails the job ("Schedules") |
| EDA decision environment | `FlashArray EDA DE` | image from `aap_eda_de_image`, pulled with `aap_eda_de_pull_policy`: the image `aap/decision-environment.yml` or `make de` builds, pushed to a registry or loaded into the store the activation workers use ("Images on a containerized platform") |
| EDA project | `FlashArray EDA` | same repository and branch |
| EDA credential types and credentials | `FlashArray fleet`, `FlashArray API`, `Orchestrator service account`; `FlashArray fleet - <organization>`, `FlashArray - <array>`, `Orchestrator service account - flasharray-eda` | same inputs as the controller types; injected as variables (the fleet list as `purefa_arrays`); `Platform user - flasharray-eda` (the built-in `Red Hat Ansible Automation Platform` type, the user the activations launch job templates as, host `<gateway>/api/controller/`; `aap_eda_platform_*`) |
| EDA rulebook activations | `FlashArray rulebook - <name>` | one per file in `extensions/eda/rulebooks/platform/`, with the fleet credential, the `Platform user - flasharray-eda` credential (the one the `run_job_template` actions launch as) and, when it exists, the orchestrator credential attached; disabled unless the site vars say otherwise ("The Event-Driven Ansible controller side") |

The names in the job template column are fixed: the orchestrator workflow
definitions and the platform rulebooks' `run_job_template` actions refer
to them. `orchestrator/job_templates.txt` lists the nineteen that a
definition or a platform rulebook launches, and
`tests/unit/test_playbook_artifacts.py` checks that `seed.yml` carries
them. The other four are not in that file: `FlashArray - apply baseline`
is launched by people and the git-push ruleset only, and
`FlashArray - self check`, `FlashArray - definitions check` and
`FlashArray - digest` by their schedules and people.

`FlashArray - orchestrator post` runs `playbooks/orchestrator_post.yml`,
which must be in the synced project. It is created only when the
orchestrator credential exists and `aap_seed_orchestrator_template` is
true (the default).

## How the array credentials reach the playbooks

The playbooks address an array as `fa_url` and `api_token`: host variables
in the standalone inventory, which reads them from the environment. On the
platform the seed provides them through credentials, and the inventory
holds names only.

**The fleet credential.** The `FlashArray fleet` type carries every array
in one secret input, a JSON list of `{name, fa_url, api_token}` that the
seed builds from the environment variables `aap_arrays` names, and injects
it as the extra_var `purefa_fleet_json`. Every array-facing playbook starts
with `playbooks/tasks/resolve_array.yml`. It leaves `fa_url` and
`api_token` alone when they are already set; otherwise it picks the entry
whose `name` is the array the launch names (`target_array`,
`at_risk_array`, the request's array, the drill's `target_array`) and sets
`fa_url`, `api_token` and `credential_array` from it. Every job template
that reaches an array carries this credential, so one template, one
workflow copy and one orchestrator definition serve every array: the
launch variables say which array, the credential resolves it. The token
list is stored encrypted in the platform's credential store and is visible
to nobody.

A token is rotated in two steps. Re-run the seed with
`-e aap_update_secrets=true`, which stores the new token in the controller
and the EDA credentials. Then recreate the activations with
`tools/activation_audit.py --recreate --all` ("Checking the activations").
The EDA controller copies a credential's values into an activation when
the activation is created, so until then every activation presents the
old token, however often it restarts, and each poll of that array fails.
When the new token belongs to another user, the REST event source
follows by itself: it reads the user of the token it presents from each
array and counts that user's audit records as the automation's, beside
the users in `automation_users`. Add the user to the list as well,
before the seed run. The syslog source holds no token and goes by the
list alone, so without the user it records each of the playbooks'
commands as a person's.

`apply_baseline`, whose play spans every array, resolves each host's own
entry and applies every host in the limit. Its template is seeded with a
limit of `localhost` (the play that refreshes the checkout) plus
`aap_default_array`, and every template prompts for the limit.

**One array per launch.** The `FlashArray API` type injects one array's
pair as the extra_vars `fa_url`, `api_token` and `credential_array`. Extra
vars override host variables, so a job given that credential runs against
that array whatever host it names. The seed keeps one such credential per
array for launches that pin an array: an orchestrator node's
`credential_names`, a workflow node's credential list, a person in the
credential prompt. Every array-facing playbook refuses to run when
`credential_array` is not the array it was asked to act on, so a mismatch
fails the job before any array call; outside the platform
`credential_array` is undefined and the check is skipped. With a
single-array credential attached, `apply_baseline` applies only that array
and ends the other hosts instead of failing.

**Not chosen: host variables.** `fa_url` and `api_token` on each host of
the `FlashArrays` inventory would also let one job span every array, but
inventory variables are stored and displayed in clear to anyone with read
access to the inventory, and sit outside the credential store's rotation
and audit.

## Images on a containerized platform

The published decision environment image is `flasharray-eda-de` under
`ghcr.io/sdodsley` ([docs/PACKAGING.md](../docs/PACKAGING.md), "Published
image"). With `aap_eda_de_registry: ghcr.io/sdodsley` the seed names it and
the platform pulls it with the `missing` policy, so nothing is loaded by
hand.

For an image built on the platform host, two image stores matter on a
containerized Ansible Automation Platform. The controller's task container
keeps its own container image store, separate from the host user's. The
Event-Driven Ansible activation workers start activations through the host
user's podman service, which the installer runs with a storage
configuration of its own (the workers' `CONTAINER_HOST` is that user's
podman socket; the worker image carries no podman). An image that exists
only in the host user's command-line store (for example
`localhost/flasharray-eda-ee` built on the same machine) fails at job or
activation start with "pinging container registry localhost": a
`localhost/` name the store lacks is pulled from a registry called
localhost. Either push the image to a registry the platform can pull from
(the private automation hub counts) and reference it by that name, or load
it into the stores that need it:

    podman save localhost/flasharray-eda-ee:latest \
      | podman exec -i automation-controller-task podman load
    podman save localhost/flasharray-eda-de:latest | podman --remote load

The second command loads through the socket the activation workers use.
Set `aap_eda_de_pull_policy: never` for an image loaded that way, so the
worker never tries to pull the `localhost/` name.

## Paths inside the execution environment

A job runs in a fresh container. `aap_job_extra_vars` points `alert_log`,
`request_dir` and `baseline_dir` at `/tmp`, which exists, is writable and
vanishes with the job. The durable record of a platform job is its output
and its artifacts (the `set_stats` at the end of every playbook, shown on
the job and passed to the next workflow node). Two things need a path that
outlives a job:

- the controller-tier workflow and the orchestrator's capacity workflow:
  `capacity_reclaim.yml` reads, in a later job, the request file
  `capacity_request.yml` wrote. Without a shared path it rebuilds the
  request from the artifacts the launching node passes (`array` or
  `at_risk_array`, and `candidates`), so the reclaim works without one,
  but the request and its outcome then sit in two jobs' outputs rather
  than in one file;
- the baseline playbooks: `baseline_dir` is a git checkout.

For those, expose a host directory to the jobs (Settings > Jobs > Paths to
expose to isolated jobs), pin the templates to the instance group whose
nodes have it, and point the three variables there.

## The controller-tier workflow

`FlashArray - capacity reclaim (controller tier)` is the approval gate that
takes the place of the standalone webhook ruleset on the platform. Launch
it by hand with the variables the capacity rule passes to
`capacity_request.yml` (`at_risk_array`, `used_pct`, `days_to_full`, ...
and `target_array` set to the same array so the notify records carry it).
The platform capacity rulebook does not launch it; that rulebook runs
`FlashArray - capacity request` on its own or hands the event to the
orchestrator. The variables must have the event's shape:
`candidate_targets` is a list of `{array, used_pct}` records, not a list
of names.

The request node's artifacts (`request_id`, `at_risk_array`,
`candidate_count`, `candidates`) are passed to the following nodes as extra
vars. From them the reclaim node learns `request_id` and, when
`request_dir` is not a path both jobs share, rebuilds the request ("Paths
inside the execution environment"). The reclaim node passes
`rebuild_from_artifacts: true`; without it the playbook refuses a missing
request file.

Launch permission on `FlashArray - capacity reclaim` is permission to
eradicate already-destroyed objects, because the reclaim rebuilds its
request from the `candidates` it is given when no request file exists.
Grant it to the workflow's and the orchestrator's identity only, and give
people the workflow, not the template.

The approval node waits `aap_approval_timeout_s` seconds for an approver.
Denial or timeout takes the failure edge to a warning notify; a failed job
takes it to a critical one. The reclaim node runs with
`reclaim_action: eradicate_pending` and records the approver as
`workflow-approval`; the platform's activity stream holds who approved.

## Schedules

Five things run on the platform's clock, as controller schedules on the
templates above (`ansible.controller.schedule`). The iCal rules are built
from `aap_dr_drill_schedule`, `aap_self_check_schedule`,
`aap_definitions_check_schedule` and `aap_digest_schedule`: the time is a
quoted `HH:MM` in `aap_schedule_timezone`, the weekday an iCal code, and
the digest's `every_minutes` a whole number of minutes. The seed refuses
an unquoted time, which YAML reads as a number. It also refuses an
interval that is not a positive whole number or is longer than
`digest_window_minutes`: the first digest has no earlier digest job to
start from, looks back one window, and would miss the rest of a longer
interval. A schedule with `enabled: false` is created and never fires.

A schedule launches its template with the template's extra vars plus its
own extra data. A failed job is reported by the template's failure
notification (`Slack - flasharray-eda` when the bot token is seeded), so a
failed drill, a broken pager path or a drifted definition reaches the
channel with its link into the platform.

- **`FlashArray - DR drill (nightly)`** runs `FlashArray - DR drill` on
  `aap_dr_drills` with `dr_drill_fail_job: true`: a drill that finds no
  completed snapshot to copy from, or whose copy fails, fails the job
  after publishing its artifacts. The standalone replication rulebook
  drills off a tick; the platform rulebook leaves that ruleset out ("The
  Event-Driven Ansible controller side"), so on the platform this schedule
  is the drill. The orchestrator's `dr_drill_schedule.json` runs
  the same drill from the orchestrator with a notify on failure; a site
  with both keeps one and disables the other. Two drills at the same hour
  are harmless (the second finds the first's copy in flight and skips) but
  pointless. To keep this schedule, unpublish the orchestrator's workflow
  (its page in the orchestrator, or `POST
  /api/v1/workflows/{id}/unpublish`), which deletes the orchestrator's
  schedule, and list `dr_drill_schedule.json` in
  `aap_orchestrator_skip_definitions`, so the definitions check does not
  call the unpublished workflow drift. A later `tools/ao_sync.py` run
  takes `--skip dr_drill_schedule.json` so it is not published again. To
  keep the orchestrator's, set `aap_dr_drill_schedule.enabled: false`.
- **`FlashArray - self check (weekly)`** runs `playbooks/self_check.yml`
  on every array of the inventory. Each array tests its own notification
  paths: a test e-mail to its alert watchers (`/alert-watchers/test`;
  `aap_self_check_alert_watchers` names them, empty means every enabled
  one), a `purity.test` line to each syslog server (`/syslog-servers/test`;
  the syslog rulebook records the line when it arrives, so the alert log
  holds both ends of that round trip) and its phone-home test
  (`/support/test`, which answers for phone home and remote assist).
  `aap_self_check_tests` picks the tests; `ntp` (`/arrays/ntp/test`) and
  `snmp_managers` (`/snmp-managers/test`) may be added. The job writes one
  `self_check` record per destination: a failure is critical and, after
  one retry, fails the job; an array with nothing to test (no enabled
  watcher, no syslog server) is a warning.
- **`FlashArray - definitions check (nightly)`** runs
  `playbooks/definitions_check.yml`, two comparisons that write nothing.
  `tools/ao_sync.py --check` compares the orchestrator's published workflow
  definitions against `orchestrator/*.json`, as the service account the
  orchestrator credential injects; `aap_orchestrator_project` and the
  `aap_orchestrator_*` names fill the definitions' placeholders. This
  comparison is skipped when that credential is not seeded.
  `tools/activation_audit.py` compares the extra vars of each activation
  named for a platform rulebook file (`FlashArray rulebook - <file>`)
  against the site vars the seed read: the site file laid over the example
  file, put on the template as `expected_activation_vars`. The audit
  renders what each activation should carry from them exactly as the seed
  does. It reads the platform through the `Platform token - flasharray-eda`
  credential, whose environment also gives it the gateway and the TLS
  setting. The job fails on drift and on a comparison that was attempted
  and could not be completed; when neither comparison can be attempted it
  writes a warning record and does not fail. Every seed run refreshes the
  template's copy of the site vars, so the check says whether the
  activations match the last seed; "Checking the activations" is the same
  comparison by hand, against the site file itself.
- **`FlashArray - digest (every quarter hour)`** runs `playbooks/digest.yml`
  every `aap_digest_schedule.every_minutes` minutes; it is the platform's
  half of the burst-to-digest path. `FlashArray - notify` counts the
  array's notify jobs created in the last `digest_window_minutes`, through
  the controller API with the platform token credential on its template.
  From `digest_burst_threshold` of them on, it records the notification
  with `held: true` instead of posting it. A critical one is still posted
  unless `digest_hold_critical` is true, and a count the API cannot answer
  holds nothing. The digest job reads the notify jobs that finished after
  the previous successful digest's read (its `read_until` artifact; the
  last window when there is none), keeps those whose artifacts say `held`,
  and posts one message per array through the Slack webhook credential:
  the count, the counts per severity and the kinds of notification with
  their counts. A notify
  job's artifacts exist only once it has finished, so the boundary is a
  finish time: a job still running when one digest reads the API is read
  by the next. The three `digest_*` settings sit in `aap_job_extra_vars`
  and reach both templates; the platform token needs read on the
  controller's jobs. Standalone, the alerts rulebook runs the same
  playbook on a tick and both playbooks read the alert log instead of the
  API. With `aap_digest_paragraph: true` and `aap_llm` set, the job also
  asks the model for a paragraph under each array's digest, worded from
  counts the playbook makes ([README.md](../README.md#model-text)); the
  seed refuses it without a model.
- **`FlashArray - explain alerts (every five minutes)`** runs
  `playbooks/explain_alerts.yml`: a language model's words on the
  routed alerts ([README.md](../README.md#model-text)). It is created
  disabled. To use it, set `aap_llm` (`enabled: true`, the base URL of
  the Ollama server as the execution environment reaches it, and a
  model that server lists) and `aap_explain_schedule.enabled: true`;
  the seed refuses the schedule without a model and an interval under
  five minutes. The job reads the `FlashArray - alert runbook` jobs
  that finished in the last fifteen minutes through the controller API
  (the key, severity, array and runbook note from their artifacts, the
  alert's text from their extra vars) and leaves out what the earlier
  explanation jobs list as explained in their artifacts. It shows the
  runbook note as the site wrote it. It asks about at most
  three alerts, one at a time, and posts each answer through the Slack
  webhook credential. The template reaches no array and carries the
  platform token credential; the token needs read on the controller's
  jobs. No rulebook launches it. It starts two minutes past the
  digest's schedule, so with the digest's paragraph on the two jobs
  do not ask the model in the same minute.

## The Event-Driven Ansible controller side

The rulebooks an activation runs are the platform rulebooks under
`extensions/eda/rulebooks/platform/`, generated from the standalone ones
by `tools/platform_rulebooks.py` (`python tools/platform_rulebooks.py`;
`tests/unit/test_platform_rulebooks.py` fails when the committed files
drift). A platform rulebook has the standalone rulebook's rulesets,
sources and rules, with three differences:

- every `run_playbook` is a `run_job_template` naming the job template
  above for that playbook, in the organization `aap_organization`, passing
  the same extra vars minus `alert_log`, `request_dir` and `baseline_dir`
  (the templates carry those);
- the project's event sources are named by their collection FQCN
  (`sdodsley.flasharray_eda.purefa_events`,
  `sdodsley.flasharray_eda.purefa_syslog`), which is how an activation
  resolves them from the decision environment;
- the rulesets whose only source is `ansible.eda.webhook` (the capacity
  approvals and the git push) are left out, because on the platform those
  are event streams with their own credentials or the controller-tier
  workflow; `APPROVAL_TOKEN` and `GIT_WEBHOOK_SECRET` are therefore not
  seeded. The rulesets whose only source is `ansible.eda.tick` (the DR
  drill, the notification digest and the alert explanations) are left out
  as well: on the platform
  those are the schedules above.

The seed creates the decision environment, the project, the three
credential types with their credentials, and one activation per platform
rulebook (`rulebook_name` is the file's path relative to
`extensions/eda/rulebooks`, `platform/<file>`, which is how the controller
lists a rulebook in a subdirectory). Each activation gets:

- as extra vars, the rulebook vars file (`FAEDA_VARS`, else
  `vars/example.yml`) laid over `vars/example.yml`, so a key the site file
  lacks keeps its default, plus `aap_organization`. The controller refuses
  an activation whose extra vars and credentials define the same key, so
  what a credential injects is removed: `purefa_arrays` and
  `config_arrays` (the config and change-control sources fall back to the
  fleet list), and `orchestrator_url` when the orchestrator credential is
  attached;
- the `FlashArray fleet - <organization>` EDA credential, whose type
  injects the arrays list as the variable `purefa_arrays`, the list the
  `purefa_events` source polls, so the plugin needs no environment
  variables and one credential covers the fleet;
- the `Orchestrator service account - flasharray-eda` EDA credential when
  `AO_CLIENT_ID` is set, which injects `orchestrator_url`.

The per-array EDA credentials (`FlashArray - <array>`) are seeded but not
attached: the fleet credential covers every array, and the controller
refuses two credentials of one injecting type on an activation ("Key:
fa_url already exists in extra_vars"). They serve a rulebook copy that
polls one array only.

The activations are **disabled** by default (`aap_eda_activations_enabled:
false`). `ansible.eda.rulebook_activation` creates an activation enabled
whatever it is told and cannot modify one afterwards. The enabled flag is
the one thing the seed can still change, so every run sets it on every
activation through the enable and disable endpoints. Set the variable true
in the site vars file once the decision environment image, with the
`sdodsley.flasharray_eda` collection in it, is in the activation workers'
store or in a registry they pull from, and keep it true: a run with the
example default disables every running activation. The seed enables the
activations ten seconds apart, because activations started in the same
second contend for the EDA websocket and some fail their first start.

`aap_alertmanager_url` is the Alertmanager the "FlashArray - Alertmanager
silence" template talks to, as the execution environment reaches it (on a
containerized platform a loopback-only Alertmanager is out of reach). The
playbook sends no credentials, so reach the API over a network only the
execution environment can, or through a proxy that authenticates on the
job's behalf. Empty, the template is a recorded no-op and the DR workflows
run the same; an Alertmanager that does not answer is recorded in the job
and the switchover goes on.

## Checking the activations

An activation keeps the extra vars it was created with. The seed renders
them from the site file laid over `vars/example.yml`, so a key the site
file has lost takes the example default: an `orchestrator_url` that falls
back to `orchestrator.example.com` sends every handoff to the placeholder,
with nothing but a warning record in a job to show for it. Two checks stop
that. The seed refuses to render extra vars whose `orchestrator_enabled`
is true while `orchestrator_url` is the example placeholder, unless the
orchestrator credential injects it. And `tools/activation_audit.py`
compares each activation named for a platform rulebook file with what the
seed would render from the site file:

```
export AAP_TOKEN=...            # a platform token with EDA read (and write for --recreate)
python tools/activation_audit.py --url https://<gateway> --vars vars/<site>.yml \
    [--organization FlashArray] [--allow KEY]... [--recreate [--all] [--enable]] [--retry-minutes N] [--insecure] [--json]
```

It prints one line per activation: `ok`, or the keys whose values differ,
are missing or are extra, plus any value that is an example placeholder
(`example.com`, documentation IP ranges, `REPLACE_AT_`) and any activation
that is disabled or not running. `--allow KEY` accepts a placeholder a site
means (a baseline that really is `example.com`). The exit status is 1 when
anything is wrong, so a schedule can run it; on a platform seeded with the
default `aap_eda_activations_enabled: false` every activation is reported
disabled and the audit exits 1 until they are enabled.

The keys only a standalone rulebook reads (the tick intervals, the webhook
ports, `dr_drills`, `digest_window_minutes`, `digest_paragraph` and
`explain_alerts`) are not part of an activation's extra vars. No platform
rulebook names them, the seed leaves them out, and the audit does not
report an activation that carries one. A variable added to
`vars/example.yml` for a standalone ruleset changes no activation.

`--recreate` deletes each activation whose vars differ from the expected
ones, creates it again with those vars and the same project, rulebook,
decision environment, credentials, policies and enabled flag, and waits
for it to run. `--enable` creates it enabled whatever flag the old one
carried, for the activations a sweep switched off. A create the gateway
answers with an error but the controller carried out is found by name and
kept. A placeholder-only, disabled or stopped activation is reported, not
recreated, and nothing is recreated while the expected vars themselves
carry a placeholder (fix the site file first). Each delete and create is
printed as it happens, old id and new id, because the Rule Audit rows stay
under the old id.

`--recreate --all` recreates every activation, whether its vars differ or
not. A rotated credential needs it, because an activation keeps the
credential values it was created with ("How the array credentials reach
the playbooks" has the two steps).

The gateway's transient answers (5xx, 403, a dropped connection on a
read) are retried for two minutes; `--retry-minutes` changes that, and the
nightly definitions check passes ten (`definitions_check_retry_minutes`).
Each expected activation, one per file in
`extensions/eda/rulebooks/platform` (`--rulebooks`), is read by name (a
`name=` query, narrowed to the exact name) and not from the list: the
list takes ten seconds on a busy platform, and a list the gateway times
out ejects the API for a while. An activation the seed has not created
yet is named as not created, not counted as wrong.

Run the audit after the seed and after any change to the site file; the
nightly `FlashArray - definitions check` runs the same comparison against
the site vars of the last seed run ("Schedules").

An unreachable array, a revoked token or a wrong URL reaches a person
instead of a debug line. The `purefa_events` plugin counts consecutive
failed polls per array and signal and sets `escalate: true` on
`purefa_poll_error` once they reach its `poll_error_escalate` source
argument (default 10). The health rulebook pages at warning on the first
failure of a streak (once an hour per array and signal); the other polling
rulebooks record theirs at info, which the default Slack floor keeps in
the alert log, so one unreachable array is one page rather than one per
rulebook. Every rulebook pages at critical once its own streak escalates
(once every six hours).

## Re-running safely

Run the same command again. Objects are matched by name, only differences
are applied, and the seed never deletes anything. What a re-run does and
does not change:

- `destroy_current_nodes` on the workflow is off by default;
  `-e aap_rebuild_workflow_nodes=true` recreates the nodes, which always
  reports changed.
- Secrets cannot be read back from the platform: controller credentials
  are updated only with `-e aap_update_secrets=true`, and EDA credentials
  report changed on every run. An activation keeps the credential values
  it was created with: after a rotation, recreate the activations with
  `tools/activation_audit.py --recreate --all`.
- `ansible.eda.rulebook_activation` cannot modify an existing activation,
  which keeps the rulebook and the extra vars it was created with. To give
  one a changed rule or a new vars key, delete it in the UI or through the
  API and re-run, which recreates only that one; for drifted vars,
  `tools/activation_audit.py --recreate` does both ("Checking the
  activations"). A rule that reads a key the activation's copy of the vars
  file lacks fails at source start with "is undefined". A change to a
  plugin of the collection travels further: the collection is built into
  the decision environment, so the image is rebuilt, loaded into the store
  the activation workers use, and the activation recreated.
- Every run sets `aap_eda_activations_enabled` on every FlashArray
  activation, so a site whose activations are running keeps the key true
  in its vars file. The seed touches those activations only: it asks for
  each expected one by its full name, one per platform rulebook file, and
  keeps the exact match itself, because the API's `name=` filter is a
  substring match. An activation whose rulebook file is gone is left as it
  is; delete it by hand.
- The two projects are synced when the seed creates them and not on later
  runs, and the job templates do not update the project on launch. After a
  push, sync the controller project (and the EDA project, before recreating
  an activation) or a job runs the revision the project last fetched.
- A gateway answering 503 or 504 while the platform is busy fails the one
  task that hit it; the seed is idempotent, so the next run finishes the
  rest.
- A release that changes a file in `orchestrator/` needs
  `tools/ao_sync.py` after the seed; the nightly definitions check names
  the files until it has run.

## After a host reboot

The platform's services come back through their systemd user units, but
the activations need help. The activation worker marks an instance that
had already reached its restart ceiling as failed and does not restart
it, and the starts it does attempt can meet a websocket path that is not
ready and fail as well. A post-boot tool starts what the platform left
behind, and two changes to the platform let the first starts succeed.

**The post-boot tool.** `tools/activation_restart.py` waits for the EDA
API (`--wait-minutes`, default 10) and pauses. Then, for a watch window
(`--watch-minutes`, default 10), it reads each activation named for a
platform rulebook file and starts every enabled one that is not running.
The window is needed because the activation worker reconciles the
instances that did not survive the boot on its own schedule, seconds or
minutes after the API answers, and until then they read as running. The
tool starts one activation at a time and waits for it to run before the
next (`--restart-minutes`, default 6), so the host sees no start storm. A
start that fails is tried again (`--attempts`, default 3), and `--passes`
(default 2) bounds the passes that restart one activation. A disabled
activation is left alone and named in the summary.

The tool reads the platform as the audit does (`AAP_HOSTNAME`,
`AAP_TOKEN`, `AAP_VALIDATE_CERTS`, or `--url` and `--insecure`) and exits
1 when the API did not answer in time or an activation would not start. A
user unit ordered after the EDA and gateway units runs it at boot:

    [Unit]
    After=automation-eda-api.service automation-eda-daphne.service
    After=automation-eda-activation-worker-1.service automation-gateway-proxy.service
    [Service]
    Type=oneshot
    Environment=AAP_HOSTNAME=<the gateway, as aap_hostname in the seed vars> AAP_VALIDATE_CERTS=false
    ExecStart=/bin/bash -c 'AAP_TOKEN="$(cat %h/.config/aap/aap_token)" exec python3 %h/work/flasharray-eda/tools/activation_restart.py --wait-minutes 15'
    [Install]
    WantedBy=default.target

The token is read from its file when the unit runs and never stored in
the unit. The tool's lines are in the system journal under the unit
(`journalctl _SYSTEMD_USER_UNIT=<unit>.service`) and its exit status in
`systemctl --user show <unit> -p ExecMainStatus`; the user's own journal
may hold nothing.

**The failed-start allowance.** The platform stops restarting an
activation after five failed starts
(`ACTIVATION_MAX_RESTARTS_ON_FAILURE`), and what it counts is not the
restart count the API shows. A host reboot counts as a failed start for
every activation, a start that succeeds does not give the allowance back,
and the restart action leaves the count as it is. Enabling a disabled
activation resets the count, so the tool starts an activation by disabling
it and enabling it again. An activation the tool started has its full
allowance; one that came back without the tool keeps the count it had.
For a platform that has been through several reboots, `--reset` disables
and enables every enabled activation, one at a time, whether it runs or
not.

**First starts.** After a boot the platform starts every activation at
once, and two things make those first starts fail. Each failed start
spends part of the allowance above, and its rulebook still runs long
enough to act on what is open.

First, the platform's units have no order among themselves, so the
activation workers can start the activations before the websocket server
listens, and the connections are refused. A drop-in for the two activation
worker units makes them wait for the websocket path:

    # ~/.config/systemd/user/automation-eda-activation-worker-<n>.service.d/10-wait-for-websocket.conf
    [Unit]
    After=automation-eda-api.service automation-eda-daphne.service automation-eda-web.service
    [Service]
    ExecStartPre=/bin/sh -c 'for i in $$(seq 1 90); do c=$$(curl -sk -o /dev/null -m 5 -w "%%{http_code}" https://localhost:<EDA_PORT>/api/eda/ws/ansible-rulebook); case "$$c" in 000|502|503|504) sleep 2;; *) exit 0;; esac; done; exit 0'
    TimeoutStartSec=300

`<EDA_PORT>` is the port of `WEBSOCKET_BASE_URL` in the EDA settings (8445
in a default install). The path answers 404 to a plain request once the
websocket server is up and 502 before; the wait gives up after three
minutes and lets the worker start.

Second, the websocket server (daphne, the `automation-eda-daphne`
container) receives every activation's connection in the same second and
allows a handshake five seconds (`--websocket_connect_timeout`). It closes
the connections it has not accepted by then, the proxy answers 502, and
ansible-rulebook does not connect again; a minute later the start fails
with "Activation is unresponsive. Readiness check for ansible-rulebook
timed out". With twenty-five activations on the platform (this project's
ten beside another project's) most first starts fail this way, and the
platform's retries clear them over the next minutes. With sixty seconds
every activation holds its first start. The option belongs to the
container's command, so the container is created again with it:

    podman inspect automation-eda-daphne --format '{{json .Config.CreateCommand}}'
    systemctl --user stop automation-eda-daphne.service
    podman rm automation-eda-daphne
    <the create command, with --websocket_connect_timeout 60 before aap_eda.asgi:application>
    <the new container's id in the PIDFile line of ~/.config/systemd/user/automation-eda-daphne.service>
    systemctl --user daemon-reload
    systemctl --user start automation-eda-daphne.service

The installer creates the container without the option, so the change is
made again after an installer run.

## Activation memory

The EDA server gives every activation container 200 MB
(`PODMAN_MEM_LIMIT`). On a host with many cores an ansible-rulebook
process holds 150 to 190 MB of anonymous memory within an hour and the
container starts to swap. The installer inventory raises the limit:

    eda_extra_settings=[{"setting": "PODMAN_MEM_LIMIT", "value": "1g"}]

An activation takes the new limit at its next start
(`podman --remote inspect <container> --format '{{.HostConfig.Memory}}'`
shows it).

## Verified on a platform

The seed and the controller-tier workflow are exercised on Ansible
Automation Platform 2.7 (containerized growth topology, one RHEL 9 host),
seeded from empty by this playbook, with the execution environment built
from `aap/Containerfile.ee` and loaded into the controller's task container.
What was exercised there, with dates and results, is in
[docs/VERIFICATION.md](../docs/VERIFICATION.md), "Exercised on a platform".

## What it cannot seed

- **The automation orchestrator.** It has no certified collection, and the
  seed does not drive its API: the AAP integration, the service account
  and its client credentials, the EDA trigger with the service account
  bound to it, and the workflow definitions are set up as
  [orchestrator/README.md](../orchestrator/README.md) describes. The seed
  only stores the service account's credentials, once they exist, so that
  `FlashArray - orchestrator post` and the activations can use them.
  `AO_URL` is the orchestrator as the jobs reach it; for an orchestrator on
  the platform host of a containerized platform that is
  `https://host.containers.internal:<port>`, because a job's execution
  environment cannot reach the host's own address. Red Hat documents the
  add-on for OpenShift-based deployments only, so a containerized AAP 2.7
  may not be able to host it.
- **The images.** The execution environment and the decision environment
  are references by name and image; building and pushing them is outside
  the platform.
- **The Automation Hub token** the collection install needs, and the
  platform's own subscription.
- **Approvers.** The workflow approval accepts any user with the approve
  permission on the workflow; granting that role is a platform RBAC step.
- **The Slack app.** The incoming webhook, the bot token and the Socket
  Mode token are created at api.slack.com for the channel
  ([slack/README.md](../slack/README.md)); the seed stores the webhook and
  the bot token once they exist, and the approval bot runs beside the
  platform, not on it.
