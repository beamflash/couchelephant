<p align="center">
  <img src="docs/images/logo.png" alt="CouchElephant" width="520">
</p>

<h1 align="center">CouchElephant</h1>
<p align="center"><b>A CouchElephant never forgets.</b></p>

CouchElephant is a free, open source DVR server. It records live TV from an
antenna tuner (HDHomeRun, or an emulator such as Threadfin or Dispatcharr) or
an IPTV playlist (M3U). It reads the guide, follows your teams and shows, picks
the live broadcast rather than the repeat, and plays recordings in its own web
pages, even while they are still recording. HDHomeRun owners get SiliconDust's free
guide with one press.

**Plex is not required.** CouchElephant runs on its own, with its own guide,
its own recorder and its own library. If you already use Plex's DVR, you can
connect it instead: CouchElephant then fixes Plex's choice of airing and can
hand finished recordings to your Plex library. Both ways are the same free
server.

- **Free and complete.** The server is MIT licensed. Every feature works from
  its own web pages, and nothing on the server is locked or paid. The one extra
  in the apps today is multiview.
- **A guide with one press, or your own.** HDHomeRun owners get SiliconDust's free
  guide (2 days ahead). For more, use your own Schedules Direct account, an XMLTV
  file or link, or your Plex DVR's guide.
- **Bring your own tuners.** HDHomeRun boxes and emulators, and M3U playlists,
  as many of each as you like. CouchElephant ships no channel lists and no
  stream links.
- **Optional apps.** The iPhone, iPad and Apple TV apps are on the
  [App Store](https://apps.apple.com/app/id6835290009). They are free for 30
  days, then one purchase unlocks them for good. The server never needs them.
  Multiview plays up to 9 live channels at once on an Apple TV 4K (3rd
  generation) or newer, and up to 4 on older Apple TVs and on iPad. Android and
  Google TV apps are coming soon.

Latest version and downloads: [releases](https://github.com/beamflash/couchelephant/releases/latest).
Setup guides and help: the [CouchElephant wiki](https://couchelephant.app/wiki/).
Community and support: [CouchElephant Discord](https://discord.gg/BYN5ymSXc7).

---

## What it does

- **Records the live broadcast** of every game your teams play. Follow any of
  about 1,300 pro and college teams.
- **Records by conditions, not only by name.** A smart filter can say "comedy or
  sci-fi, not rated TV-MA, first shown after 2015, in HD".
- **Limits a rule to some channels**, or to networks such as "only ABC, CBS and
  FOX" when Plex gives the guide.
- **Waits for shows and games the guide does not list yet.** Most guides reach
  about two weeks ahead, the free HDHomeRun guide 2 days. CouchElephant shows what it is waiting for, and books it when
  the guide lists a real airing.
- **Records from several tuners at once.** Antenna and playlist channels share
  one guide. A game on two channels is booked once.
- **Plays live TV and recordings in the browser**, from the start, even while
  they still record.
- **Skips ads.** Press **Skip ad**, or turn on automatic skipping. CouchElephant
  finds the breaks itself and learns the sound of commercials it has seen
  before.
- **Can use an AI service to find ad breaks more exactly (Beta).** Off at first.
  It works with Anthropic, OpenAI, Google Gemini, OpenRouter, any
  OpenAI-compatible service such as Ollama, or a command line tool on the
  server.
- **Plays Plex DVR recordings too**, if you connect Plex, even while Plex is
  still recording. Watch positions sync both ways.
- **Keeps or deletes recordings by your rules**: all, the newest few, or some
  days after you watch them.
- **Backs up your rules and settings** to a file, on a schedule, or as a live
  copy in PostgreSQL, MySQL or SQLite.
- **Sends alerts** to Discord, Telegram, Notifiarr or your own webhook.

## If you use Plex's DVR

Connecting Plex is optional. If you do, CouchElephant also fixes a Plex bug.

Plex's guide marks the live airing as a premiere. Plex ignores that mark and
picks the lowest channel number, so it can record a repeat instead. This is a
[known bug](https://forums.plex.tv/t/dvr-scheduling-wrong-airing-of-mlb-baseball-games/910902),
reported in March 2025.

CouchElephant reads the mark, chooses the airing, and books that one airing in
Plex by channel and time, so Plex has nothing left to choose. It shows you every
choice it made and why. Plex rules cannot hold conditions, so CouchElephant
keeps those rules itself and books each airing as it comes.

It also tells you when Plex stops updating its guide.

You can add the HDHomeRun guide, an XMLTV guide or a playlist next to Plex. Plex channels stay with
Plex.

## What it looks like

### Home

Where CouchElephant DVR shows what it is recording right now, what it recorded
lately, and what is on now. A recording plays from its start while it is still
being made.

![Home](docs/images/home.png)

### The guide

Channels down, time across. Both load more as you reach the edge. Bright teal
means the program will record. Faded teal means it is a live broadcast.

| Dark | Light |
| --- | --- |
| ![Guide, dark](docs/images/guide-dark.png) | ![Guide, light](docs/images/guide-light.png) |

### Choosing what to record

Press **Record** to see the options. In a Plex house you also get Plex's own
options. Each option is marked with whose it is, and the bar at the top says
whether CouchElephant or Plex will make the recording.

![Record options](docs/images/record-options.png)

Opening a program shows every airing of it, which one is live, and why it is
being recorded if it already is.

![Program panel](docs/images/program-panel.png)

### The schedule

The **Schedules** page lists what will record, soonest first, and says who
booked each one and why. In a Plex house it includes Plex's own bookings. See it
as a list or a calendar. Finished recordings are on the **Recordings** page.

| Agenda | Calendar |
| --- | --- |
| ![Agenda](docs/images/schedule-agenda.png) | ![Calendar](docs/images/schedule-calendar.png) |

### Passes

A pass keeps matching new airings on its own. Open one to see what it will
record next and why it chose that broadcast. In a Plex house, Plex's own rules
are listed here too, in the other color.

![Passes](docs/images/passes.png)

### Waiting for the guide

A pass can follow something the guide does not list yet. It shows as a plan, not
a recording. The date is only as exact as the source gives it: a day, or only a
month. A plan becomes a recording when the guide lists the airing. If the date
passes with no match, CouchElephant tells you.

Follow a team and its whole published season shows as plans. No key is needed.

Stations often list a regional game only as "NFL Football" until the week of the
game. When the league's schedule puts your team in that slot, CouchElephant books
it as a stand-in and marks it with an info icon. When the guide names the game,
the recording takes the real title.

### Adding a schedule

Follow a team, a program, or a set of conditions. In a Plex house where
Plex makes the recording, a team or a program with no source limit becomes an
ordinary Plex rule.

![Add a schedule](docs/images/add-schedule.png)

### Smart filters

Each group matches all, any or none of what it holds, and groups can sit inside
groups. Before you create the filter, it shows how many programs match and lists
the first few.

![Smart filter](docs/images/smart-filter.png)

Padding and keep rules are on every pass. In a Plex house, Plex's own settings
are there too, with Plex's own explanation of each one a hover away.

### When the guide is the problem

A pass can only record what the guide lists, so every sync checks how far ahead
the guide reaches. In a Plex house it also checks that Plex still updates its
guide. A problem puts a badge on the sync button and shows a notice that says
what is wrong and what to do. The notice goes away when the problem is fixed.

### Telling you about it

Add as many notifications as you like. Each has its own name and its own list of
events, so problems can go to one channel and recordings to another.

- **Discord** needs only a webhook URL from your channel's settings. A bot also
  works.
- **Telegram** needs a bot token. CouchElephant finds your chat ID for you.
- **Notifiarr** works if you already use it.
- **A JSON webhook** works with your own script, Home Assistant or n8n. It gets
  one POST per message, with an optional bearer token:

  ```json
  {"source": "couchelephant", "severity": "bad", "title": "Plex has not refreshed its guide", "body": "Plex last refreshed 5 days ago.", "event": "epg_stale", "sent_at": "2026-11-20T15:04:05Z"}
  ```

  Severity is `ok`, `warn` or `bad`. Any 2xx answer counts as delivered,
  unless the reply is JSON with `"ok": false`.

A problem sends one alert when it starts, a reminder as often as you choose, and
one alert when it is fixed. An event, such as a finished recording, sends one
alert.

![Notifications](docs/images/settings-notifications.png)

### Settings

Sections are on the left, with tabs inside each. The search box searches all of
them.

**Channel sources** holds your tuners, guide data and IPTV playlists. Its
**Program info** tab finds air dates past the end of the guide. TVmaze covers
series and TheSportsDB covers team seasons, both without a key. A free TMDB key
adds movies.

| Plex server | Devices | Channels |
| --- | --- | --- |
| ![Settings, Plex](docs/images/settings-plex.png) | ![Settings, devices](docs/images/settings-accounts.png) | ![Settings, channels](docs/images/settings-artwork.png) |

### Backups

Export your rules and settings to a file, back them up on a schedule, or keep a
live two-way copy in another database.

| Export and import | Database copy |
| --- | --- |
| ![Export and import](docs/images/settings-data.png) | ![Database copy](docs/images/settings-backingstore.png) |

### First run

The setup page asks whether you use Plex. With no Plex, it finds your tuners,
takes a playlist if you have one, and asks for a guide. With Plex, you sign in to
Plex. It tests each step and tells you what can wait.

![First run](docs/images/first-run.png)

### Recording settings

**Settings, Recording, Recording** sets the padding, what happens when a game runs
long, and, in a Plex house, which DVR makes new recordings (**Default DVR**).

![Recording settings](docs/images/settings-recorder.png)

### On a phone

| Guide | Schedules |
| --- | --- |
| ![Mobile guide](docs/images/mobile-guide.png) | ![Mobile schedules](docs/images/mobile-schedules.png) |

## Getting started

You need a tuner (an HDHomeRun, an emulator such as Threadfin or Dispatcharr,
or an M3U playlist) and a guide. An HDHomeRun comes with one that lists 2
days. A Schedules Direct account or an XMLTV file or link usually lists more. If you already run Plex's DVR, Plex is enough.

The easiest way to install is the download page at
[couchelephant.app](https://couchelephant.app), with installers for Windows,
macOS and Linux. On Linux, one line does it:

```bash
curl -fsSL https://couchelephant.app/install.sh | sudo sh
```

Or use Docker. The recordings folder turns the recorder on:

```bash
docker run -d --name couchelephant --restart unless-stopped \
  --network host \
  -v /opt/couchelephant/data:/data \
  -v /opt/couchelephant/recordings:/recordings \
  -e TZ=UTC \
  ghcr.io/beamflash/couchelephant:latest
```

The same image is on Docker Hub as `datbird/couchelephant`. The repository also
has a `docker-compose.yml`.

**On Unraid**, search for CouchElephant in **Apps**. The template fills in the
port and the appdata path for you.

**From source**, if you would rather build it yourself: clone the repository
and run `docker build -t couchelephant .`

Open `http://your-host:8710`. The Welcome page asks whether you use Plex.

- **No Plex:** CouchElephant finds HDHomeRun boxes on your network, or takes
  one by address. Add a playlist if you have one, then the HDHomeRun guide,
  Schedules Direct or an XMLTV guide.
- **Plex:** sign in with Plex, or put in your server address and token. The
  address has to work from inside the container, so `127.0.0.1` only works if
  Plex runs in it too.

Host networking lets the apps and the server find each other, and lets the
server find your tuners. If you must use Docker's bridge network, use
`-p 8710:8710` instead, set this machine's address in **Settings, Devices and
remote access, Devices** (or `COUCHELEPHANT_ADDRESS`), and type that address in
the app.

**In a Plex house, preview mode is on for a new install.** Rules work out
which airing they would choose and show it, but nothing is written to your
Plex DVR. Turn it off under **Settings, Recording, Plex** once the choices look
right. With no Plex, there is no preview mode.

**Nobody is asked to sign in** on a new install, which suits a box on your own
network. Turn on local accounts or Cloudflare Access under **Settings,
Devices and remote access, Remote access** before you open the server to the internet.

Full instructions are in [docs/INSTALL.md](docs/INSTALL.md).

## Tests

```bash
./scripts/test.sh
```

More than 3,500 tests cover the server, its web pages, and the services it talks
to. The services are fakes, so no test reaches a real Plex, Discord, Telegram or
Notifiarr. Every file a test writes goes to a scratch folder. See
[docs/DEVELOPING.md](docs/DEVELOPING.md).

`scripts/test.sh --shots` makes every picture above from an invented guide, so
none of them shows anybody's real television.

## Documentation

| | |
| --- | --- |
| [**Help and guides (the wiki)**](https://couchelephant.app/wiki/) | Setup, recording your teams, the apps, and fixes |
| [Install and configure](docs/INSTALL.md) | Docker, volumes, environment, tuners, guides, and Plex if you use it |
| [How recording works](docs/RECORDING.md) | Choosing the airing, passes, source limits, who owns a rule |
| [Architecture](docs/ARCHITECTURE.md) | Modules, the database, the sync loop |
| [HTTP API](docs/API.md) | Every endpoint |
| [Accounts](docs/AUTH.md) | Off, local, or Cloudflare Access |
| [Your data](docs/DATA.md) | Export and import, scheduled backups, and a two-way database copy |
| [Developing](docs/DEVELOPING.md) | Running it locally, the test suite, the deploy script |
| [Releasing](docs/RELEASING.md) | Tagging a version, the published image, Unraid Community Applications |
| [Plex API notes](docs/PLEX-NOTES.md) | For Plex houses: how Plex's DVR API really behaves |

## License

MIT. See [LICENSE](LICENSE). Third-party notices are in
[THIRD_PARTY.md](THIRD_PARTY.md).
