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
  const cfg = await rawApi("/api/auth/config").catch(() => ({}));
  const patientPage = PAGE.roles.includes("patient");
  return new Promise((resolve) => {
    const err = h("p", { class: "signin-err" });
    const box = h("div", { class: "card signin" });
    const veil = h("div", { class: "signin-veil" }, box);
    const done = (x) => { saveSession(x); veil.remove(); resolve(); };
    const fail = (e) => { err.textContent = e.message; };
    if (patientPage) {
      const phone = h("input", { type: "tel", placeholder: "Mobile number", autocomplete: "tel" });
      const code = h("input", { inputmode: "numeric", placeholder: "6-digit code", autocomplete: "one-time-code" });
      const hint = h("p", { class: "muted" });
      const step2 = h("div", { hidden: true }, h("label", {}, "Code ", code),
        h("button", { class: "primary", onclick: () => rawApi("/api/auth/otp/verify", { phone: phone.value, code: code.value }).then(done, fail) }, "Sign in"));
      box.append(h("h2", {}, "Sign in with your phone"),
        h("label", {}, "Mobile ", phone),
        h("button", { onclick: async () => {
          try {
            const r = await rawApi("/api/auth/otp", { phone: phone.value });
            step2.hidden = false; err.textContent = "";
            hint.textContent = r.demo_code ? `Demo: no SMS is sent. Your code is ${r.demo_code}.` : "We sent a code by SMS.";
            code.focus();
          } catch (e) { fail(e); }
        } }, "Send code"),
        step2, hint, err,
        cfg.demo ? h("p", { class: "muted" }, "Demo profiles: Ravi Kumar 98480 00001 (his contact: 98480 00002), Fatima Begum 98480 00011.") : null);
      if (!cfg.sms_signin) err.textContent = "Phone sign-in is not set up on this server. In an emergency call 108.";
    } else {
      const user = h("input", { autocomplete: "username", placeholder: "User name" });
      const pw = h("input", { type: "password", autocomplete: "current-password", placeholder: "Password" });
      const go = () => rawApi("/api/auth/login", { user: user.value, password: pw.value }).then((x) => {
        if (!PAGE.roles.includes(x.role)) return fail(new Error(`This screen is for ${PAGE.roles.join(" or ")} accounts.`));
        done(x);
      }, fail);
      pw.addEventListener("keydown", (ev) => { if (ev.key === "Enter") go(); });
      box.append(h("h2", {}, "Sign in to continue"), h("label", {}, "User ", user), h("label", {}, "Password ", pw),
        h("button", { class: "primary", onclick: go }, "Sign in"), err,
        cfg.demo ? h("p", { class: "muted" }, demoHint(cfg)) : null);
    }
    document.body.append(veil);
    box.querySelector("input").focus();
  });
}

function demoHint(cfg) {
  const ex = { dispatcher: "dispatcher", hospital: "hospital-H1", crew: "crew-A1", police: "police-<junction id>" };
  return `Demo accounts (simulated city only): ${PAGE.roles.map((r) => ex[r]).filter(Boolean).join(", ")}; ${cfg.demo_password ? `password "${cfg.demo_password}"` : "ask the organiser for the password"}.`;
}

function showWho() {
  const s = session(), n = $("nav.top");
  if (!s || !n || s.role === "driver") return;
  n.querySelector(".who")?.remove();
  n.append(h("span", { class: "who" }, h("span", {}, s.name || s.scope),
    h("a", { href: "#", onclick: (ev) => { ev.preventDefault(); dropSession(); location.reload(); } }, "Sign out")));
}

async function rawApi(path, body, method, token) {
  const opts = { method: method || (body === undefined ? "GET" : "POST"), headers: {} };
  if (body !== undefined) {
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(body);
  }
  if (token) opts.headers.Authorization = `Bearer ${token}`;
  const r = await fetch(API + path, opts);
  const data = await r.json().catch(() => ({}));
  if (!r.ok) {
    const e = new Error(data.detail || r.statusText);
    e.status = r.status;
    throw e;
  }
  return data;
}

async function api(path, body, method) {
  try {
    return await rawApi(path, body, method, session()?.token);
  } catch (e) {
    if (e.status !== 401 || !PAGE.roles.length) throw e;
    dropSession();  // expired or signed out elsewhere: sign in again, then retry once
    await signIn();
    showWho();
    return rawApi(path, body, method, session()?.token);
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
const SVGNS = "http://www.w3.org/2000/svg";
const svg = (tag, attrs = {}) => {
  const el = document.createElementNS(SVGNS, tag);
  for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, v);
  return el;
};

const TRAFFIC_COLORS = { clear: "#1a8a66", slow: "#f0a202", jammed: "#d7192f", blocked: "#0e2a47" };
const ROAD_COLOR = "#c9d1cb";

class CityMap {
  constructor(container, network, opts = {}) {
    this.net = network;
    this.opts = opts;
    const lats = network.junctions.map((j) => j.pos[0]);
    const lngs = network.junctions.map((j) => j.pos[1]);
    this.b = { minLat: Math.min(...lats), maxLat: Math.max(...lats), minLng: Math.min(...lngs), maxLng: Math.max(...lngs) };
    // Same scale both ways so real streets keep their shape.
    this.kx = Math.cos(((this.b.minLat + this.b.maxLat) / 2) * Math.PI / 180);
    const spanX = (this.b.maxLng - this.b.minLng) * this.kx || 1e-6, spanY = (this.b.maxLat - this.b.minLat) || 1e-6;
    this.pad = 50;
    this.scale = 900 / Math.max(spanX, spanY);
    this.W = spanX * this.scale + 2 * this.pad;
    this.H = spanY * this.scale + 2 * this.pad;
    const dense = network.segments.length > 400;
    this.root = svg("svg", { class: "citymap", viewBox: `0 0 ${this.W} ${this.H}`, preserveAspectRatio: "xMidYMid meet" });
    container.innerHTML = "";
    container.append(this.root);
    this.layers = {};
    for (const name of ["roads", "route", "junctions", "places", "cars", "vehicles", "top"]) {
      this.layers[name] = svg("g");
      this.root.append(this.layers[name]);
    }
    this.jpos = Object.fromEntries(network.junctions.map((j) => [j.id, j.pos]));
    this.segEls = {};
    for (const s of network.segments) {
      const pts = (s.points && s.points.length >= 2 ? s.points : [this.jpos[s.start], this.jpos[s.end]]).map((p) => this.xy(p));
      // Shift each road to its left-hand side (Indian roads) so both directions show.
      const off = dense ? (s.main ? 2.2 : 1.4) : 4;
      const shifted = pts.map((p, i) => {
        const a = pts[Math.max(0, i - 1)], b = pts[Math.min(pts.length - 1, i + 1)];
        const dx = b[0] - a[0], dy = b[1] - a[1], len = Math.hypot(dx, dy) || 1;
        return [p[0] + (dy / len) * off, p[1] - (dx / len) * off];
      });
      const width = dense ? (s.main ? 3.5 : 2) : (s.main || s.free_flow >= 50 ? 6 : 4);
      const line = svg("polyline", {
        points: shifted.map((p) => p.map((v) => v.toFixed(1)).join(",")).join(" "), fill: "none",
        stroke: opts.roadColor || ROAD_COLOR, "stroke-width": opts.roadWidth ? width * opts.roadWidth : width, "stroke-linecap": "round", "stroke-linejoin": "round", class: "seg",
      });
      line.dataset.id = s.id;
      line.dataset.road = s.road || "";
      const title = svg("title");
      title.textContent = s.road ? `${s.road} (${s.id})` : s.id;
      line.append(title);
      if (opts.onSegment) line.addEventListener("click", (ev) => { ev.stopPropagation(); opts.onSegment(s.id); });
      this.segEls[s.id] = line;
      this.layers.roads.append(line);
    }
    for (const j of network.junctions) {
      const [x, y] = this.xy(j.pos);
      if (j.police) {
        const g = svg("g", { class: "police" });
        g.append(svg("circle", { cx: x, cy: y, r: 11, fill: "#f0a202", stroke: "#fff", "stroke-width": 2 }));
        const t = svg("text", { x, y: y + 5, "text-anchor": "middle", "font-size": 14, "font-weight": 800, fill: "#0e2a47" });
        t.textContent = "P";
        g.append(t);
        const title = svg("title");
        title.textContent = `${j.name} (police post)`;
        g.append(title);
        this.layers.junctions.append(g);
      } else if (!dense) {
        this.layers.junctions.append(svg("circle", { cx: x, cy: y, r: 4, fill: "#aab4ad" }));
      }
    }
    if (network.name && network.name !== "Simulated grid") {
      const credit = svg("text", { x: this.W - 8, y: this.H - 8, "text-anchor": "end", "font-size": 14, fill: "#56636b" });
      credit.textContent = "Map data © OpenStreetMap contributors";
      this.layers.top.append(credit);
    }
    if (opts.onClick) {
      this.root.addEventListener("click", (ev) => opts.onClick(this.latlng(ev)));
      this.root.style.cursor = "crosshair";
    }
    this.markers = {};
    this.anim = {};
    requestAnimationFrame(() => this.animate());
  }

  xy([lat, lng]) {
    return [this.pad + (lng - this.b.minLng) * this.kx * this.scale, this.pad + (this.b.maxLat - lat) * this.scale];
  }

  latlng(ev) {
    const pt = this.root.createSVGPoint();
    pt.x = ev.clientX; pt.y = ev.clientY;
    const p = pt.matrixTransform(this.root.getScreenCTM().inverse());
    return [this.b.maxLat - (p.y - this.pad) / this.scale, this.b.minLng + (p.x - this.pad) / (this.kx * this.scale)];
  }

  setTraffic(traffic) {
    for (const [sid, t] of Object.entries(traffic)) {
      const el = this.segEls[sid];
      if (!el) continue;
      el.setAttribute("stroke", TRAFFIC_COLORS[t.status] || ROAD_COLOR);
      el.querySelector("title").textContent = `${el.dataset.road ? el.dataset.road + " · " : ""}${t.v} km/h, ${t.status} (from ${t.src}${t.n ? `, ${t.n} vehicles` : ""}) · ${sid}`;
      el.setAttribute("stroke-dasharray", t.status === "blocked" ? "6 6" : "");
    }
  }

  setRoutes(routes) {
    this.layers.route.innerHTML = "";
    for (const r of routes) {
      if (!r.points || r.points.length < 2) continue;
      const pts = r.points.map((p) => this.xy(p).join(",")).join(" ");
      this.layers.route.append(svg("polyline", { points: pts, fill: "none", stroke: r.color || "#2f6db5",
        "stroke-width": 14, "stroke-opacity": 0.28, "stroke-linejoin": "round", "stroke-linecap": "round" }));
    }
  }

  // Generic marker. kind: ambulance, patient, hospital, car, me
  marker(id, kind, pos, label, extra = {}) {
    let m = this.markers[id];
    const layer = kind === "car" ? "cars" : kind === "ambulance" || kind === "me" ? "vehicles" : "places";
    if (!m) {
      m = svg("g", { class: `mk mk-${kind}` });
      if (kind === "ambulance") {
        m.append(svg("rect", { x: -16, y: -11, width: 32, height: 22, rx: 5, fill: "#fff", stroke: "#d7192f", "stroke-width": 3 }));
        m.append(svg("path", { d: "M-3,-7h6v4h4v6h-4v4h-6v-4h-4v-6h4z", fill: "#d7192f" }));
      } else if (kind === "patient") {
        m.append(svg("circle", { r: 16, fill: "#d7192f", "fill-opacity": 0.22 }));
        m.append(svg("circle", { r: 8, fill: "#d7192f", stroke: "#fff", "stroke-width": 2 }));
      } else if (kind === "hospital") {
        m.append(svg("rect", { x: -14, y: -14, width: 28, height: 28, rx: 6, fill: "#0e2a47" }));
        m.append(svg("path", { d: "M-3,-9h6v6h6v6h-6v6h-6v-6h-6v-6h6z", fill: "#fff" }));
      } else if (kind === "me") {
        m.append(svg("circle", { r: 11, fill: "#2f6db5", stroke: "#fff", "stroke-width": 3 }));
        m.append(svg("path", { d: "M0,-20 L6,-10 L-6,-10z", fill: "#2f6db5", class: "arrow" }));
      } else {
        m.append(svg("circle", { r: extra.parked ? 3 : 4, fill: extra.parked ? "#aab4ad" : "#56636b", "fill-opacity": 0.75 }));
      }
      if (label) {
        // Hospital names go below the icon, so an ambulance parked there does not cover them.
        const t = svg("text", { y: kind === "car" ? -8 : kind === "hospital" ? 32 : -20, "text-anchor": "middle", "font-size": 15, class: "mk-label" });
        t.textContent = label;
        m.append(t);
      }
      if (extra.onClick) m.addEventListener("click", (ev) => { ev.stopPropagation(); extra.onClick(); });
      this.layers[layer].append(m);
      this.markers[id] = m;
      this.anim[id] = { from: this.xy(pos), to: this.xy(pos), t0: performance.now(), dur: 1 };
    }
    const to = this.xy(pos);
    const a = this.anim[id];
    const now = performance.now();
    const cur = this.current(a, now);
    // Move smoothly between updates instead of jumping.
    this.anim[id] = { from: cur, to, t0: now, dur: kind === "ambulance" || kind === "car" || kind === "me" ? 900 : 1 };
    if (extra.heading != null) m.dataset.heading = extra.heading;
    m.dataset.seen = "1";
    return m;
  }

  current(a, now) {
    const f = Math.min(1, (now - a.t0) / a.dur);
    return [a.from[0] + (a.to[0] - a.from[0]) * f, a.from[1] + (a.to[1] - a.from[1]) * f];
  }

  sweep() { // remove markers not refreshed since the last sweep
    for (const [id, m] of Object.entries(this.markers)) {
      if (!m.dataset.seen) { m.remove(); delete this.markers[id]; delete this.anim[id]; }
      else delete m.dataset.seen;
    }
  }

  animate() {
    const now = performance.now();
    for (const [id, m] of Object.entries(this.markers)) {
      const [x, y] = this.current(this.anim[id], now);
      const rot = m.dataset.heading != null && m.classList.contains("mk-me") ? ` rotate(${m.dataset.heading})` : "";
      m.setAttribute("transform", `translate(${x},${y}) scale(${this.opts.markerScale || 1})${rot}`);
    }
    requestAnimationFrame(() => this.animate());
  }
}

function legend() {
  return h("div", { class: "legend" },
    ...Object.entries({ clear: "Clear, 70% of normal speed or more", slow: "Slow, 40–70%", jammed: "Jammed, under 40% for 2 min", blocked: "Blocked" })
      .map(([k, v]) => h("span", {}, h("i", { style: `background:${TRAFFIC_COLORS[k]}` }), v)));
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
  const n = (name || "").replace(/\s*\(demo\)\s*$/i, "").trim();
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
  const links = [["sos.html", "Patient SOS"], ["dispatcher.html", "Dispatcher"],
    ["ambulance.html", "Ambulance crew"], ["hospital.html", "Hospital"], ["police.html", "Traffic police"], ["driver.html", "Driver"]];
  return h("nav", { class: "top", "aria-label": "Screens" },
    h("a", { class: "brand", href: "index.html" }, brandMark(), "Smart Ambulance"),
    ...links.map(([href, label]) => h("a", { href, class: `tab ${href === active ? "on" : ""}`, "aria-current": href === active ? "page" : false }, label)));
}
