<p align="center"><img src="static/icon-512.png" alt="homelab-ntp icon" width="112"></p>

<h1 align="center">homelab-ntp</h1>

A self-contained, GPS-disciplined NTP server with a live web dashboard, in a single container.

It bundles three things, supervised by one tiny init script:

| Process | Role |
|---|---|
| **gpsd** | Reads the GPS receiver (NMEA over USB serial) and shares time with chrony |
| **chronyd** | Serves NTP to your network, using the GPS plus internet servers as sources |
| **dashboard** | Python (stdlib only, no pip packages) web UI for monitoring all of the above |

## Features

- **Sync health at a glance**: Synchronised / Slightly off / Out of sync / Not synchronised (with the reason and configurable limits), plus offset, frequency error, stratum, RMS and root delay/dispersion
- **Offset history chart** with 1h / 6h / 24h ranges, a min–max band so short spikes stay visible, gaps where data is missing, a hover tooltip (time, offset, min/max, frequency), and **event markers**: coloured lines mark when sync was lost or restored, a source became a falseticker, or GPS or chrony had problems (hover for details, click to jump to that event in the Events panel; the *Events* checkbox hides them). The last 24 hours are saved and survive container restarts and recreations; anything older is deleted automatically. No external libraries or CDN, so it works fully offline
- **Offset by time source chart**: one line per time source (GPS, Cloudflare, your router…), so you can see at a glance which server disagrees with the others. The line far from zero and from the pack is the odd one out, and the dashboard says so in plain words. Hover for every source's value at that moment; click a name to isolate it. Follows the same 1h / 6h / 24h range as the offset chart and is also saved across restarts
- **Server time**: the *Sync status* card always shows the current date and time of the machine running homelab-ntp (the time it serves), ticking every second, with or without GPS. It follows the server's clock, not the browser's, so it stays right even if your computer's clock is off
- **GPS panel**: fix type, position, altitude, HDOP/PDOP, estimated time error, the detected receiver (driver and chip, e.g. `u-blox · HW 00070000`), and a signal-strength chart colored by constellation (GPS, Galileo, GLONASS, BeiDou, SBAS, QZSS, NavIC) with used/seen counts
- **Sky view**: a polar plot of every satellite by azimuth and elevation (north up, zenith at the centre, horizon at the rim), colored by constellation, with a table of constellation, PRN, elevation, azimuth, signal strength and whether each satellite is used in the fix
- **Time sources table** with friendly source names (Cloudflare, Google, NTP Pool… with the IP address in a tooltip, and your own names), chrony's selection state (selected, combined, excluded, falseticker...), plus per-source frequency, standard deviation and sample count, and a summary of how many sources are online, offline or still unresolved
- **Light on resources:** the page stops polling while its browser tab is hidden and refreshes immediately when you switch back (the server keeps recording history either way)
- **Version in the footer**, taken from the git tag the image was built from (links to that release on GitHub)
- **NTP request rate** chart: requests per second over the last 1 h, 6 h, 24 h, 7 d or 30 d (your choice is remembered), with the rate that is dropped, the limit of the optional **request spike** alert drawn on it, and markers where that alert was raised and cleared (hover for details, click to jump to the event). It is built from the same persistent counter as *NTP requests served*, so it survives restarts too
- **NTP requests served** shown for the last 1 hour, 24 hours, 7 days, 30 days or Forever (your choice is remembered), counted persistently so the numbers survive chrony, container restarts and recreations
- **Events panel** listing every problem and recovery (sync lost, GPS, falseticker, chrony or gpsd errors, Telegram delivery failures) with full diagnostic details, kept across restarts
- **Telegram alerts** when time sync is lost, the GPS fix is lost, chrony flags a source as a falseticker, and, if you switch them on, when the clock offset goes above a limit you choose or too few satellites are used, with details, recovery messages, flap protection and retry when the internet is down (see below)
- **Dark mode** toggle (follows your system setting on first visit, then remembers your choice)
- Self-healing: if gpsd, chronyd or the dashboard crashes, it is restarted after 3 seconds

## Requirements

- Docker with Compose
- A GPS receiver that gpsd supports, passed through as a device (default `/dev/ttyACM0`)
- A host that lets the container hold `SYS_TIME` (used by chronyd)

No GPS? The container still runs and syncs from the network sources only. If a device is simply missing, the GPS card shows "offline". To switch GPS off entirely, set `GPS_ENABLED=0`: gpsd is not started, chrony's GPS refclock is removed from its config, the GPS and Sky view panels disappear from the dashboard, and GPS alerts are off. You can then drop the `devices:` line from your compose file.

## Quick start

```bash
docker compose up -d
```

This pulls the prebuilt multi-arch image `ameer1234567890/homelab-ntp` (also published as `ghcr.io/ameer1234567890/homelab-ntp`). To build from source instead, replace the `image:` line in `docker-compose.yml` with `build: .` and run `docker compose up -d --build`.

- Dashboard: `http://<host>:5433`
- NTP server: `<host>:123/udp`

Point your clients at the host, for example in `/etc/chrony/chrony.conf` or `/etc/systemd/timesyncd.conf`:

```
server <host> iburst
```

Check the logs (all three processes share one stream):

```bash
docker logs -f homelab-ntp
```

## Using the dashboard

**Sync status.** The *Sync status* card turns the clock's state into one of four labels, so you can tell at a glance whether anything needs attention (hover the label for the rules, with your actual limits):

| Label | Colour | Meaning |
|---|---|---|
| **Synchronised** | green | chrony is synchronised and the system clock's offset is **under 1 ms** |
| **Slightly off** | amber | chrony is synchronised, but the offset is **1 ms or more** (and under 100 ms). The clock is usable, just less accurate than you may want |
| **Out of sync** | red | the offset is **100 ms or more** |
| **Not synchronised** | red | chrony itself reports "Not synchronised", **whatever the offset is**. A free-running clock can still be within a millisecond for a while, so a small offset is not proof that anything is being kept in sync |
| *Stale data* | grey | the dashboard has no current data, so it makes no claim about the clock |

Below the label, a line says why when it is not green, for example "Offset 2.3 ms is over the 1 ms tolerance". The two limits are `SYNC_WARN_MS` (default 1) and `SYNC_BAD_MS` (default 100), in milliseconds and fractions are fine (`0.25` is 250 µs). Network-only setups, and GPS without a PPS signal, often sit a little above 1 ms and spend their time on amber even though nothing is wrong; raising `SYNC_WARN_MS` to something like 5 or 10 fits those. A pending leap second ("Insert second" or "Delete second") still counts as synchronised. These labels are only for display: the Telegram alerts have their own rules (see below) and do not use these limits. If you set a value that is not a positive number, or `SYNC_WARN_MS` is not below `SYNC_BAD_MS`, the log says so and the defaults (1 and 100) are used.

**Offset by time source.** The chart below the clock-offset chart draws what *each time source* reported, so a source that has drifted away from the others is easy to spot. Every point is one measurement: how far that source's clock was from this machine's (positive means the source is ahead), at the moment chrony took it. Sources are measured at their own pace (a GPS receiver every 16 s, internet servers every 1 to 17 minutes), so lines have a different number of points; only real measurements are stored, never repeated readings of the same one. A line near the dashed zero line agrees with the system clock. Sources are named as in the table below (your own names, providers, hostnames; pool members, which share a name, are told apart by their IP address). The chips under the chart show each source's **median offset** over the selected range, largest first; click one to isolate that line, click again to release it. A dashed line is a source chrony no longer uses (a pool member that was replaced, say), and a red chip shows chrony's own verdict for a source it distrusts (*falseticker*, *too variable*, *unusable*).

The **odd one out** tag and the sentence under the chart are a simple rule, not a diagnosis: of the sources chrony currently uses, the one whose median offset is furthest from the middle of the pack, if it is at least 50 µs away and at least 1.5 times as far as the next one. It needs three or more sources (with two there is nothing to differ from), and it can be a perfectly healthy source that is just less accurate than the rest, such as an internet server next to a GPS. The chart's scale is linear and always includes zero, so one source that is far off (a falseticker 200 ms away) flattens the others; click a name to look at one source alone. Hover for exact values.

**Event markers on the chart.** Problems and recoveries that concern the clock are drawn on the offset chart as thin vertical lines with a small flag at the top: red for a problem (sync lost, GPS fix lost, a falseticker, the clock offset beyond your limit, too few satellites, chrony unreadable), amber for a warning (gpsd connection trouble), green for a recovery. They line up with the offset curve, so you can see at a glance what the clock did when something happened. A source that flaps is drawn with every one of its transitions, even though the Events panel folds them into one row. Hover a flag for the event's title, time and first line of detail (events that fall within a pixel or two of each other are listed together); click it to jump to that event, expanded, in the Events panel. Tick or untick **Events** above the chart to show or hide the markers (remembered in your browser). Telegram, password and log-housekeeping events are not drawn, since they say nothing about the clock; they are still in the Events panel. Only events that are still in the event log appear, so clearing the log removes the markers too.

**Source names.** Sources are shown by name, not IP address: `time.cloudflare.com` appears as **Cloudflare**, `time.google.com` as **Google**, anything from `pool.ntp.org` as **NTP Pool** (vendor pools such as `debian.pool.ntp.org` as *NTP Pool (Debian)*), plus Microsoft, Apple, Meta, Amazon, NIST, PTB, NICT, Netnod, Ubuntu and others. Hover a name to see its **IP address** and the hostname it was configured with. Servers the dashboard doesn't recognise show their configured hostname, or their IP for sources configured by IP (a server on your LAN, say). Click ✏️ to give any source your own name (for example "Router"); an empty name goes back to the automatic one. A name is stored under the source's hostname when that is unique, and under its IP address when several sources share one hostname (pool members), so each pool member can be named separately. The names come from `chronyc -N`, which prints the hostnames written in `chrony.conf`, matched with the addresses from `chronyc -n`. The *Reference* and *Stratum* cards and Telegram alerts use the same names.

**Reading the time sources table.** Beyond offset and error, each source shows chrony's regression statistics: *Frequency* is how fast the local clock runs relative to that source (hover for the frequency skew and the time span it was estimated over), *Std dev* is how scattered that source's offset samples are (smaller is steadier; a serial GPS without PPS is typically hundreds of microseconds, a good LAN or internet server tens), and *Samples* is how many measurements the estimate is based on. Chrony needs at least 3 samples before these numbers mean anything, so they show "–" until then. The header counts sources `online`, `offline` and `bursting`, and **`unresolved`**: sources whose hostname DNS hasn't resolved yet. Chrony keeps retrying, so a brief non-zero count at startup is normal; highlighted in orange, it means check DNS (see Troubleshooting).

**Offset history.** Pick 1h, 6h or 24h above the chart; your choice is remembered in the browser. Hover (or touch and drag) to see the exact values. The line is the average offset and the shaded band is the min–max within each point, so a brief spike is still visible on the 24h view, where each point averages 3 minutes. A break in the line means no data was collected then (for example while the container was stopped or chrony was failing). The chart refreshes every 10 s (1h), 30 s (6h) or 60 s (24h); the Offset card above it updates every 2 s. Both pause while the tab is hidden.

**Password for changes.** Set `EDIT_PASSWORD` and every change made from the dashboard needs it: renaming a time source, clearing the event log, and the Telegram test message. The dashboard asks when you first make a change and remembers the password for that browser tab only (cleared when the tab closes); a wrong password asks again. It is enforced by the server on each request, not just hidden in the page, so `curl` is blocked too. Wrong guesses are limited **per client address**: after 5 wrong passwords within a minute from one address, changes from *that address* are blocked for the rest of the minute (even with the right password), while everyone else carries on as normal; the right password clears an address's count. IPv6 clients count per /64, so rotating privacy addresses do not help a guesser, and a backstop of 30 wrong guesses in a minute from any number of addresses blocks changes for everyone for the rest of that minute. A lockout adds a "Repeated wrong passwords" entry (naming the address, never the password) to the Events panel. If you run the dashboard behind a reverse proxy, every request appears to come from the proxy's address, so the per-address limit then applies to all your users together, as one shared address. Viewing the dashboard never needs a password. The dashboard speaks plain HTTP, so the password crosses your network unencrypted: put it behind an HTTPS reverse proxy (and see `ALLOWED_ORIGINS`) if that matters. It is a guard against accidental or casual changes, not a full login system.

**Reading the GPS card.** The *Receiver* row shows what gpsd detected (hover for the full chip and firmware strings). The legend shows `used/seen` satellites per constellation; if only GPS-family satellites are reported, a note says so (see Troubleshooting). In the bar chart, faded bars are satellites seen but not used in the fix; hover a bar for its constellation, number and signal strength. **Reading the sky view.** Filled markers are satellites used in the fix, outlines are seen but unused, and marker size follows signal strength. Rings mark 0° (horizon), 30° and 60° elevation. A clear sky view in all directions, with satellites spread around the plot, gives a better fix than a cluster on one side. Satellites for which the receiver reports no valid position stay in the table but are left off the plot. Constellation names come from gpsd's `gnssid`; for receivers that don't report it, they are inferred from the satellite number.

## NTP requests served

The *NTP requests served* card has an interval selector: **1h, 24h, 7d, 30d or Forever**. Next to the request count it shows the dropped requests and NTS-KE connections for the same interval, and the interval you pick is remembered in your browser. When counting started less than one interval ago (a fresh install, say), the card says "counted since <date>" so a 30-day figure is not mistaken for a full month.

**Request rate chart.** Below the per-source chart, *NTP request rate* shows requests per second (blue) and dropped requests per second (red) with a 1h / 6h / 24h / 7d / 30d selector, computed from those per-minute counts, so it needs no extra storage and goes back as far as the counter does (30 days). Long ranges are averaged into buckets of whole minutes (a 7-day view uses 42-minute buckets), so a short burst looks smaller on a long range than on a short one: pick the range to match what you are looking for. Hover for the exact values. A minute in which nothing was counted shows as zero. If the **request spike** alert is on, its trigger level is drawn as a dashed line, and the note under the chart says what is usual and what the rate is now.

chrony's own counter (`chronyc serverstats`) starts again from zero every time chronyd restarts, so the dashboard does not display it directly. Instead it records how much the counter grew between polls and adds that up, per minute, in `ntp-served.jsonl` in the data directory. Because only the growth is stored, it also copes with chronyd restarting while the dashboard keeps running (the counter drops, and the new value counts as new requests). Per-minute counts are kept for 30 days, so the 1 h, 24 h, 7 d and 30 d figures are exact to the minute; minutes older than that are folded into a running total that **Forever** shows, so it never loses anything and the file stays a few MB at most. The file is written every 30 seconds and when the container stops, and is rewritten compactly every few hours (and at startup) through a temporary file, so a crash cannot corrupt it. It lives in the same volume as the offset history, so **keep `./chrony-state` mounted** and the counts survive restarts, upgrades and recreations.

Things to know: counting starts when you first run this version (earlier traffic is unknown); requests that arrive while the container is stopped are never seen; if the container is killed abruptly, up to 30 seconds of counts can be lost; and if chronyd restarts and, in the few seconds before its first poll, already served more requests than the previous counter reading, a few requests can go uncounted.

## Events and error details

**Times.** Every time on the dashboard is shown in your browser's own time zone: the Events list, the times inside an event's details ("Since …", "Flapped 14 times between … and …"), the chart tooltips and the alert pill. Under the hood the server writes times inside event text as ISO UTC (for example `2026-12-12T09:12:08Z`, which is also what you get from `/api/events`) and the page converts them as it displays them; events saved by earlier versions, which said "Since 09:12:08 UTC", are converted too, using the date of the event they belong to. The one deliberate exception is the GPS panel's *GPS time* row: that is the receiver's own clock reading, which is UTC by definition and is labelled as such, so you can compare it with the system clock. Telegram messages cannot know where you are reading them, so their clock times (the "Since …" line, and "delayed, happened at …") use the container's time zone, shown with its abbreviation: set `TZ` (for example `TZ=Europe/Berlin`) to have them in yours; without it they are in UTC and say so.

Whenever something goes wrong or recovers, the dashboard records an **event**: time sync lost or restored, GPS fix lost, a source flagged as a falseticker, the clock offset going beyond `ALERT_OFFSET_MS`, too few GPS satellites (`ALERT_MIN_SATS`), a spike in the request rate (`ALERT_SPIKE_FACTOR`), chrony or gpsd becoming unreadable, chrony output that could not be parsed, and Telegram messages that could not be delivered. The **Events** panel at the bottom of the page shows them newest first; click an event to expand its details, tick *Problems only* to hide recoveries, and problems that are still ongoing are pinned in red above the list. Events are saved in `events.jsonl` in the data directory, so they survive restarts; the last `EVENT_LOG_SIZE` (default 500) are kept. They are recorded even if Telegram is not set up.

**Flapping and repeats.** A source that keeps dropping out and coming back would otherwise fill the log (and push out everything else) with pairs of "problem" and "recovered" entries. So repeats are folded into one row that is updated in place: when something recovers and then fails *again* within `EVENT_FLAP_MINUTES` (default 30), the earlier problem and recovery entries are merged into a single row titled, for example, **Falseticker: Cloudflare (1.1.1.1) — flapped 14 times**. That row always shows the current state (red while it is down, green once it is back), the span (hover the time), when it last went down or recovered, and the **latest** problem's full diagnostics; it moves to the top whenever it changes. It stays one row for as long as the trouble keeps recurring within the window; after a quiet spell longer than that, the next problem starts a new entry, so a flap last Tuesday and another today are two rows. The same problem reported over and over with no recovery in between (repeated wrong passwords, say) becomes one row marked **(×5)**. *Problems only* keeps flapping rows in view even while the source is up. On the offset chart a flapping row still draws **every** transition as its own marker, so you can see exactly when each outage happened. Folding is per alert (each source is tracked separately), and `EVENT_FLAP_MINUTES=0` turns it off. It affects only the event log: Telegram messages are not folded, so a source that flaps every few minutes still sends a problem and a recovery message each time.

**Clearing the log.** The **Clear…** button in the Events header (it appears when there is something to clear) deletes every event after an inline confirmation, in memory and in `events.jsonl`. If `EDIT_PASSWORD` is set, it asks for the password first, like the other changes. Clearing does not hide problems that are still ongoing (they stay pinned in red until they resolve), and it records one new entry, "Event log cleared", with how many events were removed, so a cleared log is never silent. If the file cannot be emptied (read-only volume, say), you get an error and nothing is removed.

Each problem notification (Telegram and the Events panel) includes what you need to diagnose it, not just a one-line reason:

- **Time sync lost:** when it began, the current reference and leap status, offset, RMS and root delay/dispersion, how many sources are answering, and one line per source (state, stratum, reach, time since its last reply, offset). If chrony itself is unreadable: how long ago the last good read was.
- **GPS fix lost:** fix type, satellites used/seen, HDOP/PDOP, seconds since the receiver last reported, the receiver model and port, and how chrony sees the GPS source.
- **Falseticker:** the source's own numbers, plus the offsets of the sources that agree.

## Telegram alerts

homelab-ntp can message you on Telegram when something goes wrong. It is off until you give it a bot token and chat ID.

**What triggers an alert**

| Alert | Fires when |
|---|---|
| 🔴 **Time sync lost** | chrony reports "Not synchronised", no source is selected, chrony has fallen back to its local clock (only possible if your own `chrony.conf` has a `local` directive, which makes chrony claim to be a time source even with no real one; the bundled config has none), or the dashboard cannot read chrony at all |
| 🔴 **GPS fix lost** | gpsd is not responding, has stopped sending updates, or the receiver has no fix. Only when a GPS device is present (`ALERT_GPS=auto`) |
| 🔴 **Falseticker: *source*** | chrony excludes a source because its time disagrees with the others (one alert per source, named like in the table, e.g. “Cloudflare (162.159.200.1)”) |
| 🔴 **Clock offset too large** *(optional)* | the system clock is more than **`ALERT_OFFSET_MS`** milliseconds away from true time, in either direction (default: the dashboard's red limit, `SYNC_BAD_MS`, 100 ms) |
| 🔴 **NTP request spike** *(optional)* | the request rate over the last 5 minutes is at least **`ALERT_SPIKE_FACTOR`** times the usual rate (the median minute of the previous 24 hours) **and** at least **`ALERT_SPIKE_MIN_RPS`** requests per second (default 5). Not judged until about an hour of history exists, nor while chrony cannot be read. The message includes the rate, the usual rate, the busiest minute and how much was dropped |
| 🔴 **Few GPS satellites** *(optional)* | fewer than **`ALERT_MIN_SATS`** satellites are used in the GPS fix (default 4, what a 3D fix needs). Only when a GPS device is present, and only while the receiver has a fix: with no fix, **GPS fix lost** already says so, and you are not told twice |

Each comes with a 🟢 message when it clears, saying how long it lasted, and every problem message carries the facts you need (when it began, the reference and leap status, each source's state and offset, the GPS fix, satellites, HDOP and receiver).

**The three optional rules.** They are off until you give them a limit, so an upgrade never starts sending new messages by itself. Setting a limit switches its rule on:

```yaml
    environment:
      - ALERT_OFFSET_MS=5      # tell me when the clock is more than 5 ms off (fractions work: 0.5 is 500 µs)
      - ALERT_MIN_SATS=5       # tell me when fewer than 5 satellites are used
      - ALERT_SPIKE_FACTOR=3   # tell me when requests per second reach 3x the usual rate...
      - ALERT_SPIKE_MIN_RPS=20 # ...but only when that is at least 20 requests per second (default 5)
```

**How the spike rule decides.** *Recent* is the average rate over the last 5 whole minutes. *Usual* is the median per-minute rate over the 24 hours before that, counting only minutes in which something was counted (a minute with no change in chrony's counter may just be one in which the app was not running), so an earlier burst does not move it; it is not available, and the rule does not judge, until 60 such minutes exist. The alert is raised when recent is at least `ALERT_SPIKE_FACTOR` times usual and at least `ALERT_SPIKE_MIN_RPS`, and once raised it holds until the rate falls below half way between usual and the trigger (with a factor of 3: below 2 times usual), so a rate hovering around the limit does not raise and clear it again and again. Pick `ALERT_SPIKE_MIN_RPS` for your traffic: a quiet server can triple from 0.2 to 0.6 requests per second without anything being wrong, while for a busy pool server 20 or 100 may be the number that matters. A spike is not necessarily an attack: a popular client, a change in how the pool routes users to you, or a monitoring probe can all do it. The message includes how much of it was dropped by rate limiting.

All of them use the same debounce as the other alerts: the condition must last `ALERT_AFTER` seconds before you hear about it and be gone for `ALERT_RECOVER_AFTER` before the 🟢 message, so a clock hovering around the limit does not produce a stream of messages. Pick `ALERT_OFFSET_MS` with your hardware in mind: a PPS-disciplined GPS stays within microseconds, while a network-only setup commonly wanders by a few milliseconds. If you list the rules yourself with `ALERT_ON` (for example `ALERT_ON=sync,gps,offset,sats`), that list decides, and a limit whose rule is not in it is ignored with a note in the log. Unknown names in `ALERT_ON` (a typo such as `offest`) are reported in the log instead of being ignored silently. Both rules also appear in the Events panel, and on the offset chart as markers, like the other alerts; hover the 🔔 pill to see what is watched, limits included.

**Set it up**

1. In Telegram, talk to [@BotFather](https://t.me/BotFather), send `/newbot`, and copy the token it gives you.
2. Open a chat with your new bot and press **Start**, or add the bot to a group. (A bot cannot message you first.)
3. Find the chat ID: send the bot any message, then open `https://api.telegram.org/bot<TOKEN>/getUpdates` in a browser and look for `"chat":{"id":123456789`. Group IDs are negative. Treat the token like a password.
4. Add both to the compose file and restart:

```yaml
    environment:
      - TELEGRAM_BOT_TOKEN=123456:ABC-your-token
      - TELEGRAM_CHAT_ID=123456789
```

   To keep the token out of the compose file, use files instead (for example Docker secrets): set `TELEGRAM_BOT_TOKEN_FILE=/run/secrets/telegram_token` and `TELEGRAM_CHAT_ID_FILE=...`.
5. Check the **🔔 Telegram** pill in the dashboard header, and click it to send a test message. It shows ✓ or the exact error. Hover it to see what is being watched and any active alerts.

**Designed not to cry wolf**

- A problem must last **60 s** (`ALERT_AFTER`) before you hear about it, and must be gone for **30 s** (`ALERT_RECOVER_AFTER`) before the 🟢 message. A flapping source produces one alert, not a stream.
- **No alerts for the first 10 minutes** after the container starts (`ALERT_STARTUP_GRACE`), because chrony needs a while to pick a source and a GPS needs time for its first fix.
- Nothing repeats while a problem lasts, unless you set `ALERT_REPEAT_MINUTES` for reminders.
- Active alerts are saved to `alerts-active.json`. If the container restarts mid-problem you are not alerted twice, and you still get the 🟢 message when it clears.
- If sync is lost because the internet is down, Telegram may be unreachable too. Messages are queued and retried with growing delays for up to 6 hours, then delivered with a note of when they actually happened. Permanent errors (wrong token, bot blocked) are not retried; they appear on the pill as ⚠ and in `docker logs`.

**Limits.** Alerts come from the dashboard process itself, so if the whole host or container is down, you hear nothing. For that, use an external check (an uptime monitor pinging `/healthz`, or a heartbeat service). Messages travel through Telegram's servers, so they contain your hostname and source names. The `ALERT_NAME` setting can change the hostname shown.

## Configuration

Set these under `environment:` in `docker-compose.yml`.

| Variable | Default | Description |
|---|---|---|
| `PORT` | `8080` (image) / `5433` (compose) | Dashboard listen port. Keep the `ports:` mapping and this value in sync; the health check follows it |
| `EDIT_PASSWORD` | none | If set, the dashboard asks for this password before it renames time sources, clears the event log, or sends the Telegram test message. Viewing stays open. `EDIT_PASSWORD_FILE` reads it from a file instead (Docker secret) |
| `SYNC_WARN_MS` / `SYNC_BAD_MS` | `1` / `100` | Offset limits, in milliseconds, for the Sync status label: **Slightly off** (amber) from `SYNC_WARN_MS`, **Out of sync** (red) from `SYNC_BAD_MS`. `SYNC_WARN_MS` must be the smaller. Display only: they do not affect alerts |
| `GPS_ENABLED` | `1` | Set to `0` (or `false`/`no`/`off`) to disable GPS altogether: no gpsd, no GPS refclock in chrony, no GPS panels in the UI, no GPS alerts |
| `GPS_DEVICE` | `/dev/ttyACM0` | Serial device for gpsd. If missing, the container starts without GPS |
| `CHRONYD_ARGS` | `-d -x` | Arguments for chronyd. `-x` means it serves time but does **not** adjust the host clock; remove it to let chrony discipline the host clock |
| `GPSD_LISTEN_ALL` | off | Set to `1` to expose gpsd on `:2947` to other machines (otherwise localhost only) |
| `POLL_SECONDS` | `2` | How often the backend polls chrony and gpsd |
| `DATA_DIR` | `/var/lib/chrony` | Where `ntp-served.jsonl` (request counts), `source-names.json` (your custom source names; `client-names.json` and `client-baselines.json` left by older versions are no longer used and can be deleted), `history.jsonl` and `source-history.jsonl` are stored |
| `HISTORY_INTERVAL` | `10` | Seconds per stored history sample (polls within an interval are averaged) |
| `HISTORY_PERSIST` | on | Set to `0` to keep history (the offset charts and the request counts) in memory only, nothing written to disk |
| `GPSD_HOST` / `GPSD_PORT` | `127.0.0.1` / `2947` | Where the dashboard looks for gpsd |
| `ALLOWED_FRAME_ANCESTORS` | `self` | Who may show the dashboard in a frame, e.g. `https://ha.example.lan:8123` for Home Assistant's `panel_iframe` (several: separate with spaces or commas; `none` forbids all framing, `*` allows any site). See *Security notes* |
| `ALLOWED_ORIGINS` | none | Comma-separated extra origins allowed to make changes from a browser (rename a source, clear events), e.g. `https://ntp.example.lan`. Only needed behind a reverse proxy that rewrites the `Host` header |
| `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` | unset | Enable Telegram alerts. Either can instead be given as `..._FILE` pointing at a file (Docker secrets) |
| `ALERT_ON` | `sync,gps,falseticker` | Which alert types are active: any of `sync`, `gps`, `falseticker`, `offset`, `sats`. If you leave it out, `offset` and `sats` are added automatically when their limit below is set; if you set it, it decides on its own |
| `ALERT_OFFSET_MS` | `SYNC_BAD_MS` (100) | Offset limit, in milliseconds, for the **Clock offset too large** alert. Setting it switches that alert on |
| `ALERT_SPIKE_FACTOR` | `3` | How many times the usual request rate the last 5 minutes must reach before **NTP request spike** fires (a number above 1.1). Setting it switches that alert on |
| `ALERT_SPIKE_MIN_RPS` | `5` | The request rate, in requests per second, below which the spike alert never fires however large the ratio (a number, 0 or more) |
| `ALERT_MIN_SATS` | `4` | Fewest satellites that may be used in the GPS fix before **Few GPS satellites** fires (a whole number, at least 1). Setting it switches that alert on |
| `ALERT_GPS` | `auto` | `auto`: GPS alerts only if a GPS device exists (or gpsd is remote); `on` / `off` to force |
| `EVENT_LOG_SIZE` | `500` | How many events the Events panel keeps (older ones are dropped) |
| `TZ` | `UTC` | Your time zone as a name, for example `Europe/Berlin` or `America/New_York`: the clock times in Telegram messages (the "Since 10:03:11 CET" line) are shown in it, with the zone's abbreviation. The dashboard needs no setting: it always shows times in your browser's time zone |
| `EVENT_FLAP_MINUTES` | `30` | A problem that recovers and returns within this many minutes is folded into one "flapped N times" row (and the same problem repeated with no recovery into one "×N" row). `0` turns folding off |
| `EVENTS_PERSIST` | `1` | `0` keeps events in memory only, not in `events.jsonl` |
| `ALERT_NAME` | container hostname | Name shown in messages |
| `ALERT_URL` | none | Adds an "Open dashboard" link to each message, e.g. `http://ntp.lan:5433` |
| `ALERT_AFTER` / `ALERT_RECOVER_AFTER` | `60` / `30` | Seconds a problem must last, and be gone, before a message is sent |
| `ALERT_STARTUP_GRACE` | `600` | Seconds after start during which nothing is judged |
| `ALERT_REPEAT_MINUTES` | `0` | Send a reminder this often while a problem lasts (0 = never) |
| `TELEGRAM_API_URL` | `https://api.telegram.org` | Bot API endpoint, for a proxy or self-hosted Bot API server |
| `DEMO` | off | `1` runs the dashboard only, with simulated data (see Troubleshooting) |

**chrony config.** The image ships a default at `config/chrony.conf`. To use your own, mount it over `/etc/chrony/chrony.conf` (the commented line in the compose file). The compose file's `./chrony-state` volume holds the drift file and your custom source names.

**Rate limiting.** The default config has `ratelimit interval 1 burst 16`. An address that sends more than about one request per 2 seconds on average, or more than 16 in a burst, has up to 75% of the excess dropped; one response in four or so still goes out, so well-behaved clients behind a shared address (carrier-grade NAT, an office) keep working, and clients that start with a burst (`iburst`) are not affected. Dropped requests are counted as **dropped** on the *NTP requests served* card. This reduces traffic from abusive or misconfigured clients; it is not DDoS protection. To tune it, edit `config/chrony.conf` (`interval` is a power of 2 in seconds, so `3` is the chrony default of one per 8 s; `burst` is 1 to 255; `leak` is 1 to 4) or remove the line to turn it off. The number of addresses chrony can track at once is set by `clientloglimit`, which the bundled config leaves at chrony's default.

**Stable device name.** USB serial devices can renumber after a reboot. If that happens, map a stable path instead, e.g. `/dev/serial/by-id/usb-...` (see `ls /dev/serial/by-id/`), and set `GPS_DEVICE` to match.

## How it works

```
 GPS receiver ──USB──▶ gpsd ──SHM──▶ chronyd ──UDP 123──▶ your clients
                         │               │
                         └─ :2947 (JSON) │ chronyc -c (command socket)
                                  ▼      ▼
                               dashboard (:PORT) ──▶ browser
```

History is kept as one sample per 10 s for 24 hours (8,640 samples, roughly 350 KB). It is held in memory and appended to `history.jsonl` in `DATA_DIR` every 30 seconds and when the container stops. **Data older than 24 hours is removed automatically**: it is dropped from memory as soon as it expires, and the file is rewritten without it at startup and then whenever it holds expired samples (checked at most every 15 minutes), so the file never holds much more than 24 hours. Each time source's offsets (the per-source chart) are kept the same way in `source-history.jsonl`: one line per measurement rather than per poll, so far fewer lines than samples (with five sources, a GPS measured every 16 s and four internet or LAN servers, about 10,000 lines or 340 KB for the full 24 hours), with the same 24-hour limit and clean-up. The rewrite goes through a temporary file and is atomic, so a crash cannot corrupt it. Writes are batched to be gentle on SD cards. If the process is killed abruptly rather than stopped, up to the last 30 seconds of samples is lost. **Keep `./chrony-state` mounted at `/var/lib/chrony` (as in the compose file)**: that folder is what survives the container being recreated. If the data folder is not on a mounted volume, the log prints a warning at startup and the dashboard shows a notice under the chart.

`supervisor.py` starts gpsd, then chronyd, then the dashboard. The dashboard polls `chronyc -c` (tracking, sources, sourcestats, activity, serverstats) and reads gpsd's JSON stream directly, then serves a static page (an HTML file, `style.css` and `app.js`; the last two are served uncached so they always match the page) plus a small JSON API. It asks chronyc for numeric addresses (`-n`), so no reverse-DNS lookups happen on each poll, and looks up the configured hostnames (`-N`) only when a new source appears and once a minute.

**Compression.** Text responses (the page, `style.css`, `app.js`, the SVG icons and every JSON answer) are gzip-compressed whenever the browser says it accepts gzip, which every browser does. Measured in Chromium on the demo: the page, stylesheet and script go from 76 KB to 27 KB, the 24-hour per-source history from 75 KB to 22 KB, and the first 7 seconds of a page load (including the polling) from 145 KB to 49 KB, for under 3 ms of CPU on the largest payload. Images (PNG, ICO) and responses under 500 bytes are sent as they are, and a result that would come out larger is never sent. Compressed or not, text responses carry `Vary: Accept-Encoding`, and compressed ones `Content-Encoding: gzip`, so a reverse proxy in front will neither compress them again nor mix up the two versions. Only gzip is offered, because brotli is not in Python's standard library; a proxy can add brotli on top if you want it. This is safe with the policy and the headers above, and no response contains a secret (the password and the Telegram token are never sent to the browser), so there is nothing for compression-based attacks such as BREACH to recover. Nothing to configure.

### HTTP API

| Endpoint | Description |
|---|---|
| `GET /api/status` | The server's current time (`now`, unix seconds), current chrony and GPS data, errors and alert status (`alerts`: configured, monitoring, active alerts, last error; never the token or chat ID), and `served`: `{"1h": [requests, dropped, NTS-KE], "24h": ..., "7d": ..., "30d": ..., "forever": ..., "since": unix time}` |
| `GET /api/history?range=1h\|6h\|24h` | Offset history: `points` are `[time, mean_µs, min_µs, max_µs, freq_ppm]`, averaged into at most ~500 buckets of `bucket` seconds |
| `GET /api/request-rate?range=1h\|6h\|24h\|7d\|30d` | Requests per second over time (default `24h`): `points` are `[time, requests/s, dropped/s]` (time is the middle of the bucket; `bucket` is its length in seconds), `recent` is the average over the last `recent_s` seconds, and `alert` is `null` while the spike alert is off, else `{factor, min_rps, usual, threshold, baseline_s}` (`usual` and `threshold` are `null` while it is still learning) |
| `GET /api/source-history?range=1h\|6h\|24h` | Offset of each time source: `series` is a list of `{key, label, ip, state, current, points}`, where `points` are `[time, offset_µs]` (one per measurement, positive when the source is ahead of the clock; a series with more than ~600 points is averaged into buckets of `bucket` seconds), `label` is the display name, `state` is chrony's selection state for it (`*`, `+`, `-`, `x`, `~`, `?`) and `current` is false for a source chrony no longer lists. At most 12 sources |
| `POST /api/sources/name` | Body `{"key": "time.google.com", "name": "Big G"}`; empty name removes it. Use the `key` field of a source from `/api/status`. Same origin rules as above |
| `POST /api/events/clear` | Body `{}`; deletes the whole event log and records one "Event log cleared" entry. Returns `{cleared, rev}`. Same origin and password rules as the other changes |
| `POST /api/alerts/test` | Body `{}`; sends a test message to Telegram. Returns `{ok, error}`. Same origin rules as above, and limited to one per 5 s |
| `GET /healthz` | Returns `ok`, or `503` when chrony has not been read successfully for 30 s (5 × `POLL_SECONDS` if that is longer). Used by the Docker health check |

The API sends only what the dashboard itself reads, plus the fields listed above that are documented for other clients. A field nobody uses is removed rather than kept "just in case" (a test fails if one appears). If you build on the API and miss a field that older versions sent, such as `gps.speed`, `gps.epx`, `gps.epy`, `chrony.server.cmd_hits`, `alerts.last_sent` or `alerts.limits.spike_min_rps`, say so and it can come back with a README entry.

## Troubleshooting

**A "demo data" badge appears.** The backend is running with `DEMO=1`, which shows simulated data. Remove that variable to see real data. Demo mode is never enabled automatically.

**A red error banner appears and the cards are empty.** The backend couldn't get data from chrony. The banner shows the reason, for example `chronyc not found on PATH` (chrony isn't installed) or chronyc's own message such as `Cannot talk to daemon` (chronyd isn't running yet or crashed). Check `docker logs homelab-ntp` for chronyd errors, and verify chrony is present with `docker exec homelab-ntp which chronyc`.

**A red banner appears, the cards are dimmed and the status says "Stale data".** The dashboard is showing the last good numbers, but they are no longer current. The banner says why and for how long, for example `chronyc tracking failed: 506 Cannot talk to daemon (failing for 40s) · showing data from 40s ago`. If it reads `Can't reach the dashboard backend`, your browser can't reach the dashboard process itself (container stopped, wrong port, network). Backend errors are also written to `docker logs homelab-ntp`, once when they start and once when they recover.

**The GPS card shows a "stale" tag and a `gpsd` line.** gpsd stopped sending updates or the connection dropped; the line shows the reason. The values below it are the last ones received.

**Sources show as `unresolved`.** Chrony couldn't resolve the hostname of one or more `server` or `pool` entries, so it isn't polling them yet. It retries on its own, so wait a minute after startup. If the count stays above 0, test DNS from inside the container (`docker exec homelab-ntp nslookup time.cloudflare.com`), and check that the container can reach your DNS server. Note that a `pool` directive that resolves to fewer addresses than `maxsources` also leaves some slots unfilled; that is not an error.

**The chart says "Collecting samples…".** Fewer than two history points exist for the selected range, which is normal for the first 20 seconds or so after a fresh start. If it persists with a working backend, check that `docker logs homelab-ntp` shows `history: loaded N samples`, and that `DATA_DIR` is writable.

**The per-source chart says "Collecting samples…" or has fewer lines than the table.** A source only gets a point when chrony measures it, which for internet servers can be a minute or more apart (and up to about 17 minutes once chrony has settled), so a fresh start needs a few minutes before a line appears. A source that has never answered (reach 0) has nothing to draw. A source chrony stopped using keeps its dashed line until its points age out after 24 hours.

**History disappears when the container is recreated.** `history.jsonl` lives in the `./chrony-state` volume; make sure that volume is mapped to `/var/lib/chrony` in your compose file. The dashboard shows a "History is saved inside the container…" notice under the chart when it detects that no volume is mounted there. (If `/var/lib/chrony` is not writable, the app falls back to another folder inside the container, which is exactly that situation: fix the permissions of the mounted folder.)

**A yellow warning banner appears.** chronyc returned output the dashboard couldn't fully understand, for example a row with the wrong number of columns. Essential data (tracking, sources) failing stops the update and shows a red error; problems with optional data (server stats, source stats) or with single rows are skipped and listed in the yellow banner, and everything else keeps working. The message names the command and column. When reporting a problem, include it along with the chrony version printed at the top of `docker logs homelab-ntp`.

**I only see GPS satellites (no GLONASS, BeiDou or Galileo).** Those systems have satellites in orbit too, and the dashboard shows every system gpsd reports, each in its own color. If none appear, gpsd is only being told about GPS, so the cause is the receiver, not the dashboard. To check:

1. Look at the **Receiver** row in the GPS card. It shows the chip generation gpsd detected, for example `u-blox · HW 00070000`.
2. See exactly what gpsd receives (this prints the receiver and a satellite count per system):

```bash
docker exec -i homelab-ntp python3 - <<'EOF'
import collections, json, socket
s = socket.create_connection(("127.0.0.1", 2947), timeout=30); s.sendall(b'?WATCH={"enable":true,"json":true};\n')
names = {0: "GPS", 1: "SBAS", 2: "Galileo", 3: "BeiDou", 5: "QZSS", 6: "GLONASS", 7: "NavIC"}
for line in s.makefile():
    m = json.loads(line)
    if m.get("class") == "DEVICES": print("Receiver:", [(d.get("driver"), d.get("subtype")) for d in m["devices"]])
    if m.get("class") == "SKY" and m.get("satellites"):
        print("Satellites by system:", dict(collections.Counter(names.get(x.get("gnssid"), x.get("gnssid")) for x in m["satellites"]))); break
EOF
```

If that also shows only GPS (and SBAS or QZSS), the receiver is not sending other systems. The usual reasons:

- **It is set to GPS only.** Many cheap USB GPS dongles ship that way, even when the chip could do more.
- **The chip cannot track them.** As a rule, u-blox 7 generation chips (hardware code starting `0007`) track GPS and GLONASS but not BeiDou or Galileo, while the M8 generation (`0008`) can track several systems, usually only two or three at once, so enabling one may mean disabling another. Check your module's datasheet; receivers from other makers need their own vendor tool.

For a u-blox receiver you can change this with `ubxtool` from gpsd's client tools (the `gpsd-clients` package; it must be able to reach gpsd on port 2947, which only listens inside the container unless you set `GPSD_LISTEN_ALL=1`). Per gpsd's `ubxtool` manual: `ubxtool -p CFG-GNSS` lists which systems are enabled, `ubxtool -e GLONASS` (or `BEIDOU`, `GALILEO`) enables one, and `ubxtool -p SAVE` makes the change permanent; some firmware needs the protocol version passed with `-P`. I have not run these against a receiver here, and they reconfigure the module itself, so read the manual for your chip first. New systems take a few minutes to appear after a change.

Note that for keeping time, GPS alone is enough. Extra systems mainly help when part of the sky is blocked.

**GPS shows "offline" or "waiting for gpsd".** Check that the device is passed through and the right path is used (`docker exec homelab-ntp ls -l /dev/ttyACM0`), and look for gpsd errors in the logs.

**The `GPS` source is unreachable or never selected.** gpsd needs a fix before chrony can use it; give it a few minutes with a clear sky view. Without a PPS signal, GPS-over-serial time is only accurate to roughly tens of milliseconds, so chrony may prefer the network sources for precision.

**Network sources show `pending` or `no response` while GPS is selected.** In chrony, the `?` state covers both startup (fewer than 3 samples collected) and lost connectivity. The dashboard tells them apart using the Reach column. `pending` (reach above 0) is normal for the first minute or two after start, and also if replies keep failing chrony's quality checks. `no response` (reach 0) means no replies are arriving at all: check DNS and outbound UDP 123 from the container, for example:

```bash
docker exec homelab-ntp chronyc sources -v
docker exec homelab-ntp chronyc ntpdata
docker exec homelab-ntp nslookup time.cloudflare.com
```

**Sources show IP addresses instead of names.** The automatic names need chrony 4.0 or newer (the container's chrony is). If the container runs an older chrony, or `chronyc -N` is denied, the dashboard falls back to IPs without any error; use ✏️ to name sources yourself. A source you configured by IP address in `chrony.conf` has no hostname to show, and a hostname the dashboard doesn't recognise is shown as is: rename it with ✏️ if you want a friendlier label.

**Several sources are all called "NTP Pool".** They are separate servers handed out by the pool, each with its own IP address; hover to see which is which, or rename them individually with ✏️.

**The pill says "alerts off".** `TELEGRAM_BOT_TOKEN` or `TELEGRAM_CHAT_ID` is empty or missing in the container: check with `docker exec homelab-ntp env | grep -c TELEGRAM`, and recreate the container after editing compose (`docker compose up -d`).

**The test message fails.** The pill shows Telegram's reason. `401` or `404`: wrong or revoked token. `400 chat not found`: wrong chat ID, or you never pressed Start on the bot (or the bot is not in the group). `403`: you blocked the bot or it was removed. `cannot reach Telegram`: the container has no internet or DNS access.

**A real problem produced no message.** Check, in order: the pill is 🔔 (not 🔕); the startup grace period has passed (hover the pill); the problem lasted longer than `ALERT_AFTER`; for GPS alerts, that the container sees a GPS device (otherwise `ALERT_GPS=auto` disables them; use `ALERT_GPS=on`); for the offset and satellite alerts, that `ALERT_OFFSET_MS` / `ALERT_MIN_SATS` is set (or the rule is listed in `ALERT_ON`), that the log has no "is not in ALERT_ON" note, and, for satellites, that the receiver has a fix (with none, **GPS fix lost** is the alert you get); and the pill does not show ⚠ (delivery failing).

**All my clients seem to come from one address.** With published ports (bridge networking), Docker's NAT can hide the real client addresses from chrony. That matters for the rate limit (`ratelimit` counts requests per client address, so everyone behind one address is limited as one) and for `allow`/`deny`. The dashboard does not list clients, but you can look at what chrony sees with `docker exec homelab-ntp chronyc clients`. Use `network_mode: host` instead of `ports:` if chrony needs the real addresses, and remember the dashboard is then on whatever `PORT` is set.

**Container shows `unhealthy`.** The health check requests `/healthz` on `PORT`. Make sure `PORT` matches the port the dashboard actually listens on. A `503` means the dashboard is running but cannot read chrony; the error is shown on the dashboard and in the container log.

## Security notes

- The dashboard has **no login**: anyone who can reach it can read everything on it, such as the GPS position and the state of your time sources. It does not show the addresses of your NTP clients (it does not ask chrony for its client list). Changes (renaming sources, clearing events, the Telegram test) can be protected with `EDIT_PASSWORD`, which is rate limited per client address (see "Password for changes"); without it, anyone who can reach the dashboard can make those changes. Keep it on a trusted LAN or put it behind a reverse proxy with auth.
- **CSRF protection:** the source rename, clear-events and test-alert endpoints reject requests that aren't `application/json`, that carry a cross-site `Sec-Fetch-Site`, or whose `Origin` doesn't match the dashboard's own host (or `ALLOWED_ORIGINS`). This stops other websites from changing your settings through your browser. Scripts without an `Origin` header (e.g. `curl -H 'Content-Type: application/json' ...`) still work. It does not replace authentication, and it can't stop DNS-rebinding attacks.
- **Browser security headers.** Every response carries `X-Content-Type-Options: nosniff` and `Referrer-Policy: no-referrer`. The page also carries a strict **Content-Security-Policy**: everything must come from the dashboard itself (`default-src 'self'`), scripts are `app.js` plus the page's one small inline theme script (allowed by its SHA-256 hash, computed from `index.html` when it is served, so it cannot go out of date), nothing is ever evaluated (no `eval`, no inline event handlers, no `javascript:` links), `<style>` elements are not allowed (`style.css` is), and the page may talk only to its own server. The one relaxation is **inline `style=""` attributes** (`style-src-attr 'unsafe-inline'`), which the dashboard uses for chart colours and bar heights; browsers older than about 2022 (Firefox before 105, Safari before 15.4) ignore that directive and would show those few things unstyled. A policy violation can only be seen in a browser, so the tests guard the page against constructs it would block. There is no `Strict-Transport-Security` header, because the dashboard speaks plain HTTP: add it at your reverse proxy if you serve it over HTTPS. If a proxy adds its own CSP, the browser applies both.
- **Framing.** By default only the dashboard itself may show the dashboard in a frame (`frame-ancestors 'self'`, plus `X-Frame-Options: SAMEORIGIN` for old browsers), which stops other websites from putting it in an invisible frame to trick a click. Dashboards such as Home Assistant (`panel_iframe`) or Homepage embed it from a different origin, and that needs `ALLOWED_FRAME_ANCESTORS` (below): a space- or comma-separated list of `self`, `none`, `*` or origins like `https://ha.example.lan:8123`. `X-Frame-Options` is left out whenever the list is more than plain `self` or `none`, because it cannot express a list. A value with any mistake in it is ignored as a whole (the log says which word) and the default applies, so a typo can never leave a stray `*` behind.
- The default `chrony.conf` has `allow 0.0.0.0/0` and `allow ::/0`, so the NTP server answers anyone who can reach UDP 123 over IPv4 or IPv6. Tighten them to your LAN (for example `allow 192.168.0.0/16` and your IPv6 prefix) if the host is internet-facing. Whether IPv6 clients can actually reach the container depends on your Docker setup (the container needs IPv6 networking, or host networking); the `allow` line only permits them once they arrive.
- gpsd is bound to localhost unless you set `GPSD_LISTEN_ALL=1`.
- The Telegram bot token is read from the environment or a file, is never sent to the browser or returned by the API, and is masked if it ever appears in an error message or log. Anyone who can reach the dashboard can trigger a test message (at most one per 5 seconds), but cannot read or change the token.

## Version

The footer shows which version is running, for example `v1.4.0`. It comes from the git tag: the release workflow (`.github/workflows/build.yml`, which runs when you push a tag) hands the tag, the commit and the repository name to the image as the build arguments `APP_VERSION`, `GIT_SHA` and `GIT_REPO`, and the Dockerfile turns them into environment variables of the same names. The footer links to that release's page on GitHub; the version is also in `/api/status` (`version`) and on the first line of `docker logs homelab-ntp`.

- **Tag builds** show the tag exactly as you pushed it (`v1.4.0` stays `v1.4.0`), with the short commit next to it.
- **Manual workflow runs** (the *Run workflow* button) are not tagged, so they show `dev-<short commit>`, linked to that commit.
- **Local builds** (`docker build .` with no build arguments) show `dev`, with no link. To fake a release locally: `docker build --build-arg APP_VERSION=v1.4.0 --build-arg GIT_SHA=$(git rev-parse HEAD) --build-arg GIT_REPO=you/homelab-ntp -t homelab-ntp .`
- The values are checked before they reach the page (letters, digits and `. _ + -` only, at most 64 characters); anything else falls back to `dev`.
- The same tag also becomes the image's OCI labels (`docker inspect`), via the workflow's `labels:` setting.
- Remember that the workflow's image tags use semver, so push tags like `v1.4.0` or `1.4.0`.

## Development

Run the UI with fake data, no chrony, gpsd or GPS needed:

```bash
DEMO=1 PORT=8080 python3 supervisor.py     # or: DEMO=1 python3 app.py
```

Run the parser tests (stdlib only, no chrony needed):

```bash
python3 -m unittest discover -s tests -v
```

CI runs these tests and `pyflakes` on every branch push, tag push and pull request. The image is only built and published after they pass, for tags and manual runs.

Layout:

```
app.py           the application: settings, shared state, the poller, alert wiring, the data behind the charts, startup
chrony.py        talks to chronyd: runs `chronyc`, parses its CSV output (knows nothing about the application)
gpsd.py          reads GPS data from gpsd and turns it into the dashboard's GPS snapshot (knows nothing about the application)
httpapi.py       the HTTP interface: JSON API, the page and static files (knows nothing about the application's internals)
demodata.py      fake chrony, gpsd, history, request counts and events for demo mode (DEMO=1)
supervisor.py    init: runs and restarts gpsd / chronyd / dashboard
alerts.py        Telegram alerts: conditions, diagnostic details, debounce state machine, delivery
events.py        Persistent event log behind the Events panel
served.py        Persistent NTP request counts behind the 1h/24h/7d/30d/Forever selector
sourcehistory.py per-source offset history behind the Offset by time source chart (the request rate chart reads the counter in served.py)
sourcenames.py   friendly source names: provider catalog, name matching, display rules
static/index.html  the page's markup, plus a 3-line inline script that applies the saved theme before first paint
static/style.css   the page's styles: light and dark theme as CSS variables, responsive rules
static/app.js      the dashboard's JavaScript (no build step, no libraries)
static/*.svg|ico|png  icon, favicon (SVG + ICO), Apple touch icon
tests/           unit tests (chrony parsing, poller, history, per-source history, alerts, HTTP API, source names)
config/chrony.conf default chrony config baked into the image
Dockerfile, docker-compose.yml
```

**How the Python modules fit together.** `app.py` is the only module that holds settings and shared state. `chrony.py`, `demodata.py` and `gpsd.py` import nothing from it. `httpapi.py` does not import it either: `app.py` binds the handler to itself (`H = httpapi.make_handler(sys.modules[__name__])`), and the handler looks up state, stores and settings on that object when a request arrives, so tests can patch `app.SOMETHING` and the handler sees it. Anything new that needs an application setting belongs in `app.py`, passed to the other modules as an argument or through that binding. Every module must also be listed on the Dockerfile's `COPY` line; a test checks that.

**Base image.** The image is built on Alpine Linux 3.25 (`FROM alpine:3.25` in the Dockerfile), with `python3`, `chrony` and `gpsd` from Alpine's repositories (chrony 4.9 and gpsd 3.27 at the time of the upgrade); Python is used for the standard library only, so there is nothing to `pip install`. Alpine 3.25 fetches packages from `cdn.alpinelinux.org`, so if you build behind a firewall or proxy with an allow-list of domains, add that name. When a newer Alpine release comes out, change the version in the `FROM` line, run the tests (`python3 -m unittest discover -s tests`), and build the image once locally before tagging a release.

## License

[MIT](LICENSE) © 2026 Ameer Dawood
