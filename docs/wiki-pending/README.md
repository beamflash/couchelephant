# Wiki changes waiting for the multiview release

Copy these into the wiki (`ce-wiki-pages`) when multiview is released, then
delete this folder.

- New page: `Multiview.md` (this folder).
- `_Sidebar.md`: add `- [[Multiview]]` under `- [[The apps|The-apps]]`.
- `The-apps.md`: under the list of what the apps do, add:

  > On Apple TV and iPad, **multiview** plays up to 9 live channels at once
  > (up to 4 on older Apple TVs and iPads), each on its own tuner. See
  > [[Multiview]].

- `Troubleshooting.md`: add a section:

  > ## Multiview says no free tuner
  >
  > Each channel in multiview uses a tuner, and a recording always comes
  > first. The message says what holds each tuner ("3 by multiview, 1 by a
  > recording of ..."). Remove a tile, or wait for the recording to end. A
  > second tile of a channel already on screen, or of a channel being
  > recorded, needs no extra tuner. See [[Multiview]].

- `Changelog.md`: the release's CHANGELOG lines.
