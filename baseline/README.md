# Baseline

Desired state per array, one YAML file named after the inventory host
(`<array>.yml`). `example.yml` shows the schema; this directory holds
nothing else.

The git baseline itself is a separate repository, checked out on the EDA
host at the path `baseline_dir` names in the vars file
(`/opt/flasharray-eda-baseline` in `vars/example.yml`). Two playbooks use
it:

- `playbooks/apply_baseline.yml` pulls it when the change control rulebook
  receives a signed push webhook;
- `playbooks/reconcile.yml` reads it when an audited out-of-band change
  needs reverting.

An `<array>.yml` placed in this directory, for example for a hand run with
`-e baseline_dir=$PWD/baseline`, is gitignored, so site data is never
committed here. With this directory as `baseline_dir` there is no
`baseline/.git`, so the apply playbook skips the `git pull` and records an
empty `git_head`. Use a separate checkout when the push webhook should
fast-forward the baseline before applying it.

Settings the reconcile and apply playbooks manage:

| Key | Module | On audit of |
| --- | --- | --- |
| `ntp_servers` | `everpure.flasharray.purefa_ntp` | `purearray setattr --ntpserver` |
| `dns.domain`, `dns.nameservers` | `everpure.flasharray.purefa_dns` | `puredns setattr` |

Other governed commands (directory services, eradication config, admin
settings, SMTP, syslog, SNMP, alert watchers) are reported with the audit
details but not rewritten: each of those either needs a secret the
baseline must not hold or can lock an administrator out.
