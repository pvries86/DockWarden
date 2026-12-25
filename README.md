# DockWarden

Watches the Docker containers in your homelab and only tells you what matters, through [ntfy](https://ntfy.sh).

![The dock: every container is a block, and containers with a problem are lit](docs/dock.jpg)

- **Crash, failed health check or out of memory:** one notification with a short analysis by Claude. A deliberate stop or update does not count.
- **All day:** counts error lines every 5 minutes, without AI. Claude only judges *new* kinds of errors, or known ones that get
  much worse. You get a notification if you have to do something.
- **Every night:** fixed rules for full disks and frequent restarts, without AI.
- **Backups:** checks every three hours, without AI, whether [Kopia](https://kopia.io) still makes its backups: late, never made, files that
  failed, or suddenly much smaller (such as a folder that is no longer mounted).
- **Every week:** a report with at most three points. Nothing to do means no message.

Works with one or more servers through the Docker API, on amd64 and arm64. Plain Python, no dependencies.
This is a young hobby project: use shadow mode for a few days to see whether it suits you.

## Getting started
You need Docker with Compose and a topic on [ntfy](https://ntfy.sh). Claude is optional, but without it errors are only counted.

```sh
mkdir dockwarden && cd dockwarden
curl -fLO https://raw.githubusercontent.com/pvries86/DockWarden/main/compose.yaml
curl -fL https://raw.githubusercontent.com/pvries86/DockWarden/main/.env.example -o .env
mkdir data && sudo chown 1000:1000 data
stat -c %g /var/run/docker.sock     # fill in this number as DOCKER_GID
nano .env
docker compose up -d
```

Open http://localhost:8080. On another computer you first have to set `WEB_ADDRESS`; read the warning below.
Fill in your ntfy topic and, if you want, a token for Claude on the Settings page, and use the test buttons there.

**There is no login.** By default the web interface only listens on the server itself. Put a reverse proxy with a login in front, or
set `WEB_ADDRESS=0.0.0.0` if you trust everyone on your network.

### Claude
Use a Claude subscription (run `claude setup-token` on a computer with Claude Code) or an API key, and fill it in on the Settings page. Without either, crash
notifications arrive without an analysis, errors are listed but not judged, and there is no weekly report.

Usage stays low: similar errors are merged, every kind is judged once, and up to 40 go into one call. Reviews run at most once an hour, except
for new errors that look severe (at most five times a day), and pause for an hour after a failed call. There are hard limits for 24 hours (20 calls, of which 10 for reviews). At the limit, crash notifications
still arrive, without analysis.

### More servers
Add them to `SERVERS`, for example `home=unix:///var/run/docker.sock,cloud=tcp://192.0.2.20:2375`. The Docker API on port 2375 has no login and
gives full access, so only use it within a network you trust or a VPN. If you only use `tcp://` addresses, remove `docker.sock` and `group_add`
from `compose.yaml`.

### Versions
`latest` is the last release, `0.3` stays within 0.3, and `edge` is the current state of the main branch.

## Web interface
Problems with an explanation, advice and the course over 30 days, plus containers, backups, notifications, weekly reports and settings.
Errors with the same cause are shown as one problem. *Resolve* reports it again if it comes back, *Ignore* does not.
Both take you to the next problem in the list, with *Undo* for the previous one. *Previous* and *Next*, or the arrow keys, go through the list without changing anything.
Problems that stay away for 14 days are resolved automatically.
After the restart of a whole server, new errors wait 10 minutes. What does not happen again after that is resolved without a notification. If you stop a container, its problems move out of sight until it runs again.

![Backups per folder, with the one that is late](docs/backups.jpg)

Known, harmless errors can also be ignored with a rule on the Settings page, one per line: `container name: part of the error line`.
`/status` returns 200 if everything works, and 503 if a server cannot be reached, logs are not read, the nightly check did not run,
a notification could not be sent or Claude keeps failing. Use it for a monitor such as Uptime Kuma, with its own way to notify you.

### Settings
ntfy, Claude, limits, times, the language of the analyses and shadow mode (store notifications instead of sending them) are on the Settings page.
The topic and tokens are stored in the data folder and never shown again. Servers stay in `.env`. Every setting can also be given a starting value with an environment variable, such as
`DISK_LIMIT=90`; see `dockwarden/config.py`.

### Backups
A container named `kopia`, or with an image of that name, is found automatically. DockWarden asks it for the list of backups and
schedules, so it needs no password. It does not test whether a backup can be restored.

## Security and privacy
- Access to the Docker API or `docker.sock` is in effect full access to that server. Never expose port 2375 to the internet.
- DockWarden only reads, with one exception: it runs a few fixed commands in containers. That is `df` in the first running container that has
  it, and `kopia snapshot list` and `kopia policy list` in the Kopia container.
- With Claude set up, error lines are sent to Anthropic; notifications go to your ntfy server. Passwords, tokens and email addresses are
  hidden as well as possible, but this is not guaranteed to catch everything.
- Claude only gets text and no tools.
- Claude Code is not part of the image; the container downloads it from Anthropic once a token is filled in.

## Development
`python -m unittest discover -s tests` runs the tests, and `DATA_DIR=/tmp/demo python docs/demo.py` shows the web interface with made-up data.
DockWarden is not affiliated with Docker, Anthropic, ntfy or Kopia.
