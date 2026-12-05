# PixelBro for Android

A native Android shell (Kotlin) around the same signed web bundle the iPhone app runs (`ios_app/web`). Every screen,
theme and feature in that bundle works here too, and phones get the same remote updates you publish for the iPhones.

## Install

`PixelBro.apk` in this folder is ready to install (Android 13 or newer). Copy it to the phone and open it, or with
the phone connected over USB:

```
~/Library/Android/sdk/platform-tools/adb install -r PixelBro.apk
```

Then pair it like the iPhone app: enter a pairing code from the host.

## Updates without reinstalling

Both kinds of update come from your server, signed with the same passphrase-locked update key as the iPhone app:

- **Screens** (almost every change): the shared web bundle. Phones download it, check the signature, switch over,
  and go back by themselves if a version doesn't start. Same as on iPhone.
- **The Android app itself** (when the native part changes): a signed APK. The app downloads it, checks the
  signed manifest and the file's SHA-256, then hands it to Android's installer. The first time, Android asks to
  allow "Install unknown apps" for PixelBro; each update then shows Android's own "Update this app?" prompt
  (tap Update). Downloads happen by themselves; the install starts when you tap Install in You › App, or when
  PixelBro goes to the background (the prompt then appears when you come back).

Uploading and deploying, from the Mac:

```
cd Android && ./gradlew assembleRelease && cd ..       # only when the Android app itself changed
.venv/bin/python scripts/upload_apps.py --apk --deploy  # --apk only for a new APK; without --deploy they wait
```

The script uploads the packages to the server, which keeps them (with every past release); deploying (here with
--deploy, or Control › App updates) has the server sign them and tell open apps at once. Nothing is signed on the Mac:
release APKs are built **unsigned** and the server signs them with PixelBro's Android key, which lives only on the
server (`/opt/pixelbro/certs/android_release.jks`). Android only accepts updates signed with that same key, so the
server's copy must never be lost.

## Build

```
export JAVA_HOME=$(echo ~/Library/Java/JavaVirtualMachines/jdk-21*/Contents/Home)
./gradlew assembleRelease     # app/build/outputs/apk/release/app-release.apk
./gradlew assembleDebug       # debug build: WebView inspector and test hooks on
```

The build runs `backend/ios_update.py` to package `ios_app/web` as the built-in copy and bundles
`ios_app/update_key.pub` to pin which remote updates are accepted. Release builds come out unsigned
(`app-release-unsigned.apk`; the server signs them); each build gets a newer version code automatically (seconds since 1970).

## How it works

| Piece | File |
|---|---|
| WebView host, bridge (`window.webkit.messageHandlers.pb`, same API as the iPhone shell), request proxy | `MainActivity.kt` |
| Device key (P-256 in Android Keystore / StrongBox), pairing id, session cookies | `Identity.kt` |
| Server requests, session renewal by signed challenge | `Api.kt` |
| Built-in bundle, signed updates (Ed25519), trial and rollback | `WebAppStore.kt` |
| Live events (WebSocket) | `LiveEvents.kt` |

The page is served from `https://app.pixelbro.local`, which never touches the network: every request is answered in
the app. Requests with a body go through the bridge, because WebView doesn't show a request's body to the app. The
bridge answers only the app's own page in the main frame; pages the server sends (games) run sandboxed.

Not on Android: Apple's on-device model (chats kept on the phone, answering when the server is busy) and on-phone
pictures (Core ML). The page hides those parts on Android.

Debug test hook: `adb shell am start -n com.alexanderwitlock.pixelbro/.MainActivity --es pairCode CODE --es pairName NAME --ez resetPairing true`
