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

The browser screens use the Archivo typeface (SIL Open Font License, `web/fonts/OFL.txt`),
served from `web/fonts/`, so they need nothing from Google or another font service.

## Phone apps

The Flutter patient, ambulance crew and driver apps are in [`mobile/`](mobile/README.md). They use
the same server API as the browser screens.

## Put the test version online (free: Render + Vercel)

The server runs on Render's free plan and the screens on Vercel. Vercel cannot run the server
itself: it only runs short functions, so it cannot keep the simulation going or hold the live
connections that move the ambulance on the map. Everything below is free, with no card needed.

**1. TomTom key (live traffic, optional).** Sign up at <https://developer.tomtom.com> and copy the
API key. The free plan allows 20,000 traffic requests a month; the server uses at most 25 an
hour (about 18,600 a month), asking first about roads ahead of moving ambulances. Without a key
the traffic is simulated.

**2. Server on Render.** In <https://render.com>: **New → Blueprint**, pick this repository. Render
reads `render.yaml` and asks for:
- `DEMO_PASSWORD`: the password for the demo staff accounts. Choose one: the site is public.
- `TOMTOM_API_KEY`: the key from step 1, or leave it empty.
- `CORS_ORIGINS`: leave it empty for now.

The build downloads the real Hyderabad roads from OpenStreetMap; if that fails, the simulated grid
is used. When the build is done, note the address, for example `https://smart-ambulance-api.onrender.com`,
and open `…/api/auth/config` to check it answers. The free server sleeps after about 15 idle minutes;
the first visit after that takes about a minute.

**3. Screens on Vercel.** In <https://vercel.com>: **Add New → Project**, import this repository, keep
the root directory as it is (`vercel.json` sets the rest), and add the environment variable
`API_URL` = the Render address from step 2. Deploy. The screens are at the Vercel address, for
example `https://smart-ambulance.vercel.app/dispatcher.html`.

**4. Lock the server to your screens (optional).** Back in Render, set `CORS_ORIGINS` to the
exact address your Vercel site opens at: copy it from the browser's address bar, with `https://`
and no `/` at the end, for example `https://server-mu-two-90.vercel.app`. Separate several with
commas. `https://*.vercel.app` also allows Vercel's preview addresses. A wrong address blocks the
site completely: the screens then say "The server refuses this site". To undo it, delete the setting.

**What testers do:** open the Vercel address.
- **Patient app:** any 10-digit number. The sign-in code is shown on screen, because no SMS is sent.
- **Staff screens:** `dispatcher`, `hospital-H1`, `crew-A1` and so on, with your `DEMO_PASSWORD`.

The Render server can also serve the screens itself at `…/web/`.

The phone apps can use the same server:

```bash
flutter run --target lib/main_patient.dart --dart-define=SERVER_URL=https://smart-ambulance-api.onrender.com
```

What this test version is not:
- **No saved history:** the free Render server has no disk, so a restart starts fresh. Set
  `DATABASE_URL` to a free PostgreSQL database, for example from Neon, to keep history.
- **Simulated people:** the hospitals, ambulances and patients are demo data, and the other
  cars are simulated. With a TomTom key they drive at the real speeds where TomTom has data.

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

### Creating an account

Every staff sign-in box has a **Create account** tab: your name, role, where you work (the
hospital, ambulance or police post), a user name and a password of at least 8 characters.
The account is saved in the database (`accounts` table), so it survives restarts, and you are
signed in straight away.

- **Test site (`SIMULATE=1`):** anyone can create an account, the same as the public demo accounts.
- **With `SIGNUP_CODE` set** (Render, **Environment**): the form asks for that code. Give it
  only to your staff. Do this before any real use.
- **Real use without `SIGNUP_CODE`:** sign-up is off; add accounts with `python -m app.auth add`.
- Sign-up tries are limited to 10 an hour per network, right or wrong, so the code cannot be guessed.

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

## Keeping the record (database)

With `SIMULATE=0` the server keeps everything in a database, so a restart loses nothing:
- medical profiles;
- every emergency with its events, triage, vitals and times;
- alerts, road reports and hospital beds;
- ambulance positions;
- each road's learned usual speed by weekday and 15-minute slot, and the ambulance time factor.

Driver-app positions are not kept.

After a restart, open trips carry on. Tracking links keep working, ambulances stay busy, roads
stay blocked until cleared, and trips under way get a route planned again from where the
ambulance is now. Closed trips stay in the database as history but leave the screens.

| `DATABASE_URL` | Database |
| --- | --- |
| not set | `server/data/ambulance.db` (SQLite, nothing to install) |
| `sqlite:///path/file.db` | SQLite at that path |
| `postgresql://user:password@host/dbname` | PostgreSQL or Supabase (see below) |

### Supabase (free hosted PostgreSQL)

On Render's free plan the server's disk is wiped at every restart, so without a database the
test version forgets its trips. Supabase's free plan keeps them:

1. At supabase.com, create a project. Pick the region nearest your Render server (Render's
   default is Oregon, so "West US"). Every save travels between the two, and a far region
   makes each one slower.
2. In the project, click **Connect** and copy the **Session pooler** connection string. Render's
   network cannot reach the "Direct connection" address. Put your database password in place
   of `[YOUR-PASSWORD]`. If the password has symbols such as `@` or `#`, choose a new one made
   of letters and digits, or URL-encode it.
3. On Render, open the service, then **Environment**. Add `DATABASE_URL` with that string and
   save. The server restarts and makes its tables. To make them by hand instead, paste
   `server/db/supabase.sql` into Supabase's **SQL Editor** and run it. It is safe to run more
   than once. (`python -m app.store sql` prints the same script.)
4. On the dispatcher screen, **How the test is going** should now show **Saved in: supabase**.

The screens get their live updates from the server itself, so Supabase Realtime is not needed.
The server turns on row level security for its tables with no rules. That stops Supabase's
public API key from reading the medical data, while the server, which owns the tables, still
can. Do not turn it off. A free Supabase project pauses after a week with no use; restore it
from the Supabase dashboard.

The tables are made on first start. The simulated demo starts fresh each time unless
`DATABASE_URL` is set. Set it there too to try a restart: simulated time carries on from where it stopped.

A patient can delete their own medical profile (`DELETE /api/profiles/{id}`). New profiles get
random ids, so an old trip never points at someone else's profile.

To run the storage tests on PostgreSQL as well as SQLite:

```bash
TEST_DATABASE_URL=postgresql://postgres@127.0.0.1:5432/test python -m pytest -q tests/test_store.py
```

## The map

The screens use MapLibre GL JS (BSD-3, in `web/vendor/maplibre/`) with the free OpenFreeMap
"positron" style, so the whole of India can be panned and zoomed with no API key. Country
borders are hidden: maps shown in India must use the official boundary, and OpenStreetMap's
does not match it. If the tiles cannot be reached, the screens fall back to the roads alone on a
plain background. Icons are from Lucide (ISC licence, `web/vendor/LUCIDE-LICENSE.txt`).

### Anywhere in India

The server starts with one area of roads, the pilot area. When an SOS, or a phone that has just
found its location, comes from a place more than `SERVICE_RADIUS_M` (default 1500) metres from
any loaded road, the server loads that place on demand (`server/app/areas.py`):

- It downloads the roads in a square of about 2.8 × 2.8 km around the place (side set by
  `AREA_HALF_SIDE_M`, default 1400). The roads, the hospitals there and the name of the place come
  from OpenStreetMap, through the public Overpass servers, tried in turn (`OVERPASS_URLS`).
- Up to four real hospitals become destinations. Their names are real, but their beds and
  waiting times are invented and labelled "(demo beds)". If the map has no hospital there, a
  demo hospital is used.
- Two demo ambulances (ALS and BLS, numbers `DEMO R1-1` and so on), three police posts and 15
  simulated cars are added. In demo mode they get demo accounts too, for example `crew-R1A1` and
  `hospital-R1H1`.
- The first SOS from a new place takes up to a minute. After that, the place works like the
  pilot area. The SOS screen starts loading as soon as the phone knows where it is, so loading
  usually finishes before the 5-second countdown ends.
- Each loaded place is a separate area with its own roads. No route crosses from one area to
  another, and a trip only uses the ambulances and hospitals of its own area.
- Loaded places are saved in the database (`areas` table, compressed), so a restart does not
  download them again.
- At most `MAX_AREAS` (default 6) places stay loaded. When a new place needs room, the one used
  longest ago that has no trip under way is unloaded. At most `AREAS_PER_HOUR` (default 30) new
  places are loaded per hour.

The server refuses an SOS, with a message to call 108, from outside India or from a place where
OpenStreetMap has almost no roads. It answers "map service busy" (HTTP 503) when no Overpass
server responds. `AUTO_AREAS=0` turns all of this off; it is on by default when `SIMULATE=1`.
The phone apps in `mobile/` do the same. The patient app starts loading a new place as soon as it
has the phone's location. The crew app shows the roads where its ambulance is, and the driver app
shows the roads where the car is.

API: `GET /api/areas` lists the loaded places. `GET /api/network?area=R1` returns one place's
roads. `POST /api/areas/prepare {lat, lng}` loads a place ahead of time and needs any sign-in.
`GET /api/state?areas=base,R1` sends traffic for those areas only.

## Use a real map (OpenStreetMap)

The Hyderabad pilot area is already included (`server/data/hyderabad_pilot.osm.json`: 1,835
junctions, about 260 km of road; map data © OpenStreetMap contributors, ODbL). Start with
`CITY=data/hyderabad_pilot.json`; on Render this happens on its own. Demo hospitals and
ambulance bases are placed at main-road crossings (`main_road_within_m` in the city file), so
trips do not start or end down a side lane. For another area:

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

## Live traffic (TomTom free plan, or Google Routes API)

**TomTom (free):**

```bash
TOMTOM_API_KEY=... uvicorn app.main:app --port 8000
```

For each chosen road the server asks TomTom's Traffic Flow Segment Data for the speed at the
middle of the road. It keeps the answer only when TomTom's road passes within 40 m of ours, and
it uses the answer's direction to decide which side of a two-way road the speed is for. A road
TomTom reports closed is set to walking pace. Answers with low confidence are dropped. The budget
defaults to 25 requests an hour, which keeps a month under the free 20,000. With the simulation on,
simulated cars drive at TomTom's speed on roads it has measured.

**Google Routes API (billed):**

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
| Road segments of 100–500 m from a real map; map service live traffic first (TomTom free plan or Google) | `app/osm.py`, `app/city.py`, `app/live_traffic.py` |
| Data stored: profiles, emergencies, vitals, alerts, reports, beds, usual speeds; SQLite or PostgreSQL; survives restarts | `app/store.py`; fuller PostGIS design in `server/db/schema.sql` |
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

- **Mappls.** Only the Google Routes traffic feed is written; a Mappls feed would plug in the same way.
- **MQTT, Redis and Firebase push.** WebSockets carry live updates; there is no push to a phone
  whose app is closed, and one server process holds live state (no Redis, so no second server yet).
- **HTTPS and an SMS provider.** Run the server behind an HTTPS proxy (tokens must not travel in
  plain text), and connect an SMS provider for patient sign-in codes.
- **First-aid text.** The steps shown are placeholders and must be written and approved by doctors.

This system works alongside the 108 service and does not replace it. It does not diagnose
disease or control traffic signals.
