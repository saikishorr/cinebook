# CineBook Scanner (Android)

A one-screen app for the cinema door. Staff sign in with their CineBook staff account, scan the QR code on the
customer's ticket email (`CINEBOOK:<booking ref>`), and the screen turns **green (admit)** or **red (do not admit)**,
with the name, film, show time and seats.

The server does every check (`POST /admin/tickets/scan`, migration 022):

| Result | Meaning |
|---|---|
| VALID | Paid booking, show today and not over. It is now marked as scanned in. |
| ALREADY_ADMITTED | Scanned in before, so this is probably a copy or screenshot of the ticket. |
| NOT_FOUND | Not a CineBook ticket, or no such booking. |
| NOT_PAID / CANCELLED / SHOW_CANCELLED | The booking or the show is not valid. |
| TOO_EARLY / SHOW_OVER | Entry opens 3 hours before the start and closes when the film ends. |
| OTHER_THEATRE | A staff account limited to one theatre scanned a ticket for another. |

Any staff role can scan. Each scan-in is recorded in the audit log.

## Install

`release/CineBookScanner.apk` (about 330 KB). Copy it to the phone and open it. Allow "install unknown apps"
when Android asks. The phone needs Google Play services; the first scan downloads Google's scanner screen.
The app needs no camera permission.

## Server address

- **EC2:** `http://<elastic-ip>/api` (or `https://your-domain/api`)
- **This PC on the same Wi-Fi:** start the API so the phone can reach it, then use `http://<PC's Wi-Fi IP>:8000`
  (find the IP with `ipconfig`):
  ```powershell
  cd backend; ..\.venv\Scripts\python -m uvicorn app.main:app --host 0.0.0.0 --port 8000
  ```
  Windows Firewall will ask to allow Python on private networks; allow it.

Plain `http://` is allowed so that local testing works. Use `https://` in production.

## Build

```powershell
$env:JAVA_HOME = "C:\Program Files\Android\Android Studio\jbr"
.\gradlew.bat assembleRelease      # -> app\build\outputs\apk\release\app-release.apk
```

`local.properties` (git-ignored) must point `sdk.dir` at the Android SDK. Release builds are signed with the
local debug key so they install directly. Use your own key for the Play Store.
