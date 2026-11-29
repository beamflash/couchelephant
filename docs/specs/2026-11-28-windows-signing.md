# Signed Windows installer and server

Status: built 2026-11-28. Piece 1 of `2026-11-27-january-launch.md` (the
Windows half). The owner approved Azure signing at $9.99 a month and asked
that the Windows server itself is signed, not only the installer.

## Why

An unsigned installer gets the SmartScreen "Windows protected your PC" page,
and Smart App Control (Windows 11) blocks unsigned programs outright. The
server runs as a service and loads ffmpeg, comskip and many Python libraries;
any one of them unsigned can be blocked.

## Account (set up once, by hand)

- Azure Artifact Signing, Basic ($9.99 a month, 5,000 signatures). Microsoft
  account robby@beamflash.com, subscription 2b434d4e-...-48f61c9d88bb.
- Resource group and account `beamflash-signing`, West Central US, endpoint
  `https://wcus.codesigning.azure.net/`.
- Identity: Individual (the owner is a sole proprietor for now), validated
  2026-11-28. Certificate profile `couchelephant`, Public Trust. Subject
  `CN=Robert Brown, O=Robert Brown, L=Kansas City, S=ks, C=US`. A Beamflash
  organization validation can replace it later; the publisher name then
  changes and SmartScreen reputation starts again.
- GitHub reaches Azure with no stored secret: app registration
  `couchelephant-github-signing` trusts GitHub's OIDC token for subject
  `repo:beamflash/couchelephant:environment:signing` and, because this repo
  uses GitHub's immutable subject format, also
  `repo:beamflash@279131547/couchelephant@1466229567:environment:signing`.
  It holds only the
  "Artifact Signing Certificate Profile Signer" role on the account.
- GitHub environment `signing` admits only `v*` tags and holds the three
  Azure ids as variables.

## What the build does

On a release tag only (other runs build the same installer unsigned):

1. After both PyInstaller builds and the WinSW download,
   `packaging/windows/sign_list.ps1` lists every .exe, .dll and .pyd under
   the server, the tray and WinSW that has no valid signature. Files a vendor
   already signed keep theirs.
2. The Artifact Signing action signs that list (SHA256, Microsoft's RFC 3161
   timestamp, so signatures stay valid after the certificate's short life).
3. Inno Setup builds the installer from the signed files. Its `SignTool`
   (`packaging/windows/inno_sign.ps1`, the same signing module, Azure CLI
   credential only) signs the uninstaller it writes and then the finished
   installer, and stops the build if either comes back unsigned.
4. `packaging/windows/check_signed.ps1` fails the build unless every program
   file has a valid signature, the ones we signed carry a timestamp, and the
   installer, `couchelephant.exe`, `CouchElephantTray.exe` and the service
   wrapper carry Robert Brown's signature.
5. The installer test then installs and runs the signed build.

## Left as it is

- macOS signing (Developer ID, notarisation) is the other half of piece 1.
