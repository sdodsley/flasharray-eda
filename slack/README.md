# Slack approval bot

`approval_bot.py` posts every pending approval into one Slack channel as a
card with Approve and Reject buttons: the automation orchestrator's
approvals and automation controller's workflow approval nodes. A click goes
back as the decision, with the Slack user recorded
([Identities](#identities)). The bot uses Slack Socket Mode, an outbound
websocket from wherever it runs, so it needs no public endpoint and no
firewall change. The cards complement the notifications that
`playbooks/notify.yml` posts through the incoming webhook and the
platform's own Slack notification template
([README.md](../README.md#notifications)); neither of those can take a
decision.

A card follows its approval to the end:

- While the approval waits, the bot reminds the channel in the card's
  thread at half and at ninety percent of the decision window. The second
  reminder mentions the approvers, or `SLACK_ESCALATE`, and is shown in
  the channel.
- When the approval leaves the queue the bot reads how it ended and
  rewrites the card: approved or rejected and by whom, whether from here
  or in a UI; cancelled; or expired.
- An expired orchestrator approval fails its execution with nothing done
  and nobody told (orchestrator/README.md, "Placeholders"). The bot
  therefore posts a critical message in the channel, with the mentions,
  and launches the controller's notify template for a critical record in
  the alert log.
- A timed-out controller approval sends its workflow down the failure
  edge, whose own notify node is the record, so it gets the channel
  message only.
- A read of the final status that fails is retried on the next two polls.
  After the third failure an approval past its window is treated as
  expired rather than forgotten, and any other gets a card that says it
  was decided elsewhere. An approval the system still reports pending
  (left out of a list page) keeps its card.
- A second click on an approval already decided is refused by the
  orchestrator or the controller, and the bot tells the user in an
  ephemeral message.
- The posted cards are kept in `STATE_DIR`, so a restart edits them
  instead of posting them again and still closes them when their
  approvals end.

## The Slack app

One app in the workspace, created at api.slack.com/apps:

- **Bot token** (`xoxb-...`): OAuth & Permissions, bot token scope
  `chat:write`; install the app and invite the bot to the channel
  (`/invite @<bot name>`), because a bot cannot post into a channel it is
  not a member of.
- **App-level token** (`xapp-...`): Settings, Socket Mode, enabled, with
  the `connections:write` scope.
- Interactivity & Shortcuts switched on (no request URL with Socket Mode).

## Identities

- **Orchestrator:** a user login (`AO_USERNAME` with `AO_PASSWORD_FILE`)
  for a user who is in a group the approval nodes name (`approvers` in the
  shipped definitions) and holds the `project-user` role on the project,
  nothing wider. A service account (`AO_CLIENT_ID` and `AO_CLIENT_SECRET`)
  can list the approvals but cannot decide them: the orchestrator accepts
  users and groups as approvers, not service accounts. The decision is
  recorded as that identity with `via Slack by <user> (<id>)` in the
  decision notes.
- **Controller:** a token (`AAP_TOKEN` or `AAP_TOKEN_FILE`) of a user with
  the approve permission on the workflows and, for the record of an
  expired approval, the execute permission on `NOTIFY_TEMPLATE`
  (`FlashArray - notify`), nothing wider. Controller approvals carry no
  notes field; the platform's activity stream records the token's user,
  the bot's log records the Slack user.

Who may click: `SLACK_APPROVERS`, a comma-separated list of Slack user
ids. Empty means anyone in the channel, which is a lab setting; set it
anywhere that matters. A refused click gets an ephemeral reply and nothing
is decided.

## Run

Standalone:

    pip install slack_sdk
    set -a; . ~/.config/slack/flasharray-eda.env; set +a
    AO_URL=https://orchestrator.example.com AO_USERNAME=admin AO_PASSWORD_FILE=/path/to/password \
    AAP_HOST=https://aap.example.com AAP_TOKEN_FILE=/path/to/token \
    python slack/approval_bot.py

As a container beside the other listeners, with the password and the token
handed over as podman secrets rather than carried in the environment.
Every `*_FILE` variable reads its value from a file. A secret is mounted
readable under `/run/secrets/<name>`; a 600-mode file bind-mounted from
the host would be unreadable to the image's non-root user under rootless
uid mapping:

    podman secret create ao-admin /path/to/ao-admin-password
    podman secret create aap-token /path/to/aap-token
    mkdir -p ~/.config/slack/bot-state
    podman run -d --name eda-approval-bot --restart=unless-stopped --network host \
      --env-file ~/.config/slack/flasharray-eda.env \
      -e AO_URL=https://orchestrator.example.com -e AO_USERNAME=admin -e AO_PASSWORD_FILE=/run/secrets/ao-admin \
      -e AAP_HOST=https://aap.example.com -e AAP_TOKEN_FILE=/run/secrets/aap-token \
      -e STATE_DIR=/state -v ~/.config/slack/bot-state:/state:Z,U \
      --secret ao-admin --secret aap-token \
      -v $PWD/slack/approval_bot.py:/app/approval_bot.py:ro,Z \
      registry.access.redhat.com/ubi9/python-312 \
      sh -c 'pip install -q slack_sdk && python /app/approval_bot.py'

On a rootless host the restart policy is applied after a reboot only by
the user's `podman-restart.service`. Enable it once with
`systemctl --user enable --now podman-restart.service` (with
`loginctl enable-linger` for that user), or the container stays exited
until someone starts it.

A card is posted once per approval. `SLACK_CHANNEL` may be a name: Slack
accepts it for the post and the bot keeps the channel id the post returns
for the card's later updates. The decision window comes from the approval
itself (`timeout_at` in the orchestrator, `approval_expiration` in the
controller). A controller node with no timeout has no window and no
reminders. Nothing secret is logged.

The posted cards are written to `cards.json` under `STATE_DIR`
(`--state-dir` on the command line) after every change, so a restart picks
them up. An approval still pending keeps its card; one that ended while
the bot was down gets its card rewritten with the outcome on the first
poll. The `U` on the volume makes the directory writable by the image's
non-root user under rootless podman; the host user then reads the file
with `podman unshare cat`. Without the `U` every write fails, and the bot
says so once and runs on in memory. Without a state directory the record
lives in memory: a restart posts a fresh card for every approval still
pending, and the earlier card keeps its buttons (a click on either decides
the same approval).

Two projects on one Slack app share one bot. Socket Mode hands each button
click to one of the app's open connections, so a second bot instance on
the same app would lose the clicks meant for the other. Instead the one
instance polls both systems, so its identities need the approve rights on
both projects' workflows and execute on both notify templates.
`SLACK_ROUTES` sends each project's cards to its own channel by the prefix
of the workflow name, for example `Other=#other-project`, and
`NOTIFY_ROUTES` names that project's notify template for the expiry
record. A second Slack app, with its own tokens and bot instance, is the
other way to keep the projects apart.

The runs that prove the bot against a workspace, an orchestrator and a
controller (the card, the click, the reminders, the expiry message and
record, and the state across a restart) are in
[docs/VERIFICATION.md](../docs/VERIFICATION.md).

## Variables

| Variable | Meaning |
| --- | --- |
| `SLACK_BOT_TOKEN`, `SLACK_APP_TOKEN`, `SLACK_CHANNEL` | the app's tokens and the channel (name or id); each token also as `*_FILE` |
| `SLACK_APPROVERS` | Slack user ids allowed to decide; empty = anyone in the channel; also who the last reminder and the expiry message mention |
| `SLACK_ESCALATE` | text put in front of the last reminder and the expiry message instead of the approver mentions, for example `<!subteam^S0123>` or `<!here>` |
| `STATE_DIR` | directory for `cards.json`, the record of the posted cards; unset keeps it in memory |
| `NOTIFY_TEMPLATE` | the controller template that writes the critical record of an expired orchestrator approval (default `FlashArray - notify`; empty = no record) |
| `SLACK_ROUTES` | `prefix=channel,prefix=channel`: an approval whose workflow name or title starts with a prefix is posted to that channel instead of `SLACK_CHANNEL`, and its reminders and expiry message follow it |
| `NOTIFY_ROUTES` | `prefix=template`: the notify template for the expiry record of approvals matching the prefix (default `NOTIFY_TEMPLATE`) |
| `AO_URL`, `AO_UI_URL`, `AO_VERIFY_CERTS` | orchestrator API base, the UI the card links to (default the API base), TLS verification (default true); unset `AO_URL` = not watched |
| `AO_USERNAME` + `AO_PASSWORD_FILE` (or `AO_PASSWORD`), or `AO_CLIENT_ID` + `AO_CLIENT_SECRET` (or `AO_CLIENT_SECRET_FILE`) | the orchestrator identity; only a user login can decide (see [Identities](#identities)) |
| `AAP_HOST`, `AAP_TOKEN` or `AAP_TOKEN_FILE`, `AAP_VERIFY_CERTS` | the platform gateway and a controller token; unset `AAP_HOST` = not watched |
| `AAP_UI_URL` | the platform address the card links to (default `AAP_HOST`); the platform's own notification links come from its `TOWER_URL_BASE` setting, which the seed sets from `aap_url_base` |
| `POLL_SECONDS` | poll interval, default 30 |

`tests/unit/test_approval_bot.py` drives the bot with a fake HTTP function
and a fake Slack client: the cards, the decision routing, the approver
list, both systems' API calls and final-status reads, the reminders
against a fake clock, the state file across a restart, and the expiry page
and record. `slack_sdk` is imported only by `main()`.
