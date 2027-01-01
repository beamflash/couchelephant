# Install and configure

## What you need

- A tuner: an HDHomeRun box, an emulator such as Threadfin or Dispatcharr, or
  an M3U playlist from your own IPTV provider. Any number of each.
- A guide: SiliconDust's free guide for HDHomeRun owners (2 days ahead), an XMLTV
  file or link, or your own Schedules Direct account.
- Either the installer for your system from [couchelephant.app](https://couchelephant.app), or Docker.

**Plex is not required.** If you already run Plex's DVR, you can use Plex as
the tuner and guide instead, or mix Plex with playlists, the HDHomeRun guide and XMLTV guides.
CouchElephant does not need to run on the same machine as Plex, and it never
touches your media files.

CouchElephant ships no channel lists and no stream links. You bring your own.

## Install it

Get the installer for Windows, macOS or Linux from
[couchelephant.app](https://couchelephant.app). The Windows installer and
everything it installs are signed (publisher Robert Brown). On Linux, this
picks the right package for you:

```bash
curl -fsSL https://couchelephant.app/install.sh | sudo sh
```

## Run it with Docker

```bash
docker run -d --name couchelephant --restart unless-stopped \
  --network host \
  -v /opt/couchelephant/data:/data \
  -e TZ=UTC \
  ghcr.io/beamflash/couchelephant:latest
```

Host networking lets the apps find the server by themselves, and lets the
server find HDHomeRun tuners. The web page is on port 8710.

The image is built for `linux/amd64` and `linux/arm64`, so the same tag works
on an ordinary server and on a Pi. Pin a version if you would rather choose
when to move: `:1` follows fixes within a major version, `:1.2.3` never moves.

The same image is on Docker Hub as `datbird/couchelephant`. Either address
works; GHCR is the one to prefer, because Docker Hub allows only 100
anonymous pulls per address per six hours and everyone behind your router
shares that count.

There is a `docker-compose.yml` in the repository that does the same thing.

**Bridge network instead.** If you cannot use host networking, use
`-p 8710:8710` in place of `--network host`. On Docker's bridge network the
container cannot announce itself on your home network, so the apps will not
list it; it says so once in its log. Add `-e COUCHELEPHANT_ADDRESS=192.168.1.20`
(this machine's address), or type it in **Address the apps use** under
**Settings, Devices and remote access, Devices**, so the Welcome page and the
QR code show the right address. Type that address in the app. See
[Can't find the server?](https://couchelephant.app/wiki/cant-find-the-server/).

### On Unraid

Search for **CouchElephant** in **Apps**. The template sets host networking, port
8710, the appdata path `/mnt/user/appdata/couchelephant` and a recordings folder,
which turns the recorder on. You configure everything else in the app.

If CouchElephant DVR moves recordings into a Plex library, check **PUID** and **PGID**.
They must be the user and group Plex runs as. The Unraid template starts them at
`99` and `100` (advanced view).
Plex makes each show's folder as its own user, and CouchElephant can write
into whatever Plex makes only when it runs as that same user. **Settings,
Recording, Plex** says which user made your library's folders. If a folder still
blocks a recording, CouchElephant tells you which one and gives the command to
run. On Unraid, **Tools, New Permissions** on the share fixes every folder at
once.

The template lives in
[datbird/unraid-templates](https://github.com/datbird/unraid-templates), which
is what Community Applications reads.

### From source

Clone the repository and run `docker build -t couchelephant .`, then use
`couchelephant` in place of the image name above.

Settings, rules and accounts live in the data volume. Recordings are in the
recordings folder (and, if you use it, the library folder), so back those up too.

| Path in the volume | What it holds |
| --- | --- |
| `couchelephant.db` | The guide cache, rules, and the decision log |
| `auth.db` | Accounts and sessions, kept apart so rebuilding the cache cannot take them |
| `logos/` | Cached channel logos, and any you supplied yourself |

## Environment

| Variable | Default | What it does |
| --- | --- | --- |
| `COUCHELEPHANT_DATA` | `/data` in Docker | The data folder. The installers use `C:\ProgramData\CouchElephant` on Windows, `~/Library/Application Support/CouchElephant` on macOS and `/var/lib/couchelephant` on Linux |
| `COUCHELEPHANT_PORT` | `8710` | The port it listens on |
| `COUCHELEPHANT_DB` | `couchelephant.db` in the data folder | The main database |
| `COUCHELEPHANT_AUTH_DB` | next to the main one | Accounts and sessions |
| `COUCHELEPHANT_LOGOS` | `logos` in the data folder | Cached channel artwork |
| `COUCHELEPHANT_RECORDINGS` | `/recordings` in Docker; `recordings` in the data folder for the installers | Where CouchElephant DVR keeps its files. It is off unless this folder exists. **Settings, Recording, Storage** can pick another folder later, and the choice there wins |
| `COUCHELEPHANT_LIBRARY` | `/library` in Docker | The Plex library folder a finished recording is moved into, in a Plex house or with **Also send recordings to Plex**. Without it, finished recordings go to `library/` inside the recordings folder |
| `COUCHELEPHANT_ADDRESS` | none | The address of this machine on your home network, such as `192.168.1.20`. The QR code under Settings carries it. Set it when the container is on Docker's bridge network, where it cannot see that address itself. **Address the apps use** in **Settings, Devices and remote access, Devices** does the same and wins over this. With **Allow access from outside your home network** on, the QR code is an `https://` address |
| `PUID`, `PGID` | none | Docker only. Run CouchElephant as this user and group, so it can write the folders Plex makes in your library. Set them to the user Plex runs as (on Unraid, usually `99` and `100`). Without them the container runs as root, as before. `PGID` defaults to `PUID`. The user keeps the group of every `/dev/dri` device, so hardware encoding still works. CouchElephant takes over only `/data` and `/recordings`, never the library |
| `COUCHELEPHANT_FFMPEG`, `COUCHELEPHANT_FFPROBE`, `COUCHELEPHANT_COMSKIP`, `COUCHELEPHANT_FPCALC` | the bundled copy, else `PATH` | Use this program instead |
| `COUCHELEPHANT_RECON_URL` | `https://recon.couchelephant.app` | The hub for [commercial fingerprints](../deploy/recon-worker/README.md) |
| `COUCHELEPHANT_RELEASES_URL` | GitHub's latest release | Where it checks for a new version. Set it empty to turn the check off |
| `COUCHELEPHANT_LOG_STDOUT` | `1` | `0` keeps the log out of `docker logs` |
| `COUCHELEPHANT_AI_HOME` | a folder in the data folder | Where the AI service programs and their sign-ins live |
| `TZ` | `UTC` | The container's clock |

Everything else is a setting in the app, not an environment variable, because
it is the kind of thing you change while looking at the result.

## CouchElephant DVR

CouchElephant DVR is CouchElephant recording from your tuners itself. **With
no Plex it is the recorder, so turn it on.** In a Plex house it is optional
and runs next to Plex DVR; skip it and Plex makes every recording, as it
always has.

It records from HDHomeRun boxes and emulators, and from M3U playlists, and it
plays a recording from its start while it is still being made. See
[Who makes the recording](RECORDING.md#who-makes-the-recording) for what it
does.

With no Plex, this is all it needs:

```bash
docker run -d --name couchelephant --restart unless-stopped \
  --network host \
  -v /opt/couchelephant/data:/data \
  -v /opt/couchelephant/recordings:/recordings \
  --device /dev/dri \
  -e TZ=UTC \
  ghcr.io/beamflash/couchelephant:latest
```

Host networking lets it find HDHomeRun boxes on your network. Finished
recordings are filed in `library/` inside the recordings folder, with the
same folders and names Plex uses. **Settings, Recording, Storage** can point that
somewhere else.

In a Plex house that moves recordings into Plex:

```bash
docker run -d --name couchelephant --restart unless-stopped \
  --network host \
  -v /opt/couchelephant/data:/data \
  -v /opt/couchelephant/recordings:/recordings \
  -v /path/to/your/plex/media:/library \
  --device /dev/dri \
  -e TZ=UTC \
  ghcr.io/beamflash/couchelephant:latest
```

| Addition | What it is for |
| --- | --- |
| `/recordings` | Where a recording is made, the copies you watch, and (with no Plex) the library of finished recordings. A local disk. Allow about 4 GB for each hour held. **Mounting this is what turns the recorder on** |
| `/library` | Plex houses only. The folder your Plex library reads, so a finished recording can be moved into it. Without it recordings are kept in `/recordings` and not moved |
| `--device /dev/dri` | Lets an Intel or AMD graphics chip make the copy you watch. Without it the processor does the work, which a small machine may not manage for more than one recording at a time |

The container must be able to write to both folders.

Then open **Settings, Recording, Recording**. It says whether the recorder
can run and why not. In a Plex house, **Settings, Recording, Plex** asks two things for the
move into Plex: which folder inside `/library` takes shows and which takes
films, and which Plex library each belongs to. CouchElephant finds the tuners
Plex uses by itself. If one is missing, add it by address under **Settings,
Channel sources, Tuners**.

A station sends MPEG-2 video, which a television app and most browsers cannot
play. So each recording has two files: the broadcast, untouched, which is what
Plex receives, and a copy made for watching (H.264, with the station's own 5.1
sound and a stereo track). In a Plex house the copy is kept
for two days after Plex has the recording and is made again on demand.

### The Apple TV and iPhone apps

The Apple TV app and the iPhone and iPad app play what CouchElephant
records, tune live channels, show the guide, and record from it. They are
free to download from the
[App Store](https://apps.apple.com/app/id6835290009) (all countries except
China mainland). They have a
30-day free trial, then a one-time unlock.
The first run lists every CouchElephant on your home network by name; pick
yours. If none shows after a few seconds, or the app was not allowed to look
for devices on your network, type the address instead. You can also scan the
QR code under **Settings, Devices and remote access, Devices** with an iPhone or iPad
camera. The server announces itself unless you turn off **Let apps find this server on your network** in that same place. If the server's address
changes later, a paired app finds it again by itself. With sign-in on the
app shows a six-letter code, and you type that code under **Settings,
Devices and remote access, Devices** and press **Approve** to let that device in. A phone is listed there too,
with the same per-device settings as a television.

The **Home** tab in the web app shows the same three lists and plays in a
browser.

## Set it up with no Plex

Open `http://your-host:8710` and pick **No Plex** on the welcome page.

1. **Tuners.** It lists the HDHomeRun boxes it finds on your network. Add a
   box or an emulator by address if it is not listed.
2. **IPTV playlists.** Optional. Add an M3U playlist by link or file, with its
   own user agent, headers and stream limit.
3. **Guide.** Press **Use the HDHomeRun guide** (free, 2 days ahead), sign in to your
   Schedules Direct account, or add an XMLTV file or link. Channels link to the guide
   by `tvg-id`, number (HDHomeRun guide and Schedules Direct) or name. You can change any link under **Settings,
   Guide, Channels**. A channel with no guide can still be watched live and recorded
   by time.

Everything works from here: the guide, passes, recording, live TV, and
playing recordings in the browser. Later, add, refresh or remove guide
sources and playlists under **Settings, Channel sources** (guide data and IPTV playlists have their own tabs).

## Point it at Plex (optional)

Only if you use Plex's DVR. Pick **Plex** on the welcome page. The welcome
page, and later **Settings, Channel sources, Plex server**, has a **Sign in with Plex** button.

1. Press **Sign in with Plex**. A four-character code shows on the page.
2. Open [plex.tv/link](https://plex.tv/link), sign in to Plex if it asks, and
   type the code.
3. Back on the page, pick your Plex server by name if you have more than one.
   Only servers your account owns are listed, so sign in with the account that
   runs the server, not one that was shared with you.

CouchElephant tries each address Plex lists for that server, nearest first
(for a local server, Plex's `plex.direct` name and then the plain address),
and keeps the first one that answers and has a DVR. It never saves a relay
address: if only Plex's relay answers, it says so and you can enter the
address yourself. If none answers it names every address it tried. The code runs out after about 15 minutes; press the
button again for a new one. On a new install this also turns on Preview mode.

### Enter it yourself

If plex.tv cannot be reached, or you would rather not sign in, type the address
and token. On the welcome page, press the **Enter it yourself** link. In
**Settings, Channel sources, Plex server** the address and token form is already shown.

**Address.** The address must work from inside the container. `127.0.0.1` only
works if Plex is running in that same container, which it is not, so use the
machine's real address.

**Token.** On the Plex server this is the `PlexOnlineToken` in
`Preferences.xml`. It is kept in the local database and never written to a log.
The field shows dots once one is stored; leave them alone to keep the current
token.

Press **Test connection**. It checks three separate things and tells you which
one failed:

| What it says | What to do |
| --- | --- |
| No server address set | Fill in the address |
| No token set | Paste the token |
| Could not reach *address* | Wrong host, wrong port, or nothing listening. Remember it must resolve from inside the container |
| The server answered but rejected the token | The token is wrong or expired |
| Reached it, but it has no DVR | Add a tuner to Plex first |

## Timezone

Under **Settings, Guide**. Every time in the app is shown in this zone.
The guide itself is stored as UTC timestamps, so changing this never moves a
recording.

## Recording folders

Under **Settings, Recording, Plex**, CouchElephant suggests the TV
and Movies folders from your Plex libraries, and checks it can write to each.
Nothing is saved until you press **Use these folders**. A folder that belongs
to another computer, such as Plex on a NAS, shows why it cannot be used here;
type a folder this computer can reach instead.

## Preview mode

Plex houses only. On for a new install that uses Plex, under **Settings,
Recording, Plex** (the **Preview mode** checkbox). With no Plex it is off.

With it on, rules work out which airing they would choose and show it to you,
but nothing is written to your DVR. It exists so you can watch CouchElephant
make its choices before you trust it with your server. Turn it off when the
choices look right.

## Notifications

Off for a new install. **Settings, Notifications.**

Nothing is sent until you fill in **Add a notification** and press **Save**. Add as many as you like, name each
one, pick its **Type**, and tick which events it carries (**Problems** and **Activity**), so faults can go to one channel and
recordings to another.

| Type | What you need | How to get it |
| --- | --- | --- |
| **Discord (webhook)** | a webhook URL | Channel settings, Integrations, Webhooks, New Webhook, Copy URL. No bot, no application, no OAuth |
| **Discord (bot)** | a bot token, and a Discord channel id | For a bot you already run. Turn on Developer Mode in Discord, right-click the channel, Copy Channel ID |
| **Telegram** | a bot token, and a chat | Ask `@BotFather` for a token. Paste it, save, message your bot once, then press **Find chat** and it reads the id for you |
| **Notifiarr** | your **global** API key, and a Discord channel id | The key is on your Notifiarr account. Integration-specific keys are rejected by the passthrough. For the channel: turn on Developer Mode in Discord, right-click the channel, Copy Channel ID |
| **Webhook (JSON)** | the full URL, and optionally a bearer token | For your own script, relay, Home Assistant or n8n. The URL looks like `http://192.168.1.10:8791/notify`. It needs no channel: it is handed the severity and picks the channel itself. One POST per message, with `Authorization: Bearer <token>` only when a token is set. Severity is `ok`, `warn` or `bad`. Any 2xx answer counts as delivered, unless the reply is JSON with `"ok": false` |

All of them are outbound only. Nothing listens, nothing polls, and nothing here
ever needs a port forwarded, which matters on a home server with no public
address.

**Press Send a test on each one before you trust it.** The verdict says what
happened rather than only that it failed.

Both the Discord webhook URL and the Telegram, Notifiarr or webhook token are kept
like passwords: masked in the page and never written to a log. A Discord webhook
URL is a bearer credential, so anyone holding it can post into your channel. A
webhook's address is not a credential, so it is shown back to you rather than
masked.

**A webhook picks the channel, not CouchElephant.** Every message carries its
severity, and your receiver can route on it: a fault goes to the channel you watch and
everything else, a recording that started, a pass that booked something, a fault
that cleared, goes to the channel you read later. Nothing has to be configured
twice, and this end never learns which channels exist.

A fault is announced when it opens, mentioned again on the interval you choose
(**Repeat a problem alert**) while it stays open, and announced once more when it clears. A one-off event,
like a pass booking a recording, is said exactly once however many syncs run.
A notification added today is not sent a backlog of what is already open.

Suggestions are never sent. Only a fault, or something that actually happened,
is worth interrupting you for.

## Use it away from home

Not needed if you reach the box over a VPN or an existing tunnel. Leave
**Allow access from outside your home network** off and nothing below applies.

To open it to the internet, see [AUTH.md](AUTH.md) first. Then, on your
router, forward:

- **The CouchElephant port** (8710 unless you changed it) to this computer.
  Plain HTTP and HTTPS both arrive here.
- **Port 443** to this computer, only if you want a real certificate for a
  domain. Let's Encrypt must reach the same CouchElephant port from the
  outside on 443, so forward external 443 to the CouchElephant port, for
  example 443 to 8710. No port 80 is needed.

Give the computer a fixed address on your router so the forward keeps working.

## Sign-in

Off for a new install. See [AUTH.md](AUTH.md).

Turn it on before this is reachable from anywhere but your own network.

## Sync

The guide refreshes on a timer, default 60 minutes, set under **Settings, Guide** (**Update the guide every**). Each sync pulls channels, programs, airings, teams and Plex's own
recordings, then re-runs every pass. The sync icon in the header runs one now,
and its tooltip carries the last result.
