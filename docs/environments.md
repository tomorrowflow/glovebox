# Environments

Glovebox has three tiers (ADR 0007). Each runs under its own operating-system identity, so a ticket can never reach test state or production data. One tool, `scripts/env.py`, runs the throwaway and test tiers; production is the operator's own work. Throwaway runs in rootless Docker on the Linux factory nodes. Test and production run **natively** (a Python virtualenv started by launchd, no Docker) on the Mac mini, because the iMessage source needs macOS.

## The tiers

| | Throwaway | Test | Production |
|---|-----------|------|------------|
| User | `factory` (Linux) | `glovebox-test` (hidden macOS user) | `frogger` (macOS) |
| OpenClaw node | the ticket's factory node | `glovebox-test` | none |
| Host | the factory node's host | the Mac mini, `florians-mac-mini` (macOS, arm64) | the Mac mini |
| Runtime | rootless Docker | native: a virtualenv, run by launchd system daemons | native: a virtualenv, run by a launchd agent |
| Port | a free loopback port, chosen by Docker | **8765**, on loopback only; the tailnet reaches it through HTTPS on the same port (see below) | **8775**, on loopback only; the tailnet reaches it through HTTPS on the same port (see "Publishing production to the tailnet") |
| Compose project | `glovebox-<8 hex digits of the checkout path>` | none | none: the operator's own deployment; only `env.py check --url` is used |
| Who touches it | the ticket | the daemon `glovebox.test.ensure-test` | the operator administers it; an agent reaches only the gate, with a scoped operator-issued token |
| What runs | the ticket's own checkout | only `origin/main`, long-lived | a `main` commit that is green on test |
| Data rule | fictional fixture cast only | fictional fixture cast only | the operator's real accounts; secrets only on the host (ADR 0004) |
| Stand-ins | all of them (below) | all of them (below) | none: real sources |

Nobody reaches a tier above their own. Tickets and agents never administer production; the only access an agent has is the gate itself, with a scoped agent token the operator issued (see "Publishing production to the tailnet").

### Commands

| Tier | Commands |
|------|----------|
| Throwaway | `python3 scripts/env.py up`, `check`, `reset`, `down` |
| Test | `python3 scripts/env.py up`, `check`, `reset`, `down`, `ensure-test`, `install-timer` (as `glovebox-test`; the tier is detected from the user) |
| Production | the runbook below |

`scripts/env.py` is stdlib-only Python and needs `git`. Throwaway needs `docker compose` 2.24 or newer (rootless Docker). The native test tier needs Python 3.12 or newer (see the Mac test host section) and network access to PyPI for `up`.

The backend follows the platform: the test tier is native on macOS and in Docker elsewhere; throwaway is always Docker. `GLOVEBOX_ENV_BACKEND` (`docker` or `native`) overrides it for the test tier, so the tooling can be exercised on a Linux node.

| Command | What it does |
|---------|--------------|
| `up` | Creates `.env` with a freshly generated `GLOVEBOX_TEST_TOKEN` if the file is missing (and leaves an existing file alone, except for the pinned clock below). It then adds `GLOVEBOX_FIXED_NOW=2026-01-06T18:00:00Z` to `.env` when the file has no `GLOVEBOX_FIXED_NOW` line, so that the gate's 30-day window holds the fixture cast (see "The pinned clock"); a line the operator wrote, even an empty one, is kept. **Docker:** runs `docker compose pull`, builds the gate image, seeds the fixture cast, and starts the stack. **Native:** creates `.venv` from the checkout if it is missing, installs the checkout into it with the pins in `constraints.txt` when those changed, seeds the fixture cast, tells the launchd-run `serve` processes which release to run, and waits up to 90 seconds until both run that release and `check` passes. Safe to repeat: with the same commit, pins and gate settings nothing restarts. A changed `GLOVEBOX_ENV_PUBLISH_HOST`, `GLOVEBOX_ENV_PUBLISH_PORT` or `GLOVEBOX_ENV_ALLOWED_HOSTS` counts as a new release, so the next `up` restarts the gate with it. |
| `check` | Exits 0 when the stand-ins are healthy and the gate answers an MCP `initialize` request with a valid JSON-RPC 2.0 success reply (matching id, `protocolVersion`, `capabilities`, and `serverInfo` with `name` equal to `glovebox` and a string `version`); exits 1 otherwise (any other reply, a reply that is not HTTP, or a URL that is not `http` or `https`, counts as `unhealthy`). Prints fixed status words only (`ok`, `unreachable`, `unhealthy`, `missing`), never a response body, an error message or a secret. On a local stack it then lists the accounts the test token covers and asks for one item of each `fixture_mail` account (the kind the bootstrap registers) by its handle, and prints `items: ok`, `items: empty` or `items: unhealthy`; an item of any other account does not count. The stack is healthy only if every fixture mail account serves an item and the token covers at least one, so a gate that answers every request but serves nothing (the clock outside the cast's dates) is reported unhealthy, and `ensure-test` fails with it. `--url URL` checks a gate at that MCP URL instead of the local stack, without asking for items (its accounts are the operator's, not the fixture cast); the bearer token then comes from the environment variable `GLOVEBOX_TEST_TOKEN`, or from the one named by `--token-env`. Without `--url` the token comes from the environment, else from `.env`. Natively, `check` probes the gate on loopback and each stand-in's `/healthz`. |
| `reset` | Reseeds the fictional fixture cast from `fixtures/cast.json`. Seeding twice gives byte-identical state. Overlapping seeds (a manual `reset` during the timer's `ensure-test`) take turns on a lock file in the state directory, so neither fails. Natively the stand-ins read the state on every request, so no restart is needed. |
| `down` | **Docker:** removes the containers, network and volumes. **Native:** tells `serve` to stop the gate and the stand-ins, waits for them to exit and removes the seeded state; the daemons stay loaded and idle. `.env` stays (and `.venv` natively), so the token survives. |
| `ensure-test` | Test tier only. Fetches `origin/main`, moves the checkout to it, runs `up` and then `check` with the updated script. Safe to run repeatedly; it exits without effect if another run holds `.env.lock`, and it refuses to run if the checkout has local changes. |
| `install-timer` | Test tier. **Linux:** writes `glovebox-test-env.service` and `glovebox-test-env.timer` into `~/.config/systemd/user/` (units in `deploy/systemd/`), reloads systemd and runs `systemctl --user enable --now glovebox-test-env.timer`. The timer runs `ensure-test` 30 seconds after it starts and then every 5 minutes. **macOS:** only `--no-enable --unit-dir DIR` is accepted. It writes the three test plists of `deploy/launchd/` into `DIR` and creates `~/Library/Logs/glovebox-test`; the wizard (root) installs them, see the Mac test host section. `--user` sets the daemons' user (default `glovebox-test`) and `--python` the interpreter they run (default: the one running `install-timer`). On Linux `--no-enable --unit-dir DIR` only writes the units, and works on any tier. |
| `serve SERVICE` | Native test tier only; the launchd daemons run it, nobody runs it by hand. Runs `gate` or `standins` in the foreground: it keeps the service's process alive while `up` wants it, restarts it when the wanted release changes, or 5 seconds after the process dies, and stops it on `down` or when launchd stops the daemon. When `ensure-test` changes `scripts/env.py`, it stops the service and re-executes the new script in the same process. |

Environment knobs: `GLOVEBOX_ENV_TIER` (`throwaway` or `test`) overrides the detected tier, `GLOVEBOX_ENV_BACKEND` the backend, `GLOVEBOX_ENV_PROJECT` the compose project name, and `GLOVEBOX_ENV_PUBLISH_PORT` the test tier's gate port (default 8765). Docker interpolates it from the shell, then from `.env`; natively `.env` wins over the shell, as for the two native-only knobs `GLOVEBOX_ENV_PUBLISH_HOST` and `GLOVEBOX_ENV_ALLOWED_HOSTS` described under the stack. Natively an empty value (`KEY=`) clears the setting, even one the shell has: it is a new release, and the next `up` restarts the gate with the default. Lines starting with `#` are comments. The first four exist so the tooling can be exercised on a throwaway host without touching the long-lived test stack.

### The pinned clock

The gate measures its 30-day mail window from `GLOVEBOX_FIXED_NOW` when it is set and from real time otherwise, and the fixture cast is dated 5 to 9 January 2026. On a real clock every cast item is outside the window, and the gate answers `list_accounts` with the account `current` and `list_items` with `items: []` (this is what the GLB-1.23 capture found on the Mac mini on 2026-11-28, because `up` wrote only the token to `.env`). So `up` writes `GLOVEBOX_FIXED_NOW=2026-01-06T18:00:00Z` to `.env` on both fixture tiers: after the cast's last mail and message, and before its first calendar event, so the mail window holds all the mail and the calendar look-ahead all the events. Natively the gate gets it with the rest of `.env`; on Docker compose passes it to the gate (`GLOVEBOX_FIXED_NOW: ${GLOVEBOX_FIXED_NOW:-}`). To use another clock, set it in `.env` yourself; clearing it (`GLOVEBOX_FIXED_NOW=`) puts the real clock back, and `check` then reports the empty gate. Production never has it: it does not use `.env`, and its `gate.env` leaves the clock unset.

**After merging a change to the test tier**, the operator reruns `python3 scripts/env.py ensure-test` as `glovebox-test` on the Mac mini, instead of waiting for the five-minute timer, and reads its output: it moves the checkout to `origin/main`, writes the pin into the existing `.env` (the new line is a new release, so the gate restarts with it) and ends with `items: ok` from `check`. Then the GLB-1.23 capture can be rerun. The output holds no token; do not paste `.env`.

## The stack

On Docker, `compose.yaml` holds three services; `compose.test.yaml` is the override where the Linux test tier differs (fixed port 8765, `restart: unless-stopped`). Natively the same three parts run without containers. Both publish the gate on loopback by default; the settings below are the only way past that, and they stop at tailnet addresses.

- `gate`: the Glovebox service. Docker: built from `deploy/Dockerfile.gate`, listening on 8765 in the container; throwaway publishes it on a free loopback port and `check` finds it with `docker compose port`. Native: `.venv/bin/glovebox` on `127.0.0.1:8765`.
- `standins`: the stand-ins, one listener per outside service (`deploy/standins/standins.py`). Natively they bind `127.0.0.1` (`STANDINS_HOST`) on the same ports.
- `seed`: a one-shot job that writes the fixture cast into the state (`deploy/standins/seed.py`): the `state` volume on Docker, `.run/state/seed` under the checkout natively.

Native state lives under the checkout, owned by the tier's user and gitignored: `.venv/` (the virtualenv), `.run/` (the seeded state, the `desired` file that `up` and `down` write and `serve` reads, and one pid file per service that also names the release it runs) and `.env`. Logs go to `~/Library/Logs/glovebox-test/`; launchd does not rotate them, so the operator trims them.

The gate accepts only operator-issued agent tokens, checked against its database on every request. The stacks start it as `glovebox serve --bootstrap-fixture`, which registers a `fixture` account for the mail stand-in and an agent token whose value is `GLOVEBOX_TEST_TOKEN` (passed as `GLOVEBOX_FIXTURE_TOKEN`; only its digest is stored), so the test environment's token is a real issued token and `check` sends it. The bootstrap is safe to repeat at every start, and a token the operator revoked stays revoked. A request without an active token gets `401` before any MCP handler runs. The gate keeps its SQLite database (permitted fields, handle mappings, sync state; no raw text) at `GLOVEBOX_DB`: the `gate-data` volume on Docker, `.run/state/glovebox.db` natively, so `down` removes it on both, and handles survive a restart but not a `down`. The test tier listens on 8765 on loopback of the Mac mini. Nodes on other hosts reach it through tailnet-only HTTPS in front of that loopback listener (see "Publishing the test gate to the tailnet" below). Two settings make that possible, and both default to the loopback-only behaviour:

- `GLOVEBOX_ALLOWED_HOSTS` (the gate): extra `Host` header values to serve, comma-separated, each exact: `host` or `host:port`, with no wildcard of any kind. The gate's MCP transport always answers `421 Misdirected Request` to a `Host` header that is not `localhost`, `127.0.0.1`, `[::1]` or listed here (DNS-rebinding protection). A wildcard or malformed entry stops the gate at start, without echoing the value. Browser origins stay loopback only. The token check runs first, so a caller without an active token gets `401` whatever `Host` it sends, and a listed host never skips authentication.
- `GLOVEBOX_ENV_PUBLISH_HOST` and `GLOVEBOX_ENV_ALLOWED_HOSTS` (the native runner): the address the native gate listens on (default `127.0.0.1`) and the value it passes to the gate as `GLOVEBOX_ALLOWED_HOSTS`. The operator sets them in `.env`: the launchd daemons have only what their plists give them, so a value exported in a shell reaches only a runner started from that shell (the tooling run by hand on a throwaway host), never the daemons. Any change to `.env` is a new release, so the next `up` restarts the gate with it; that includes a rotated `GLOVEBOX_TEST_TOKEN`. Changing a setting restarts the stand-ins too, which is harmless: they keep no state of their own. The publish host must be a loopback or tailnet address (`100.64.0.0/10`, `fd7a:115c:a1e0::/48`); `0.0.0.0`, `::`, a name and any other address are refused, so a public listener is not a setting of this tool. A publish host other than `127.0.0.1` or `::1` is added to the allowed hosts as `host:port`, so that the local `check` can probe it. The stand-ins always bind loopback, and Docker is unchanged: `compose.test.yaml` still publishes on loopback only.

### Environment names

| Name | Where | Meaning |
|------|-------|---------|
| `GLOVEBOX_TEST_TOKEN` | `.env` on the stack's host; node profile | The test token. Generated on the node that runs the stack; never committed. |
| `GLOVEBOX_PROD_TOKEN` | node profile of an agent that uses production | The production agent token the operator issued (step 6a). The operator keeps it in the secrets store as `GLB_PROD_TOKEN`, as the test token is `GLB_TEST_TOKEN` there. Pass it with `--token-env GLOVEBOX_PROD_TOKEN`; never print it. |
| `GLOVEBOX_TEST_URL` | node profile | The test environment's tailnet URL: `https://florians-mac-mini.tail974337.ts.net:8765` (the `/mcp` path may be left off). Set by the operator. |
| `GLOVEBOX_ENV_PUBLISH_HOST` | `.env` on the Mac mini (the daemons see nothing else) | The address the native test gate listens on; default `127.0.0.1`. Loopback or tailnet addresses only. |
| `GLOVEBOX_ENV_PUBLISH_PORT` | `.env` on the Mac mini (the daemons see nothing else) | The port the native test gate listens on; default 8765, which the tailnet HTTPS publication expects. |
| `GLOVEBOX_ENV_ALLOWED_HOSTS` | `.env` on the Mac mini (the daemons see nothing else) | Extra `Host` values the native test gate serves, exact and comma-separated; default none. |

Nodes that use the test environment read `GLOVEBOX_TEST_URL` and `GLOVEBOX_TEST_TOKEN`. To check it from another node: `python3 scripts/env.py check --url "$GLOVEBOX_TEST_URL"`. A URL with no path (or only `/`) gets `/mcp` added; a URL with any other path is probed as given, so `.../mcp` and other mount points both work. The remote check proves reachability, the host allow-list and the token, by an MCP `initialize` request; it does not look at the stand-ins, which stay local to the Mac mini. On the Mac mini itself, `python3 scripts/env.py check` as `glovebox-test` always works.

### Publishing the test gate to the tailnet

The operator decided (ADR 0007) that the test gate is reached at `https://florians-mac-mini.tail974337.ts.net:8765` and nowhere else: the gate stays on `127.0.0.1:8765`, and tailnet-only HTTPS (Tailscale Serve, not Funnel) terminates in front of it. No public listener, no wildcard host, and no stand-in leaves loopback. Do this on the Mac mini, in this order, and escalate before doing anything that widens it:

1. As `glovebox-test`, add the exact host the clients use to `.env` (the file is `chmod 600`; do not print it) and run `python3 scripts/env.py up`, which restarts the gate with it (the setting is part of the release, so `up` notices the change; the timer's `ensure-test` does the same within 5 minutes): `GLOVEBOX_ENV_ALLOWED_HOSTS=florians-mac-mini.tail974337.ts.net:8765`. Leave `GLOVEBOX_ENV_PUBLISH_HOST` unset.
2. Run the class suite against that checkout first (`.venv/bin/python -m pytest -n auto`, which includes the real-HTTP host and token tests in `tests/test_hosts.py`) and `python3 scripts/env.py check`.
3. Publish: `tailscale serve --bg --https=8765 http://127.0.0.1:8765`. It serves the tailnet only; `tailscale serve status` must show no `Funnel on`.
4. Give the factory node's profile the scoped fixture token without printing it (the value of `GLOVEBOX_TEST_TOKEN` in the test checkout's `.env`; it is a fictional-data token) and `GLOVEBOX_TEST_URL=https://florians-mac-mini.tail974337.ts.net:8765`.
5. From a factory node: `python3 scripts/env.py check --url "$GLOVEBOX_TEST_URL"` must exit 0. A `421` (reported as `gate: unhealthy`) means the `Host` the proxy forwards is not the listed one; a `401`, the same word, means the token. Neither is fixed by listing a wildcard.

## Data rule

Throwaway and test hold only the **fictional fixture cast** in `fixtures/cast.json`: invented people, addresses in the reserved `example.test` domain and numbers in the reserved fictional range 555-0100 to 555-0199. Never put real, pseudonymised or production-copied data in a fixture, an environment, a log or a commit. `.env` is gitignored. Test secrets are generated on the test node; production secrets stay with the operator. Test and production share the Mac mini but never a user, a checkout, a data directory or a secret.

## Stand-ins

Every outside service has a deterministic stand-in; no vendor sandbox account is used. The stand-ins speak plain HTTP and JSON from the seeded state, not the vendor protocols, and each answers `GET /healthz` (503 until seeded) and `GET /` with its fixture. They are for testing only and never count as delivering a source (ADR 0003). The gate reaches them through `GLOVEBOX_STANDIN_*` variables, at the addresses below. It reads `GLOVEBOX_STANDIN_MAILBOX_MAIL` as its fixture mail source (source kind `fixture_mail`) and `GLOVEBOX_STANDIN_INFERENCE_LOCAL` and `_EXTERNAL` as the addresses of the local and external inference backends (`docs/inference.md`; they replace the address of the local and external backends. With no classifier configuration the gate asks local inference, so a stack without one classifies through the local stand-in, whose canned reply `unknown` is not a JSON proposal and gives the status `invalid`); the source tickets read the rest. `GLOVEBOX_MAIL_FIXTURE`, a path to a document of the same shape, replaces it for tests and local runs; setting both is a configuration error. A messenger stand-in's document (`account`, and `conversations` with their `messages`, as in `fixtures/cast.json`) is read by the second fixture source kind, `fixture_messenger`: the operator adds it with `glovebox account add NAME --kind fixture_messenger --source URL-or-file`, and the stack's bootstrap does not register one. It is the pattern the live Signal and WhatsApp sources follow. The Signal source, kind `signal`, reads the same document from the Signal stand-in or from the Signal bridge (`GET /` only, an http(s) source; same token rules as the iMessage bridge); see `docs/signal.md`. A calendar stand-in's document (`account`, and `events` with `id`, `start` and `end`, as in `fixtures/cast.json`) is read by the source kind `fixture_calendar`, added the same way (`glovebox account add NAME --kind fixture_calendar --source URL-or-file`; the stack's bootstrap does not register one); its events are served only by the calendar tools `get_availability`, `list_events` and `list_overlaps`, for the next 90 days. The cast's events are dated 7 to 9 January 2026, so a gate whose clock is later than that serves none of them; pin `GLOVEBOX_FIXED_NOW` earlier to see them (the fixture stacks do, see "The pinned clock"). The iMessage source, kind `imessage`, reads the same document shape from the iMessage stand-in (`GET /` only; a bridge on another host needs a bearer token from a credentials file, only the stand-in and loopback go without) and, with a file path as its source, the Mac's own Messages database read-only; see `docs/imessage.md`.

| Outside service | Stand-in | Address in the Docker stack (native: `127.0.0.1:<port>`) | Variable |
|-----------------|----------|----------------------|----------|
| mailbox.org mail | canned fixture | `standins:9101` | `GLOVEBOX_STANDIN_MAILBOX_MAIL` |
| mailbox.org calendar | canned fixture | `standins:9102` | `GLOVEBOX_STANDIN_MAILBOX_CALENDAR` |
| Office 365 mail | canned fixture | `standins:9103` | `GLOVEBOX_STANDIN_O365_MAIL` |
| Office 365 calendar | canned fixture | `standins:9104` | `GLOVEBOX_STANDIN_O365_CALENDAR` |
| Signal bridge | canned fixture | `standins:9105` | `GLOVEBOX_STANDIN_SIGNAL` |
| iMessage bridge | canned fixture | `standins:9106` | `GLOVEBOX_STANDIN_IMESSAGE` |
| WhatsApp bridge | canned fixture | `standins:9107` | `GLOVEBOX_STANDIN_WHATSAPP` |
| Local inference | canned stub: `POST /v1/chat/completions` always answers `unknown` | `standins:9108` | `GLOVEBOX_STANDIN_INFERENCE_LOCAL` |
| External inference | canned stub, same answer | `standins:9109` | `GLOVEBOX_STANDIN_INFERENCE_EXTERNAL` |

Consequences (ADR 0007): live sources are never exercised on throwaway or test; their acceptance is operator-run against the operator's own accounts. The inference stand-ins say nothing about classification quality or inference resource use. The `o365_mail` source kind does not read the Office 365 mail stand-in above: it speaks Microsoft's own protocols over https, so only the test suite exercises it, against its own TLS stand-in (`docs/o365.md`). The same goes for `o365_calendar` and the canned Office 365 calendar stand-in, which serves the `fixture_calendar` document shape, not Graph: the test suite exercises it against a scripted TLS stand-in of the sign-in service and Graph (`tests/o365_standin.py`, `docs/office365-calendar.md`).

## Mac test host

The operator decided on 2026-11-21 that test and production run on the Mac mini (`florians-mac-mini`, macOS, arm64), natively, and records why in ADR 0007: the iMessage source needs macOS. This replaces the 790 as the test host. The test tier is the hidden macOS user `glovebox-test` with the OpenClaw node `glovebox-test`, created by the operator with `~/test-node-wizard.sh`. The test environment is installed by ticket 03.

### The launchd contract

`glovebox-test` has no login session and no sudo, so a user agent could never run for it, and `env.py` could never call `launchctl` for it. Every test job is therefore a **system LaunchDaemon** with `UserName` set to `glovebox-test`, installed once by root, and `env.py` manages the stack without root after that.

1. As `glovebox-test`, with a checkout and Python 3.12 or newer: `python3 scripts/env.py install-timer --no-enable --unit-dir DIR`. It writes the three plists below into `DIR`, each with `UserName`, a `Label` and logs under `~/Library/Logs/glovebox-test`, and creates that log directory. launchd does not create it.
2. As root, once, the wizard copies them to `/Library/LaunchDaemons` (owner `root:wheel`, mode `644`) and bootstraps them in the system domain: `launchctl bootstrap system /Library/LaunchDaemons/<label>.plist`.
3. From then on, as `glovebox-test`: `env.py up`, `check`, `reset`, `down` and `ensure-test` need no root. `up` and `down` write `.run/desired`; the `serve` processes started by the daemons read it and start, restart or stop the gate and the stand-ins, which are children owned by `glovebox-test`. Nothing in `env.py` calls `launchctl`, `sudo` or anything in the system domain.

| Plist (`deploy/launchd/`) | Label | Runs | Lifetime |
|---|---|---|---|
| `glovebox.test.gate.plist` | `glovebox.test.gate` | `env.py serve gate --tier test` | at load, kept alive |
| `glovebox.test.standins.plist` | `glovebox.test.standins` | `env.py serve standins --tier test` | at load, kept alive |
| `glovebox.test.ensure-test.plist` | `glovebox.test.ensure-test` | `env.py ensure-test --tier test` | at load, then every 300 seconds |

The gate and stand-in daemons start idle: until the first `up` there is no virtualenv and nothing is asked for, so they run nothing. `env.py` is re-executed by `serve` when `ensure-test` updates it, so a change to the tooling needs no new bootstrap. A change to the plists themselves does: render again with `install-timer`, copy, and `launchctl bootout` and `bootstrap` as root.

### What needs a GUI login

| Part | Needs a login session? |
|------|------------------------|
| Test gate, stand-ins and `ensure-test` (this section) | No. System daemons of a hidden user. The iMessage stand-in is an HTTP fixture and needs no Messages. |
| Production gate as a launchd agent (below) | Yes: `frogger` must be logged in, because a LaunchAgent lives in the user's GUI session. |
| Messages signed in under `frogger` (the iMessage source) | Yes, a GUI session at least once to sign in and grant Full Disk Access, and a logged-in session for Messages to keep syncing. This is why production is a LaunchAgent and not a daemon. |

### Preconditions

Check these as `glovebox-test` before ticket 03:

- **Python.** `python3 --version` prints 3.12 or newer. Use the Homebrew interpreter (`/opt/homebrew/bin/python3`), not `/usr/bin/python3`, which is older, and pass it as `--python` to `install-timer`: launchd's default `PATH` would otherwise find the old one. Homebrew must allow `glovebox-test` to read it (the default).
- **git.** `GIT_TERMINAL_PROMPT=0 git fetch --dry-run origin` succeeds without any prompt, as `glovebox-test`. There is no keychain without a login session, so use an SSH deploy key in `~/.ssh` with read access to `tomorrowflow/glovebox`, or a token in a `chmod 600` `~/.git-credentials` file with `credential.helper store`, not `osxkeychain`. The plist sets `GIT_TERMINAL_PROMPT=0`, so a missing credential fails the run instead of hanging it.
- **launchd domain.** The jobs are in the **system** domain: `launchctl print system/glovebox.test.gate` works for root and shows `UserName` as `glovebox-test`. There is no `gui/<uid>` domain for this user.
- **Isolation.** `glovebox-test`'s home directory is not readable by `frogger` or by the other users, and `glovebox-test` cannot read `frogger`'s.
- **Network.** `up` runs `pip install` against PyPI, as `glovebox-test`.

## The Contacts probe

`scripts/contacts_probe.py` (GLB-3.01, `docs/prd/contacts-source-of-truth.md`, ticket 1) is an **operator-run** check of Apple's Contacts framework on the Mac mini. It is not part of the gate or of either tier: the test tier's user has no login session and no address book, so the probe runs in the operator's own login (`frogger`), in Terminal.app (screen sharing counts), from a checkout there. It needs the `contacts` extra, three pinned PyObjC wheels that install only on macOS: `.venv/bin/pip install -c constraints.txt -e ".[contacts]"`. Elsewhere the script prints `framework_available: no` and exits 1.

It prints one `key: value` line each: a fixed word, yes or no, or a count, never a name, a number or an error message; the only identifier it can show is a container's, with `read --ids` on a terminal, since the operator needs one to name the test container. **It writes only to a test container** the operator names: not the system's default container, at most 50 cards (`glovebox.contacts.guard`, which the sidecar reuses). The guard is checked again on a fresh listing before every save, every save names that container (the framework's default is never used), and a delete is refused for anything the container does not hold. The probe reads no field of a card of another container (the listing counts every container's cards by their identifiers alone, so that it can say which one is the default and how full each is) and never writes to iCloud. Each command that writes asks one `y` on a terminal first, saying what it will add and remove; without a terminal, or on anything but `y`, it writes nothing. An exception the framework raises is printed as the word `exception`, never its text.

**The test container.** In Contacts, Settings, Accounts, switch on "On My Mac" if it is not shown, or use a second account made for the purpose. It must not be the default account (Contacts, Settings, General, "Default Account"). It needs no cards: the probe adds fictional ones from `fixtures/cast.json` and removes them again.

**The run**, from the checkout, in this order:

1. **Over SSH first** (`ssh mini`, then the command below with `--timeout 15`): `.venv/bin/python scripts/contacts_probe.py read --timeout 15`. Note `status_before`, `access_request_returned` and `status_after`. If it leaves the status `denied`, `tccutil reset AddressBook` makes macOS ask again.
2. **In Terminal on the mini:** `.venv/bin/python scripts/contacts_probe.py read --ids`. Note whether a permission dialog for Terminal appeared (the probe cannot see that; `status_before: not_determined` says one was due), then allow it. The output lists the containers by number with their type, cards, groups and whether each is the default; `--ids` adds the identifiers. Pick the test container's.
3. `.venv/bin/python scripts/contacts_probe.py run --container ID`: the note, the labeled date, the two kinds of failing save, the group, and the clean-up. The last lines, `cards_before` and `cards_after`, `groups_before` and `groups_after`, must be equal.
4. `.venv/bin/python scripts/contacts_probe.py merge-setup --container ID` adds two cards of one fictional person. In Contacts select both, Card, Merge Selected Cards, then `merge-check --container ID`; its `merge_result` says whether the two became one card or two linked ones.
5. `.venv/bin/python scripts/contacts_probe.py cleanup --container ID` removes only what it can prove the probe made, so it works after a restart: a card whose company is `Glovebox probe` and eight hex digits (a random token of the run; the probe sets it on every card it makes, in a field separate from the note and the date it is testing) and that is named like the cast, and a group named `Glovebox probe`, the same digits and a number, with at least one member and every member such a card of the same token. An empty group with the probe's name is ambiguous and is left. The probe's own run, which holds its token in memory, removes its groups even when empty. A pattern is still a convention, since the probe keeps no record outside Contacts: a company and a group name that someone wrote to look like the probe's would be taken for its own, which is why the container must be a test container. The shared marker `added by Glovebox` and a group name that only starts like the probe's are no proof, since anyone can write them: such cards and groups are left, and counted as `cleanup_skipped_cards`, `cleanup_skipped_groups` and `cleanup_marked_not_ours`. If merging cards in Contacts changes the company, the merged card is no longer proven and is left for you to delete by hand.

**Entering the answers.** Copy the lines (not the `container_N_id` ones) into the table in the ticket's section of `docs/prd/contacts-source-of-truth.md`: yes, no and counts. The operator's report is the same, never a name, a number or an identifier. Open questions 1 and 2 of that spec are then closed by the operator.

## The LaunchAgent probe and the write probe (GLB-4.01)

Two more **operator-run** parts of the probe, for `docs/prd/contacts-sync.md` ("Runtime and permission", "The narrow change to the no-update contract"). Nothing runs them on a factory node and nothing here writes to iCloud. Their answers go into the table of `docs/issues/contacts-sync/01-launchagent-permission-and-write-probe.md`, as fixed words, yes or no, and counts, never a name, a number or an identifier. The flow of the permission question is in `docs/flows/contacts-permission.html`.

**The LaunchAgent part.** `scripts/contacts_probe.py agent --output FILE` is the command that launchd starts. It asks for access only if the status is `not_determined`, then counts the containers and their cards by identifier (no field of a card, no write) and appends one block of lines to `FILE`, which it opens as mode `0600` and makes `0600` if it existed with wider rights. A block starts with `agent_run` (its number), `agent_minute` (minutes since the epoch, for "15 minutes later") and `started_by` (`launchd` when launchd's label is the job's, else `other`), and ends with `agent_finished: yes`; a block without it is a run that was killed or never returned. `read` prints the same `cards_total`, so that the agent's count and Terminal's compare in one line.

1. In Terminal on the mini, as `frogger`, from the checkout with the `contacts` extra installed: `.venv/bin/python scripts/contacts_probe.py read` and note `status_before`, `cards_total` and whether a dialog for Terminal appeared. Then `tccutil reset AddressBook` makes the agent's request the first one. It clears Terminal's grant too, so Terminal asks again the next time it reads (the write part below, or a later `read`): allow it then; that dialog is not the agent's.
2. Fill in `deploy/launchd/glovebox.contacts-probe.plist` (`@REPO@`, `@OUTPUT@`, for example `~/Library/Logs/glovebox/contacts-probe.log`, whose directory you make with `mkdir -p -m 700`), copy it to `~/Library/LaunchAgents/glovebox.contacts-probe.plist` and `launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/glovebox.contacts-probe.plist`. It runs at once and every 15 minutes, and only in the GUI session (`LimitLoadToSessionType` `Aqua`).
3. **At the screen**, a dialog may appear within a minute. Report which program it names: `python`, `terminal`, `other`, or `none` if no dialog appeared. Read the first block of the file: `status_before`, `status_after`, `access`.
4. Wait for the next start (15 minutes) and read the second block: whether `status_before` is `authorized` and no dialog appeared.
5. Compare `cards_total` of the agent's block with Terminal's `read`.
6. Log out and in again, and read the new block. Reboot with automatic login and nobody at the screen, and read the new block. Lock the screen, wait for a start, unlock, and read the block. Rebuild the virtualenv at another commit (`rm -rf .venv`, `git checkout COMMIT`, the install command above), wait for a start, and read the block. For each, the answer is whether the block reads `access: full` with no dialog.
7. When done: `launchctl bootout gui/$(id -u)/glovebox.contacts-probe`, delete the plist and the output file. If the status after any step is `denied` or the count differs, the permission part has failed, and tickets 02 to 05 of `docs/issues/contacts-sync/` do not start.

**The write part**, in the test container only, with the guard of the probe above (not the default container, at most 50 cards, checked on a fresh listing before every save). Each save names that container. A card or group is changed, and a member taken out of a group, only if the probe can prove it made it: a card named like the cast with the probe's company, or a card with no name at all with the probe's owner name as its **department** (a card with no name has no company to carry it; whether the department changes how Contacts shows such a card is part of the answer below). `cleanup` removes both.

- `write-run --container ID` makes fictional cards and groups and removes them again. On one card that holds a number, an address, a date and a related name already it does the three updates of the sync, each one save with the counts of the card's fields read before and after: append a number; append the date labeled `added by Glovebox`, or `Glovebox probe` if the card already carries the marker; write the related name labeled `name chosen by sender (Glovebox hint)`, read it back by its label, and remove the entries with exactly that label. Then it saves a card with no name into a group of its own, and takes one of two cards out of a group. For each update it prints `_save` (yes or no), `_save_failure` and `_save_error_code` if the framework refused, `_before` and `_after` (the count of the fetched field), `_others_unchanged` (yes or no, over every other count, the photo and the postal address included) and `_readback` (`change_only`, `no_change`, `other_fields_changed`, `wrong_change` or `card_missing`). The last lines, `cards_before` and `cards_after`, `groups_before` and `groups_after`, must be equal.
- `write-setup --container ID` adds, and leaves, one fictional card for you to edit and one card with no name in a group. In Contacts, **by hand**, give the first card a note, a photo and a postal address. Look at the card with no name in Contacts, and on the phone if the test container syncs to it, and report how each shows it: `number` (by its phone number), `no_name`, `hidden`, `department` (by the probe's text) or `other`.
- `write-check --container ID --card hand` then does the three updates on that card. Open it in Contacts afterwards: the answer is whether the note, the photo and the postal address are as they were, yes or no each.
- `merge-setup --container ID`, the merge by hand ("Card, Merge Selected Cards") and `merge-check` as before, then `write-check --container ID --card merged`. It refuses unless the merge left one record that the probe can still prove it made (`write_check: not_one_record` or `not_proven_ours`: report that, it is an answer).
- `cleanup --container ID` at the end.

If an update of the card with a note or of the merged card fails (the error number is in `_save_error_code`, and `134092` was seen on two other saves), ticket 03 (the handover) does not start and the handover is grilled again.

## Reading Contacts: the live reader (GLB-3.05)

`glovebox contacts check` and `glovebox label import --config PATH` (`docs/contact-labels.md`, "Reading Contacts") are **operator-run** too, for the same reason as the probe: the commands need a login session with an address book and a window for the permission question, which the test tier's user has none of. They run as `frogger` in Terminal.app on the mini (screen sharing counts, SSH does not), from the checkout, with the `contacts` extra installed. The first command that reads asks macOS once whether Terminal may access the contacts; the grant is to Terminal, and may be switched off again after the run (System Settings, Privacy & Security, Contacts; `tccutil reset AddressBook com.apple.Terminal` makes macOS ask again). **Nothing is written to Contacts and nothing to a database you did not name:** the reader has no call that writes, and every change to the gate is one confirmed transaction of `label import`, which you answer `n` in these steps.

**The run**, in this order. Report counts and yes or no, never a name, a number or an identifier:

1. **The test container's config.** In Contacts make the test container as for the probe (an account that is not the default, no more than 50 cards). `.venv/bin/glovebox contacts check --ids` lists the containers; note the test container's identifier. Write `~/Documents/glovebox-sidecar/test.json` (mode `0600`) with `"gate_db"` naming a **scratch** database made for this run (a path that does not exist yet) and `"contacts": {"container": "ID", "test": true, "default_region": "DE"}`; add the fictional cast to the container as cards, by hand or with the probe's `merge-setup`.
2. `.venv/bin/glovebox contacts check --config ~/Documents/glovebox-sidecar/test.json`: the permission status, every container's counts, `pin: container N, test`. Report the status and whether the pin line says `test`.
3. `.venv/bin/glovebox label add --contact +15550101 --label "Bob Sample"` with `GLOVEBOX_DB` set to the scratch database, then `.venv/bin/glovebox label import --config ~/Documents/glovebox-sidecar/test.json`, answered `n` to every question. The plan names the test container and holds the fictional cast alone. Report the counts of the plan.
4. **The book.** Write `~/Documents/glovebox-sidecar/sidecar.json` (mode `0600`, the file `label suggest` reads) with `"gate_db"` naming the service's database and `"contacts": {"container": "ID_OF_ICLOUD", "default_region": "DE"}`, no `"test"`. `.venv/bin/glovebox contacts check --config ~/Documents/glovebox-sidecar/sidecar.json`: report the permission status, the number of containers, and the card count of each (counts only).
5. `.venv/bin/glovebox label import --config ~/Documents/glovebox-sidecar/sidecar.json`, answered `n` to every question (the plan shows names on the terminal; only its counts go to the report). Report the counts of each section and that nothing changed: `glovebox label list --origins`, with `GLOVEBOX_DB` set to the service's database, shows the same labels and the same `last reconciled` line as before.

A config marked `test` over the service's database is refused with one fixed line before anything is read: try it once, with `"test": true` and the service's `gate_db`, and report that it was refused.

## Grouping duplicates: the first writes to Contacts (GLB-3.08)

`glovebox contacts duplicates --config PATH [--cleanup]` (`docs/contact-labels.md`, "Duplicates") is the first command of the sidecar that **writes to Contacts** (the probe above, a script, wrote to a test container before it), and what it writes is exactly a group named `Glovebox: duplicates N` with cards of the pinned container in it, and the removal of such a group: it changes, deletes, merges and links no card. Like the commands above it is **operator-run**: it needs the login session, the address book and the permission window. It reads the gate's database (ties and labels) and never writes it. Run it as `frogger` in Terminal.app on the mini, from the checkout, with the `contacts` extra installed. Report counts and yes or no, never a name, a number or an identifier.

**Backup first.** Every step below that can write to the gate's database or to Contacts starts from a backup of the gate's database, mode `0600`, beside the database, made before the run. This is the first step of each run, and it is not skipped because the command writes nothing to the gate: the acceptance of GLB-3.05 was answered `y` twice on the service database with no backup, and the result could not be restored exactly. **Before this ticket is merged, a run on the service database is answered `n` to every write question**; the `y` answers on the service database wait for the merged checkout.

**A. In the test container, with a scratch gate database** (nothing here touches the service database or iCloud):

1. **Back up the scratch gate database, mode `0600`, beside it.** Make the scratch database if it does not exist yet (`GLOVEBOX_DB=~/Documents/glovebox-sidecar/scratch.db .venv/bin/glovebox label list`), then, with `GLOVEBOX_DB` set to **the database the config's `gate_db` names**:

   ```sh
   umask 077
   BACKUP="$GLOVEBOX_DB.backup-$(date +%Y%m%dT%H%M%S)"
   sqlite3 "$GLOVEBOX_DB" ".backup '$BACKUP'"
   chmod 600 "$BACKUP"
   stat -f '%Lp' "$BACKUP"   # prints 600
   sqlite3 "$BACKUP" "pragma integrity_check"   # prints ok
   ```

   Report that the mode is `600` and the check says `ok`. (`.backup` is SQLite's own online copy, as in "Deploying a release that migrates the database".)
2. **The cast.** `test.json` is the config of the GLB-3.05 run (a test container that is not the default and holds at most 50 cards, a scratch `gate_db`). Put four fictional cards in the container, by hand: two that share a phone number (a pair) and two that share a mail address (the second pair). `.venv/bin/glovebox contacts check --config ~/Documents/glovebox-sidecar/test.json`: note the container's card count (4) and group count.
3. `.venv/bin/glovebox contacts duplicates --config ~/Documents/glovebox-sidecar/test.json`, answered `n`. Report the counts (`sets: 2`, `cards in sets: 4`, `earlier groups: 0`), that the command asked `create 2 in the test container (local)? [y/N/p]`, and, from `contacts check`, that the group count did not change. Run it once more with its output piped (`| cat`): it must print the three counts and nothing else.
4. The same command, answered `y`. Report from `contacts check` that the group count rose by 2 and the card count is still 4. In Contacts the two groups `Glovebox: duplicates 1` and `Glovebox: duplicates 2` each hold the two cards of a pair.
5. **Merge one pair by hand.** In Contacts select the two cards of a group and choose Card, Merge Selected Cards. `contacts check`: the card count is 3.
   Merge the pair of **`Glovebox: duplicates 1`**, so that the group that may be refused is group 1.
6. The command again, answered `y`. It asks `remove 2 earlier groups and create 1`. Report from `contacts check` that the card count is still 3 (the merge is the only change of the card count) and that a group of your own is still there. The group of the merged pair was refused by the framework in the first run of this step (a Core Data error, `134092`): the command now takes the cards out of such a group and asks again. **This step and step 7 are the repeat that shows whether the real framework accepts it.** Two outcomes, and report which:
   - *Accepted* (no `could not be removed` line, exit 0): **one group is left**, the other pair's, named `Glovebox: duplicates 1`.
   - *Group 1 stays* (the counts `1 group could not be removed (kept as it is)` and the framework's error numbers, exit 1): the other pair's set must still have got its group, **under a free number**: the output says `set 1 made as Glovebox: duplicates 2`, and **two groups** are in Contacts, group 1 (the kept one, not changed) and group 2. Report the counts and the numbers it printed, that group 2 holds the two cards of the other pair, and that the line `not made` is **not** there (yes or no). Do not delete group 1 yet: step 7 comes first.
   Run it once more, answered `y`, if group 1 stays: the groups are the same afterwards (group 1 kept, the other pair's group under 2) and the group count did not grow (yes or no).
7. `.venv/bin/glovebox contacts duplicates --config ~/Documents/glovebox-sidecar/test.json --cleanup`, answered `y` **before any manual recovery**, with the merged card still in the container. Report the printed counts and error numbers. If the groups are gone: **no group is left** (yes or no). If group 1 stays: the others are gone (yes or no) and the card count is still 3. In both cases the card count is still 3 (the cards of the merged pair are still there and any group of your own is untouched). Then run `sqlite3 "$GLOVEBOX_DB" "select count(*) from contact_labels"` against the scratch database and its backup: the same count.
8. **Manual recovery, only if a group stayed.** Delete the group that stays in Contacts by hand (select it in the sidebar, Delete) and report that the card count is the same before and after (yes or no) and that `contacts check` shows no group named `Glovebox: duplicates N` (yes or no).

**The note comparison (GLB-3.12).** Whether a note on a manually merged card has to do with the refusal (`docs/prd/contacts-source-of-truth.md`, "A group that Contacts will not delete"). Same test container, scratch gate and backup as above, **fictional cards only, and a note only of fictional text typed by hand in Contacts: the command never reads or writes a note, and no note, name, number or identifier goes in a report**. Delete any group of the reserved names first (step 8) so that each case starts clean, and run the cases one at a time, with one pair in the container and one more pair that stays unmerged:

| Case | Do by hand | Then |
|---|---|---|
| 1 | merge a pair, no card of it has a note | `contacts duplicates` answered `y`, then `--cleanup` answered `y` with the merged card still there |
| 2 | merge a pair of which one card has a note | the same |
| 3 | no merge; one card of a pair has a note | the same |

For each case report only: in case 2, whether the merged card still has a note when you look at it in Contacts (yes or no, never what it says), whether the rerun's group was removed (yes or no), whether the group of the merged pair stayed after the `--cleanup` (yes or no), the error numbers and counts the command printed, the card count before and after (only a merge may change it), and that the group of the other pair and a group of your own were untouched (yes or no). The cases tell the merge from the note; what they do not show is in the spec (one container, one macOS version, not iCloud). Case 4 of the spec's table, the unmerged pair without a note, is the removal of the other pair's group in steps 6 and 7 above.

**B. The first iCloud write** (`sidecar.json` of the GLB-3.05 run: the service's `gate_db`, `"container"` the iCloud container's identifier, no `"test"`). Not before the A run has passed, and not before this ticket is merged for the `y` answers:

1. **Back up the service's gate database, mode `0600`, beside it**, with the gate's own environment (`set -a; . ~/.config/glovebox/gate.env; set +a`, so that `GLOVEBOX_DB` is the database the `sidecar.json`'s `gate_db` names), by the commands of step 1 of A. Report mode `600`, `ok`, and that the three counts of "Deploying a release that migrates the database" (labels, accounts, tokens) are the same in the backup and the live file. The command only reads this database, and the backup is what lets the operator say so afterwards.
2. `.venv/bin/glovebox contacts check --config ~/Documents/glovebox-sidecar/sidecar.json`: report the iCloud container's **card count and group count before**.
3. `.venv/bin/glovebox contacts duplicates --config ~/Documents/glovebox-sidecar/sidecar.json`, answered `n`. Read the plan on the terminal (names stay there); report the counts of sets, of cards in them, of earlier groups, and how many sets are marked `shared identity` or `not grouped`. **Before the ticket is merged, stop here**: this is the run answered `n`.
4. After the merge, from the merged checkout: the same command, answered `y` (or `p`, set by set, for the sets you trust). Report the number of groups made, and from `contacts check` the card count (unchanged) and the group count.
5. **Merge one set** in Contacts (select the cards of a group, Card, Merge Selected Cards). Run the command again, answered `y`: it asks to remove the earlier groups and create one fewer. Report that the group of the merged set is gone (or, if Contacts kept it, the counts and error numbers printed and that the set that is left was made under a free number), and the **card count after**: it is the count before, minus what the merge removed.
6. `.venv/bin/glovebox contacts duplicates --config ~/Documents/glovebox-sidecar/sidecar.json --cleanup`, answered `y`, leaves no group named `Glovebox: duplicates N`. Compare the service database's three counts with the backup's, and `glovebox label list --origins` with what it showed before: the same. Report the card counts before and after the whole run, and that the group `Glovebox` and your own groups are still there.

If anything goes wrong in A or B, `--cleanup` removes the groups it can, and a group that stays can be deleted in Contacts by hand (it holds no card of its own); a card is never lost by the command (a group's removal leaves its cards), and the gate's backup is there if a label looks wrong. A failed run is **not** promised to be repaired by running again: read the counts and the error numbers it prints. A group that stays does not stop the others: the sets that are still to be made are made under the next free number (the output says `set N made as Glovebox: duplicates M`), so a stuck group can wait for you to delete it by hand.

**Two terminals.** The command takes a lock on the pinned container for its last check and its writes. Do not start a second `contacts duplicates` for the same container while one is asking: if you confirm in both, the second says that another run is changing the groups and writes nothing, or finds its plan stale.

## Suggesting from Contacts: the operator's run (GLB-3.06)

`glovebox label suggest --config PATH` (`docs/contact-labels.md`, "Suggesting from Contacts") is **operator-run** for the reasons of the two runs above: it needs your login session, an address book and the Terminal permission. It reads Contacts and the message sources you name and **writes nothing to Contacts**: the reader has no call that writes. What it can write is to the gate's database: labels and ties, in one transaction, only after you confirm on the terminal (`--yes` is refused). So, by the operator's acceptance addendum of 2026-12-22, **the first step is a backup of the gate's database**, and **a run on the service's database before this ticket is merged is answered `n` to every write question** (the bulk question, each per-person question, each tie question): on 2026-12-22 an unmerged reader was answered `y` twice on the service's database with no backup, and the result could not be restored exactly (GLB-3.05).

Report counts and yes or no, never a name, a number or an identifier.

1. **Back up the gate's database, mode `0600`, beside it.** Do this first, and again before **every** command below that can write (the scratch database's included: steps 3 and 4 say where). The function backs up the database `GLOVEBOX_DB` names:

   ```sh
   backup_gate() {
     BACKUP="$GLOVEBOX_DB.backup-GLB-3.06-$(date +%Y%m%dT%H%M%S)"
     (umask 077; sqlite3 "$GLOVEBOX_DB" ".backup '$BACKUP'") && chmod 600 "$BACKUP" || return
     ls -l "$BACKUP"
     sqlite3 "$BACKUP" "pragma integrity_check"
     for file in "$BACKUP" "$GLOVEBOX_DB"; do
       sqlite3 "$file" "select count(*) from contact_labels; select count(*) from contact_ties; select count(*) from reconciliation"
     done
   }
   set -a; . ~/.config/glovebox/gate.env; set +a    # GLOVEBOX_DB: the service's database
   backup_gate
   ```

   `ls` must show `-rw-------`, `integrity_check` must print `ok`, and the three counts of the backup must equal those of the database; note them. The backup holds the database's secret key and the digests of the agent tokens: it stays next to the database, is never printed, copied or sent, and you delete it by hand once the run is accepted.
2. **The test container and the synthetic stores.** Make the test container as for the probe (an account that is not the default, at most 50 cards; `.venv/bin/glovebox contacts check --ids` lists the containers) and add two cards to it: `Bob Sample`, `+4915550101`, and `Cara Stone`, `+4915550102`. Then, from the checkout, with the `dev` extra installed (`.venv/bin/pip install -c constraints.txt -e ".[contacts,dev]"`):

   ```sh
   .venv/bin/python scripts/suggest_scratch.py ~/Documents/glovebox-sidecar/scratch --container ID_OF_THE_TEST_CONTAINER
   ```

   It makes, in a new folder, synthetic message stores (a WhatsApp chat under a LID that its map joins to Bob's number, an iMessage chat with Cara, and a chat under a LID nothing joins), an empty scratch gate database and `sidecar.json` (mode `0600`, `"test": true`), and prints the path of the config and the clock to pin. Nothing in them is real. The scratch database is empty but it is a gate database, so it is backed up too: step 3 does it before each command.
3. **The run in the test container.** With `export GLOVEBOX_FIXED_NOW=2026-01-10T12:00:00Z` (the stores are dated to that clock) and `GLOVEBOX_DB` set to the scratch database `.../scratch/gate.db`: **run `backup_gate` first, and again before each command of this step that can write** (the `label import` and the last `label suggest` below). Then `.venv/bin/glovebox label suggest --config ~/Documents/glovebox-sidecar/scratch/sidecar.json`. The counts of the reconciliation come first and name the test container; the plan proposes Bob and Cara and a line for the chat that is only an ID. Report whether Bob's row says `ties: ... to +4915550101`. Answer `y` to the bulk question and type a label at the line of the chat that is only an ID. Then:
   - `.venv/bin/glovebox label list --origins`: the labels of Bob's number and of his LID are `Bob Sample`, origin `gate`, and the time of the last reconciliation is still `never` (report yes or no).
   - `sqlite3 "$GLOVEBOX_DB" "select count(*) from contact_ties"` prints `1` (report yes or no: one tie, Bob's LID to his number; the ID with no number has none).
   - In Contacts, rename Bob's card to `Robert Sample`, then `.venv/bin/glovebox label import --config ~/Documents/glovebox-sidecar/scratch/sidecar.json`: the rename line carries the LID, marked `(tie)`. Answer `y`; `label list --origins` shows Bob's number and his LID as `Robert Sample`, origin `contacts` (report yes or no). The chat that is only an ID is untouched and counted `in the gate only`.
   - Run the command once more, answering `n`, and report whether it lists nothing more to tie.
4. **The book, answered `n`.** With `GLOVEBOX_DB` set to the service's database again (`. ~/.config/glovebox/gate.env`), run `backup_gate`. Write `~/Documents/glovebox-sidecar/sidecar.json` (mode `0600`) as in "Reading Contacts: the live reader", step 4 (the service's `gate_db`, the iCloud container, no `"test"`), unset `GLOVEBOX_FIXED_NOW`, and run `.venv/bin/glovebox label suggest --config ~/Documents/glovebox-sidecar/sidecar.json`. **Answer `n` to the bulk question and press Enter at every per-person question, or `q`; answer `n` to every tie question.** The exit status is 1 (you were asked and confirmed nothing). Report the counts of the reconciliation, how many people the plan proposes, how many lines `labeled IDs that a store now ties to a card` lists, and that nothing changed: repeat the counts of step 1 (they equal the ones noted), and `label list --origins` shows the same `last reconciled` line as before.

If a run before the merge was answered `y` on the service's database by mistake, do not edit the file: stop the gate, follow "Rolling back" in "Deploying a release that migrates the database", restoring the backup of step 1.

## Adding cards to Contacts: the operator's run (GLB-3.07)

`glovebox label import` (the `new card` lines) and `glovebox label suggest` (the question about the people confirmed on no card) can **write to Contacts** (`docs/contact-labels.md`, "New cards in Contacts"): a card, in the group `Glovebox`, in the one container the config pins. It is the first write of Glovebox outside its own database, so every step that can write is the operator's own, in your login in Terminal.app on the mini (the test tier's user has no address book), **in a test container first**. The automated proofs run over a fake and never touch Contacts. The writer has no call that updates or deletes a card, so what a run adds, you remove by hand in Contacts; `glovebox` never does.

By the operator's acceptance addendum of 2026-12-22 **the first step is a backup of the gate's database**, again before each command below that can write, and **a run on the service's database before this ticket is merged is answered `n` to every write question**, the card question included: on 2026-12-22 an unmerged reader was answered `y` twice on the service's database with no backup, and the result could not be restored exactly (GLB-3.05). Report counts and yes or no, never a name, a number or an identifier.

1. **Back up the gate's database, mode `0600`, beside it.** The function backs up the database `GLOVEBOX_DB` names:

   ```sh
   backup_gate() {
     BACKUP="$GLOVEBOX_DB.backup-GLB-3.07-$(date +%Y%m%dT%H%M%S)"
     (umask 077; sqlite3 "$GLOVEBOX_DB" ".backup '$BACKUP'") && chmod 600 "$BACKUP" || return
     ls -l "$BACKUP"
     sqlite3 "$BACKUP" "pragma integrity_check"
     for file in "$BACKUP" "$GLOVEBOX_DB"; do
       sqlite3 "$file" "select count(*) from contact_labels; select count(*) from contact_ties; select count(*) from reconciliation"
     done
   }
   set -a; . ~/.config/glovebox/gate.env; set +a    # GLOVEBOX_DB: the service's database
   backup_gate
   ```

   `ls` must show `-rw-------`, `integrity_check` must print `ok`, and the three counts of the backup must equal those of the database; note them. The backup holds the database's secret key and the digests of the agent tokens: it stays next to the database, is never printed, copied or sent, and you delete it by hand once the run is accepted.
2. **The production card count, before.** With the production config (`~/Documents/glovebox-sidecar/sidecar.json`: the service's `gate_db`, the iCloud container, no `"test"`): `.venv/bin/glovebox contacts check --config ~/Documents/glovebox-sidecar/sidecar.json`. Note the card count of each container.
3. **The test container and the synthetic stores.** As in "Suggesting from Contacts", step 2, but **leave Bob Sample and Cara Stone out of the container**: they are the two fictional people to confirm, so they must be on no card (an empty test container is right; other fictional cards do no harm). `scripts/suggest_scratch.py ~/Documents/glovebox-sidecar/scratch --container ID_OF_THE_TEST_CONTAINER` makes the stores, an empty scratch gate database and `scratch/sidecar.json`. In that file's `"contacts"` section set `"marker"` to what the probe (GLB-3.01) found usable: `"date_field"` (the default) unless it found the note readable and writable.
4. **Two people confirmed, two cards.** With `export GLOVEBOX_FIXED_NOW=2026-01-10T12:00:00Z` and `GLOVEBOX_DB` set to the scratch database (`.../scratch/gate.db`): **run `backup_gate` first**, then `.venv/bin/glovebox label suggest --config ~/Documents/glovebox-sidecar/scratch/sidecar.json`. The plan lists three people on no card: Cara, Bob and a chat that is only an ID. Type `Cara Stone` and `Bob Sample` at their lines (the label questions say which is which) and press Enter at the third, then answer `y` to `add 2 cards for the people confirmed on no card to "Glovebox" in the test container (local)? [y/N/p]`. Report, in counts and yes or no:
   - the output says `added 2 cards to "Glovebox"` with no `not confirmed in the group` (yes or no);
   - in Contacts, the group `Glovebox` of the test container holds two cards (count), each with a name, one phone number and the mark and **no other field** (yes or no): the mark is a date field labeled `added by Glovebox` and dated 2026-01-10, or the note, as the config says;
   - `.venv/bin/glovebox label list --origins` shows the labels of the two numbers and Bob's LID, origin `gate`, and `last reconciled: never` (yes or no); `sqlite3 "$GLOVEBOX_DB" "select count(*) from contact_ties"` prints `1`;
   - the run again, answered `n`: nothing is proposed for the two and no card is made (the cards count in the test container is still 2).
5. **The same cards through `label import`.** `backup_gate`, then `.venv/bin/glovebox label import --config ~/Documents/glovebox-sidecar/scratch/sidecar.json`: the plan shows `3 more follow their card` (counted), and a `y` makes their origin `contacts` (`label list --origins`, yes or no). A second run says `nothing to change` (yes or no).
6. **An interrupted run converges.** An interrupted save cannot be timed by hand, so make the state it leaves: in the test container make a card for a third fictional person by hand, `Dave Fixture`, `+4915550103`, with a date field labeled `added by Glovebox` (the marker; use the note instead if the config says `note`). `backup_gate`, then `label import --config ~/Documents/glovebox-sidecar/scratch/sidecar.json`: the plan lists `added by Glovebox, no label (1)` and asks about it by itself (`m1`). Answer `y`: the label is taken from the card, origin `contacts` (yes or no), and a second run says `nothing to change` and makes no card (the card count is the same). Then give the gate a label for a fourth person on no card, `.venv/bin/glovebox label add --contact +4915550104 --label "Eve Placeholder"`, run `label import` and answer `y` to the new card: one card is made (count), and a second run proposes nothing.
7. **Does one save fail whole or in part?** The probe's `atomic_*` lines (GLB-3.01, `docs/prd/contacts-source-of-truth.md`) say whether a failing save leaves part of itself done. Nothing here depends on the answer: each card is its own save and what Contacts holds is read back (`docs/contact-labels.md`), and the automated tests fail the fake at every point. If the probe has been run, copy its `atomic_*` words into the ticket's section of the spec.
8. **The production card count, after.** `unset GLOVEBOX_FIXED_NOW`, set `GLOVEBOX_DB` to the service's database again and run `contacts check --config ~/Documents/glovebox-sidecar/sidecar.json` as in step 2. Report whether the card count of each production container equals the one noted before (yes or no): the test runs read and wrote the test container alone (`"test": true` reads no card of another container).
9. **The first iCloud write: one person, one card.** Only once steps 1 to 8 are reported accepted, and the ticket is merged. `set -a; . ~/.config/glovebox/gate.env; set +a`, **`backup_gate`**, then `.venv/bin/glovebox label suggest --config ~/Documents/glovebox-sidecar/sidecar.json`. At "not on a card", type a label for **one** person who is on no card and has a number or an address, and press Enter at every other line (or `q` after it). Answer `y` to the card question for that person (with `p`, answer `y` for that person only). Report: the output says `added 1 card to "Glovebox"` (yes or no); the card is in the group `Glovebox` of the iCloud container with the name, the number or address and the mark and no other field (yes or no); it is on the iPhone after the sync (yes or no); `contacts check` shows the iCloud container's cards one more than in step 2 (yes or no); `label list --origins` shows the label with origin `gate`; and an agent that reads an item of that sender is served the label as `sender_label` (yes or no). Then `label import`, answered `n`, shows the label as `follows its card` and proposes no card for that person.

If a card was made that should not have been, delete it in Contacts by hand: Glovebox has no call that deletes one. If the gate's database has to go back, stop the gate and follow "Rolling back" in "Deploying a release that migrates the database", restoring the backup of step 1.

## The Contacts sync: the operator's run (GLB-4.02)

`glovebox contacts sync --config PATH` (`docs/contact-labels.md`, "The Contacts sync") applies what you changed in Contacts to the gate's labels with nobody asked, holds what is over a threshold or follows an incomplete read, and records its state; `glovebox contacts status` shows the state. It **writes nothing to Contacts**, and until GLB-4.05 you start it by hand in Terminal.app on the mini. It **writes to the gate's database**: label renames, new identities and removals, and the record of the run. So every step below starts with a mode-`0600` backup of the gate's database, as for the other writing commands, and the first run on the service's database is the one after the ticket is merged. The automated proofs run over a fake book on the factory nodes. Report counts and yes or no, never a name, a number or an identifier.

**This release migrates the gate's database.** It adds four tables (`contacts_sync`, `contacts_baseline`, `contacts_missing`, `contacts_removals`) and changes no column of an older one; the first `glovebox` command of the release that opens the database (the sync, `contacts status`, any `label` or `token` command, the gate's start) creates them empty. Follow "Deploying a release that migrates the database": the backup comes first (`RELEASE=GLB-4.02`), and the rollback is the backup put back, in that order. An older release ignores the four tables, so a rollback loses only what the sync recorded and wrote. A token issued before names no `get_contacts_sync` operation and does not see the tool: issue a new one (`glovebox token issue ...`, which names every operation unless `--operation` is given) for the agent that is to read it. The migration is rehearsed on fictional data, with its backup and its rollback, by `tests/test_sync_migration.py`.

**The lock.** The sync holds a lock for its whole run, a file `glovebox-contacts-<hash>.lock` **beside the gate's database** (it moved from `TMPDIR`; the file is empty and stays). `contacts duplicates`, the writes of `label import` and the card writers take it too, and a command that finds it held writes nothing and says `another command is changing this container or its labels`. Run one at a time.

**A. In the test container, with a scratch gate** (after step 3 of "Suggesting from Contacts" has made `scratch/gate.db` and `scratch/sidecar.json` over the fictional cast, with the cast's numbers labeled by a `label import` answered `y`; **`unset GLOVEBOX_FIXED_NOW`**, since the sync's two reads are 10 minutes apart by the clock):

1. **Back up the scratch gate, mode `0600`**, with `backup_gate` of "Adding cards to Contacts", step 1, and `GLOVEBOX_DB` set to the scratch database. Report mode `600`, `ok`, and equal counts.
2. **A first run.** `.venv/bin/glovebox contacts sync --config ~/Documents/glovebox-sidecar/scratch/sidecar.json`, then `glovebox contacts status --config ~/Documents/glovebox-sidecar/scratch/sidecar.json`. Report the counts of each and the state (`ok` is expected, `incomplete_read` if the scratch gate's `last reconciled` saw more cards than the test container holds now). A second run: `0 renamed, 0 new, 0 follow their card, 0 removed` (yes or no).
3. **A rename.** In Contacts rename one fictional card, run the sync: `1 renamed` and `label list --origins` shows the new name with origin `contacts` (yes or no). No question was asked (yes or no).
4. **A number removed, in two runs.** Take one number off a fictional card, run the sync, wait 10 minutes, run it again. Report that the first run says `0 removed` and the label is still there, and that the second says `1 removed` and the label is gone (yes or no each). If you put the number back between the two runs the second says `0 removed` and the label stays.
5. **Six cards deleted.** Delete 6 fictional cards, run the sync twice with 10 minutes between: the second run says `held for you: 6 removals`, state `held`, and **no label is gone** (yes or no each). `contacts status` shows `held for you: 6 removals, 0 renames, since MINUTE`. Then answer it on the terminal: `label import --config ...` shows `removals (6)`; answer `n` and run the sync again: it is still `held` (yes or no); answer `y`: the next sync says `state: ok`. Report the counts of each run and of `contacts status`.
6. **Nothing was written to Contacts.** `contacts check --config ...` shows the same card count for the test container before and after step 2 and step 3 apart from the cards you changed by hand (yes or no), and the card count of the production container is unchanged (yes or no).

**B. On the book and the service's database, at the merge.** Only after A is reported accepted. `set -a; . ~/.config/glovebox/gate.env; set +a`, then **`backup_gate`** and the migration backup above (the first run migrates the database). With `~/Documents/glovebox-sidecar/sidecar.json` (the service's `gate_db`, the iCloud container, no `"test"`, no `GLOVEBOX_FIXED_NOW`):

1. `.venv/bin/glovebox contacts sync --config ~/Documents/glovebox-sidecar/sidecar.json`. Report its counts and its state. Removals need a second run 10 minutes later, so a first run removes none (yes or no).
2. `.venv/bin/glovebox contacts sync --config ...` again straight away: **it reports no change**, `0 renamed, 0 new, 0 follow their card, 0 removed` (yes or no), and `contacts status` shows the state of the second run.
3. `label list --origins` ends with the `last complete contacts sync` line (yes or no) and `last reconciled` is the one it showed before (yes or no).

If a state is `held` or `incomplete_read`, nothing was lost: read `contacts status`, and answer the hold on the terminal with `label import --config ...`. If the labels are not what they were, stop the gate and restore the backup as in "Rolling back".

**A sync taken out of the scheduler on purpose** (GLB-4.05 and later) reads `stopped` once its last scheduled run is 45 minutes old. `glovebox contacts status --unscheduled` forgets that run and nothing else.

## Handing the adopted cards over: the operator's run (GLB-4.03)

`glovebox contacts handover --config PATH` (`docs/contact-labels.md`, "The handover") is the first command of the sidecar that **changes a card that exists**, and what it changes is one date: the mark `added by Glovebox`, added to the dates of an adopted card of the pinned container, **through the Contacts application** (a fixed script run by `osascript`: the framework cannot save a card that carries a note). It also makes duplicates groups (`Glovebox: duplicates N`: the empty group by the framework, the cards added through the application, the group read back before any card is marked) and removes none. It is **operator-run**, in Terminal.app on the mini, from the checkout, with the `contacts` extra installed, and never started by the sync. It reads the gate's database and never writes it. It changes more cards in one answer than anything before it, so the first iCloud write goes in steps. Report counts and yes or no, never a name, a number or an identifier.

**Backup first.** Every step below that can write to Contacts starts from a backup of the gate's database, mode `0600`, beside it, made before the run (the commands of step 1 of "Grouping duplicates", `GLOVEBOX_DB` set to the database the config's `gate_db` names). The command does not write the gate, and the backup is what lets you say so afterwards. **Before this ticket is merged, a run on the service database is answered `n` to every write question**; the `y` answers on the iCloud container wait for the merged checkout. For the first iCloud write add **a Contacts archive** (Contacts.app, File, Export, Contacts Archive), your own step: it is the one way to get a card back if a save did something the read-back cannot see.

**The runs of A at `508127d` and `d671abc` (2026-12-26) failed**: every save of a card with a hand-added note was refused with Core Data error `134092` (`marked 0 of 2 cards`), and so was the group of a set (`1 group not made`). The admin session's direct tests found why: since macOS 13 writing or reading the note needs a restricted entitlement that a Python process cannot have, and the framework refuses a save of a card that carries a note even when only the dates change, a group membership included. A card with a note can be marked through Contacts itself (AppleScript, `person id`, `make new custom date`, `save`: the date added, the note unchanged, the framework reads the date). So this release marks every card and adds every card to a group **through the Contacts application**, with one fixed script run by `osascript` (`docs/contact-labels.md`, "The handover"), and the framework only makes the empty group and reads everything back. Nothing was changed in Contacts or the gate by the failed runs. **Repeat A from step 2 on this release**; reports of marks and of groups are separate.

**A precondition of both A and B: Terminal may control Contacts.** System Settings, Privacy & Security, Automation: Terminal, Contacts. The first call shows one dialog (allow it); the first call can also take a minute or more while Contacts loads the book (the script waits up to 10 minutes; the AppleEvent default of two minutes timed out on 1609 cards in the admin session's test). Report that the permission is granted (yes or no). Without it every mark and every membership fails and the run stops with the counts and a line that names the Automation permission.

**A. In the test container, with a scratch gate** (`scratch/gate.db` and a `test.json` over it, as in "Suggesting from Contacts"; nothing here touches the service database or iCloud):

1. **Back up the scratch gate, mode `0600`, beside it**, with `GLOVEBOX_DB` set to **the database the config's `gate_db` names**:

   ```sh
   umask 077
   BACKUP="$GLOVEBOX_DB.backup-$(date +%Y%m%dT%H%M%S)"
   sqlite3 "$GLOVEBOX_DB" ".backup '$BACKUP'"
   chmod 600 "$BACKUP"
   stat -f '%Lp' "$BACKUP"   # prints 600
   sqlite3 "$BACKUP" "pragma integrity_check"   # prints ok
   ```

   Report that the mode is `600` and the check says `ok`.
2. **The cast, by hand.** In the test container (at most 50 cards, not the default): two fictional cards, **A** and **B**, each with a phone number, **a note**, a photo and a postal address, all typed or picked by hand in Contacts (the framework cannot make a card with a note, and that is the case under test); a card **C** with a number the gate has no label for; and a pair **D1** and **D2** that share a phone number, **D1** with a date field you add by hand, labeled `added by Glovebox`, and **D2 with a note** (so that a group holds a card with a note). Label the numbers of A, B and D with `label add` against the scratch gate. `.venv/bin/glovebox contacts check --config ~/Documents/glovebox-sidecar/test.json`: note the card count and the group count.
3. `.venv/bin/glovebox contacts handover --config ~/Documents/glovebox-sidecar/test.json`, answered `n`. Report the counts (`adopted cards`, how many carry the mark, `to mark`, `sets`) and that it asked `create 1 group` and then `mark 2 cards ... [y/N/p]`. Run it once more with its output piped (`| cat`): it must print the plan's counts and nothing else, no name (yes or no), and `contacts check` shows the same card and group counts (yes or no).
4. The same command, answered `y` to both questions. **Report the groups and the marks separately**: `created 1 group` (yes or no; the group holds both cards of D, **D2 with its note** included, and is read back by the command before any card is marked), then `marked 2 of 2 cards` (yes or no). If the group is `not made`, no card is marked: report that and the numbers it printed. The group is addressed in the application by the identifier the framework lists, and no test on the factory nodes can show that the two agree (the person's identifier was shown to work by the admin session's direct test, the group's was not): **if marks work in a run where the group is `not made` with the permission granted, report that the group addressing failed**, and the group step is fixed before this goes further. From `contacts check` that the card count is unchanged and the group count rose by 1, and, **by sight in Contacts**, that A and B each show a date `added by Glovebox` with today's date, **and their note, photo and postal address are as you left them** (yes or no each), and that C is not marked (yes or no).
5. **A second run changes nothing.** The command again, answered `y`: `nothing to change` and the card count is the same (yes or no).
6. **Merge the pair by hand.** In Contacts select the cards of `Glovebox: duplicates 1` and choose Card, Merge Selected Cards. `contacts check`: the card count is **one fewer** (the merge is the only change of it), and **the merged card still shows the date** `added by Glovebox` (yes or no). The command again, answered `n`: the merged card is counted as carrying the mark, and the set no longer has two cards (counts).
7. **Taking a card back.** Delete the date of A in Contacts by hand. The command again, answered `p`, `y` for A (the one card it asks about), then it ends: `marked 1 of 1 card`; the card count is unchanged (yes or no).
8. **The gate is as it was.** `sqlite3 "$GLOVEBOX_DB" "select count(*) from contact_labels"` against the scratch database and its backup: the same count.

**B. The first iCloud write** (`sidecar.json` of the GLB-3.05 run: the service's `gate_db`, `"container"` the iCloud container's identifier, no `"test"`). Not before A has passed, and not before this ticket is merged for the `y` answers:

1. **Back up the service's gate database, mode `0600`, beside it**, with the gate's own environment (`set -a; . ~/.config/glovebox/gate.env; set +a`), by the commands of step 1 of A. Report mode `600`, `ok`, and that the three counts of "Deploying a release that migrates the database" (labels, accounts, tokens) are the same in the backup and the live file. **Then the Contacts archive**, and report that the file is there (yes or no).
2. `.venv/bin/glovebox contacts check --config ~/Documents/glovebox-sidecar/sidecar.json`: report the iCloud container's **card count and group count before**.
3. `.venv/bin/glovebox contacts handover --config ~/Documents/glovebox-sidecar/sidecar.json`, answered `n`. Read the plan on the terminal (names stay there) and report its counts: `adopted cards` and how many carry the mark, `to mark`, `in another container`, `sets` and how many have a group, `kept as they are`, `same label`. **Before the ticket is merged, stop here**: this is the run answered `n`.
4. After the merge, from the merged checkout: the command, answered `y` to the groups and `p` to the marks, then `y` for the **first five cards** and `q`. Report `marked 5 of 5 cards` and the groups made. **Look at those five in Contacts on the Mac and on the phone** and report, for each of the two, that the card shows the date `added by Glovebox` with today's date and that its name, numbers, photo and notes are unchanged (yes or no). `contacts check`: the card count is unchanged.
5. The command again, answered `y` to the marks: the rest. Report the counts it printed, that the card count is unchanged, and `contacts check`'s group count.
6. **A second run.** The command again: report its counts. `to mark (0)` is expected; the groups it offers now are the duplicate sets among the cards you just made writable (a number, not a name). Answer `n` to anything you have not looked at. Compare the service database's three counts with the backup's, and `glovebox label list --origins` with what it showed before: the same.

If a run stops (`the marking stopped at a card that could not be marked or read back as marked`), the cards before it stay marked and **a run again offers the ones that are left**; nothing is promised beyond what the counts say. If anything looks wrong on a card, the Contacts archive is the way back for that card (the command never deletes, merges or links one), and a mark you do not want is deleted in Contacts, which is how a card is taken back.

## Production runbook

The operator does this as `frogger` on the Mac mini. Tickets and agents never administer production: no ticket installs, configures or restarts it, and no agent issues tokens or reads its host. An agent may use production only through the gate, with a scoped, operator-issued agent token (today the `main` agent, see "Publishing production to the tailnet"); that token reads permitted fields of the accounts it is issued for and nothing else. Production secrets and upstream credentials exist only on the production host in files that the agents' users cannot read (ADR 0004).

The production host is the Mac mini, the same machine as test and a different user (ADR 0007, 2026-11-21). Nothing is installed there until the operator runs ticket 04.

1. Pick a `main` commit that is green on test: its CI passed, and the test environment has run it (`ensure-test` reports `at <commit>`, and `python3 scripts/env.py check` passes as `glovebox-test`).
2. (A release that migrates the database, GLB-3.03 and later: take the backup of "Deploying a release that migrates the database" below right after this step.) As `frogger`, stop the gate if an earlier deployment loaded it, before touching the checkout, the virtualenv or the plist. A loaded agent keeps running the old code, and `launchctl bootstrap` of a label that is already loaded fails or leaves the old process in place, so `check` could then pass against the previous release. This is safe to repeat and does nothing on the first deployment:

   ```sh
   launchctl bootout gui/$(id -u)/glovebox.prod.gate 2>/dev/null || true
   ```

   Confirm that nothing is left: `launchctl print gui/$(id -u)/glovebox.prod.gate` must fail with "Could not find service", and nothing may be listening on the production port (`lsof -nP -iTCP:<port> -sTCP:LISTEN`).
3. Clone the repository to `~/glovebox` if it is not there, and check out exactly that commit: `git -C ~/glovebox fetch origin && git -C ~/glovebox checkout --detach <commit>`.
4. Build the virtualenv at that commit with Homebrew Python 3.12 or newer, with the pinned dependencies: `cd ~/glovebox && /opt/homebrew/bin/python3 -m venv .venv && .venv/bin/pip install -c constraints.txt -e .`. Production does not use `scripts/env.py` (except `check` in step 8), `compose.yaml`, the stand-ins or the fixtures, and it does not use `.env` of test.
5. Provide the production configuration and secrets from the operator's own store, in files only `frogger` can read: `install -d -m 700 ~/.config/glovebox` and then `~/.config/glovebox/gate.env` with `chmod 600`, as `KEY=VALUE` lines. Set `GLOVEBOX_DB=$HOME/.local/share/glovebox/gate.db`, so the database, and with it every handle, account and agent token, sits outside the checkout and survives redeploys; without it the gate writes `glovebox.db` into the checkout. There is no static agent token any more: the gate starts with no accounts and refuses every request until the operator issues a token (step 6a). Upstream credentials go in one file per account, also in `~/.config/glovebox`, `chmod 600` and owned by `frogger`: the gate refuses an account whose credentials file is accessible to group or others (ADR 0004), and `glovebox account add` refuses it too. Only a source that holds upstream credentials needs such a file; the iMessage source reads `chat.db` and has none (step 7), so `account list` shows `-` for it (step 6a). Do not copy anything from test. Never put a secret in the plist, in the checkout or in a log.
6. Install the launchd plist as a LaunchAgent. `deploy/launchd/glovebox.prod.gate.plist` is a template. A fresh account has neither `~/Library/LaunchAgents` nor the log directory, and launchd creates neither, so make both, then fill in the template, then lint the result:

   ```sh
   mkdir -p ~/Library/LaunchAgents ~/Library/Logs/glovebox
   sed -e "s|@REPO@|$HOME/glovebox|g" -e "s|@HOME@|$HOME|g" \
       -e "s|@SECRETS@|$HOME/.config/glovebox/gate.env|g" \
       ~/glovebox/deploy/launchd/glovebox.prod.gate.plist \
       > ~/Library/LaunchAgents/glovebox.prod.gate.plist
   plutil -lint ~/Library/LaunchAgents/glovebox.prod.gate.plist
   ```

   The paths must not contain `&`, `|` or `<` (`sed` does not escape them for XML). The agent sources `gate.env` and runs `.venv/bin/glovebox`. Load it in `frogger`'s GUI session, after the stop in step 2 has been confirmed: `launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/glovebox.prod.gate.plist`. It starts at every login of `frogger`, so after a reboot the Mac mini must log `frogger` in (automatic login, or the operator).
   **6a. Accounts and agent tokens.** The operator sets these up on the gateway host with the gate's own command line, never through MCP. It opens `GLOVEBOX_DB`, so source `gate.env` first; the gate need not be running, and a change takes effect on the next request:

   ```sh
   set -a; . ~/.config/glovebox/gate.env; set +a
   ~/glovebox/.venv/bin/glovebox account add <name> --kind <kind> --source <location> --credentials ~/.config/glovebox/<name>.credentials
   ~/glovebox/.venv/bin/glovebox token issue --account <name> --label <agent>
   ~/glovebox/.venv/bin/glovebox token list
   ~/glovebox/.venv/bin/glovebox token revoke <id>
   ```

   Leave out `--credentials` for a source that has no credentials file, such as `--kind imessage` or `--kind whatsapp` (the latter's source is wacli's store directory, `wacli.db` inside it; pairing and the acceptance run are in `docs/whatsapp.md`, and the source is not registered on production until that run has passed). The mailbox.org mail source (`--kind mailbox_org_mail --source imaps://imap.mailbox.org`) requires one, holding the user name and the password on two lines; see `docs/mailbox-org-mail.md`, whose acceptance run must pass before the account is registered on production. The generic IMAP source (`--kind imap --source imaps://imap.mail.me.com`, any IMAPS server, the same reader and credentials file shape; iCloud setup and acceptance in `docs/imap.md`) is registered on production only after its own acceptance run. The mailbox.org calendar source (`--kind mailbox_org_calendar --source https://dav.mailbox.org`) requires a credentials file of the same shape; see `docs/mailbox-org-calendar.md`, with its own acceptance run. Any other CalDAV server (Synology, Nextcloud) is `--kind caldav --source https://HOST/PATH` with the same credentials file; see `docs/caldav.md`. `<name>` is your own label and never reaches an agent; agents see a random account handle and the source kind. `token issue` prints the token once and stores only its digest, so put it straight into the agent's own secret store; if it is lost, revoke it and issue another. Repeat `--account` to cover several accounts and `--operation` to limit a token to some read operations (`list_accounts`, `list_items`, `count_items`, `group_items`, `list_commitments`, `list_topics`, `get_availability`, `list_events`, `list_overlaps`; the default is all, and a token issued before an operation existed does not name it and must be reissued to use it). `token revoke` takes effect on the token's next request. `account remove` also drops the account's stored items and calendar events, clears its sync state and removes it from every token's scope. `account list` prints one tab-separated line per account, and its last column is the credentials status: `ok` only for an account with a credentials file the gate accepts, and `-` for a source that has no credentials file (the iMessage source reads `chat.db` and has none), which is not a fault.
7. For the iMessage source: sign in to Messages under `frogger` in the GUI, and grant **Full Disk Access** to the process that reads `~/Library/Messages/chat.db`. That is the gate itself, which opens the file (source kind `imessage`, see `docs/imessage.md`), so macOS ties the grant to its real interpreter (`readlink -f ~/glovebox/.venv/bin/python`, which resolves to a Homebrew path). A Homebrew upgrade changes that path and silently revokes the grant, so check it after each upgrade. Grant it in System Settings, Privacy & Security, in the GUI session. Do not register the account on production until the isolated acceptance run in `docs/imessage.md` has passed: without a real, accepted source production stays parked, and a source that cannot be read reports `blocked`.
8. Verify: `~/glovebox/.venv/bin/python ~/glovebox/scripts/env.py check --url <production MCP URL> --token-env GLOVEBOX_PROD_TOKEN` (the system `python3` on the mini is too old). The flag supplies the issued production agent token through that variable; without it the check reads `GLOVEBOX_TEST_TOKEN`. Export the variable in the shell that runs the check, and never print the token. It must exit 0; `unhealthy` covers a wrong `Host` as well as a wrong token (see "Publishing production to the tailnet", step 4). Because step 2 stopped the old gate and was confirmed, a pass is the new release answering. Then confirm that the credentials cannot be read by the agents' Linux users (ADR 0004; do this at merge and after every change to the files): for each agent user, `sudo -u <agent user> cat ~/.config/glovebox/<name>.credentials` and `sudo -u <agent user> sqlite3 "$GLOVEBOX_DB" .tables` must both fail with `Permission denied`, `ls -ld ~/.config/glovebox ~/.local/share/glovebox` must show `drwx------`, and `glovebox account list` must show `ok` as the credentials status of every account that has a credentials file (`-` for a source without one, such as iMessage). The gate and `account add` refuse a credentials file open to group or others, but they cannot see an agent that shares `frogger`'s user or reaches the file another way, so this check is the operator's.
9. If `check` fails, stop the deployment by repeating step 2, restore the previous commit, rebuild the virtualenv (step 4) and bootstrap again (step 6), and investigate on throwaway or test. A release that migrates the database also needs the database restored from the backup taken before step 3, because the database does not go back with the commit: follow "Rolling back" in the next section, in its order, instead of this step.

### Deploying a release that migrates the database: back up first, and how to roll back

The gate's database is the only state production keeps (handles, accounts, agent tokens, operator labels), and a release can change its schema. **Opening the database with the new code is what migrates it**, and the gate is not the only thing that opens it: the first `account`, `token` or `label` command of the new release (`label list` included) migrates it, as does the first start of the gate. The way back is the backup below, never an edit of the migrated file.

GLB-3.03 is the first such release. It adds a column `contact_labels.origin` (every existing label gets the origin `gate`) and two tables, `contact_ties` and `reconciliation`, which start empty. No label, handle, account or token changes, and the gate serves what it served. The same procedure holds for every later release that says it migrates. GLB-4.02 is the next: four tables of the Contacts sync, empty, and a new read operation `get_contacts_sync` that only a newly issued token names (`docs/environments.md`, "The Contacts sync: the operator's run"; the rehearsal is `tests/test_sync_migration.py`).

**Before the first migration** (step 2 has stopped the gate and its absence is confirmed; do not check out the new commit or run any `glovebox` command of it yet). This applies once a production database exists; on a first deployment there is nothing to back up, and the database is made at the new release's first start. Take the backup once, on the first pass of step 2, and never on the repeat of step 2 in a rollback: by then the file is migrated and the backup must stay the one made before. As `frogger`, with the old release still in `~/glovebox`:

```sh
set -a; . ~/.config/glovebox/gate.env; set +a
install -d -m 700 ~/.local/share/glovebox/backups
RELEASE=GLB-3.03   # the ticket of the release about to be deployed
BACKUP=~/.local/share/glovebox/backups/gate-$(date +%Y%m%dT%H%M)-before-$RELEASE.db
sqlite3 "$GLOVEBOX_DB" ".backup '$BACKUP'"
chmod 600 "$BACKUP"
git -C ~/glovebox rev-parse HEAD > "$BACKUP.commit"
sqlite3 "$BACKUP" "pragma integrity_check"
sqlite3 "$BACKUP" "select count(*) from contact_labels; select count(*) from accounts; select count(*) from tokens"
sqlite3 "$GLOVEBOX_DB" "select count(*) from contact_labels; select count(*) from accounts; select count(*) from tokens"
```

- `.backup` is SQLite's own online copy, so it is consistent even if the gate were still running; with the gate stopped a plain `cp` of the file would do as well, but `.backup` is the one form that is right in both cases.
- The backup holds the database's secret key and the digests of every agent token, like the database itself, so it stays in a `700` directory outside the checkout, mode `600`, and is never copied elsewhere or printed.
- `integrity_check` must print `ok`, and the three counts of the backup must equal the three of the live file. Compare counts only; read no label, name or token, and note the three counts: the rollback compares against them. The `.commit` file records which release the backup belongs to, which is the release to restore it with.
- Keep the backup until the new release has run in production for as long as the operator wants to be able to go back, and delete it by hand after that (it holds the digests of tokens that may since have been revoked).

Then deploy as in steps 3 to 8. The first start of the new release migrates the file. Afterwards `~/glovebox/.venv/bin/glovebox label list` prints the same labels as before, and `label list --origins` shows `gate` beside each and `last reconciled: never`.

**Rolling back** (the release fails `check`, or the labels are not what they were). Do it in this order, so that no command of the new release touches the restored file:

1. Stop the gate and confirm that nothing is left, exactly as in step 2 (and take no new backup). In the shell you use from here on, name the backup to restore: `ls ~/.local/share/glovebox/backups`, then `BACKUP=~/.local/share/glovebox/backups/<the file, without .commit>`.
2. Check out the release the backup was taken at and rebuild the virtualenv (steps 3 and 4): `git -C ~/glovebox checkout --detach "$(cat "$BACKUP.commit")"`. From here on, run only the old release's `glovebox`: the new release's command line would migrate the file again.
3. Put the migrated file aside, with the journal beside it if there is one, then restore the backup in its place. Keep the migrated file until the old release is confirmed healthy, so that nothing is lost by a wrong guess:

   ```sh
   set -a; . ~/.config/glovebox/gate.env; set +a
   mv "$GLOVEBOX_DB" "$GLOVEBOX_DB.migrated"
   if [ -e "$GLOVEBOX_DB-journal" ]; then mv "$GLOVEBOX_DB-journal" "$GLOVEBOX_DB.migrated-journal"; fi
   cp "$BACKUP" "$GLOVEBOX_DB"
   chmod 600 "$GLOVEBOX_DB"
   ```

4. The gate need not be running for the old release's command line (step 6a), so look at the restored file before the gate answers anyone. Compare counts only: `~/glovebox/.venv/bin/glovebox account list | wc -l`, `token list | wc -l` and `label list | wc -l` against the three counts noted at the backup (each listing is one line per row, `token list` revoked tokens included). What was written after the backup is not in it: labels added or changed, accounts added, handles minted for new items, and agent tokens issued or revoked. A token issued since is gone, so an agent that was given one needs a new one, a handle an agent still holds from after the backup stops resolving, and a token revoked since is active again until the operator revokes it again (`token list` shows which are active). Do this now, before step 5.
5. Bootstrap the gate again (step 6) and run `check` (step 8).
6. When the old release is confirmed healthy, delete the migrated copy by hand (it holds the same secrets): `rm "$GLOVEBOX_DB.migrated"`.

To rehearse the procedure, use the test tier and its fictional cast, never a copy of production (Data rule). The migrations are proved by `tests/test_label_origin.py` and `tests/test_sync_migration.py` on a database of the previous schema built from the fictional cast.

### Publishing production to the tailnet

The operator decided on 2026-11-23 (ADR 0007) that production is reached at `https://florians-mac-mini.tail974337.ts.net:8775` and nowhere else, so that the OpenClaw `main` agent can use it. It mirrors the test gate's publication above: the gate stays on `127.0.0.1:8775`, and tailnet-only HTTPS (Tailscale Serve, not Funnel) terminates in front of it. No public listener and no wildcard host. Do this as `frogger` on the Mac mini, after step 6a, and escalate before doing anything that widens it:

1. Add the exact host the clients use, and the port, to `~/.config/glovebox/gate.env` (the file is `chmod 600`; do not print it): `GLOVEBOX_PORT=8775` and `GLOVEBOX_ALLOWED_HOSTS=florians-mac-mini.tail974337.ts.net:8775`. Leave `GLOVEBOX_HOST` unset, so the gate listens on `127.0.0.1`. The gate reads `gate.env` only at start, so restart it: `launchctl kickstart -k gui/$(id -u)/glovebox.prod.gate`.
2. Publish: `tailscale serve --bg --https=8775 http://127.0.0.1:8775`. It serves the tailnet only; `tailscale serve status` must show the 8775 mapping and no `Funnel on`.
3. Issue the agent's token (step 6a, `--label main` for the `main` agent) and put it straight into that agent's own secret store; never print it elsewhere.
4. From the agent's node: `python3 scripts/env.py check --url https://florians-mac-mini.tail974337.ts.net:8775 --token-env GLOVEBOX_PROD_TOKEN` must exit 0. The issued production token reaches the node as `GLOVEBOX_PROD_TOKEN`; never print its value. Without `--token-env` the check reads `GLOVEBOX_TEST_TOKEN`. `check` reports both a `421` (the `Host` the proxy forwards is not the listed one) and a `401` (the token) as `gate: unhealthy`, without the status code, so the output alone does not say which it was: check the listed host in `gate.env` and that the token is not revoked in `glovebox token list`. Neither is fixed by listing a wildcard.

On the Mac mini itself (not the agent's node), run `scripts/env.py` with `~/glovebox/.venv/bin/python`, not `python3`: the system `python3` is 3.9 and fails at import (`str | None`).
