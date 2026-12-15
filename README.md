<p align="center">
  <img src="docs/images/logo.png" alt="CouchElephant" width="520">
</p>

<h1 align="center">CouchElephant</h1>
<p align="center"><b>A CouchElephant never forgets.</b></p>

CouchElephant is a free, open source DVR server. It records live TV from an
antenna tuner (HDHomeRun, or an emulator such as Threadfin or Dispatcharr) or
an IPTV playlist (M3U). It reads the guide, follows your teams and shows, picks
the live broadcast rather than the repeat, and plays recordings in its own web
pages, even while they are still recording.

**Plex is not required.** CouchElephant runs on its own, with its own guide,
its own recorder and its own library. If you already use Plex's DVR, you can
connect it instead: CouchElephant then fixes Plex's choice of airing and can
hand finished recordings to your Plex library. Both ways are the same free
server.

- **Free and complete.** The server is MIT licensed. Every feature works from
  its own web pages. Nothing on the server is locked or paid.
- **Bring your own guide.** An XMLTV file or link, or your Plex DVR's guide.
  Schedules Direct support (with your own Schedules Direct account) is built
  and stays switched off until Schedules Direct approves CouchElephant.
- **Bring your own tuners.** HDHomeRun boxes and emulators, and M3U playlists,
  as many of each as you like. CouchElephant ships no channel lists and no
  stream links.
- **Optional apps.** Apple TV, iPhone and iPad apps are separate, optional
  viewers of the server you run. The server never needs them. On Apple TV
  and iPad, multiview plays up to 9 live channels at once (up to 4 on older
  Apple TVs and iPads), each on its own tuner, with the sound on the one in
  focus.

Latest version and downloads: [releases](https://github.com/beamflash/couchelephant/releases/latest).
Setup guides and help: the [CouchElephant wiki](https://couchelephant.app/wiki/).
Community and support: [CouchElephant Discord](https://discord.gg/BYN5ymSXc7).

---

## What it does

- **Always take the live broadcast**, for every game a team plays, without you
  looking at the guide. Follow any of about 1,300 pro and college teams.
- **Record by conditions rather than by name.** A smart filter is a nested
  tree: "comedy or sci-fi, not rated TV-MA, first shown after 2015, in HD".
- **Limit a rule to several networks or channels**, such as "only ABC, CBS and
  FOX".
- **Follow something the guide has not heard of yet.** Guides reach about two
  weeks ahead, because no broadcaster has decided further out. So a series
  announced for next spring, or the rest of your team's season, has no row to
  match. CouchElephant holds the intention instead. It shows what it is
  waiting for, and the moment the guide carries a real airing it becomes an
  ordinary recording. Nothing outside the guide ever books anything, because
  only the guide knows the channel.
- **Record from several tuners at once**: antenna boxes and playlist channels
  side by side in one guide. A game on two channels is booked once.
- **Watch live and play recordings** in the browser, from the start, while
  they still record. Skip ads in a finished recording.
- **Local and opt-in anonymous commercial fingerprints.** Learns non-invertible audio
  fingerprints from verified commercial breaks on your standalone or
  Plex-optional server to sharpen standard ad skipping, save AI tokens, and
  optionally share zero-PII signatures (off by default).
- **Optional AI-assisted commercial detection (Beta).** Off by default behind
  the advanced toggle in Settings. Connect an API service (Anthropic, OpenAI,
  Google Gemini, or OpenAI-compatible / Ollama) or a local CLI tool to snap ad
  break edges on finished or live recordings, with automatic fallback to
  standard detection.
- **Play Plex DVR recordings too (optional).** If you connect Plex and let
  Plex make the recordings, CouchElephant lists and plays them in its web pages
  and apps (even while Plex is still recording, from a temporary read-only
  copy), matches edits by sound when Plex finishes, and syncs watch positions
  both ways without ever writing to Plex's folders.
- **Keep or tidy recordings** with keep rules per pass: all, the newest N, or
  some days after you watch them.
- **Keep your decisions somewhere else.** Export them to a file, back them up
  on a schedule, or keep a live two-way copy in PostgreSQL, MySQL or another
  SQLite file.
- **Say it somewhere you will actually see it.** Notifications go out to Discord,
  Telegram, Notifiarr or a relay on your own network, and you choose which
  events reach which channel.

## If you use Plex's DVR

Connecting Plex is optional. If you do, CouchElephant also fixes a Plex bug.

Plex's guide already flags the live airing as a premiere. Plex ignores that
flag and breaks the tie on the lowest channel number. This is a
[known bug](https://forums.plex.tv/t/dvr-scheduling-wrong-airing-of-mlb-baseball-games/910902),
reported in March 2025 and still open.

CouchElephant reads the flag, chooses the airing, and creates a one-shot
recording pinned with `lineupChannel` and `startTimeslot`, so Plex has nothing
left to choose. Every decision it makes, including the ones it declines, is
written down and shown to you. A Plex rule takes one channel or none, and no
conditions, so CouchElephant keeps those rules itself and books each airing
as it comes.

It also tells you when Plex stops keeping its own guide up to date. When that
happens nothing breaks: passes keep running, and the guide gets a day shorter
every day until what you wanted is past the end of it. CouchElephant checks
every sync and badges the sync button instead.

A Plex house can also add an XMLTV guide or a playlist. Plex channels stay
with Plex.

## What it looks like

### Home

Where CouchElephant DVR shows what it is recording right now, what it recorded
lately, and what is on now. A recording plays from its start while it is still
being made.

![Home](docs/images/home.png)

### The guide

A real two-axis guide. Channels down, time across, both loading more as you
reach the edge. Teal means CouchElephant scheduled it. In a Plex house,
blue-gray means Plex did.

| Dark | Light |
| --- | --- |
| ![Guide, dark](docs/images/guide-dark.png) | ![Guide, light](docs/images/guide-light.png) |

### Choosing what to record

Press record and you get CouchElephant's options. In a Plex house you also get
Plex's own options, read from Plex rather than copied here. Each row is marked
with whose feature it is, and a bar across the top says which of the two will
end up owning the recording.

![Record options](docs/images/record-options.png)

Opening a program shows every airing of it, which one is live, and why it is
being recorded if it already is.

![Program panel](docs/images/program-panel.png)

### The schedule

What will actually record. In a Plex house that includes Plex's own grab
list. Two views over the same data, and every entry says who booked it and
why.

It reads outward from now. What is still to come comes first, soonest at the
top. What already aired follows, most recent first.

| Agenda | Calendar |
| --- | --- |
| ![Agenda](docs/images/schedule-agenda.png) | ![Calendar](docs/images/schedule-calendar.png) |

### Passes

A pass keeps matching new airings on its own. Open one to see what it will
record next and why it chose that broadcast. In a Plex house, Plex's own rules
are listed here too, in the other color.

![Passes](docs/images/passes.png)

### Waiting for the guide

A pass can follow something the guide has not reached. Those show as plans
rather than bookings, with the date at exactly the precision the source gave
it: a kickoff if the league published one, only a month if that is all anyone
has announced. None of them are booked. Each becomes a real recording the
moment the guide carries an airing for it, and if the guide runs past
the date with no match, you are told which one.

Follow a team and this fills with its whole published season, seventeen games
for an NFL side, months before any broadcaster is named. No key is needed. The
card opens showing the next three and expands on request, and the calendar
draws all of them: a dated fixture in its own day, and anything known only to a
month in a band under the grid, because a calendar cell is a day and a month is
not.

A game the guide carries without naming it is booked anyway. Broadcasters
often list a regional game as a bare "NFL Football" until the week of the
game. When the league's schedule puts your team's kickoff in exactly that
slot, CouchElephant books the slot as a stand-in. The schedule shows the
matchup, the guide's generic name under it, and an info icon that explains the
difference. When the guide names the game, the recording moves onto the named
listing, so the recording gets the real title too.

### Adding a schedule

Follow a team, a program, or a set of conditions. In a Plex house, a team or
a program with no source limit becomes an ordinary Plex rule.

![Add a schedule](docs/images/add-schedule.png)

### Smart filters

A nested tree: every group matches all, any or none of what it holds, and
groups nest as deep as you like. It counts what it would record, and shows the
first matches, before you create it.

![Smart filter](docs/images/smart-filter.png)

Padding and keep rules are on every pass. In a Plex house, Plex's own settings
are there too, with Plex's own explanation of each one a hover away.

### When the guide is the problem

A pass can only record what the guide carries, so CouchElephant checks that
the guide keeps moving. In a Plex house it checks that Plex is doing its own
job. Every sync it asks Plex how often it intends to
refresh the guide, when it last did, and how far ahead the guide now reaches.
A problem badges the sync button, because a guide that has stopped moving is a
sync problem. A notice says what is wrong and what to do, clears itself when
the condition clears, and cannot be dismissed.

### Telling you about it

A notice on a page nobody has open is a notice nobody reads. So the same checks
send.

Add as many notifications as you like. Each one is named, and each carries its
own list of events, so faults can go to one channel and recordings to another.

- **Discord needs no bot.** A webhook URL from your own channel settings is the
  whole integration.
- **Telegram needs a token but no running bot.** One outgoing message at a time.
  It finds your chat id for you rather than making you hunt for a number.
- **Notifiarr**, if you already run it. One bot in one channel, and everything
  you own arrives through it instead of through a webhook set up per
  application.
- **A JSON webhook**, for your own script, relay, Home Assistant or n8n. It
  names no channel: it is handed the severity and decides for itself, so a
  fault lands in the channel you watch while a recording that started lands in
  the one you read later. It gets one POST per message, with an optional bearer
  token:

  ```json
  {"source": "couchelephant", "severity": "bad", "title": "Plex has not refreshed its guide", "body": "Plex last refreshed 5 days ago.", "event": "epg_stale", "sent_at": "2026-11-20T15:04:05Z"}
  ```

  Severity is `ok`, `warn` or `bad`. Any 2xx answer counts as delivered,
  unless the reply is JSON with `"ok": false`.

A fault reports its whole life: once when it opens, a reminder on the interval
you pick while it stays open, and once when it clears. A one-off event, like a
pass booking something, is said exactly once. A notification added today is not sent
a backlog of what is already open.

![Notifications](docs/images/settings-notifications.png)

### Settings

Sections down the left, sub-tabs inside each, and a search that reads all of
them.

A **Channel sources** section holds your guide data and IPTV playlists. Its
**Program info** tab looks past the end of the guide.
TVmaze covers announced series and needs no key and no account, so that works
out of the box. Two optional free keys widen it: TheSportsDB for a team's
published season, and TMDB for films. Neither is required, and you are only
told about one if it would add something to what you already follow.

| Plex | Remote access | Channels |
| --- | --- | --- |
| ![Settings, Plex](docs/images/settings-plex.png) | ![Settings, accounts](docs/images/settings-accounts.png) | ![Settings, artwork](docs/images/settings-artwork.png) |

### Getting your decisions out, and back

Export them to a file, back them up on a schedule, or keep a live two-way copy
in another database.

| Export and import | Database copy |
| --- | --- |
| ![Export and import](docs/images/settings-data.png) | ![Database copy](docs/images/settings-backingstore.png) |

### First run

It asks whether you use Plex. With no Plex, it finds your tuners, takes a
playlist if you have one, and asks for a guide. With Plex, it signs in to
Plex. Either way it tests each step before saving and tells you what you can
leave for later.

![First run](docs/images/first-run.png)

### CouchElephant DVR settings

Settings, Recording, Recording says whether the recorder can run and, in a
Plex house, which DVR is the default for new recordings (**Default DVR**).

![CouchElephant DVR settings](docs/images/settings-recorder.png)

### On a phone

| Guide | Recordings |
| --- | --- |
| ![Mobile guide](docs/images/mobile-guide.png) | ![Mobile recordings](docs/images/mobile-recordings.png) |

## Getting started

You need a tuner (an HDHomeRun, an emulator such as Threadfin or
Dispatcharr, or an M3U playlist) and a guide (an XMLTV file or link). Or, if
you already run Plex's DVR, just Plex. The easiest way in is the download
page at [couchelephant.app](https://couchelephant.app): one installer for
Windows, macOS and Linux. On Linux, one line does it:

```bash
curl -fsSL https://couchelephant.app/install.sh | sudo sh
```

The second way is Docker.

```bash
docker run -d --name couchelephant --restart unless-stopped \
  --network host \
  -v /opt/couchelephant/data:/data \
  -e TZ=UTC \
  ghcr.io/beamflash/couchelephant:latest
```

The same image is on Docker Hub as `datbird/couchelephant`, if you would
rather pull from there. There is a `docker-compose.yml` in the repository if
you would rather use that.

**On Unraid**, search for CouchElephant in **Apps**. The template fills in the
port and the appdata path for you.

**From source**, if you would rather build it yourself: clone the repository
and run `docker build -t couchelephant .`

Open `http://your-host:8710`. The Welcome page asks whether you use Plex.

- **No Plex:** CouchElephant finds HDHomeRun boxes on your network, or takes
  one by address. Add a playlist if you have one, then an XMLTV guide.
- **Plex:** sign in with Plex, or put in your server address and token. The
  address has to work from inside the container, so `127.0.0.1` only works if
  Plex runs in it too.

Host networking lets the apps and the server find each other, and lets the
server find your tuners. If you must use Docker's bridge network, use
`-p 8710:8710` instead, set this machine's address in **Settings, Devices and
remote access, Devices** (or `COUCHELEPHANT_ADDRESS`), and type that address in
the app. With no Plex, mount a folder for recordings
too (see [docs/INSTALL.md](docs/INSTALL.md)).

**In a Plex house, preview mode is on for a new install.** Rules work out
which airing they would choose and show it, but nothing is written to your
Plex DVR. Turn it off under **Settings, Recording, Plex** once the choices look
right. With no Plex there is nothing to preview against, so it is off.

**Nobody is asked to sign in** on a new install, which suits a box on your own
network. Turn on local accounts or Cloudflare Access under **Settings,
Devices and remote access, Remote access** before this is reachable from anywhere else.

Full instructions are in [docs/INSTALL.md](docs/INSTALL.md).

## Tests

```bash
./scripts/test.sh
```

More than 2,600 checks: the airing choice, the pin, the smart filter compiler, the
three-way merge behind the database copy, the Plex client and the three notification
services against fake servers that reproduce the real ones' quirks, every
endpoint, and a browser suite that drives the guide, the record panel, the
recordings page, the smart filter builder, backup and restore, settings, the
phone layout and first run. It refuses to start unless every path it would
write to is scratch, and no test may reach Plex, Discord, Telegram or
Notifiarr. See [docs/DEVELOPING.md](docs/DEVELOPING.md).

Every picture above is made by `scripts/test.sh --shots`, from an invented
guide in `tests/demo_guide.py`. None of them shows anybody's real television,
and they can be remade whenever the interface changes.

## Documentation

| | |
| --- | --- |
| [**Help and guides (the wiki)**](https://couchelephant.app/wiki/) | Setup, recording your teams, the apps, and fixes, in plain words |
| [Install and configure](docs/INSTALL.md) | Docker, volumes, environment, tuners, guides, and Plex if you use it |
| [How recording works](docs/RECORDING.md) | Choosing the airing, passes, source limits, who owns a rule |
| [Architecture](docs/ARCHITECTURE.md) | Modules, the database, the sync loop |
| [HTTP API](docs/API.md) | Every endpoint |
| [Accounts](docs/AUTH.md) | Off, local, or Cloudflare Access |
| [Your data](docs/DATA.md) | Export and import, scheduled backups, and a two-way database copy |
| [Developing](docs/DEVELOPING.md) | Running it locally, the test suite, the deploy script |
| [Releasing](docs/RELEASING.md) | Tagging a version, the published image, Unraid Community Applications |
| [Plex API notes](docs/PLEX-NOTES.md) | For Plex houses: what Plex really returns, and the traps in it |

## License

MIT. See [LICENSE](LICENSE). Third-party notices are in
[THIRD_PARTY.md](THIRD_PARTY.md).
