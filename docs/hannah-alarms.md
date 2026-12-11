---
title: Hannah Alarms
description: Set and manage one-time alarms on an Android phone from Kindroid.
kind: guide
scope: voice-harness
status: current
reviewed: 2026-12-11
---

# Hannah Alarms

Hannah Alarms manages one-time alarms on one paired Android 12 or later phone.
It has its own Kindroid App registration, Office PC service, and phone APK.

## Office PC

Run the bridge with Python 3.11 or later. Generate two different random URL-safe
tokens of 32–128 characters. Supply the first as the
HANNAH_ALARMS_APP_TOKEN environment variable and the second as
HANNAH_ALARMS_PHONE_TOKEN. Keep the keys in private storage. Use a private state
directory outside the App repository.

    py -3 office_bridge.py --state C:\private\hannah-alarms

The bridge serves two loopback addresses. Publish 127.0.0.1:8791 through a
dedicated public HTTPS route for Kindroid. Publish 127.0.0.1:8792 through a
private Tailscale Serve route scoped to your phone. The public route accepts
/v1/hannah-alarms. The phone listener handles commands and receipts.

Review the existing Serve and Funnel routes before publishing. For example, on
an Office PC with free HTTPS ports 443 and 9444, use these commands.

    tailscale serve --bg --https=9444 http://127.0.0.1:8792
    tailscale funnel --bg --https=443 http://127.0.0.1:8791

Funnel allows 443, 8443, and 10000. If Hannah Tasks already uses the public
port 10000, add the alarm path to that listener. The task root and alarm path
then address their respective loopback listeners.

    tailscale funnel --bg --https=10000 --set-path=/v1/hannah-alarms http://127.0.0.1:8791/v1/hannah-alarms

Map any custom public gateway to the app listener only.

## Kindroid

Keep kin.json and main.js at the root of the separate App repository. Replace
alarms.example.com in both manifest grants with the alarm Funnel's hostname
and, for 8443 or 10000, its port. The App uses Kindroid's TCP relay on those
ports and verifies the Office PC TLS certificate.

Use an independent KIN_PROGRAM such as hannah-alarms. Upload using the same
Kindroid CLI as Hannah Tasks.

    node <path-to-kin.mjs> send .

Review the grants in Kindroid's **Apps** screen, enter the App token as
**alarms-token**, and attach the App to the intended Kin for one-on-one chat.
Set and reschedule at least five minutes ahead. Use **List alarms** to get real
alarm IDs for edits and deletions. The list comes from the phone and contains
all currently scheduled alarms. A queued or uncertain response means the app
has yet to confirm the change. Check the phone list before repeating a change.

## Android

Build the **Hannah Alarms** APK from the Voice Harness checkout with JDK 17 and
Android SDK platform 36. It installs alongside the voice-call app.

    .\android\gradlew.bat -p android :alarms:assembleDebug :alarms:lintDebug

Install android/alarms/build/outputs/apk/debug/alarms-debug.apk. In the app,
allow notifications, exact alarms, and full-screen alerts. Enter the private
Office PC HTTPS origin and the phone token, then select **Connect**. Leave the
connection enabled to receive changes with the screen closed. For an idle
handset, use **Battery optimization settings** to allow background network
access for Hannah Alarms if required by the device. Tailscale must be connected.

Android handles ringing offline after the phone confirms an alarm. The ringing
screen and heads-up notification both have **Dismiss**. After a reboot, unlock
the phone before the alarm is due so Android can restore its schedule. Open
Hannah Alarms after a reboot to resume receiving new commands. Changes expire
if the phone is unavailable for five minutes for set or edit, two minutes for delete,
or if the requested time arrives first. **List alarms** reports an unavailable
phone when it cannot retrieve a current list.

## Verification

The offline fixture covers the Kindroid relay, authentication scope, all four
actions, duplicate requests, and uncertain delivery. Run it from the harness
with .\scripts\test.ps1 -Pattern test_hannah_alarms.py.

On a fresh, disposable Android emulator, build the test APK with
:alarms:assembleDebugAndroidTest. Install it alongside the debug APK, allow
notifications and exact alarms, and run the local scheduling fixture.

    adb -e shell am instrument -w com.voiceharness.alarms.test/com.voiceharness.alarms.AlarmFixture

For handset acceptance, close the screen and let the locked phone enter idle.
Set an alarm five minutes ahead and wait for confirmation. List it, edit it and
list it again. Disconnect the network and verify that it rings only at the
edited time and that **Dismiss** stops it. Reconnect and verify that deleting
another alarm removes it from the list and prevents it from ringing.

Live Kindroid acceptance is separate. Use an approved disposable conversation
to exercise set, edit, list, and delete against the paired test phone.
