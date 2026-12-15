# Smart Ambulance System with Traffic Prediction

A working pilot of the design in *Smart Ambulance System with Traffic Prediction*. It connects
the patient, ambulance, traffic police, drivers and hospital through one central server that
estimates traffic, predicts it a few minutes ahead and routes the ambulance to a suitable hospital.

It runs on one computer. By default it uses a **simulated city** (6 × 6 junctions about 400 m apart
in Hyderabad, 3 hospitals, 4 ambulances, 4 police junctions, 60 driver-app cars and a few parked
phones). It can also load **real roads from OpenStreetMap** and take **live traffic from the
Google Routes API** (see below). Each phone app has a browser screen here, and the Flutter
patient, crew and driver apps in [`mobile/`](mobile/README.md) use the same API.

## Run it

```bash
cd server
pip install -r requirements.txt
SIM_SPEED=4 uvicorn app.main:app --port 8000
```

Open <http://localhost:8000>. `SIM_SPEED` is how many times faster than real time the simulation
runs (default 4). `SIMULATE=0` turns the simulation off, so only real app data moves things.

Every screen asks you to sign in (see [Sign-in](#sign-in-and-who-sees-what)). In the simulated
city there are demo accounts with the password `demo`: `dispatcher`, `hospital-H1`…`H3`,
`crew-A1`…`A4` and `police-<junction id>`. Patients sign in with a demo phone number, for example
`98480 00001`; no SMS is sent, and the code is shown on screen.

### Demo in 2 minutes

1. Open **Dispatcher** in one tab (sign in as `dispatcher` / `demo`) and **Patient app** in another
   (phone `98480 00001`, then the code shown).
2. In the patient app, tap the map to set your location and press **SOS**. You can cancel within 5 seconds.
3. On the dispatcher screen, click the new emergency, answer the call-back questions and press
   **Dispatch**. If nobody answers, press **No answer**; this also happens on its own after 90 s.
4. Open the **family view** link to watch the ambulance move with its arrival time.
5. With **Block road** selected, click a road on the ambulance's route: the route changes at once
   and the crew hears "Road ahead blocked. New route."
6. Open **Hospital**, **Traffic police** and **Ambulance app** to see the pre-alert, vitals and junction alerts.

## Phone apps

The Flutter patient, ambulance crew and driver apps are in [`mobile/`](mobile/README.md). They use
the same server API as the browser screens.

## Sign-in and who sees what

| Who | Signs in with | Sees and can do |
| --- | --- | --- |
| Patient or family | Phone number and a one-time SMS code | Their own profile and relatives' profiles that list them as emergency contact; SOS with those; their tracking link |
| Dispatcher | User name and password | Everything: all emergencies, triage, road reports, metrics |
| Hospital staff | User name and password | Their own hospital: beds, accept/decline, incoming patients' medical details and vitals. Not the caller's phone or address |
| Ambulance crew | User name and password, tied to one ambulance | That ambulance's trip, the patient's details and phone, sending its GPS, vitals, trip status, road reports |
| Traffic police | User name and password, tied to one junction | Alerts for their junction, where ambulances are going, road reports. No patient details |
| Driver app | Nothing to type: an anonymous id | Sends position and speed; gets only alerts meant for it |
| Family with a link | Nothing: the random link code | That one trip until it ends |

Only the signed-in crew of an ambulance can send its position, so nobody else can move an
ambulance on the map or trigger alerts with it. Each rule has a test in `tests/test_auth.py`.

How it works:
- **Tokens:** signed with HMAC-SHA512 and good for 12 hours (staff) or 30 days (patients).
- **Passwords:** stored as PBKDF2-SHA512 hashes.
- **Limits:** 5 wrong passwords lock that user name for 5 minutes. SMS codes are limited to
  3 per number per 10 minutes and 5 tries each, and expire after 5 minutes.
- **Tokens on phones:** the apps keep them in Android Keystore / iOS Keychain.

For real use (`SIMULATE=0`):

```bash
export AUTH_SECRET=$(python3 -c "import secrets; print(secrets.token_hex(32))")
python -m app.auth add dispatcher1 --role dispatcher
python -m app.auth add ts09em1081 --role crew --scope A1
python -m app.auth add care-er --role hospital --scope H1
python -m app.auth add sr-nagar --role police --scope J2_2
```

- `AUTH_SECRET` is required. Without it, the server refuses to start with `SIMULATE=0`.
- Accounts are kept in `server/data/accounts.json`, or the file named by `ACCOUNTS_FILE`. That file
  is ignored by git.
- There are no demo accounts and no on-screen codes.
- Patient sign-in needs an SMS provider: set `auth.send_sms` in `app/main.py` to a function that
  sends the text. Until then, phone sign-in answers "not set up", and the app still offers Call 108.
- The SMS gateway that forwards SOS texts must send the `X-Gateway-Key` header matching `SMS_GATEWAY_KEY`.

## Use a real map (OpenStreetMap)

1. Download the roads for the pilot area once (south, west, north, east). The example is about
   2.7 × 2.7 km around Punjagutta and Banjara Hills:

   ```bash
   cd server
   python -m app.osm fetch 17.415 78.435 17.440 78.460 -o data/hyderabad_pilot.osm.json
   ```

   It prints how many junctions and road segments it built. Roads are cut at every junction and
   into parts of at most 500 m; one-way streets, roundabouts and `maxspeed` tags are respected,
   and pieces of road that cannot be driven both into and out of are dropped.

2. Edit `server/data/hyderabad_pilot.json`: the partner hospital(s), ambulance stations and police
   junctions, as latitude/longitude. Each is snapped to the nearest junction. The hospitals in the
   file are **demo data** with made-up beds and specialties. Leave `police_posts` empty and set
   `auto_police_posts` to let the server pick the busiest main-road junctions, at least 400 m apart.

3. Start the server with that city:

   ```bash
   CITY=data/hyderabad_pilot.json SIM_SPEED=4 uvicorn app.main:app --port 8000
   ```

For a different area, copy the city file, change `bbox`, `osm_file` and the places, and fetch again.
Map data is © OpenStreetMap contributors (ODbL); the map screens show this credit.

## Live traffic (Google Routes API)

```bash
GOOGLE_MAPS_API_KEY=... CITY=data/hyderabad_pilot.json SIMULATE=0 uvicorn app.main:app --port 8000
```

Every `TRAFFIC_INTERVAL_S` seconds (default 300) the server asks Routes API `computeRoutes` for a
traffic-aware drive along chosen road segments and stores the speed as the map service value.
Roads ahead of active ambulances go first, then main roads in turn. Answers whose route clearly
leaves the road (a detour) are ignored. Requests are billed per call, so they are capped at
`TRAFFIC_MAX_PER_HOUR` (default 600); `GET /api/metrics` shows usage and the last error. With
`SIMULATE=0` the clock runs in real time and nothing is simulated: positions come from the apps.

The key needs the Routes API enabled. Restrict it to that API and keep it out of the code.

## What is implemented, and where

| From the document | Where |
| --- | --- |
| SOS with location and medical profile; SMS fallback; family booking; 5-second cancel; Telugu, Hindi, English | `web/sos.html`, `POST /api/sos`, `POST /api/sms` |
| Dispatcher call-back (consciousness, breathing, bleeding, chest pain); no answer → emergency | `app/dispatch.py: assess`, `web/dispatcher.html` |
| Assign the available, suitably equipped ambulance with the shortest predicted travel time | `app/system.py: _assign` |
| Traffic estimation: 3-minute median of moving vehicles, < 3 vehicles → map service or past data, clear/slow/jammed bands, jammed only after 2 min under 40 % | `app/traffic.py` |
| Prediction `v_pred = w·v_now + (1−w)·v_usual`, `w = e^(−h/15)` | `app/traffic.py: predict_speed` |
| Route by summing predicted segment times for when the ambulance reaches each segment, found with time-dependent A* (straight-line and landmark lower bounds, so it returns the same route as Dijkstra while searching about half as many junctions) | `app/routing.py: Router.fastest` |
| Automatic rerouting: every 60 s and at once on a report; 60 s and 10 % saving; 2-minute hold; next turn ≥ 200 m; blocked → switch at once; voice message | `app/routing.py: should_reroute`, `app/system.py: check_reroute` |
| Driver alerts: ≤ 500 m ahead on the route, ≤ 25 m from the line, heading within 45°, once per trip | `app/alerts.py: driver_should_alert` |
| Police alerted about 90 s before the ambulance reaches their junction | `app/alerts.py: police_to_notify` |
| Hospital ranking by specialty, free bed and travel plus waiting time; accept/decline; bed data age | `app/dispatch.py: rank_hospitals`, `web/hospital.html` |
| Vitals (SpO2, pulse, BP, breathing, temperature, consciousness, sugar, ECG) to the hospital before arrival | `web/ambulance.html`, `POST /api/emergencies/{id}/vitals` |
| Live tracking over WebSocket, random link code that stops working when the trip ends, last-update age | `web/track.html`, `/ws/track/{code}` |
| Road reports (accident, block, flooding, procession) remove a road until cleared | `POST /api/reports`, `web/police.html` |
| Ambulance time factor learned from recorded trips; prediction error vs current speed alone | `app/system.py: _segment_done`, `GET /api/metrics` |
| Road segments of 100–500 m from a real map; map service live traffic first | `app/osm.py`, `app/city.py`, `app/live_traffic.py` |
| Tables from "Data stored" | `server/db/schema.sql` |
| Privacy: hospitals see medical details but not caller details, police see no patient data, drivers are anonymous and never see ambulances; only verified crew move an ambulance | `app/auth.py`, `app/main.py`, `tests/test_auth.py` |

The thresholds (500 m, 25 m, 45°, 90 s, 60 s, 10 %, 200 m, 2 min) are constants at the top of
`alerts.py`, `routing.py` and `traffic.py`, ready to tune during testing.

## Tests

```bash
cd server && python -m pytest -q
```

They check the document's worked example (600 m, 12 km/h now, 24 km/h usual, 10 minutes ahead →
about 18 km/h and 2 minutes), the estimation and jam rules, the reroute rules, the three-phone
alert test (only the car ahead is alerted), hospital ranking and complete simulated trips.

## Not in this pilot build

- **Map tiles.** The map screens draw the roads themselves; there is no background map image.
- **Mappls.** Only the Google Routes traffic feed is written; a Mappls feed would plug in the same way.
- **MQTT, Redis, Firebase push and PostgreSQL.** In-memory state and WebSockets stand in for them.
- **HTTPS and an SMS provider.** Run the server behind an HTTPS proxy (tokens must not travel in
  plain text), and connect an SMS provider for patient sign-in codes.
- **First-aid text.** The steps shown are placeholders and must be written and approved by doctors.

This system works alongside the 108 service and does not replace it. It does not diagnose
disease or control traffic signals.
