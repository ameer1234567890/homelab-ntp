# Environment variables

Set these under `environment:` in `docker-compose.yml`. For the chrony config, rate limiting and device names, see [Configuration](../README.md#configuration) in the README.

| Variable | Default | Description |
|---|---|---|
| `PORT` | `8080` (image) / `5433` (compose) | Dashboard listen port. Keep the `ports:` mapping and this value in sync; the health check follows it |
| `INSTANCE_NAME` | none | A name for this installation, to tell several apart: shown in the dashboard header and the browser tab title, and used in Telegram messages. Up to 40 characters |
| `ALLOWED_HOSTS` | none | Extra names the dashboard may be reached by, comma-separated (for example `ntp.example.com`). IP addresses, names without a dot, names ending `.local`, `.lan`, `.home`, `.home.arpa`, `.internal`, `.localdomain` or `.localhost`, and the hosts in `ALLOWED_ORIGINS` always work. Requests for any other name get `421`, which stops other websites reaching the dashboard through your browser (DNS rebinding). `*` turns the check off |
| `EDIT_PASSWORD` | none | If set, the dashboard asks for this password before it renames time sources, clears the event log, or sends the Telegram test message. Viewing stays open. `EDIT_PASSWORD_FILE` reads it from a file instead (Docker secret); if that file is missing, unreadable or empty, changes are disabled |
| `SYNC_WARN_MS` / `SYNC_BAD_MS` | `1` / `100` | Offset limits, in milliseconds, for the Sync status label: **Slightly off** (amber) from `SYNC_WARN_MS`, **Out of sync** (red) from `SYNC_BAD_MS`. `SYNC_WARN_MS` must be the smaller. Display only: they do not affect alerts |
| `GPS_ENABLED` | `1` | Set to `0` (or `false`/`no`/`off`) to disable GPS altogether: no gpsd, no GPS refclock in chrony, no GPS panels in the UI, no GPS alerts |
| `GPS_DEVICE` | `/dev/ttyACM0` | Serial device for gpsd. If missing, the container starts without GPS |
| `CHRONYD_ARGS` | `-d -x` | Arguments for chronyd. `-x` means it serves time but does **not** adjust the host clock; remove it to let chrony discipline the host clock |
| `GPSD_LISTEN_ALL` | off | Set to `1` to expose gpsd on `:2947` to other machines (otherwise localhost only) |
| `POLL_SECONDS` | `2` | How often the backend polls chrony and gpsd |
| `DATA_DIR` | `/var/lib/chrony` | Where `ntp-served.jsonl` (request counts), `source-names.json` (your custom source names; `client-names.json` and `client-baselines.json` left by older versions are no longer used and can be deleted), `history.jsonl`, `source-history.jsonl`, `events.jsonl` (the event log, unless `EVENTS_PERSIST=0`) and `alerts-active.json` (alerts still in progress) are stored |
| `HISTORY_INTERVAL` | `10` | Seconds per stored history sample (polls within an interval are averaged) |
| `HISTORY_PERSIST` | on | Set to `0` to keep history (the offset charts and the request counts) in memory only, nothing written to disk |
| `GPSD_HOST` / `GPSD_PORT` | `127.0.0.1` / `2947` | Where the dashboard looks for gpsd |
| `ALLOWED_FRAME_ANCESTORS` | `self` | Who may show the dashboard in a frame, e.g. `https://ha.example.lan:8123` for Home Assistant's `panel_iframe` (several: separate with spaces or commas; `none` forbids all framing, `*` allows any site). See [Security notes](../README.md#security-notes) |
| `ALLOWED_ORIGINS` | none | Comma-separated extra origins allowed to make changes from a browser (rename a source, clear events), e.g. `https://ntp.example.lan`. Only needed behind a reverse proxy that rewrites the `Host` header |
| `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` | unset | Enable Telegram alerts. Either can instead be given as `..._FILE` pointing at a file (Docker secrets) |
| `ALERT_ON` | `sync,gps,falseticker` | Which alert types are active: any of `sync`, `gps`, `falseticker`, `offset`, `sats`, `spike`, `restart`. If you leave it out, `offset`, `sats` and `spike` are added automatically when their limit below is set; if you set it, it decides on its own. `restart` sends a message when the supervisor restarts a crashed or hung service, at most one an hour for each; it is never added by itself |
| `ALERT_OFFSET_MS` | `SYNC_BAD_MS` (100) | Offset limit, in milliseconds, for the **Clock offset too large** alert. Setting it switches that alert on |
| `ALERT_SPIKE_FACTOR` | `3` | How many times the usual request rate the last 5 minutes must reach before **NTP request spike** fires (a number above 1.1). Setting it switches that alert on |
| `ALERT_SPIKE_MIN_RPS` | `5` | The request rate, in requests per second, below which the spike alert never fires however large the ratio (a number, 0 or more) |
| `ALERT_MIN_SATS` | `4` | Fewest satellites that may be used in the GPS fix before **Few GPS satellites** fires (a whole number, at least 1). Setting it switches that alert on |
| `ALERT_GPS` | `auto` | `auto`: GPS alerts only if a GPS device exists (or gpsd is remote); `on` / `off` to force |
| `EVENT_LOG_SIZE` | `500` | How many events the Events panel keeps (older ones are dropped) |
| `TZ` | `UTC` | Your time zone as a name, for example `Europe/Berlin` or `America/New_York`: the clock times in Telegram messages (the "Since 10:03:11 CET" line) are shown in it, with the zone's abbreviation. The dashboard needs no setting: it always shows times in your browser's time zone |
| `EVENT_FLAP_MINUTES` | `30` | A problem that recovers and returns within this many minutes is folded into one "flapped N times" row (and the same problem repeated with no recovery into one "×N" row). `0` turns folding off |
| `EVENTS_PERSIST` | `1` | `0` keeps events in memory only, not in `events.jsonl` |
| `ALERT_NAME` | `INSTANCE_NAME`, else container hostname | Name shown in messages, if it should differ from `INSTANCE_NAME` |
| `ALERT_URL` | none | Adds an "Open dashboard" link to each message, e.g. `http://ntp.lan:5433` |
| `ALERT_AFTER` / `ALERT_RECOVER_AFTER` | `60` / `30` | Seconds a problem must last, and be gone, before a message is sent |
| `ALERT_STARTUP_GRACE` | `600` | Seconds after start during which nothing is judged |
| `ALERT_REPEAT_MINUTES` | `0` | Send a reminder this often while a problem lasts (0 = never) |
| `TELEGRAM_API_URL` | `https://api.telegram.org` | Bot API endpoint, for a proxy or self-hosted Bot API server |
| `DEMO` | off | `1` runs the dashboard only, with simulated data (see [Troubleshooting](../README.md#troubleshooting)) |
