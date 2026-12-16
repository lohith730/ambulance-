# Smart Ambulance phone apps (Flutter)

One Flutter code base for the three phone apps in the design:

| App | Entry point | What it does |
| --- | --- | --- |
| Patient and family | `lib/main_patient.dart` | One-tap SOS with a 5-second cancel, location and profile, call 108, SMS fallback with no internet, family booking, live tracking, first-aid steps |
| Ambulance crew | `lib/main_crew.dart` | Trip and patient details (allergies, landmark), spoken route changes, sharing the phone's GPS every 1–2 s, vitals to the hospital, trip status |
| Driver | `lib/main_driver.dart` | Sends position and speed every 2 s; speaks "Ambulance behind you" only when the server says so. It never shows ambulance positions |

`lib/main.dart` is a single app that asks who is using the phone, handy for testing.
Screens and voice follow the language picked in Settings: English, Telugu or Hindi.

All three apps work anywhere in India. Each map shows the roads of the place the phone (or the
ambulance) is in. When a patient is somewhere the server has no roads for yet, the app asks the
server to load that place from OpenStreetMap as soon as it has the location: "Loading the roads
around you" shows until it is ready, which takes up to a minute the first time.

## Run

Start the server first (see the main README). Then, with Flutter 3.50 or newer:

```bash
flutter pub get
flutter run -d chrome --dart-define=SERVER_URL=http://localhost:8000
```

On an Android phone, the server must be reachable from the phone, for example on the same Wi-Fi:

```bash
flutter run --target lib/main_patient.dart --dart-define=SERVER_URL=http://192.168.1.20:8000
```

Build the three Android apps:

```bash
flutter build apk --target lib/main_patient.dart
```

```bash
flutter build apk --target lib/main_crew.dart
```

```bash
flutter build apk --target lib/main_driver.dart
```

The server address can also be changed in the app's Settings.

## Tests

```bash
flutter analyze && flutter test
```

## Before real use

- Plain HTTP is allowed only for the pilot (`usesCleartextTraffic` on Android, local networking on
  iOS). Use HTTPS and remove those settings for real use.
- Sign-in is built in: patients use their phone and an SMS code, the crew a user name and password
  tied to one ambulance, and drivers get an anonymous id. Tokens are kept in the phone's secure
  store. In the simulated demo the SMS code is shown on screen.
- Background location for the crew and driver apps (screen off) needs a foreground service and
  `ACCESS_BACKGROUND_LOCATION`, plus Play Store review. This version shares location while the app is open.
- The first-aid text is a placeholder and must be written and approved by doctors.
- Each app currently shares one package id (`in.pilot.smartambulance.smart_ambulance`). Give each
  its own id (Android flavors) before publishing three separate store apps.
