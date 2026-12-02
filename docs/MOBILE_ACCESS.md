# Mobile and Chromebook access

Monkey Bot's control center is a responsive web app (PWA). The same deployed
instance is used from a Chromebook, Android phone, or iPhone; there are not
separate mobile databases or separate bot installations.

## Supported access

- **Chromebook:** open the deployed HTTPS address in Chrome. It also works in
  a normal browser tab during local development.
- **Android:** open the HTTPS address in Chrome, then use the browser menu's
  **Install app** or **Add to Home screen** action when offered.
- **iPhone:** open the HTTPS address in Safari, tap **Share**, then **Add to
  Home Screen**. Launch Monkey Bot from the new Home Screen icon.

The installed shortcut opens the same web control center in an app-like window.
A current browser is required. Use HTTPS for remote access; browsers restrict
service workers and installable app features on insecure origins (except local
development loopback addresses).

## What runs where

The phone or Chromebook is the **control screen**. It can manage accounts,
instance records, assignments, queue state, and provider lifecycle through the
authenticated API. Android emulators themselves run on a separate Linux host
with Docker and working KVM. Installing the PWA on a phone does not make that
phone host 160 emulators, and closing the browser does not stop the server-side
worker.

## Security before remote deployment

1. Deploy the API and dashboard behind HTTPS.
2. Set a long, unique `MONKEY_BOT_API_TOKEN` on the server and keep it private.
3. Do not put the API token in source control, account notes, screenshots, or
   shared devices. The dashboard currently keeps it only in the current browser
   tab's session storage.
4. Restrict server access with an authenticated reverse proxy or VPN and
   firewall rules. Do not expose Docker's socket or the emulator host's ADB
   ports to the public internet.
5. Sign out/close the browser tab on shared devices. Session storage is
   cleared when that tab session ends.

## Current implementation boundary

This is a responsive browser control center, not a native iOS/Android app.
Mobile access to management screens is supported by the web layout; live
emulator streaming and touch-to-Android remote control still need a secure
remote-viewing layer and have not been declared production-ready.
