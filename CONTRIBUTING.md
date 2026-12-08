# Contributing

This is a prototype maintained in the open. Issues and pull requests are
welcome, especially rules you wish existed and reports of what a real array
did that the code did not expect. Bugs in the `everpure.flasharray` modules
themselves go to https://github.com/Everpure-Ansible/FlashArray-Collection,
not here.

## Before you push

```
python3 -m venv venv && . venv/bin/activate
make deps      # Python requirements and the two collections
make check     # black, pyflakes, yamllint, ao_lint, unit tests, playbook syntax
```

`make check` is what CI runs; black and pyflakes cover the plugins,
`playbooks/library/`, `tools/`, `slack/` and the tests. The unit tests
need no array: the plugins, the orchestrator sync tool, the Slack bot and
the model client run against fakes ([README.md](README.md#testing) lists
what is covered). The rulebook tests check that:

- every rulebook validates against ansible-rulebook's own schema;
- every lowercase variable a rulebook references is documented in
  `vars/example.yml` (uppercase names such as `APPROVAL_TOKEN` are
  environment variables passed with `--env-vars`);
- every `vars/example.yml` key that no platform rulebook names is on the
  standalone-only list of `aap/seed.yml` and `tools/activation_audit.py`,
  which keeps it out of the activations' extra vars;
- every playbook a rule runs exists;
- the replay copies under `tests/` are rule-for-rule identical to the real
  rulebooks, throttles included.

## Conventions

- Rulebooks decide, plugins observe. A source plugin emits facts (including
  the booleans and counters rules need, because rulebook conditions cannot
  do arithmetic or use filters); policy lives in the rulebook.
- ansible-rulebook has limits to respect, not to fix: conditions allow no
  Jinja filters or arithmetic (actions do), `throttle.once_within` must be
  a literal, and `run_playbook` sees only the playbook's own directory.
  README.md ("Array and rulebook behaviour") has the short list and
  [docs/HARDWARE_NOTES.md](docs/HARDWARE_NOTES.md) the full one.
- An action that changes an array is gated by what its event carries. A
  new action states which of the three gates it has, and the gates list in
  README.md ("What it does") says so too:
  - `maintenance_active` where the event has it (alert, audit, hardware,
    host-connectivity, replication and protection events; config and
    telemetry events do not);
  - `automation_users` on audit events, so the automation never reacts to
    itself;
  - a per-site switch that falls back to notify, on the QoS cap, the
    preferred-array move and replicate-now.
- Every record a playbook appends to the alert log carries `time`, `kind`,
  `severity` and `array`.
- A playbook asks a language model only through
  `playbooks/tasks/llm_text.yml`. It hands over data its own code has
  counted and named, and only text the array or the playbook wrote,
  never text a person typed (audit arguments, a banner, a syslog line).
  It shows the answer beside its own facts as a model's
  words, and posts what it posts without a model when the answer is
  empty. No condition, module argument or other record field reads the
  answer.
- State that must survive a rulebook restart lives on the array (tags in the
  `eda` namespace) or in a file, never in a rulebook fact.
- Keep lab specifics out of committed files. `vars/local*.yml`,
  `inventory/local*.yml`, `baseline/*.yml` (except `example.yml`) and
  `*.env` are gitignored for that; no host names, addresses or
  home-directory paths from a lab belong anywhere in the tree.
- Changes that touch an array should be validated against one; say in the
  pull request what ran and what the array did.
- Every `.py` and `.sh` file starts (after the shebang, if any) with
  `# Copyright 2026 Everpure, Inc.` and
  `# SPDX-License-Identifier: Apache-2.0`.

## Writing

- Documentation describes the tree as it stands, in the present tense, for
  someone reading it today. No history words ("now", "no longer", "after
  the review", "seen live"), no commit hashes, no dates outside the
  changelog headings and the ledger. How a behaviour came about belongs in
  [docs/VERIFICATION.md](docs/VERIFICATION.md), the one chronological
  document, or in the commit message.
- One fact lives in the document that owns it. README.md says what the
  project does and how to run it; docs/DESIGN.md how it works and why;
  docs/HARDWARE_NOTES.md what the arrays, SDK, modules, ansible-rulebook and
  platform do; aap/README.md, orchestrator/README.md and slack/README.md
  their component. Other documents refer to the owner instead of repeating
  it.
- A changelog entry is one to three sentences: what changed and what an
  operator notices, naming a variable, file or template once. A release
  section opens with two to four sentences on what the release is, and an
  "Upgrading" paragraph lists its steps as one clause each. The GitHub
  release notes are the section verbatim, so it must stand alone.
- Short sentences; lists for parallel items; a paragraph describes one
  thing. No em dashes.
