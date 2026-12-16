// Shared helpers for every screen: API calls, live sockets, the city map, languages and voice.

// The server's address. Same place as the screens by default; on Vercel, config.js sets it.
const API = (window.API_BASE || location.origin).replace(/\/+$/, "");

// ---- sign-in ----------------------------------------------------------------
// Each screen says which roles may use it. Sign-ins are kept per role, so the demo can switch
// between screens without signing in again each time.
const PAGE = { roles: [] };
let signingIn = null;

function sessions() {
  try { return JSON.parse(localStorage.getItem("sessions") || "{}"); } catch { return {}; }
}
function session() {
  const all = sessions();
  for (const r of PAGE.roles) if (all[r]) return all[r];
  return null;
}
function saveSession(x) {
  const all = sessions();
  all[x.role] = x;
  localStorage.setItem("sessions", JSON.stringify(all));
}
function dropSession() {
  const all = sessions();
  for (const r of PAGE.roles) delete all[r];
  localStorage.setItem("sessions", JSON.stringify(all));
}

async function signInFor(roles) {
  PAGE.roles = roles;
  if (!session()) await signIn();
  showWho();
  return session();
}

function signIn() {
  if (!signingIn) signingIn = doSignIn().finally(() => { signingIn = null; });
  return signingIn;
}

async function doSignIn() {
  if (PAGE.roles.includes("driver")) {  // anonymous: a random id, linked to nobody
    saveSession(await rawApi("/api/auth/driver", {}));
    return;
  }
  return new Promise((resolve) => {
    const ui = signInBox(PAGE.roles.includes("patient"), (x) => { saveSession(x); ui.veil.remove(); resolve(); });
    document.body.append(ui.veil);
    ui.veil.querySelector("input:not([hidden])")?.focus();
  });
}

const ROLE_NAMES = { dispatcher: "Dispatcher", hospital: "Hospital staff", crew: "Ambulance crew", police: "Traffic police" };
const PLACE_NAMES = { hospital: "Hospital", crew: "Ambulance", police: "Police post" };

// A labelled field. Inputs use 16 px text so phones do not zoom in on focus.
function field(label, input, hint) {
  return h("label", { class: "field" }, h("span", {}, label), input, hint ? h("small", { class: "hint" }, hint) : null);
}

function passwordInput(autocomplete) {
  const input = h("input", { type: "password", autocomplete, required: true, minlength: autocomplete === "new-password" ? 8 : null });
  const toggle = h("button", { type: "button", class: "pw-toggle", "aria-label": "Show password", onclick: () => {
    const show = input.type === "password";
    input.type = show ? "text" : "password";
    toggle.textContent = show ? "Hide" : "Show";
    toggle.setAttribute("aria-label", show ? "Hide password" : "Show password");
    input.focus();
  } }, "Show");
  return { input, box: h("div", { class: "pw" }, input, toggle) };
}

// Runs a form's request with the button busy, so a slow server never looks frozen.
async function busy(button, text, work) {
  const label = button.textContent;
  button.disabled = true;
  button.classList.add("busy");
  button.textContent = text;
  try { return await work(); } finally { button.disabled = false; button.classList.remove("busy"); button.textContent = label; }
}

function signInBox(patientPage, done) {
  const err = h("p", { class: "signin-err", role: "alert" });
  const status = h("div", { class: "si-status", hidden: true, role: "status" });
  const body = h("div", { class: "si-body" });
  const box = h("div", { class: "card signin", role: "dialog", "aria-modal": "true", "aria-labelledby": "si-title" },
    h("div", { class: "si-brand" }, brandMark(22), h("span", {}, "Smart Ambulance")),
    h("h2", { id: "si-title" }, patientPage ? "Sign in with your phone" : "Welcome back"),
    h("p", { class: "si-sub" }, patientPage ? "We send a one-time code to your mobile."
      : `This screen is for ${PAGE.roles.map((r) => ROLE_NAMES[r]).filter(Boolean).join(" or ").toLowerCase()} accounts.`),
    status, body);
  const veil = h("div", { class: "signin-veil" }, box);
  const fail = (e) => { err.textContent = e.message; };
  let cfg = {}, tab = "login";

  const render = () => {
    body.innerHTML = "";
    if (patientPage) return body.append(phoneForm());
    const modes = cfg.signup && cfg.signup !== "off" && PAGE.roles.some((r) => ROLE_NAMES[r]);
    if (modes) {
      const tabBtn = (id, text) => h("button", { type: "button", role: "tab", "aria-selected": String(tab === id), class: tab === id ? "on" : "",
        onclick: () => { tab = id; err.textContent = ""; box.querySelector("#si-title").textContent = id === "login" ? "Welcome back" : "Create your account"; render(); body.querySelector("input")?.focus(); } }, text);
      body.append(h("div", { class: "si-tabs", role: "tablist" }, tabBtn("login", "Sign in"), tabBtn("create", "Create account")));
    }
    body.append(tab === "create" && modes ? createForm() : loginForm());
    if (cfg.demo && tab === "login") body.append(h("p", { class: "si-demo" }, demoHint(cfg)));
  };

  function loginForm() {
    const user = h("input", { autocomplete: "username", autocapitalize: "none", spellcheck: "false", required: true });
    const pw = passwordInput("current-password");
    const submit = h("button", { class: "primary wide", type: "submit" }, "Sign in");
    return h("form", { class: "si-form", onsubmit: async (ev) => {
      ev.preventDefault(); err.textContent = "";
      try {
        const x = await busy(submit, "Signing in…", () => rawApi("/api/auth/login", { user: user.value.trim(), password: pw.input.value }));
        if (!PAGE.roles.includes(x.role)) throw new Error(`That is a ${ROLE_NAMES[x.role] || x.role} account. This screen is for ${PAGE.roles.map((r) => ROLE_NAMES[r]).join(" or ")}.`);
        done(x);
      } catch (e) { fail(e); }
    } }, field("User name", user), field("Password", pw.box), err, submit);
  }

  function createForm() {
    const roles = PAGE.roles.filter((r) => ROLE_NAMES[r]);
    const name = h("input", { autocomplete: "name", required: true, maxlength: 60 });
    const role = h("select", {}, ...roles.map((r) => h("option", { value: r }, ROLE_NAMES[r])));
    const place = h("select", {});
    const placeField = field("Works at", place);
    const user = h("input", { autocomplete: "username", autocapitalize: "none", spellcheck: "false", required: true, pattern: "[a-z0-9][a-z0-9._\\-]{2,31}", maxlength: 32 });
    const pw = passwordInput("new-password");
    const code = h("input", { autocomplete: "off", required: true });
    const submit = h("button", { class: "primary wide", type: "submit" }, "Create account");
    let userTouched = false;
    user.addEventListener("input", () => { userTouched = true; user.value = user.value.toLowerCase(); });
    name.addEventListener("input", () => {  // suggest a user name from the name: "Asha Rao" -> "asha.rao"
      if (!userTouched) user.value = name.value.toLowerCase().normalize("NFKD").replace(/[^a-z0-9 ]/g, "").trim().split(/\s+/).join(".").slice(0, 32);
    });
    const fillPlaces = () => {
      const list = (cfg.places || {})[role.value];
      placeField.hidden = !list;
      place.innerHTML = "";
      if (list) {
        placeField.querySelector("span").textContent = PLACE_NAMES[role.value];
        place.append(...list.map((p) => h("option", { value: p.id }, p.name)));
      }
    };
    role.onchange = fillPlaces;
    fillPlaces();
    return h("form", { class: "si-form", onsubmit: async (ev) => {
      ev.preventDefault(); err.textContent = "";
      try {
        done(await busy(submit, "Creating your account…", () => rawApi("/api/auth/register", {
          name: name.value, role: role.value, scope: placeField.hidden ? "" : place.value,
          user: user.value.trim(), password: pw.input.value, code: code.value })));
      } catch (e) { fail(e); }
    } },
      field("Your name", name),
      roles.length > 1 ? field("Role", role) : null,
      placeField,
      field("User name", user, "3 to 32 small letters, digits, dots or dashes. You sign in with it."),
      field("Password", pw.box, "At least 8 characters."),
      cfg.signup === "code" ? field("Sign-up code", code, "Your organiser gives you this code.") : null,
      err, submit,
      cfg.signup === "open" ? h("p", { class: "si-demo" }, "Test version: anyone can make an account here. On a real server the organiser sets a sign-up code.") : null);
  }

  function phoneForm() {
    const phone = h("input", { type: "tel", inputmode: "tel", autocomplete: "tel", required: true, placeholder: "98480 00001" });
    const code = h("input", { inputmode: "numeric", autocomplete: "one-time-code", maxlength: 6, required: true, placeholder: "6-digit code" });
    const hint = h("p", { class: "si-demo", "aria-live": "polite" });
    const send = h("button", { class: "primary wide", type: "submit" }, "Send code");
    const verify = h("button", { class: "primary wide", type: "submit" }, "Sign in");
    const step2 = h("form", { class: "si-form", hidden: true, onsubmit: async (ev) => {
      ev.preventDefault(); err.textContent = "";
      try { done(await busy(verify, "Checking…", () => rawApi("/api/auth/otp/verify", { phone: phone.value, code: code.value }))); } catch (e) { fail(e); }
    } }, field("Code", code), verify);
    const step1 = h("form", { class: "si-form", onsubmit: async (ev) => {
      ev.preventDefault(); err.textContent = "";
      try {
        const r = await busy(send, "Sending…", () => rawApi("/api/auth/otp", { phone: phone.value }));
        step2.hidden = false;
        send.textContent = "Send a new code"; send.className = "wide";
        hint.textContent = r.demo_code ? `Demo: no SMS is sent. Your code is ${r.demo_code}.` : "We sent a code by SMS. It works for 5 minutes.";
        code.focus();
      } catch (e) { fail(e); }
    } }, field("Mobile number", phone), send);
    const wrap = h("div", {}, step1, step2, hint, err);
    if (cfg.demo) wrap.append(h("p", { class: "si-demo" }, "Demo profiles: Ravi Kumar 98480 00001 (his contact: 98480 00002), Fatima Begum 98480 00011."));
    if (cfg.sms_signin === false) err.textContent = "Phone sign-in is not set up on this server. In an emergency call 108.";
    return wrap;
  }

  // The free server sleeps when nobody uses it. Say so, and keep trying until it answers.
  const started = Date.now();
  const check = async () => {
    try {
      cfg = await rawApi("/api/auth/config", undefined, undefined, undefined, 10000);
      status.hidden = true;
      render();
    } catch (e) {
      const waited = (Date.now() - started) / 1000;
      status.hidden = false;
      if (e.refused) {  // waiting will not help: a setting must change
        status.replaceChildren(icon("circle-alert", 18), h("div", {}, h("b", {}, "The server refuses this site"), h("div", {}, REFUSED())));
        setTimeout(check, 15000);
        return;
      }
      status.replaceChildren(h("span", { class: "spin", "aria-hidden": "true" }),
        h("div", {}, h("b", {}, waited < 90 ? "Waking the server" : "The server is not answering"),
          h("div", {}, waited < 90 ? "The free server sleeps when nobody uses it. This takes up to a minute; you can fill in the form meanwhile."
            : "Still trying. If this goes on, the server may have stopped: its owner should look at the logs on Render.")));
      setTimeout(check, 4000);
    }
  };
  render();
  check();
  return { veil };
}

function demoHint(cfg) {
  const ex = { dispatcher: "dispatcher", hospital: "hospital-H1", crew: "crew-A1", police: "police-<junction id>" };
  return `Demo accounts: ${PAGE.roles.map((r) => ex[r]).filter(Boolean).join(", ")}; ${cfg.demo_password ? `password "${cfg.demo_password}"` : "ask the organiser for the password"}.`;
}

function showWho() {
  const s = session(), n = $("nav.top");
  if (!s || !n || s.role === "driver") return;
  n.querySelector(".who")?.remove();
  n.append(h("span", { class: "who" }, h("span", {}, s.name || s.scope),
    h("a", { href: "#", onclick: (ev) => { ev.preventDefault(); dropSession(); location.reload(); } }, icon("log-out", 15), "Sign out")));
}

// When a request fails, tell "server asleep or down" apart from "server up, but it refuses this
// web address" (its CORS_ORIGINS setting). A no-cors request succeeds in the second case only.
let refusedCheck = null;
function serverRefusesThisSite() {
  if (!refusedCheck) {
    refusedCheck = fetch(API + "/api/auth/config", { mode: "no-cors", cache: "no-store" })
      .then(() => true, () => false);
    setTimeout(() => { refusedCheck = null; }, 15000);  // ask again later: the setting may change
  }
  return refusedCheck;
}
const REFUSED = () => `The server is running but refuses requests from this site, ${location.origin}. ` +
  `Whoever runs it must add this address to CORS_ORIGINS in the server settings (on Render: Environment), or clear that setting.`;

async function rawApi(path, body, method, token, timeoutMs = 30000) {
  const opts = { method: method || (body === undefined ? "GET" : "POST"), headers: {} };
  if (window.AbortSignal && AbortSignal.timeout) opts.signal = AbortSignal.timeout(timeoutMs);
  if (body !== undefined) {
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(body);
  }
  if (token) opts.headers.Authorization = `Bearer ${token}`;
  let r;
  try {
    r = await fetch(API + path, opts);
  } catch {  // offline, server asleep or down, or blocked: never show the browser's "Failed to fetch"
    const offline = navigator.onLine === false;
    const refused = !offline && await serverRefusesThisSite();
    const e = new Error(offline ? "You are offline. Check your internet and try again."
      : refused ? REFUSED()
      : "Cannot reach the server. If it was asleep it wakes in about a minute; try again then.");
    e.status = 0;
    e.refused = refused;
    throw e;
  }
  const data = await r.json().catch(() => ({}));
  if (!r.ok) {
    const e = new Error(data.detail || r.statusText);
    e.status = r.status;
    throw e;
  }
  return data;
}

async function api(path, body, method, timeoutMs) {
  try {
    return await rawApi(path, body, method, session()?.token, timeoutMs);
  } catch (e) {
    if (e.status !== 401 || !PAGE.roles.length) throw e;
    dropSession();  // expired or signed out elsewhere: sign in again, then retry once
    await signIn();
    showWho();
    return rawApi(path, body, method, session()?.token, timeoutMs);
  }
}

function live(path, onMessage, onClose) {
  let ws, stopped = false;
  const open = () => {
    const tok = session()?.token;
    ws = new WebSocket(API.replace(/^http/, "ws") + path + (tok ? `?token=${encodeURIComponent(tok)}` : ""));
    ws.onmessage = (ev) => onMessage(JSON.parse(ev.data));
    ws.onclose = (ev) => {
      if (ev.code === 4401 && PAGE.roles.length) {  // not signed in, or the wrong account
        dropSession();
        signIn().then(() => { showWho(); if (!stopped) open(); });
        return;
      }
      if (onClose && onClose(ev) === false) stopped = true;
      if (!stopped) setTimeout(open, 1500);
    };
  };
  open();
  return { stop() { stopped = true; ws && ws.close(); } };
}

const $ = (sel, root = document) => root.querySelector(sel);
const h = (tag, attrs = {}, ...kids) => {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "class") el.className = v;
    else if (v !== false && v != null) el.setAttribute(k, v);
  }
  for (const kid of kids.flat()) if (kid != null) el.append(kid instanceof Node ? kid : document.createTextNode(kid));
  return el;
};

function fmtEta(s) {
  if (s == null) return "–";
  s = Math.max(0, Math.round(s));
  if (s < 60) return `${s} s`;
  return `${Math.floor(s / 60)} min ${String(s % 60).padStart(2, "0")} s`;
}
const fmtTime = (t) => new Date(t * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });

// ------------------------------------------------------------------ map
// A real map of all of India (OpenFreeMap tiles, OpenStreetMap data) drawn with MapLibre.
// On top: the roads this server knows, coloured by traffic, plus routes and markers.
// Only the area with road data can be routed; the rest of India is shown for orientation.
const SVGNS = "http://www.w3.org/2000/svg";
const svg = (tag, attrs = {}) => {
  const el = document.createElementNS(SVGNS, tag);
  for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, v);
  return el;
};

const TRAFFIC_COLORS = { clear: "#1a8a66", slow: "#f0a202", jammed: "#d7192f", blocked: "#0e2a47" };
const ROAD_COLOR = "#9aa8a0";
const MAP_STYLE = "https://tiles.openfreemap.org/styles/positron";
const INDIA = [[68.0, 6.5], [97.5, 35.7]];  // [west, south], [east, north]
const reducedMotion = () => matchMedia("(prefers-reduced-motion: reduce)").matches;

// Fetch the base map style once. International borders are left out: maps shown in India must
// use the official boundary, which OpenStreetMap does not. If the tiles cannot be reached the
// map still works, on a plain background, with our own roads.
let styleCache = null;
function baseStyle() {
  if (!styleCache) {
    const plain = { version: 8, sources: {}, layers: [{ id: "background", type: "background", paint: { "background-color": "#eef1ec" } }] };
    const timeout = new Promise((res) => setTimeout(() => res(plain), 7000));
    const load = fetch(MAP_STYLE).then((r) => r.ok ? r.json() : plain).then((s) => {
      if (s.layers) s.layers = s.layers.filter((l) => !["boundary_2", "boundary_disputed"].includes(l.id));
      return s;
    }).catch(() => plain);
    styleCache = Promise.race([load, timeout]);
  }
  return styleCache;
}

class CityMap {
  constructor(container, network, opts = {}) {
    this.net = network;
    this.opts = opts;
    const lats = network.junctions.map((j) => j.pos[0]), lngs = network.junctions.map((j) => j.pos[1]);
    this.bounds = [[Math.min(...lngs), Math.min(...lats)], [Math.max(...lngs), Math.max(...lats)]];
    this.status = {};
    this.info = {};
    this.traffic = null;
    this.areas = new Set([network.area || ""]);   // areas whose roads are drawn ("" is the first map)
    this.areaInfo = {};                             // id -> {name, bbox}, every area the server has
    this.pending = {};
    this.routes = [];
    this.markers = {};
    this.loaded = false;
    container.innerHTML = "";
    container.classList.add("map-host");
    this.el = container;
    baseStyle().then((style) => this.start(style));
    requestAnimationFrame(() => this.animate());
  }

  padding() {
    const p = typeof this.opts.padding === "function" ? this.opts.padding() : this.opts.padding;
    return p ?? 40;
  }

  start(style) {
    const india = this.opts.fromIndia;
    this.map = new maplibregl.Map({
      container: this.el, style, attributionControl: false,
      bounds: india ? INDIA : this.bounds, fitBoundsOptions: { padding: this.padding() },
      minZoom: 3, maxZoom: 19, dragRotate: false, pitchWithRotate: false,
      cooperativeGestures: !!this.opts.cooperative,
    });
    this.map.touchZoomRotate.disableRotation();
    this.map.addControl(new maplibregl.NavigationControl({ showCompass: false }), "bottom-right");
    this.map.addControl(new maplibregl.AttributionControl({ compact: true, customAttribution: "Roads © OpenStreetMap contributors" }));
    this.map.on("load", () => this.onLoad());
  }

  static roadFeatures(net) {
    const at = {};
    for (const j of net.junctions) at[j.id] = j.pos;
    return net.segments.map((s) => ({
      type: "Feature",
      properties: { sid: s.id, main: !!(s.main || s.free_flow >= 50), road: s.road || "" },
      geometry: { type: "LineString", coordinates: (s.points && s.points.length >= 2 ? s.points : [at[s.start], at[s.end]]).map(([la, ln]) => [ln, la]) },
    }));
  }

  // Dashed outlines: the first map, plus every place loaded since (drawn or not).
  outlines() {
    const box = ([[w, so], [e, n]], pad) => ({ type: "Feature", properties: {},
      geometry: { type: "LineString", coordinates: [[w - pad, so - pad], [e + pad, so - pad], [e + pad, n + pad], [w - pad, n + pad], [w - pad, so - pad]] } });
    const fs = [box(this.bounds, 0.004)];
    for (const a of Object.values(this.areaInfo)) fs.push(box([[a.bbox[1], a.bbox[0]], [a.bbox[3], a.bbox[2]]], 0));
    return { type: "FeatureCollection", features: fs };
  }

  onLoad() {
    const m = this.map;
    this.roadFs = CityMap.roadFeatures(this.net);
    const roads = { type: "FeatureCollection", features: this.roadFs };
    m.addSource("area", { type: "geojson", data: this.outlines() });
    m.addLayer({ id: "area", type: "line", source: "area",
      paint: { "line-color": "#0e2a47", "line-width": 1.5, "line-dasharray": [3, 2], "line-opacity": ["interpolate", ["linear"], ["zoom"], 10, 0.9, 14, 0.35] } });
    m.addSource("roads", { type: "geojson", data: roads, promoteId: "sid" });
    const base = this.opts.roadColor || ROAD_COLOR;
    m.addLayer({
      id: "roads", type: "line", source: "roads", minzoom: 11,
      layout: { "line-join": "round", "line-cap": "round" },
      paint: {
        "line-color": ["match", ["coalesce", ["feature-state", "status"], "none"],
          "clear", TRAFFIC_COLORS.clear, "slow", TRAFFIC_COLORS.slow, "jammed", TRAFFIC_COLORS.jammed, "blocked", TRAFFIC_COLORS.blocked, base],
        "line-width": ["interpolate", ["linear"], ["zoom"], 12, ["case", ["get", "main"], 1.6, 0.8], 15, ["case", ["get", "main"], 4, 2.2], 18, ["case", ["get", "main"], 10, 6]],
        // Each direction is its own segment; shift it to its left-hand side (India drives on the left).
        "line-offset": ["interpolate", ["linear"], ["zoom"], 12, -0.6, 15, -1.8, 18, -5],
        "line-opacity": 0.92,
      },
    });
    m.addSource("routes", { type: "geojson", data: { type: "FeatureCollection", features: [] } });
    m.addLayer({ id: "routes-casing", type: "line", source: "routes", layout: { "line-join": "round", "line-cap": "round" },
      paint: { "line-color": "#ffffff", "line-width": ["interpolate", ["linear"], ["zoom"], 12, 6, 17, 16], "line-opacity": 0.85 } });
    m.addLayer({ id: "routes", type: "line", source: "routes", layout: { "line-join": "round", "line-cap": "round" },
      paint: { "line-color": ["get", "color"], "line-width": ["interpolate", ["linear"], ["zoom"], 12, 3, 17, 9], "line-opacity": ["get", "opacity"] } });

    this.policeMarkers(this.net);

    // Hover a road: its speed and where the number came from.
    const tip = new maplibregl.Popup({ closeButton: false, closeOnClick: false, className: "road-tip", offset: 10 });
    m.on("mousemove", "roads", (ev) => {
      const f = ev.features[0];
      m.getCanvas().style.cursor = this.opts.onSegment ? "pointer" : "";
      tip.setLngLat(ev.lngLat).setHTML("").addTo(m);
      tip.getElement().querySelector(".maplibregl-popup-content").replaceChildren(this.roadInfo(f.properties.sid, f.properties.road));
    });
    m.on("mouseleave", "roads", () => { m.getCanvas().style.cursor = this.opts.onClick ? "crosshair" : ""; tip.remove(); });
    if (this.opts.onClick) m.getCanvas().style.cursor = "crosshair";
    m.on("click", (ev) => {
      if (this.markerClicked) { this.markerClicked = false; return; }
      const wants = this.opts.onSegment && (!this.opts.wantsSegment || this.opts.wantsSegment());
      if (wants) {
        const p = ev.point;
        const hit = m.queryRenderedFeatures([[p.x - 6, p.y - 6], [p.x + 6, p.y + 6]], { layers: ["roads"] });
        if (hit.length) return this.opts.onSegment(hit[0].properties.sid);
      }
      if (this.opts.onClick) this.opts.onClick([ev.lngLat.lat, ev.lngLat.lng]);
    });

    this.loaded = true;
    if (this.extra) this.drawExtra();
    for (const mk of Object.values(this.markers)) mk.marker.addTo(m);
    if (this.traffic) this.setTraffic(this.traffic);
    this.setRoutes(this.routes);
    if (this.opts.fromIndia) {
      // Show the whole country first, then fly to the test area once its tiles have drawn (3 s at most).
      let flown = false;
      const go = () => { if (flown) return; flown = true;
        m.fitBounds(this.bounds, { padding: this.padding(), duration: reducedMotion() ? 0 : 5500, essential: false }); };
      if (reducedMotion()) go();
      else { m.once("idle", () => setTimeout(go, 1200)); setTimeout(go, 3000); }
    }
    this.opts.onReady && this.opts.onReady(this);
  }

  policeMarkers(net) {
    for (const j of net.junctions.filter((x) => x.police)) {
      const el = h("div", { class: "mk mk-police", title: `${j.name} (police post)` }, icon("shield", 13));
      new maplibregl.Marker({ element: el }).setLngLat([j.pos[1], j.pos[0]]).addTo(this.map);
    }
  }

  // Draw the roads of another area (a place loaded on demand). Safe to call before the map loads.
  addNetwork(net) {
    const id = net.area || "";
    if (this.areas.has(id) && id !== "") return;
    this.areas.add(id);
    this.extra = this.extra || [];
    this.extra.push(net);
    if (this.loaded) this.drawExtra();
    this.opts.onArea && this.opts.onArea(net);
  }

  drawExtra() {
    for (const net of this.extra || []) {
      if (net.drawn) continue;
      net.drawn = true;
      this.roadFs.push(...CityMap.roadFeatures(net));
      this.policeMarkers(net);
    }
    this.map.getSource("roads").setData({ type: "FeatureCollection", features: this.roadFs });
    this.status = {};  // colour the new roads on the next traffic update
    if (this.traffic) this.setTraffic(this.traffic);
  }

  // The server's list of areas (from /api/state or /api/areas). all: draw every one (dispatcher,
  // police); else only those containing one of the points (a crew, a patient).
  async syncAreas(list, { all = false, points = [] } = {}) {
    if (!list) return [];
    let changed = false;
    for (const a of list) if (!this.areaInfo[a.id]) { this.areaInfo[a.id] = a; changed = true; }
    if (changed && this.loaded) this.map.getSource("area").setData(this.outlines());
    const inside = (a, p) => p && p[0] >= a.bbox[0] && p[0] <= a.bbox[2] && p[1] >= a.bbox[1] && p[1] <= a.bbox[3];
    const want = list.filter((a) => !this.areas.has(a.id) && (all || points.some((p) => inside(a, p))));
    const added = [];
    for (const a of want) {
      if (this.pending[a.id]) continue;
      this.pending[a.id] = rawApi(`/api/network?area=${encodeURIComponent(a.id)}`)
        .then((net) => { this.addNetwork(net); added.push(net); })
        .catch(() => {})
        .finally(() => { delete this.pending[a.id]; });
    }
    await Promise.all(Object.values(this.pending));
    return added;
  }

  areaAt(p) {
    return Object.values(this.areaInfo).find((a) => p[0] >= a.bbox[0] && p[0] <= a.bbox[2] && p[1] >= a.bbox[1] && p[1] <= a.bbox[3]);
  }

  // For /api/state?areas=...: traffic only for the roads this map draws.
  areasParam() {
    return [...this.areas].map((a) => a || "base").join(",");
  }

  roadInfo(sid, road) {
    const t = this.info[sid];
    return h("div", {}, h("b", {}, road || "Unnamed road"),
      t ? h("div", {}, `${Math.round(t.v)} km/h, ${t.status}`) : null,
      t ? h("div", { class: "muted" }, `From ${t.src}${t.n ? `, ${t.n} vehicles` : ""}`) : null,
      h("div", { class: "muted" }, sid));
  }

  setTraffic(traffic) {
    this.traffic = traffic;
    if (!this.loaded) return;
    for (const [sid, t] of Object.entries(traffic)) {
      this.info[sid] = t;
      if (this.status[sid] !== t.status) {
        this.status[sid] = t.status;
        this.map.setFeatureState({ source: "roads", id: sid }, { status: t.status });
      }
    }
  }

  setRoutes(routes) {
    this.routes = routes;
    if (!this.loaded) return;
    this.map.getSource("routes").setData({ type: "FeatureCollection", features: routes
      .filter((r) => r.points && r.points.length >= 2)
      .map((r) => ({ type: "Feature", properties: { color: r.color || "#2f6db5", opacity: r.opacity ?? 0.9 },
        geometry: { type: "LineString", coordinates: r.points.map(([la, ln]) => [ln, la]) } })) });
  }

  // Show the whole route (or any points) with the panel's padding.
  frame(points) {
    if (!this.loaded || !points || points.length < 2) return;
    const lngs = points.map((p) => p[1]), lats = points.map((p) => p[0]);
    this.map.fitBounds([[Math.min(...lngs), Math.min(...lats)], [Math.max(...lngs), Math.max(...lats)]],
      { padding: this.padding(), maxZoom: 16, duration: reducedMotion() ? 0 : 800 });
  }

  // kind: ambulance, patient, hospital, car, me
  marker(id, kind, pos, label, extra = {}) {
    let mk = this.markers[id];
    const ll = [pos[1], pos[0]];
    if (!mk) {
      const big = this.opts.markerScale > 1 ? " big" : "";
      let el;
      if (kind === "ambulance") el = h("div", { class: `mk mk-amb${big}` }, h("span", { class: "badge" }, icon("ambulance", 16)));
      else if (kind === "hospital") el = h("div", { class: `mk mk-hsp${big}` }, h("span", { class: "badge" }, icon("hospital", 16)));
      else if (kind === "patient") el = h("div", { class: `mk mk-pt${big}` }, h("span", { class: "ring" }), h("span", { class: "core" }));
      else if (kind === "me") el = h("div", { class: `mk mk-me${big}` }, h("span", { class: "arrow" }), h("span", { class: "core" }));
      else el = h("div", { class: `mk mk-car${extra.parked ? " parked" : ""}` });
      if (label) el.append(h("span", { class: "mk-label" }, label));
      if (extra.onClick) el.addEventListener("click", (ev) => { ev.stopPropagation(); this.markerClicked = true; extra.onClick(); });
      const marker = new maplibregl.Marker({ element: el, anchor: "center" }).setLngLat(ll);
      if (this.loaded) marker.addTo(this.map);
      mk = this.markers[id] = { marker, el, kind, from: ll, to: ll, t0: 0, dur: 1, label };
    }
    if (label && mk.label !== label) {
      mk.label = label;
      const lab = mk.el.querySelector(".mk-label");
      if (lab) lab.textContent = label;
    }
    if (mk.to[0] !== ll[0] || mk.to[1] !== ll[1]) {
      const now = performance.now();
      mk.from = this.current(mk, now);
      mk.to = ll;
      mk.t0 = now;
      mk.dur = ["ambulance", "car", "me"].includes(kind) && !reducedMotion() ? 900 : 1;  // glide, don't jump
    }
    if (extra.heading != null && kind === "me") mk.el.querySelector(".arrow").style.transform = `rotate(${extra.heading}deg)`;
    mk.seen = true;
    return mk.el;
  }

  current(mk, now) {
    const f = Math.min(1, (now - mk.t0) / mk.dur);
    return [mk.from[0] + (mk.to[0] - mk.from[0]) * f, mk.from[1] + (mk.to[1] - mk.from[1]) * f];
  }

  sweep() { // remove markers not refreshed since the last sweep
    for (const [id, mk] of Object.entries(this.markers)) {
      if (!mk.seen) { mk.marker.remove(); delete this.markers[id]; } else mk.seen = false;
    }
  }

  animate() {
    const now = performance.now();
    for (const mk of Object.values(this.markers)) {
      if (now - mk.t0 <= mk.dur + 50) mk.marker.setLngLat(this.current(mk, now));
    }
    requestAnimationFrame(() => this.animate());
  }
}

// Map padding that keeps the floating panel (desktop: left; phone: bottom sheet) off the action.
function panelPadding() {
  if (innerWidth <= 860) return { top: 60, left: 30, right: 30, bottom: Math.round(innerHeight * 0.5) };
  return { top: 70, left: 450, right: 70, bottom: 60 };
}

function emptyState(ic, title, text) {
  return h("div", { class: "empty", role: "status" }, icon(ic, 34), h("b", {}, title), h("div", {}, text));
}

function legend() {
  return h("div", { class: "legend", role: "list", "aria-label": "Road colours" },
    ...Object.entries({ clear: "Clear", slow: "Slow", jammed: "Jammed", blocked: "Blocked" })
      .map(([k, v]) => h("span", { role: "listitem" }, h("i", { style: `background:${TRAFFIC_COLORS[k]}` }), v)),
    h("span", { class: "legend-area" }, h("i"), "Area with road data"));
}

// ------------------------------------------------------------ languages
const I18N = {
  en: {
    sos: "SOS", hold: "Sending SOS in", cancel: "Cancel", sent: "Help is on the way", call108: "Call 108",
    sms: "No internet? Send SMS", eta: "Arrives in", status: "Status", vehicle: "Ambulance", callCrew: "Call the crew",
    lastUpdate: "Last location update", ago: "ago", ended: "This trip has ended. The link no longer works.",
    st_requested: "Request received", st_waiting: "Waiting for a free ambulance", st_assigned: "Assigned", st_on_the_way: "On the way",
    st_arrived: "Arrived", st_to_hospital: "Going to hospital", st_reached: "Reached hospital",
    firstAid: "While you wait", driverAlert: "Ambulance behind you. Please move to the left.",
    newRoute: "New route", family: "Booking for a family member (use saved address)", track: "Track the ambulance",
  },
  te: {
    sos: "SOS", hold: "SOS పంపుతోంది", cancel: "రద్దు చేయండి", sent: "సహాయం వస్తోంది", call108: "108 కి కాల్ చేయండి",
    sms: "ఇంటర్నెట్ లేదా? SMS పంపండి", eta: "చేరే సమయం", status: "స్థితి", vehicle: "అంబులెన్స్", callCrew: "సిబ్బందికి కాల్ చేయండి",
    lastUpdate: "చివరి స్థాన నవీకరణ", ago: "క్రితం", ended: "ఈ ప్రయాణం ముగిసింది. ఈ లింక్ ఇక పనిచేయదు.",
    st_requested: "అభ్యర్థన అందింది", st_waiting: "ఖాళీ అంబులెన్స్ కోసం వేచి ఉంది", st_assigned: "కేటాయించబడింది", st_on_the_way: "దారిలో ఉంది",
    st_arrived: "చేరుకుంది", st_to_hospital: "ఆసుపత్రికి వెళ్తోంది", st_reached: "ఆసుపత్రికి చేరుకుంది",
    firstAid: "వేచి ఉన్నప్పుడు", driverAlert: "మీ వెనుక అంబులెన్స్ ఉంది. దయచేసి ఎడమ వైపుకు జరగండి.",
    newRoute: "కొత్త మార్గం", family: "కుటుంబ సభ్యుని కోసం బుకింగ్ (సేవ్ చేసిన చిరునామా)", track: "అంబులెన్స్‌ను ట్రాక్ చేయండి",
  },
  hi: {
    sos: "SOS", hold: "SOS भेजा जा रहा है", cancel: "रद्द करें", sent: "मदद आ रही है", call108: "108 पर कॉल करें",
    sms: "इंटरनेट नहीं? SMS भेजें", eta: "पहुँचने में", status: "स्थिति", vehicle: "एम्बुलेंस", callCrew: "टीम को कॉल करें",
    lastUpdate: "आखिरी लोकेशन अपडेट", ago: "पहले", ended: "यह यात्रा समाप्त हो गई है। लिंक अब काम नहीं करता।",
    st_requested: "अनुरोध मिला", st_waiting: "खाली एम्बुलेंस का इंतज़ार", st_assigned: "सौंपी गई", st_on_the_way: "रास्ते में",
    st_arrived: "पहुँच गई", st_to_hospital: "अस्पताल जा रही है", st_reached: "अस्पताल पहुँची",
    firstAid: "इंतज़ार करते समय", driverAlert: "आपके पीछे एम्बुलेंस है। कृपया बाईं ओर हटें।",
    newRoute: "नया रास्ता", family: "परिवार के सदस्य के लिए बुकिंग (सहेजा पता)", track: "एम्बुलेंस ट्रैक करें",
  },
};
const VOICE_LANG = { en: "en-IN", te: "te-IN", hi: "hi-IN" };

function getLang() { return localStorage.getItem("lang") || "en"; }
function setLang(l) { localStorage.setItem("lang", l); }
function t(key) { return (I18N[getLang()] || I18N.en)[key] || I18N.en[key] || key; }

function langPicker(onChange) {
  const sel = h("select", { class: "lang", "aria-label": "Language" },
    h("option", { value: "en" }, "English"), h("option", { value: "te" }, "తెలుగు"), h("option", { value: "hi" }, "हिन्दी"));
  sel.value = getLang();
  sel.addEventListener("change", () => { setLang(sel.value); onChange && onChange(sel.value); });
  return sel;
}

function speak(text, lang) {
  if (!("speechSynthesis" in window)) return;
  const u = new SpeechSynthesisUtterance(text);
  u.lang = VOICE_LANG[lang || getLang()] || "en-IN";
  speechSynthesis.cancel();
  speechSynthesis.speak(u);
}

// A short map label: "Pilot Hospital A (demo)" -> "Pilot A", "City General Hospital" -> "City Hospital".
function shortName(name) {
  const n = (name || "").replace(/\s*\((demo|demo beds|none mapped here)\)\s*$/i, "").trim();
  if (n.length <= 16) return n;
  const w = n.split(/\s+/);
  return w.length > 1 ? `${w[0]} ${w[w.length - 1]}` : n.slice(0, 16);
}

// The mark: a white cross on siren red, the one red thing in the top bar.
function brandMark(size = 26) {
  const m = svg("svg", { width: size, height: size, viewBox: "0 0 26 26", "aria-hidden": "true" });
  m.append(svg("rect", { width: 26, height: 26, rx: 5, fill: "#d7192f" }),
    svg("path", { d: "M10 5h6v5h5v6h-5v5h-6v-5H5v-6h5z", fill: "#fff" }));
  return m;
}

function nav(active) {
  const links = [["sos.html", "Patient SOS", "siren"], ["dispatcher.html", "Dispatcher", "radio"],
    ["ambulance.html", "Ambulance crew", "ambulance"], ["hospital.html", "Hospital", "hospital"],
    ["police.html", "Traffic police", "shield"], ["driver.html", "Driver", "car"]];
  return h("nav", { class: "top", "aria-label": "Screens" },
    h("a", { class: "brand", href: "index.html" }, brandMark(), "Smart Ambulance"),
    ...links.map(([href, label, ic]) => h("a", { href, class: `tab ${href === active ? "on" : ""}`, "aria-current": href === active ? "page" : false, title: label },
      icon(ic, 17), h("span", { class: "label" }, label))));
}
