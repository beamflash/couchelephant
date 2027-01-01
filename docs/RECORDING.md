# How recording works

CouchElephant records on its own, from HDHomeRun boxes, emulators and M3U
playlists, with a guide from SiliconDust, Schedules Direct or XMLTV. Plex is optional. The parts below that name
Plex apply only to a house that connects Plex's DVR.

## The problem

The same game appears in the guide several times: live on one channel, then as
a repeat on another, often days later. Plex's guide marks the live one
`premiere: 1`. Plex ignores that and breaks the tie on the lowest channel
number, so a team pass records the repeat.

Nothing tells you. You find out when you sit down to watch a game that already
finished.

## Choosing the airing

CouchElephant groups every airing of the same program, then picks one:

1. Drop anything DRM encrypted. It cannot be recorded, so it is not a candidate.
2. Of what is left, prefer the airings flagged as a premiere.
3. Among those, take the earliest.
4. With no premiere flag anywhere, take the earliest usable airing and say so.

Two settings can change the pick. When a game airs in several languages a few
hours apart, your preferred language wins. When an antenna and a playlist carry
the same channel, your tuner preference decides.

The reason is kept with the choice, in those words, and shown in the app. If
every airing is encrypted it says that rather than silently doing nothing.

## Pinning it

Picking is not enough. Handing Plex a normal recording lets Plex choose again,
and it chooses wrong. So CouchElephant creates a **one-shot** subscription with
two settings that leave nothing open:

| Setting | Value |
| --- | --- |
| `oneShot` | `1` |
| `lineupChannel` | the channel of the airing it chose |
| `startTimeslot` | the start time of that airing |

Plex now has exactly one broadcast it can record.

## Passes

A pass follows something and keeps matching new airings on its own. Every sync
it looks at what is coming up, chooses an airing for each, and books it.

There are three kinds:

| | |
| --- | --- |
| **Sports team** | Every game the team plays, always the live broadcast |
| **Smart filter** | Anything in the guide matching a tree of conditions |
| **Program or series** | Every episode the guide carries |

The first two are offered together under **Smart Pass**, because they are the
two ways of saying "record things I have not named individually".

A pass records its decisions whether or not it acts, including the ones it
declined and why. Open a pass to see what it will record next.

### Which teams you can follow

Plex only knows the teams playing inside the guide it holds, about twelve days.
On a real server that was **76 teams**: whoever happens to be on this week. You
could not follow your team in the off-season, and a college side whose season
starts in November was simply absent in August.

So CouchElephant ships its own catalog, `app/data/teams.json`, and the list
you pick from is the union of that and whatever Plex currently knows.

| League | Teams |
| --- | --- |
| NFL, NBA, MLB, NHL, WNBA, MLS, NWSL | every side |
| NCAA | 929 schools, across football, both basketballs, baseball and hockey |
| Premier League, La Liga, Serie A and Bundesliga, with their second tiers; Ligue 1 and Liga MX | every side |

1,310 in total. Rebuild it with `python3 scripts/build_teams.py`.

**The catalog is how you find a team, not what makes a pass work.** An airing
carries Plex's own team ids, so a pass follows an id. A team Plex has seen has
one and starts at once. A team only in the catalog has none yet, so the pass
says **waiting for this team to appear in the guide** rather than looking like
it is running. The next sync that carries the team fills the id in and the pass
starts booking.

Names are matched on a normalized form, so accents, club words and punctuation
do not split one team into two: `Club Tijuana` is `Tijuana`, `FC Bayern
Munchen` is `Bayern Munich`, `San Jose State` is `San José State`. The same
rule is written in the app and in the builder, and a test compares them, since
two spellings of the rule means nothing ever matches.

Teams are also no longer deleted when they stop playing. They keep their row,
their id and their name, and lose only the "in the guide" mark. The list grows
over a season instead of shrinking to this week.

### Smart filters

A smart filter is a nested tree. A group matches **all**, **any** or **none** of
what is in it, and a group can hold more groups, to any depth. So "comedy or
sci-fi, not rated TV-MA, first shown after 2015" is one rule.

What can be asked, all of it from your own guide:

| | |
| --- | --- |
| The program | title, series, description, genre, content rating, year, kind, first shown, length |
| The broadcast | channel, network, high definition, live, day of the week, start hour |

There is no quality score. A guide carries none: not a star rating, not an
audience score, not a critic score. Content rating means the parental one,
TV-14 or PG-13.

**A blank is a decision, not a default.** The guide does not rate everything. On
one real server 294 of 400 shows carried a content rating and 40 of 159 sports
did. In SQL a missing value fails every comparison including a negative one, so
"content rating is not TV-MA" would quietly let every unrated program
through. Each condition therefore carries **or blank**, off to start with, and
the panel says how much of your guide can answer at all.

**A smart filter is always CouchElephant's.** A Plex rule follows one program
or one team. It cannot be given conditions, so there is no Plex form to hand
this to and no decision about who owns it.

**Loose filters are questioned.** The panel counts what a filter would record
before anything is created, and shows the first matches. A filter that would
book more than 40 programs, or that narrows only by where and when something
airs rather than by what it is, has to be confirmed a second time. The button
says the number. It is a question, not a refusal: press again and it is made.

### Plex's own settings on a pass

Every kind of pass, including a smart filter, is offered Plex's own recording
settings: padding before and after, resolution, whether to replace a lower
quality copy, whether to allow a partial airing, commercial detection.
CouchElephant applies them to every airing that pass books.

**They are the one-shot template's settings, not the recurring one's.** A pass
books a pinned one-shot for each airing it matches, so the three choices only a
recurring rule can honor are not offered: whether to take repeats, and the two
policies about deleting episodes it has kept. Offering a control that is
dropped on save is worse than not offering it.

The channel and the airing time are not offered either. CouchElephant sets
those itself, per airing. That pin is the mechanism this whole app exists for.

Each setting carries **Plex's own explanation of it**, taken from the template
rather than rewritten here, so there is only one version of those words.

They appear as soon as the panel opens, on every route through it: a sports
team, a program, a smart filter, before anything at all is chosen. Plex
offers the same settings whatever the program, so there is nothing to wait
for. Choosing a target afterwards refreshes them in place.

**Sport overruns, so a sports pass arrives with padding filled in**: one minute
before and thirty after, on screen, before you create it. Without it a game that
runs long is cut off at the time the guide claimed it would end, which it very
often does not.

Plex sends the two padding fields as a plain integer with no list of allowed
values, so **there is no ceiling**. The field suggests 0, 5, 15, 30, 45, 60, 90,
120 and 180 minutes after the end, and still accepts anything you type.

### Source limits

A pass can be limited to a set of networks, a set of channels, or both. The two
lists are one allowlist rather than two filters that both have to pass: naming
a network and a channel means either of them, which is what a person means by
"only ABC, CBS and channel 41.1".

The limit is applied **before** the airing is chosen, not after, so a pass
picks the best broadcast among the ones it may use rather than picking first
and then finding it disallowed. When nothing qualifies it says so, by name:
`no airing is on ABC or CBS`.

Networks come from Plex's own guide. It names a channel `41.1 KQGGDT (NBC)`,
and that trailing parenthetical is the only affiliation Plex exposes; the
tuner's channel list carries none. The name is used as it appears, without
aliasing, so the picker shows exactly what your guide says. With the
HDHomeRun guide, an XMLTV file or Schedules Direct there are no networks, so limit a pass by channel instead.

## Who owns a rule

Two systems can hold a recording rule, and the app always says which one will.

| | CouchElephant | Plex |
| --- | --- | --- |
| Color | teal | blue-gray |
| Holds the rule | CouchElephant | Plex |
| Chooses each airing | CouchElephant, every sync | Plex |
| Can limit to several networks | yes | no |
| Always takes the live broadcast | yes | no |

The rule is simple. When Plex makes the recording and nothing you set needs
CouchElephant, it becomes an ordinary Plex rule and Plex takes it from there. Set a source limit on a
recurring choice and Plex cannot express it, so CouchElephant keeps the rule and
books each airing itself.

A bar across the top of the record panel says which is about to happen, and it
updates as you change the options.

## Who makes the recording

Separate from who holds the rule is who records. With no Plex,
CouchElephant always does, also when it [sends its recordings to a Plex
server](#also-sending-recordings-to-plex-with-no-plex-house). In a Plex house CouchElephant does by
default wherever CouchElephant DVR is on, and Plex does everywhere else.

Plex has one fault no client can work around: a recording cannot be played
from its start while it is still being made. Come home an hour into a game
Plex is recording and it offers the live channel and nothing else. So
CouchElephant can make a recording itself, and every recording and every pass
carries one choice:

| Recorded by | What happens |
| --- | --- |
| Plex | Plex records it, pinned by CouchElephant, exactly as before |
| CouchElephant (default when it can record) | CouchElephant records it from the tuner. It plays from its first second while it is still recording, on the **Home** page and in the Apple TV, iPhone and iPad apps |

The choice only appears in a Plex house, and only where the recorder can run,
which means a recordings folder (`/recordings` in Docker) exists. See [Install](INSTALL.md#couchelephant-dvr).
**Settings, Recording, Recording**, **Default DVR**, picks what a new recording starts
with. Left alone, that is CouchElephant wherever CouchElephant DVR is on.
A pass that names CouchElephant is always CouchElephant's rule, because Plex
cannot hold it. Changing the choice on a pass moves what it has already booked
too: each future booking is canceled with the old recorder and made again
with the new one. A recording that has started stays where it is.

A recording CouchElephant makes goes through these states:

| State | What is true |
| --- | --- |
| scheduled | Booked. Nothing is running |
| recording | The tuner is open. It can be watched from the start |
| finished | The broadcast ended. Still held by CouchElephant |
| moving to Plex | Being copied into your Plex library |
| in Plex | Plex has it. CouchElephant still lists it and still plays it |
| missed | It did not record, with the reason |

New recordings are saved in the recordings folder shown in **Settings,
Recording, Storage**, which also shows the free space and can pick another
folder. A change moves nothing: recordings already made stay in their folder
and still play.

With no Plex, a recording stays `finished` and is filed in the CouchElephant
library folder (`library/` inside the recordings folder, or the folder you
choose in Settings, Recording, Storage), with the same folders and names the move into
Plex uses. A Plex house with no Plex folder chosen for a kind of recording does
the same.

**It is given to Plex when it has ended and nobody is watching it.** Nobody
watching means no player has reported in for three minutes; a paused player
still reports. The file Plex receives is the broadcast exactly as the tuner
sent it, under the name Plex would have used, and the place you stopped
watching goes with it as Plex's resume point. CouchElephant removes its own
copy only after Plex lists the file. The recording plays the whole way
through the move.

**A folder it cannot write is found early.** Plex makes a show's folder as its
own user, often mode 755, and a copy into it can fail even for root (NFS
squashes root to another user). CouchElephant reads the owner and mode of every show and
season folder at setup and once a day (it writes nothing there, so Plex has no
reason to rescan). For the folder a recording is booked into (or the nearest
parent that exists) it makes and removes a small test file the moment it is
booked, and again when the recording starts, never trusting the permission bits
alone. The fix is named by the library and the folder in it, not by the
container's path, and given as a command for the machine that holds the
library. One notice names the folders and the command to
copy, such as `chmod -R a+rwX "/mnt/user/tv/NFL Football (2002)"`; on Unraid,
Tools, New Permissions does the same. It is a warning until a recording is
stuck behind a folder, then it turns red and the apps get a push. After a
failed copy the recording says "CouchElephant cannot write to the folder X",
and **Retry now** tries again without waiting. CouchElephant never changes a
permission itself: only the folder's owner, or root on the machine that holds
the disk, can.

**Deleting.** CouchElephant deletes a recording only when a person asks it
to, from a device whose own **Allow delete** setting is on (on the device, or
under Settings, Devices and remote access, Devices), or from the web app as an
administrator. Before the
move to Plex that removes CouchElephant's files. After it, Plex is asked to
delete its library entry and the file is removed from the library folder. If
Plex does not answer, nothing is deleted.

What it does not do:

- It never takes a tuner Plex is using. If every tuner is busy when a
  recording is due, it closes live viewing that CouchElephant itself started,
  and otherwise keeps trying for the length of the broadcast. A late start is
  a short recording, not none.
- It does not record ATSC 3.0 channels or encrypted ones, and says so when you
  book. Record the same station on its ordinary channel number.
- It does not record one broadcast twice. A broadcast Plex already has is
  refused until that booking is canceled.
- When Plex makes the recordings (Mode 1), CouchElephant never writes to or
  streams from Plex's server; see [When Plex makes the recording (Mode 1)](#when-plex-makes-the-recording-mode-1)
  below. In Mode 2 (CouchElephant records), if Plex still holds recording
  rules of its own, CouchElephant raises a notice so games are not recorded
  twice.

### Also sending recordings to Plex, with no Plex house

A house set up with **No Plex** can still hand its finished recordings to a
Plex server, without Plex becoming anything else. In **Settings, Recording,
Recording**, tick **Also send recordings to Plex** at the bottom of the tab (it is off until
you do). Sign in with Plex, or type the server's address and token and press
**Connect**. The server only has to answer and have a TV or movie library; it
needs no DVR. Then pick the folder and the Plex library for TV and sports and
for movies, the same fields a Plex house uses, and press **Save**.

| Stays as it was | Is added |
| --- | --- |
| The guide (HDHomeRun guide, Schedules Direct, XMLTV, playlists). Plex is never a guide source | Each finished recording moves into the Plex folder for its kind and Plex scans that library |
| CouchElephant makes every recording. Plex is never offered as the recorder | The same move, retries, folder checks, notices and **Retry now** as a Plex house |
| Passes are CouchElephant's. Nothing is booked in Plex | Deleting a recording that is in Plex asks Plex to delete it too |

A kind with no folder or library chosen keeps filing into the CouchElephant
library. Recordings already filed there before you turned it on move to Plex
too, oldest first.

Turning it off drops the server (its address and token). New recordings are
filed in the CouchElephant library again. Recordings already in Plex stay
there and keep playing; nothing in the Plex library is touched. A move that
was under way stops and that recording is filed in the CouchElephant library.
The folders you picked are kept for the next time.

Inside, the setting is `plex_role`: `full` for a Plex house (guide, recorder
and library) and `library` for this. Every Plex-house behavior asks for
`full`; only the move and its folder checks also accept `library`. A database
saved before the setting existed, with a Plex server in it, reads as `full`.
To make Plex your guide and recorder instead, turn this off first, then use
**Settings, Channel sources, Other server**.

### When Plex makes the recording (Mode 1)

If Plex is connected and **Default DVR** is **Plex DVR** (and a
recordings folder exists), CouchElephant lists and plays Plex's DVR
recordings alongside its own while keeping Plex's library and `.grab` folders
strictly read-only.

- **Discovery and read-only copy.** Every `inprogress` Plex grab becomes a
  `recordings` row (`recorded_by = 'plex'`). CouchElephant locates the growing
  `.ts` / MPEG-TS file inside `.grab` by `part_file`, start time, MPEG-TS
  program/provider metadata and byte rate, then tails it read-only (`O_RDONLY`,
  share-delete on Windows, re-opened per tick on network mounts) into
  `{recordings}/{uid}/broadcast.ts`. Playback from the start, scrubbing, and
  live ad skipping work identically to CouchElephant's own recordings. An
  hourly scan also picks up already-finished Plex DVR items.
- **Disk guard and copy cap.** Plex's own recording and CouchElephant's own
  running recordings always come first. Before and during a copy, free disk
  space is checked against the remaining broadcast (counted twice when both
  volumes share a disk). If space is short, the copy stops first (`no_room`)
  and raises a notice; Plex's recording is unaffected. At most
  `plexrec_copies_max` (default 2) copies run at once.
- **Sound map.** Once Plex's final file in the library stays unchanged for
  120 seconds, CouchElephant compares its first and last megabytes against the
  copy. If they match, it switches immediately with offset `0`. Otherwise a
  background worker (`audiomap.py`) decodes 11,025 Hz mono PCM, builds
  chromaprint `fpcalc` fingerprints, matches 8-second windows in numpy, refines
  cut points and offsets with 8 kHz PCM cross-correlation, and checks quality
  gates (at least 95% covered, no gap over 30 s, duration within 1 s, at most
  40% removed).
- **Live switch and re-check.** On a trusted map, ad breaks are shifted into
  the final file's timeline (plus a final comskip scan queued on the final
  file), `source_epoch` increments, and the row flips to `in_plex`. Any active
  viewer receives a `switch` reply on its next `/position` post, reloads at the
  mapped scene (or just after a removed commercial break), and sees a brief
  edge banner. Switched rows are re-checked for 24 hours for late Plex edits.
  If a map is untrusted, the row stays `held` on its copy, raises a notice,
  retries at 1 hour and 24 hours, and offers **Plex's cut version** separately.
- **Positions, cleanup, and deletes.** Once on Plex's final file, watch
  positions sync both ways (5-second threshold, reading Plex `viewOffset` at
  most once an hour). Copies are removed after `plexrec_copy_idle_minutes`
  (default 10), or after the 24-hour re-check window when Plex commercial
  removal is enabled. Deleting in CouchElephant follows
  `plexrec_delete_in_plex` (default on, deleting via Plex's API; off removes
  only CouchElephant's copy and hides the key in `plex_hidden`).

**The bar on live TV.** On a live channel the one bar under the picture
spans the program on now, start to end, with the recorded part filled and the
playhead where you are; when the program ends it moves on to the next. The
web, Apple TV, iPad and iPhone players each draw their own controls in place
of the system's, so there is one bar. Recordings, including a
Plex recording in progress, use the same controls with the recording's own
length. With no guide data the bar shows the time on the channel instead.

**Live TV at several sizes (multiview).** A player can ask for a live
channel at a smaller size (360, 540 or 720 lines), which the encoder scales
down (on the graphics chip with VAAPI). One channel at two sizes is two live
sessions on one tuner: the second follows the first one's broadcast file from
where it is now, so it is live at once. If the first is closed while a
second size still plays, its capture is kept for the follower (its own copy
stops) and ends with the last follower; a recording that needs the tuner ends
them all. Live TV with no free tuner is refused at once, with the reason,
instead of waiting. **Maximum live streams at once** (Settings, Live TV;
0 for no limit) caps how many live copies the server
makes; a channel joined on a second screen does not count.

Padding comes from Plex's own start and end settings when the recording or
pass carries them, and from the two padding settings under **Start early and end late** (Settings, Recording, Recording)
when it does not.

**A game that runs long keeps recording.** Padding is a guess; a scoreboard
knows. When a game CouchElephant records starts, it is looked up on ESPN's
public scoreboard by its two teams and its start time. From ten minutes
before the guide's end, the scoreboard is asked every two minutes:

- Still being played (or not started yet, after a delay): the recording runs
  on to ten minutes from now, and is asked again.
- Final: it stops five minutes later, or when the padding ends, whichever is
  later. A recording is never made shorter than its padding.
- Never more than 180 minutes past the guide's end. **Games that run long**
  (Settings, Recording, Recording) turns it off or changes that limit.
- A game the scoreboard does not list, or a scoreboard that does not answer,
  leaves the padding as it was.
- Another recording that needs a tuner wins. If one is due, CouchElephant's
  or Plex's, and no tuner is free, the overtime ends there.

While the game runs over, the player's header keeps naming the game rather
than whatever the guide put after it. Covered: the NFL, NBA, WNBA, MLB, NHL,
college football and basketball, MLS, NWSL, USL, and the Premier League, La
Liga, Bundesliga, Serie A, Ligue 1 and Liga MX. A recording Plex makes cannot
be moved while it runs, so this is for CouchElephant DVR only.

**Skipping ads.** The web, Apple TV, iPhone and iPad players show a **Skip
ad** button during an ad break. comskip finds the breaks while the recording is
made and again from the whole file once it ends. An optional AI check (Beta,
with your own AI service) can improve them. The settings are under **Settings,
Recording, Commercials**. **In finished recordings** and **In live TV and
recordings still in progress** are on by default. **Skip ads automatically** is
off by default, so nothing is skipped unless you press the button. The file
Plex receives is never changed.

## Keeping and tidying

A pass has a keep rule: keep all (the default), keep the newest N, or delete
each recording some days after it is watched. One-off recordings have their
own rule. Nothing is deleted unless you choose a rule, and nothing played in
the last 6 hours is ever deleted.

**Preview pictures.** For the picture over a player's scrub bar, each
recording and each live channel gets one small picture (320 pixels wide)
every 10 seconds, in a `thumbs` folder beside its other files, so it goes
when the recording goes. They are made from the copy you watch while it
comes in, a few at a time at the lowest priority, one keyframe each: about
a minute of one processor core and 4 MB of disk for each hour of TV. A
recording that plays on demand from its file gets the missing ones from the
file. While the machine is busy, older recordings wait their turn; one still
coming in never does.

## Plex's own options

The options in the panel are read from Plex's recording template for that
program, not copied into this app. Whatever Plex offers appears, with Plex's
own labels: resolution, padding before and after, partial airings, commercial
detection, how many to keep, and so on. Settings Plex leaves unlabelled are
plumbing and stay hidden, the same as in its own dialog.

A pass carries those settings too and applies them to every broadcast it books,
so using a pass does not mean giving up padding or quality. The pin to channel
and time stays CouchElephant's, because that is the whole mechanism.

**Changing a pass changes the recordings it already booked**, as soon as you
save it. Every future booking that pass made is re-read from Plex and corrected
to match, however close the broadcast is: a settings change is made on the
recording Plex already holds, so nothing is ever canceled to apply it.

The one thing with a deadline is a booking that has to be made again, which
happens when the guide has moved the broadcast under it. That has a moment with
nothing scheduled, so it is refused close to kickoff and the reply says so:
wrong padding on a game you are recording beats no recording of it.

## Canceling

Anything CouchElephant booked can be canceled from the same panel. It deletes
the subscription in Plex and forgets the airing. If the recording had already
started, it says so, because Plex keeps the part it captured.

Canceling a recording CouchElephant is making itself stops the tuner and
removes what was recorded so far. It is not kept as a part.

## What "already handled" means

Before booking, a pass checks whether the game is covered **now**. It skips
when:

- a pass booked this program and Plex still holds that subscription, or
- a pass booked it since the last sync, which is the moment before Plex has
  been read back, or
- Plex already has a recording of it, scheduled, running or finished.

That is why an entry can read `already booked by a pass` rather than
`will schedule`.

**The live state, never the log.** This used to answer yes to any program
that had ever been written down as scheduled. A booking can be lost after it is
made: Plex drops a subscription on its own, you cancel one, or the guide
re-times the broadcast and the pinned recording stops existing. In all three
the log still said scheduled, so the pass never looked at the game again and
nothing recorded it.

A program names one episode and so one game. The rebroadcast of a game shares
its program, which is why recording either of them counts as covering it.

## Following something the guide has not reached

Plex's guide reaches about twelve days ahead. **No guide source anywhere
reaches much further.** Schedules Direct is the licensed Gracenote reseller and
accepts a request for at most 21 days; free XMLTV feeds do 7 to 14, and the
HDHomeRun guide does 2 (14 with SiliconDust's DVR guide subscription). This is not
a licensing problem to spend money on: in August no broadcaster has decided
what airs next March, so there is nothing to sell.

So a pass for a series announced for next spring, or for the rest of a team's
season, has no guide row to match. CouchElephant holds the intention instead.

**Nothing outside the guide ever books a recording.** Only a guide airing
carries a channel, so only a guide airing can be recorded.

### Where the dates come from

| Source | Covers | Key |
| --- | --- | --- |
| TVmaze | announced series, premiere dates, networks | none, ever |
| TheSportsDB | a team's published season | none. A key raises the rate limit and the depth |
| TMDB | films and release dates | a free key you register |

TVmaze needs no key and no account, so following a series works the moment the
container starts. The other two are optional and you are only told about one if
it would add something to what you already follow.

A team's season needs no key either. The endpoint matters more than the tier:
`eventsseason.php` is capped, and `eventsround.php` is not. Walked over the
rounds it returns the whole thing, measured at 272 events across 18 NFL rounds
holding all 17 games of the team followed. This was got wrong once, in the other
direction: the capped endpoint was read as "the free tier has no seasons", which
is why the paragraph below exists at all.

The ESPN public JSON was tested and rejected, twice. It returns a full season
free and keyless, but it answers a plain client and refuses a browser user
agent. Using it would mean deliberately not looking like a browser, which is
someone else's bot protection, and it would break one day without warning. It is
also unnecessary, since TheSportsDB answers the same question with a documented
endpoint.

### Precision, and why it matters

Every date carries a precision of `time`, `day`, `month` or `year`, and is
never shown at more than that. A league publishes a kickoff, so you see a
kickoff. An announcement often gives only a month, so you see a month. Showing
"March 2027" as the first of March at midnight would put a broadcast time on
the screen that nobody published, and you would plan around it.

### Becoming a real recording

Every sync looks for each waiting item in the guide, inside a window that
matches its precision. A published kickoff must land within a day of what the
league said. A month-precision guess is a whole month wide. Without the window
a title that repeats next season would bind to an intention made this one.

Sport and everything else are matched differently, because the guide describes
them differently. A game is titled by its matchup, "Kansas City Chiefs at
Denver Broncos", with the league in `grandparent_title`, and the teams in a
JSON array on the program. That array is what a team is matched against,
using the same fold the pass engine already uses to decide what to record.

A match promotes the item. From that moment the pass behaves like any other
pass and books through the path that already existed.

### When it never arrives

If the guide reaches past the date and nothing matched, you are told which one.
That is judged against how far the guide actually reaches, not against today:
before the guide gets there, silence means a short guide rather than a missing
show.

A miss is a warning and never a deletion. A show can slip a week, so the
intention is kept and it goes on looking.
