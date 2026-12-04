# Plex API notes

What a Plex Media Server really returns, as opposed to what the documentation
says. Every item here cost a debugging round, so it is written down. It matters
only to a house that connects Plex; CouchElephant runs without Plex.

## Paths

The EPG provider is addressed as `tv.plex.providers.epg.cloud:<dvrKey>`, and
the key comes from `/livetv/dvrs`. It is per server and per DVR, so it is
discovered rather than configured.

Sections have types. Shows and Sports are type 4, Movies is type 1. **Querying
a section with the wrong type returns an empty list rather than an error**,
which is how sixteen channels once came to look blank.

## A bulk listing does not carry teams

`/{provider}/sections/{n}/all` returns `Genre` but **not** `Team`. Team tags
exist only on the per-program metadata at
`/{provider}/metadata/{ratingKey}`. Sports programs have to be enriched one
at a time.

Team tags are structured, with stable ids: `{"id": 236, "tag": "Kansas City
Chiefs"}`. `/{provider}/sections/{sports}/team` lists them all and
`?team=<id>` filters. Never string-match a team name.

## The premiere flag

Each `Media` entry on an airing carries `premiere: "1"` for the live broadcast.
The repeat carries no flag. Plex has this information and ignores it when
scheduling.

## Creating a recording

`POST /media/subscriptions?<parameters>` where `parameters` comes verbatim from
the template at `/media/subscriptions/template?guid=<guid>`, **plus**
`targetLibrarySectionID` and `type`. The template parameters alone are a 400.

`prefs[key]=value` appends any setting. `prefs[oneShot]=1` with
`prefs[lineupChannel]` and `prefs[startTimeslot]` pins a recording to one
broadcast.

### The guid is not the ratingKey

`ratingKey` is stored percent-encoded: `plex%3A%2F%2Fepisode%2F...`. Pass that
to an HTTP client that encodes parameters itself and Plex receives it encoded
twice, and answers **400** to every template request. Unquote first.

### The create reply carries the new key

`{"MediaContainer": {"MediaSubscription": [{"key": "55", ...}]}}`. Read it from
there. Hunting for it afterwards in the scheduled list misses, because a
recording more than a day out is not listed there.

### A create can succeed and then be discarded

Plex answers 200, hands back a key, and then drops the subscription on its own,
for instance when the airing is a repeat and the rule is new-airings-only. Read
the subscription back before claiming anything was created.

## Reading recordings

`PUT /media/subscriptions/<key>?prefs%5B<name>%5D=<value>` changes settings on a
subscription that already exists, and it is a **partial update**: settings not
sent keep their values, the pin is untouched, and the scheduled recording
survives. Verified against a live server on 2026-09-13, where
`endOffsetMinutes` went 30, 31, 30 while `startTimeslot` and the grab did not
move. `POST` to that path is a 404, and so is `PUT` to `<key>/prefs`.

Whether the same call will move the **pin** onto a different broadcast is not
established, so a pin change is still a delete followed by a create.

`/media/subscriptions` lists rules. `/media/subscriptions/scheduled` lists
individual grab operations, which is the effective schedule.

`mediaIndex` on a grab operation says **which** airing was chosen, and it comes
back as a string on some payloads and an int on others. Coerce before using it
as an index.

A subscription's target program is on its body, under `Directory` for a
series rule and `Video` for a single event. The subscription's own `title` is
the template name, "All Episodes", which says nothing about what it follows.

Booleans are inconsistent. `oneShot` comes back as the string `'true'`, not
`'1'`.

## Settings on a template

`enumValues` packs the choices as `value:Label|value:Label`, and the labels are
URL encoded inside that string, so a time reads as `07%3A00 PM` until decoded.

Settings with an empty label are plumbing. Plex hides them in its own dialog
and so should you: `oneShot`, `remoteMedia`, `comskipEnabled`.

## Channels

The only network affiliation Plex exposes is the parenthetical in the channel
title on a guide airing: `41.1 KQGGDT (NBC)`. The tuner's own channel list,
at `/media/grabbers/devices/{id}/channels`, carries key, name, drm and hd, and
no network at all.

## DRM

ATSC 3.0 channels can be flagged DRM. Those airings cannot be recorded by
anyone, so they are excluded from every choice rather than attempted and
failed.

## A server that has just started answers 503

For well over a minute after it starts, Plex answers every request with

> `{"code":503,"title":"Maintenance","status":"Plex Media Server is currently
> running startup maintenance tasks."}`

It is listening the whole time: this is the server saying "not yet" rather than
a server that is down. Measured on 2026-09-14, ninety seconds after a reboot of
the host, on 1.43.4.

So a restart shows two faces in order. First nothing is listening, which is a
connection error. Then the 503 above. `plex.is_starting` names both, and
`sync.full_sync` waits rather than reporting a failure, because a Plex update
and a host reboot are ordinary events and neither is worth an alert.

The title is the evidence, not the status. A 503 from a reverse proxy in front
of Plex is a real fault and still has to be reported.

## Probing a live Plex DVR (`scripts/plex_probe.py`)

`scripts/plex_probe.py` watches a real Plex DVR recording read-only (`GET`
requests plus `os.stat` and `ffprobe` on `.grab` and the final file; the token
is read from an environment variable and never written to the log) and writes
JSON lines plus a `--summary` report. It never writes, renames, moves, or
deletes anything in a Plex folder.

Until the probe runs against a real live recording on hardware, the Mode 1 code
in `app/plexrec/` uses these provisional defaults (each verified against
synthetic samples and `tests/fake_plex_dvr.py`):

| Fact | Provisional default in use |
| --- | --- |
| DVR library item check (`is_dvr_item`) | First `Media.container` is `mpegts` and `Part.file` ends in `.ts` |
| Commercial removal setting (`removal_on`) | DVR `comskipEnabled` setting read as true |
| Subscription padding fields | `startOffsetMinutes` and `endOffsetMinutes` from the subscription's `Setting` list |
| `.grab` file and folder names | Any `.ts` or MPEG-TS file under `.grab` at any depth that grew in the last 60 s; no naming convention assumed |
| Grab `status` timing | `scheduled`, `inprogress`, `complete`; disappearing or going to `error` before `ends_at` is treated as canceled |
| `Part.file` while in progress | Used when present on `/media/subscriptions/scheduled`, otherwise `.grab` discovery scores by start time, MPEG-TS program/provider and byte rate |
| Move and late commercial removal | Follower reads by byte offset (surviving both rename and copy-then-delete); final file must stay unchanged for 120 s and is re-checked for 24 h |
