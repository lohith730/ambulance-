# Smart Ambulance System with Traffic Prediction

A working pilot of the design in *Smart Ambulance System with Traffic Prediction*. It connects
the patient, ambulance, traffic police, drivers and hospital through one central server that
estimates traffic, predicts it a few minutes ahead and routes the ambulance to a suitable hospital.

This build runs on one computer, with a **simulated city** (6 × 6 junctions about 400 m apart in
Hyderabad, 3 hospitals, 4 ambulances, 4 police junctions, 60 driver-app cars and a few parked
phones). Each phone app is a browser screen here; the Flutter apps would call the same API.

## Run it

```bash
cd server
pip install -r requirements.txt
SIM_SPEED=4 uvicorn app.main:app --port 8000
```

Open <http://localhost:8000>. `SIM_SPEED` is how many times faster than real time the simulation
runs (default 4). `SIMULATE=0` turns the simulation off, so only real app data moves things.

### Demo in 2 minutes

1. Open **Dispatcher** in one tab and **Patient app** in another.
2. In the patient app, tap the map to set your location and press **SOS**. You can cancel within 5 seconds.
3. On the dispatcher screen, click the new emergency, answer the call-back questions and press
   **Dispatch**. If nobody answers, press **No answer**; this also happens on its own after 90 s.
4. Open the **family view** link to watch the ambulance move with its arrival time.
5. With **Block road** selected, click a road on the ambulance's route: the route changes at once
   and the crew hears "Road ahead blocked. New route."
6. Open **Hospital**, **Traffic police** and **Ambulance app** to see the pre-alert, vitals and junction alerts.

## What is implemented, and where

| From the document | Where |
| --- | --- |
| SOS with location and medical profile; SMS fallback; family booking; 5-second cancel; Telugu, Hindi, English | `web/sos.html`, `POST /api/sos`, `POST /api/sms` |
| Dispatcher call-back (consciousness, breathing, bleeding, chest pain); no answer → emergency | `app/dispatch.py: assess`, `web/dispatcher.html` |
| Assign the available, suitably equipped ambulance with the shortest predicted travel time | `app/system.py: _assign` |
| Traffic estimation: 3-minute median of moving vehicles, < 3 vehicles → map service or past data, clear/slow/jammed bands, jammed only after 2 min under 40 % | `app/traffic.py` |
| Prediction `v_pred = w·v_now + (1−w)·v_usual`, `w = e^(−h/15)` | `app/traffic.py: predict_speed` |
| Route by summing predicted segment times for when the ambulance reaches each segment | `app/routing.py: Router.fastest` |
| Automatic rerouting: every 60 s and at once on a report; 60 s and 10 % saving; 2-minute hold; next turn ≥ 200 m; blocked → switch at once; voice message | `app/routing.py: should_reroute`, `app/system.py: check_reroute` |
| Driver alerts: ≤ 500 m ahead on the route, ≤ 25 m from the line, heading within 45°, once per trip | `app/alerts.py: driver_should_alert` |
| Police alerted about 90 s before the ambulance reaches their junction | `app/alerts.py: police_to_notify` |
| Hospital ranking by specialty, free bed and travel plus waiting time; accept/decline; bed data age | `app/dispatch.py: rank_hospitals`, `web/hospital.html` |
| Vitals (SpO2, pulse, BP, breathing, temperature, consciousness, sugar, ECG) to the hospital before arrival | `web/ambulance.html`, `POST /api/emergencies/{id}/vitals` |
| Live tracking over WebSocket, random link code that stops working when the trip ends, last-update age | `web/track.html`, `/ws/track/{code}` |
| Road reports (accident, block, flooding, procession) remove a road until cleared | `POST /api/reports`, `web/police.html` |
| Ambulance time factor learned from recorded trips; prediction error vs current speed alone | `app/system.py: _segment_done`, `GET /api/metrics` |
| Tables from "Data stored" | `server/db/schema.sql` |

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

- **Real map data and traffic.** The city is a generated grid. For the pilot, load road segments
  from OpenStreetMap or Mappls into `road_segments`, and feed `TrafficModel.set_map_speed` from the
  Google Maps or Mappls traffic API.
- **Flutter apps, MQTT, Redis, Firebase push and PostgreSQL.** The browser screens and in-memory
  state stand in for them; the API and WebSocket channels are the same ones the apps would use.
- **Login, HTTPS and ambulance verification.** These are needed before any real use.
- **First-aid text.** The steps shown are placeholders and must be written and approved by doctors.

This system works alongside the 108 service and does not replace it. It does not diagnose
disease or control traffic signals.
