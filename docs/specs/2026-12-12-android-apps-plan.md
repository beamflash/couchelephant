# Android apps: future plan (owner, 2026-12-12)

Status: **started 2026-12-25** on the owner's go. The decisions are in the private
`couchelephant-android` repository, `docs/DESIGN.md`. Below is the first plan.

## Goal

The same native experience on Android that the Apple apps give: Google TV,
Android tablets, Android phones and foldables. Same screens, same behavior,
same server, same pairing. Not a wrapper around the web page.

## The app

- **One Android app** for every Android device, with a layout per device type
  (phone, tablet, foldable, TV), the way the Apple apps share one codebase.
- **Kotlin and Jetpack Compose**, with **Compose for TV** for the Google TV
  layout (focus and remote navigation built in).
- **Media3 (ExoPlayer)** for playback, with **our own controls** on top: the
  same approach as the Apple TV player in 1.5.75. Program start and end times
  on the bar from the first second, Play/Pause and Select always working,
  scrubbing held to what is recorded, Skip ad, captions, Go to live.
- **Adaptive layout** with Jetpack WindowManager: window size classes for
  phone, tablet and desktop windows; fold posture and hinge for foldables.
- **Same server API** as the Apple apps (`/api/tv/...`), no server changes
  expected beyond what a second client family turns up.

## Feature parity with the Apple apps

| Area | Apple today | Android plan |
|---|---|---|
| Finding the server | Bonjour (`_couchelephant._tcp`), typed address, QR | Android NSD for the same service, typed address, QR scan |
| Pairing | Short code approved on the server | The same |
| Home, Guide, Recordings, Settings | Yes | The same sections and names |
| Live TV and recordings player | Own controls on AVPlayer | Own controls on Media3 |
| Multiview | TV and iPad | Google TV and tablets first; phones if it fits |
| Problem reports | Built in, encrypted | The same report format and keys |
| Background play | iPhone and iPad | Phones and tablets (media session, notification controls) |
| Top Shelf | Apple TV | Google TV home screen channel ("Watch Next" / programs row) |

## How we test

| Device | Test means | Confidence |
|---|---|---|
| Android tablet | Owner's real tablet: touch, video decode, performance | High |
| Android phones | Emulator phone profiles, plus the tablet for real decode and touch | High |
| Foldables | Emulator Pixel Fold profiles (folded, unfolded, hinge posture) | Good |
| Google TV | Official Google TV emulator with a remote (D-pad, select, back, play/pause) | Fair: layout and focus yes, real performance no |

- The emulator runs on bigboss (`android-emu`, ADB :5555). Add Google TV,
  tablet and Pixel Fold system images beside the phone one.
- Automated UI tests (Compose UI tests and Espresso) run each layout size, the
  same way the Apple app runs XCUITest on simulators. Every bug fixed gets a
  test, as on Apple.
- Screenshots for the Play Store come from those test runs, like the App Store
  pictures.

## Known risks (only real hardware shows them)

1. **Cheap Google TV sticks.** Weak CPUs and uneven codec support can stutter
   on live TV. The emulator runs on a fast PC and hides this. Biggest risk.
2. **HDMI frame-rate switching and real remotes** (voice buttons, other
   brands' remotes).
3. **Phone makers' changes to Android** (Samsung and others): background play
   and battery limits behave differently.
4. **Google Play review for TV apps** has its own quality rules (remote-only
   navigation, a TV banner, no touch-only controls). Plan for one or two
   review rounds.

## Plan, in order

1. **Groundwork:** project, server discovery and pairing, Home and Guide on
   phone and tablet. Test on the emulator and the owner's tablet.
2. **Player:** live TV and recordings with our own controls; captions; Skip ad;
   the same regression list as the Apple player (Play/Pause in every state,
   first bar shows program times, scrub limits, Skip ad while paused).
3. **Tablet and foldable layouts**, then **Google TV** (focus, remote, home
   screen row).
4. **Reports, background play, Multiview.**
5. **Play Store:** internal testing track for the owner, then closed testing,
   then release. Store pictures from the test runs.
6. **After release:** depend on user reports (the in-app report) and, if the
   product gets traction, buy hardware. First purchase: one budget Google TV
   stick (about $30 to $100), because it covers the biggest risk.

## Not in this plan

- Fire TV (Amazon's Android fork) and Android Auto: later, if users ask.
- Server changes beyond fixes that a second client family reveals.
