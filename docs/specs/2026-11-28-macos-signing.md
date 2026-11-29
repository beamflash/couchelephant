# Signed and notarized Mac app

Status: built 2026-11-28. Piece 1 of `2026-11-27-january-launch.md` (the
macOS half; the Windows half is `2026-11-28-windows-signing.md`).

## Why

An unsigned, unnotarized dmg makes macOS say the app "cannot be checked for
malicious software". The owner had to right-click and choose Open, or approve
it in System Settings. On macOS 15 and later the right-click path is gone and
System Settings is the only way. A Developer ID signature plus Apple's
notarization ticket removes the warning.

## Account (set up once, by hand)

- Apple Developer team `R2WL3RVV3S` (Robert Brown, Account Holder
  admin@beamflash.com). The membership pays for Developer ID; no extra cost.
- Certificate: Developer ID Application (G2), id `AA9P44V2H4`, subject
  `Developer ID Application: Robert Brown (R2WL3RVV3S)`, expires 2027-12-28.
  Only the Account Holder may create one, so it was made on
  developer.apple.com from a CSR; the App Store Connect key gets
  "This operation can only be performed by the Account Holder".
- The private key, certificate and .p12 (with its export password) are in
  Vaultwarden item "CouchElephant Developer ID Application".
- Notarization uses the team's App Store Connect API key `JBV5228N5V`.
- GitHub environment `signing` (only `v*` tags) holds the five secrets:
  `MACOS_DEVID_P12` (base64 .p12), `MACOS_DEVID_P12_PASSWORD`, `ASC_KEY_ID`,
  `ASC_ISSUER`, `ASC_KEY_P8`.

## What the build does

The macOS job takes the `signing` environment on a version tag. Other runs
have no secrets and build the same dmg unsigned, with a warning.

1. Imports the .p12 into a throwaway keychain.
2. `packaging/macos/sign_and_notarize.sh` signs every Mach-O file inside the
   app with the hardened runtime and a timestamp, then the app with its
   entitlements, notarizes it and staples the ticket.
3. Builds the dmg, signs it, then notarizes and staples the dmg too (a
   signed but unnotarized dmg still warns when opened).
4. Checks what a Mac will see and fails the build if any check fails:
   `stapler validate` and `spctl --assess --type open` on the dmg,
   `spctl --assess --type execute` and `stapler validate` on the app inside
   it, and the `Authority=Developer ID Application: Robert Brown (` line on
   both.

## Renewal

The certificate expires 2027-12-28. Before then, make a new one the same way
and replace the two `MACOS_DEVID_P12` secrets. Apps signed before expiry keep
working, because every signature carries a timestamp.

## Later

- A Beamflash organization membership would change the publisher name.
