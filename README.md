# DockWarden

Watches the Docker containers in your homelab and only tells you what matters, through [ntfy](https://ntfy.sh).

- **Crash, failed health check or out of memory:** one notification with a short analysis by Claude. A deliberate stop or update does not count.
- **All day:** counts error lines every 15 minutes, without AI. Claude only judges *new* kinds of errors, or known ones that get
  much worse. You get a notification if you have to do something.
- **Every night:** fixed rules for full disks and frequent restarts, without AI.
- **Backups:** checks every three hours, without AI, whether [Kopia](https://kopia.io) still makes its backups: late, never made, files that
  failed, or suddenly much smaller (such as a folder that is no longer mounted).
- **Every week:** a report with at most three points. Nothing to do means no message.

Works with one or more servers through the Docker API. Plain Python, no dependencies.

## Usage of Claude
Similar errors are merged, every kind is judged once, and up to 40 go into one call. Reviews run at most once an hour.
`MAX_CALLS_PER_DAY` and `MAX_REVIEWS_PER_DAY` are hard limits, and reviews pause for an hour after a failed call.
At the limit, crash notifications still arrive, without analysis. `/status` shows the usage of the last 24 hours.

## Getting started
1. Copy `compose.yaml` and `.env.example` (as `.env`) and fill in `.env`.
2. Create the data folder, owned by user 1000.
3. `docker compose up -d`

## Web interface
On port 8080: problems with an explanation, advice and the course over 30 days, plus containers, notifications and weekly reports.
Errors with the same cause are shown as one problem. *Resolve* reports it again if it comes back, *Ignore* does not.
Problems that stay away for 14 days are resolved automatically. There is **no login**: put it behind a reverse proxy that has one.

Known, harmless errors can also be ignored with a rule on the Settings page (`ignore.txt` in the data folder), one per line: `container name: part of the error line`.
`/status` on port 8080 returns 200 if everything works, and 503 if a server cannot be reached or the nightly check did not run.

## Settings
Limits, times, models and shadow mode are on the Settings page. Passwords, addresses and servers stay in `.env`.
Every setting can also be given a starting value with an environment variable, such as `DISK_LIMIT=90`; see `dockwarden/config.py`.

## Backups
A running container named `kopia`, or with an image of that name, is found automatically. DockWarden asks it for the list of backups and
schedules, so it needs no password. It does not test whether a backup can be restored.

## Security and privacy
- Access to the Docker API is in effect full access to that server. Never expose port 2375 to the internet.
- DockWarden only reads, with one exception: it runs a few fixed commands in containers. That is `df` in the first running container that has
  it, and `kopia snapshot list` and `kopia policy list` in the Kopia container.
- Error lines are sent to Claude (Anthropic) and notifications to your ntfy server. Passwords, tokens and email addresses are
  hidden as well as possible, but this is not guaranteed to catch everything.
- Claude only gets text and no tools.
- Claude Code is not part of the image; the container downloads it from Anthropic at the first start.

## Development
`python -m unittest discover -s tests`
