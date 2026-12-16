// Vercel build step: point the screens at the server. Set API_URL in the Vercel project,
// for example https://smart-ambulance-api.onrender.com
const fs = require("fs");
const path = require("path");

const url = (process.env.API_URL || "").trim().replace(/\/+$/, "");
if (url && !/^https:\/\/[a-z0-9.-]+(:\d+)?$/i.test(url)) {
  console.error(`API_URL must look like https://name.onrender.com (got "${url}")`);
  process.exit(1);
}
if (!url) console.warn("API_URL is not set: the screens will look for the server on their own address.");
const out = `// Written by build-config.js at deploy time.\nwindow.API_BASE = ${JSON.stringify(url)};\n`;
fs.writeFileSync(path.join(__dirname, "config.js"), out);
console.log(`config.js: API_BASE = ${url || "(same address)"}`);
