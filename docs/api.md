# HTTP API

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

The API sends only what the dashboard itself reads, plus the fields listed above that are documented for other clients. A field nobody uses is removed rather than kept "just in case" (a test fails if one appears). If you build on the API and miss a field that older versions sent, such as `gps.speed`, `gps.epx`, `gps.epy`, `chrony.server.cmd_hits`, `alerts.last_sent` or `alerts.limits.spike_min_rps`, say so and it can come back with an entry here.
