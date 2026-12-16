-- Fuller PostgreSQL + PostGIS design for a large deployment, with users, map geometry and
-- per-minute speed buckets. The running server uses the simpler tables in app/store.py
-- (SQLite or PostgreSQL), which hold the same record. Live positions would go to Redis GEO.
CREATE EXTENSION IF NOT EXISTS postgis;

CREATE TABLE users (
  id          BIGSERIAL PRIMARY KEY,
  name        TEXT NOT NULL,
  phone       TEXT NOT NULL UNIQUE,
  role        TEXT NOT NULL CHECK (role IN ('patient', 'crew', 'driver', 'dispatcher', 'hospital', 'police', 'admin')),
  language    TEXT NOT NULL DEFAULT 'en' CHECK (language IN ('en', 'te', 'hi')),
  created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Medical history is stored only with consent (Digital Personal Data Protection Act).
CREATE TABLE medical_profiles (
  user_id        BIGINT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
  blood_group    TEXT,
  allergies      TEXT,
  conditions     TEXT,
  medicines      TEXT,
  contact_name   TEXT,
  contact_phone  TEXT,
  address        TEXT,
  home           GEOGRAPHY(POINT, 4326),
  landmark       TEXT,
  photo_url      TEXT,
  consent_at     TIMESTAMPTZ NOT NULL,
  updated_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE ambulances (
  id             BIGSERIAL PRIMARY KEY,
  vehicle_no     TEXT NOT NULL UNIQUE,
  type           TEXT NOT NULL CHECK (type IN ('ALS', 'BLS')),
  status         TEXT NOT NULL DEFAULT 'available' CHECK (status IN ('available', 'busy', 'off_duty')),
  crew_phone     TEXT,
  verified       BOOLEAN NOT NULL DEFAULT false,      -- only verified ambulances can trigger alerts
  last_location  GEOGRAPHY(POINT, 4326),
  last_seen_at   TIMESTAMPTZ
);

CREATE TABLE hospitals (
  id             BIGSERIAL PRIMARY KEY,
  name           TEXT NOT NULL,
  location       GEOGRAPHY(POINT, 4326) NOT NULL,
  specialties    TEXT[] NOT NULL DEFAULT '{}',
  free_beds      INT NOT NULL DEFAULT 0 CHECK (free_beds >= 0),
  waiting_s      INT NOT NULL DEFAULT 300,
  phone          TEXT,
  last_updated   TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE emergencies (
  id               BIGSERIAL PRIMARY KEY,
  patient_id       BIGINT REFERENCES users(id),
  caller_phone     TEXT,
  location         GEOGRAPHY(POINT, 4326) NOT NULL,
  source           TEXT NOT NULL DEFAULT 'app' CHECK (source IN ('app', 'widget', 'sms', 'family')),
  ambulance_id     BIGINT REFERENCES ambulances(id),
  hospital_id      BIGINT REFERENCES hospitals(id),
  priority         TEXT CHECK (priority IN ('critical', 'urgent', 'standard')),
  status           TEXT NOT NULL DEFAULT 'requested'
                   CHECK (status IN ('requested', 'waiting', 'assigned', 'on_the_way', 'arrived', 'to_hospital', 'reached', 'closed')),
  tracking_code    TEXT NOT NULL UNIQUE,              -- long random code; link stops working when the trip ends
  triage           JSONB,
  created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
  assigned_at      TIMESTAMPTZ,
  arrived_at       TIMESTAMPTZ,
  left_scene_at    TIMESTAMPTZ,
  reached_at       TIMESTAMPTZ,
  closed_at        TIMESTAMPTZ
);
CREATE INDEX emergencies_active ON emergencies (status) WHERE status NOT IN ('reached', 'closed');

CREATE TABLE vitals (
  id             BIGSERIAL PRIMARY KEY,
  emergency_id   BIGINT NOT NULL REFERENCES emergencies(id) ON DELETE CASCADE,
  readings       JSONB NOT NULL,   -- spo2, pulse, bp, resp_rate, temp_c, consciousness, sugar_mgdl, ecg
  recorded_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE road_segments (
  id               TEXT PRIMARY KEY,
  geom             GEOGRAPHY(LINESTRING, 4326) NOT NULL,
  length_m         REAL NOT NULL CHECK (length_m BETWEEN 50 AND 600),
  free_flow_kmph   REAL NOT NULL,
  blocked_until_cleared BOOLEAN NOT NULL DEFAULT false
);
CREATE INDEX road_segments_geom ON road_segments USING GIST (geom);

-- Anonymous: no driver identity is kept here. Raw driver locations are deleted after a short period.
CREATE TABLE segment_speeds (
  segment_id     TEXT NOT NULL REFERENCES road_segments(id),
  bucket_start   TIMESTAMPTZ NOT NULL,
  median_kmph    REAL NOT NULL,
  vehicle_count  INT NOT NULL,
  source         TEXT NOT NULL CHECK (source IN ('probes', 'map', 'ambulance')),
  PRIMARY KEY (segment_id, bucket_start, source)
);

-- Usual speed for the prediction formula: by road, weekday and 15-minute slot.
CREATE TABLE usual_speeds (
  segment_id   TEXT NOT NULL REFERENCES road_segments(id),
  weekday      SMALLINT NOT NULL CHECK (weekday BETWEEN 0 AND 6),
  slot         SMALLINT NOT NULL CHECK (slot BETWEEN 0 AND 95),
  kmph         REAL NOT NULL,
  PRIMARY KEY (segment_id, weekday, slot)
);

CREATE TABLE alerts (
  id             BIGSERIAL PRIMARY KEY,
  emergency_id   BIGINT NOT NULL REFERENCES emergencies(id) ON DELETE CASCADE,
  receiver       TEXT NOT NULL,     -- anonymous driver token or police junction id
  kind           TEXT NOT NULL CHECK (kind IN ('driver', 'police')),
  sent_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
  received_at    TIMESTAMPTZ
);
