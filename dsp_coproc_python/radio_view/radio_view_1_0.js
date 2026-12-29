// Copyright (c) 2026, Matthew Schiller
// SPDX-License-Identifier: BSD-2-Clause
//
// The page of radio_view_1_0.py: spectrum and waterfall, settings of the radio, GPS. What the server sends is in docs/radio_view.md.
// It asks nobody but its own server for anything. The place of the antenna only leaves it when somebody clicks on the link to the map.
"use strict";

const MHZ = 1e6;
const GNSS_L1 = {center: 1582500000, band0: 1575420000, band1: 1561098000, band2: 1601718750};  // Hz
const BANDS = ["band0", "band1", "band2"];
const BAND_RATES = [15360000, 5120000, 10240000];  // samples a second, for when the server does not say them (in the mode wide)
const TOO_HIGH = -12, TOO_LOW = -60;               // dB of full scale: above it the samples are cut off, below it they have too few bits
const SILENCE = 7000;                              // ms without any event, although there is one every 2 s: the connection is dead
const LINES = 1000;                                // of the waterfall that are kept
const SYSTEMS = ["GPS", "Galileo", "GLONASS", "BeiDou", "QZSS", "SBAS"];

const $ = id => document.getElementById(id);

function setText(element, text) {
  if (element.textContent !== text) element.textContent = text;
}

// ---- Numbers ----

const minus = text => text.replace("-", "\u2212");
const asSentence = text => text.charAt(0).toUpperCase() + text.slice(1);  // the programs behind the server begin with a small letter
const levelText = (value, digits = 1) => minus(value.toFixed(digits));
const clock = seconds => new Date(seconds * 1000).toISOString().slice(11, 19);

// Hz as MHz: every digit that is there, and at least so many
function megahertz(hertz, least = 0) {
  const [whole, part] = (hertz / MHZ).toFixed(6).split(".");
  const digits = part.replace(/0+$/, "").padEnd(least, "0");
  return digits ? `${whole}.${digits}` : whole;
}

function duration(seconds) {
  const s = Math.floor(seconds), two = n => String(n).padStart(2, "0");
  const days = Math.floor(s / 86400);
  return `${days ? `${days} d ` : ""}${Math.floor(s / 3600) % 24}:${two(Math.floor(s / 60) % 60)}:${two(s % 60)}`;
}

const ageText = seconds => seconds < 60 ? `${seconds} s` : `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;

function decode(text) {
  const bytes = atob(text), values = new Uint8Array(bytes.length);
  for (let n = 0; n < bytes.length; n++) values[n] = bytes.charCodeAt(n);
  return values;
}

// ---- What somebody has chosen, also for the next time ----

const choice = {channel: 0, bins: 1024, rate: 1, peak: true, auto: true, low: -100, high: -50};

function loadChoice() {
  let saved = {};
  try { saved = JSON.parse(localStorage.getItem("radio_view")) || {}; } catch { /* without a memory it begins with the usual ones */ }
  const allowed = {channel: [0, 1, 2], bins: [256, 512, 1024, 2048, 4096], rate: [1, 2, 5, 10], peak: [true, false], auto: [true, false]};
  for (const [key, values] of Object.entries(allowed)) if (values.includes(saved[key])) choice[key] = saved[key];
  if (Number.isFinite(saved.low) && Number.isFinite(saved.high) && saved.low < saved.high) Object.assign(choice, {low: saved.low, high: saved.high});
}

function saveChoice() {
  try { localStorage.setItem("radio_view", JSON.stringify(choice)); } catch { /* works without */ }
}

// ---- Connection ----

let radio = null;              // the last event of this name
let source = null;
let heard = 0;                 // when the last event came, performance.now()
let lost = "";                 // why there is no connection, or empty
let failures = 0;
let retry = 0;
let opened = 0;                // when the connection was made, performance.now()

function connect() {
  clearTimeout(retry);
  if (document.hidden) return;
  if (source) source.close();
  const mine = source = new EventSource(`/events?channel=${choice.channel}&bins=${choice.bins}&rate=${choice.rate}${recordings.query()}`);
  heard = performance.now();
  const on = (name, take) => mine.addEventListener(name, event => {
    if (mine !== source) return;
    heard = performance.now();
    if (lost) {
      lost = "";
      say(`Connected again at ${clock(Date.now() / 1000)} UTC`);
    }
    failures = 0;
    take(JSON.parse(event.data));
  });
  on("radio", takeRadio);
  on("spectrum", takeSpectrum);
  on("gps", takeGps);
  on("recording", recordings.take);
  opened = performance.now();
  mine.onerror = () => {
    if (mine !== source) return;
    // A browser that got an answer which is not a stream gives up. With anything else it would try again by itself, but does not say when
    const refused = mine.readyState === EventSource.CLOSED;
    disconnected(refused ? "The server refused the connection. It takes at most 8 viewers at a time" : "No connection to the server");
  };
}

function disconnected(why) {
  source.close();
  source = null;
  lost = why;
  endOfLines();
  settings.accepted = false;
  failures++;
  retry = setTimeout(connect, Math.min(failures, 5) * 1000);
  showState();
  showSettings();
}

let saidUntil = 0, said = "";

function say(text) {
  said = text;
  saidUntil = performance.now() + 8000;
}

setInterval(() => {
  // A computer that was switched off, or a phone that slept, does not end a connection
  if (source && performance.now() - heard > SILENCE) disconnected("The server says nothing");
  if (source) missesGps(opened);
  showState();
}, 1000);

let leaves = 0;

document.addEventListener("visibilitychange", () => {
  clearTimeout(leaves);
  if (document.hidden) {
    // A browser makes only 6 connections to one server. If pages that nobody sees kept theirs, the settings of another one would never get through
    leaves = setTimeout(() => {
      if (source) source.close();
      source = null;
    }, 5000);
    return;
  }
  if (!source) connect();
  draw();
});

// ---- State ----

const highOrLow = [];  // the hint of each channel, so that it does not flicker when the level is just at the limit

function hint(n, level) {
  const before = highOrLow[n];
  if (level > TOO_HIGH - (before === "too high" ? 1 : 0)) highOrLow[n] = "too high";
  else if (level < TOO_LOW + (before === "very low" ? 1 : 0)) highOrLow[n] = "very low";
  else highOrLow[n] = "";
  return highOrLow[n];
}

function takeRadio(event) {
  const mode = radio && radio.mode;
  radio = event;
  if (settings.accepted && !radio.changing) {
    settings.accepted = false;
    forget();
  }
  if (mode !== radio.mode) highOrLow.length = 0;
  const bands = Array.isArray(radio.bands) ? radio.bands : radio.mode === "bands" && radio.channels ? radio.channels.map(channel => channel.center) : null;
  if (bands && bands.length === 3) bands.forEach((center, n) => { settings.known[BANDS[n]] = center; });
  settings.known.center = radio.center;
  settings.known.gain = radio.gain;
  settings.known.mode = radio.mode;
  showState();
  showChannels();
  showSettings();
}

function showState() {
  const changing = settings.sending || (radio && radio.changing);
  let state = "waiting", text = "Connecting";
  if (lost) [state, text] = ["lost", "No connection"];
  else if (radio && changing) text = "Changing the settings";
  else if (radio && radio.running) [state, text] = ["running", "Running"];
  else if (radio) text = "Waiting for the radio";
  $("state").dataset.state = state;
  setText($("state-text"), text);
  document.body.classList.toggle("old", Boolean(lost));
  document.body.classList.toggle("waits", Boolean(!lost && radio && (changing || !radio.running)));

  let notice = "";
  if (lost) notice = `${lost}. Trying again`;
  else if (radio && radio.problem) notice = asSentence(radio.problem);
  else if (performance.now() < saidUntil) notice = said;
  setText($("notice"), notice);
  $("notice").hidden = !notice;
  recordings.show();

  if (!radio) return;
  setText($("fact-center"), Number.isFinite(radio.center) ? `${megahertz(radio.center, 3)} MHz` : "–");
  setText($("fact-gain"), Number.isFinite(radio.gain) ? `${radio.gain} dB` : "–");
  setText($("fact-samples"), Number.isFinite(radio.bits) && radio.running ? `${radio.bits} bits for ${duration(radio.seconds || 0)}` : "–");
}

let shownChannels = "";

function showChannels() {
  const channels = radio.channels || [], box = $("channels");
  // While there are no samples, the last ones stay
  if (!channels.length) return;
  const form = `${radio.mode} ${channels.length}`;
  if (form !== shownChannels) {
    shownChannels = form;
    box.querySelectorAll(".channel").forEach(element => element.remove());
    channels.forEach((_, n) => {
      const label = document.createElement("label"), card = document.createElement("span");
      label.className = "channel";
      card.className = "card";
      if (radio.mode === "bands") {
        const input = document.createElement("input");
        Object.assign(input, {type: "radio", name: "channel", value: String(n), checked: n === choice.channel});
        input.addEventListener("change", () => choose("channel", n));
        label.append(input);
      }
      for (const name of ["name", "center", "width", "level", "lost", "hint"]) {
        const part = document.createElement("span");
        part.className = name;
        card.append(part);
      }
      label.append(card);
      box.append(label);
    });
  }
  box.querySelectorAll(".channel").forEach((label, n) => {
    const channel = channels[n], put = (name, text) => setText(label.querySelector(`.${name}`), text);
    put("name", radio.mode === "bands" ? `Subchannel ${n}` : "Full radio");
    put("center", Number.isFinite(channel.center) ? megahertz(channel.center, 3) : "–");
    put("width", `${(channel.rate / MHZ).toFixed(2)} MSPS`);
    put("level", Number.isFinite(channel.level) ? `${levelText(channel.level)} dBFS` : "–");
    put("hint", Number.isFinite(channel.level) ? hint(n, channel.level) : "");
    const milliseconds = (channel.lost || 0) * 1000;
    const missing = milliseconds < 1000 ? `${milliseconds.toFixed(milliseconds < 10 ? 1 : 0)} ms` : `${(milliseconds / 1000).toFixed(1)} s`;
    put("lost", channel.gaps ? `lost ${missing} (${channel.gaps})` : "none lost");
    label.title = `Level good between ${levelText(TOO_LOW, 0)} and ${levelText(TOO_HIGH, 0)} dBFS. ` +
      "It is that of I and Q alone: a single carrier has 3 dB more in the spectrum. " +
      `${milliseconds.toFixed(3)} ms of samples lost in ${channel.gaps || 0} gaps`;
  });
}

function choose(key, value) {
  choice[key] = value;
  saveChoice();
  connect();
}

// ---- Spectrum and waterfall: what there is to draw ----

let latest = null;       // the spectrum that is shown, with mean and peak as bytes
let lines = [];          // of the waterfall, the newest first. null: a break, when the radio was changed or the connection lost
let linesOf = "";
const otherLines = {};   // the lines of the channels that are not shown, for when somebody goes back
let drawnLines = 0;      // how many of the newest lines the picture does not have yet, or -1 if it has to be made anew
const colorRange = {low: -100, high: -50, floor: null, top: null};
const levels = {low: -100, high: 0, since: 0};
let marker = null;       // {frequency, y: of the pointer in the waterfall, in pixels of CSS, or null}

function takeSpectrum(event) {
  const line = {...event, mean: decode(event.mean), peak: decode(event.peak)};
  if (line.mean.length !== line.bins || line.peak.length !== line.bins) return;
  const key = `${line.channel} ${line.rate}`;
  if (key !== linesOf) {
    if (linesOf) otherLines[linesOf] = lines;
    linesOf = key;
    lines = otherLines[key] || [];
    if (lines.length && lines[0]) lines.unshift(null);
    drawnLines = -1;
    colorRange.floor = null;
    marker = null;
  } else if (latest && (latest.center !== line.center || line.time - latest.time > 3 / choice.rate + 1)) {
    endOfLines();
    if (latest.center !== line.center) colorRange.floor = null;
  }
  latest = line;
  lines.unshift(line);
  if (lines.length > LINES) lines.length = LINES;
  if (drawnLines >= 0) drawnLines++;
  findLevels(line);
  draw();
}

function endOfLines() {
  if (!lines.length || !lines[0]) return;
  lines.unshift(null);
  if (drawnLines >= 0) drawnLines++;
}

// The levels below which these shares of the values are
function quantiles(values, shares) {
  const counts = new Uint32Array(256), found = [];
  for (const value of values) counts[value]++;
  let value = 0, sum = counts[0];
  for (const share of shares) {
    while (value < 255 && sum < share * values.length) sum += counts[++value];
    found.push(value);
  }
  return found;
}

function findLevels(line) {
  const [least, floor, most] = quantiles(line.mean, [0.02, 0.3, 1]).map(value => line.low + value * line.step);
  const highest = Math.max(most, line.low + quantiles(line.peak, [1])[0] * line.step);

  // The axis of the spectrum goes in steps of 10 dB. It grows at once, and gets smaller only when it was too large for a while
  const low = Math.floor((least - 4) / 10) * 10, high = Math.max(low + 40, Math.ceil((highest + 4) / 10) * 10);
  const now = performance.now(), moved = colorRange.floor === null;
  if (moved || low < levels.low || high > levels.high) {
    levels.low = moved ? low : Math.min(low, levels.low);
    levels.high = moved ? high : Math.max(high, levels.high);
    levels.since = now;
  } else if (low === levels.low && high === levels.high) levels.since = now;
  else if (now - levels.since > 10000) Object.assign(levels, {low, high, since: now});

  // The colors begin just below the noise. A strong carrier may be brighter than the brightest one, so that weak signals are still seen
  const top = Math.min(floor + 35, Math.max(floor + 20, most + 2));
  const part = moved ? 1 : Math.min(1, 0.5 / choice.rate);
  colorRange.floor = moved ? floor : colorRange.floor + part * (floor - colorRange.floor);
  colorRange.top = moved ? top : colorRange.top + part * (top - colorRange.top);
  if (!choice.auto) return;
  const from = colorRange.floor - 3, to = colorRange.top;
  if (moved || Math.abs(from - colorRange.low) > 2 || Math.abs(to - colorRange.high) > 3) setColors(Math.round(from), Math.round(to));
}

function setColors(low, high) {
  if (low !== colorRange.low || high !== colorRange.high) drawnLines = -1;
  Object.assign(colorRange, {low, high});
  showRange();
}

// ---- Colors ----

// 256 colors from nearly black over blue to nearly white, whose lightness goes up evenly (OKLCH, by Bjoern Ottosson), as numbers for ImageData
const COLORS = (() => {
  const colors = new Uint32Array(256), little = new Uint8Array(new Uint32Array([1]).buffer)[0] === 1;
  for (let n = 0; n < 256; n++) {
    const t = n / 255, lightness = 0.13 + 0.85 * t, hue = (262 - 40 * t) * Math.PI / 180;
    let chroma = 0.21 * Math.sin(Math.PI * Math.min(1, 0.12 + 0.88 * t)) ** 0.8, rgb;
    // Less color until a screen can show it
    for (;; chroma *= 0.97) {
      const a = chroma * Math.cos(hue), b = chroma * Math.sin(hue);
      const l = (lightness + 0.3963377774 * a + 0.2158037573 * b) ** 3;
      const m = (lightness - 0.1055613458 * a - 0.0638541728 * b) ** 3;
      const s = (lightness - 0.0894841775 * a - 1.2914855480 * b) ** 3;
      rgb = [4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s, -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s,
             -0.0041960863 * l - 0.7034186147 * m + 1.7076147010 * s];
      if (chroma < 0.001 || rgb.every(value => value > -0.0005 && value < 1.0005)) break;
    }
    const [red, green, blue] = rgb.map(value => {
      const v = Math.min(1, Math.max(0, value));
      return Math.round(255 * (v <= 0.0031308 ? 12.92 * v : 1.055 * v ** (1 / 2.4) - 0.055));
    });
    colors[n] = little ? (255 << 24 | blue << 16 | green << 8 | red) >>> 0 : (red << 24 | green << 16 | blue << 8 | 255) >>> 0;
  }
  return colors;
})();

function colorOf(level) {
  return Math.round(Math.min(1, Math.max(0, (level - colorRange.low) / (colorRange.high - colorRange.low))) * 255);
}

let ink = {};

function readColors() {
  const style = getComputedStyle(document.documentElement);
  for (const name of ["surface", "empty", "ink", "ink-2", "grid", "axis", "mean", "peak", "marker"]) ink[name] = style.getPropertyValue(`--${name}`).trim();
  ink.font = getComputedStyle(document.body).fontFamily;
}

// ---- Drawing. All in pixels of the screen, not of CSS, so that a bin is at the same pixels in both plots ----

const picture = document.createElement("canvas");  // the waterfall with one pixel in height for each line
let sizes = null;

// Bin n reaches from n to n + 1 bins above first. Its own frequency is in the middle of that
const axisOf = line => ({first: line.center - (line.bins + 1) / 2 * line.rate / line.bins, bin: line.rate / line.bins, bins: line.bins, span: line.rate});

function resize() {
  if (!$("plot").offsetParent) return;  // the list of recordings is open
  const scale = window.devicePixelRatio || 1;
  const fit = canvas => {
    const box = canvas.parentElement.getBoundingClientRect(), width = Math.round(box.width * scale), height = Math.round(box.height * scale);
    if (canvas.width !== width) canvas.width = width;
    if (canvas.height !== height) canvas.height = height;
    return height;
  };
  const top = fit($("spectrum")), below = fit($("waterfall")), width = $("spectrum").width;
  const left = Math.round(40 * scale), right = Math.round(10 * scale), row = Math.max(1, Math.round(2 * scale));
  const next = {scale, left, width: Math.max(1, width - left - right), top: Math.round(18 * scale), bottom: top - Math.round(20 * scale),
                below, row, rows: Math.min(LINES, Math.ceil(below / row))};
  if (!sizes || next.width !== sizes.width || next.rows !== sizes.rows) drawnLines = -1;
  sizes = next;
  draw();
}

let asked = 0;

function draw() {
  if (!asked) asked = requestAnimationFrame(() => {
    asked = 0;
    if (!sizes || !latest) return;
    drawSpectrum();
    drawWaterfall();
    showReadout();
  });
}

// Steps of 1, 2 or 5 with so many zeros that there are at most this many
function stepFor(span, count) {
  const least = span / Math.max(1, count), ten = 10 ** Math.floor(Math.log10(least));
  return [1, 2, 5, 10].map(n => n * ten).find(step => step >= least * 0.999);
}

// The bin with the highest level among those that begin in this column of pixels, or the one that covers it
function binAt(line, axis, column, values = line.mean) {
  const own = axisOf(line), perPixel = axis.span / sizes.width;
  const from = Math.floor((axis.first + column * perPixel - own.first) / own.bin);
  const to = Math.floor((axis.first + (column + 1) * perPixel - own.first) / own.bin);
  let best = -1;
  for (let n = Math.max(0, from); n < Math.max(from + 1, to) && n < line.bins; n++) if (best < 0 || values[n] > values[best]) best = n;
  return best;
}

function drawSpectrum() {
  const context = $("spectrum").getContext("2d"), {scale, left, width, top, bottom} = sizes, axis = axisOf(latest);
  const x = frequency => left + (frequency - axis.first) / axis.span * width;
  const y = level => bottom - (level - levels.low) / (levels.high - levels.low) * (bottom - top);
  const sharp = value => Math.round(value) + 0.5;
  context.fillStyle = ink.surface;
  context.fillRect(0, 0, context.canvas.width, context.canvas.height);
  context.font = `${11 * scale}px ${ink.font}`;
  context.lineWidth = Math.max(1, Math.round(scale));

  // Levels
  context.textAlign = "right";
  context.textBaseline = "middle";
  context.strokeStyle = ink.grid;
  context.fillStyle = ink["ink-2"];
  const levelStep = 10 * (bottom - top) / (levels.high - levels.low) >= 22 * scale ? 10 : 20;
  context.beginPath();
  for (let level = Math.ceil(levels.low / levelStep) * levelStep; level <= levels.high; level += levelStep) {
    context.moveTo(left, sharp(y(level)));
    context.lineTo(left + width, sharp(y(level)));
    context.fillText(minus(String(level)), left - 10 * scale, Math.min(bottom - 5 * scale, y(level)));
  }

  // Frequencies, whole Hz so that nothing is rounded away
  context.textAlign = "center";
  context.textBaseline = "alphabetic";
  const step = Math.max(1, stepFor(axis.span, width / (76 * scale))), digits = Math.max(0, 6 - Math.floor(Math.log10(step) + 1e-9));
  const unit = "MHz", unitWidth = context.measureText(unit).width;
  for (let n = Math.ceil(axis.first / step); n * step <= axis.first + axis.span; n++) {
    const at = x(n * step), text = (n * step / MHZ).toFixed(digits), half = context.measureText(text).width / 2;
    context.moveTo(sharp(at), top);
    context.lineTo(sharp(at), bottom + 4 * scale);
    if (at + half < context.canvas.width && at - half > unitWidth + 8 * scale) context.fillText(text, at, bottom + 15 * scale);
  }
  context.stroke();
  context.textAlign = "left";
  context.fillText(unit, 2 * scale, bottom + 15 * scale);
  context.fillText("dBFS", 2 * scale, 9 * scale);

  // Which color of the waterfall belongs to which level
  for (let row = top; row < bottom; row++) {
    const color = COLORS[colorOf(levels.high - (row - top) / (bottom - top) * (levels.high - levels.low))];
    const bytes = new Uint8Array(new Uint32Array([color]).buffer);
    context.fillStyle = `rgb(${bytes[0]} ${bytes[1]} ${bytes[2]})`;
    context.fillRect(left - Math.round(6 * scale), row, Math.round(5 * scale), 1);
  }

  context.save();
  context.beginPath();
  context.rect(left, top, width, bottom - top);
  context.clip();
  context.lineJoin = "round";
  // With more bins than pixels the highest one of each pixel, so that no carrier gets lost
  const curve = (values, color, thick) => {
    const height = value => y(latest.low + latest.step * value);
    context.beginPath();
    if (latest.bins > width) for (let n = 0; n < width; n++) context.lineTo(left + n + 0.5, height(values[binAt(latest, axis, n, values)]));
    else for (let n = 0; n < latest.bins; n++) context.lineTo(left + (n + 0.5) / latest.bins * width, height(values[n]));
    context.strokeStyle = color;
    context.lineWidth = thick * scale;
    context.stroke();
  };
  drawMarker(context, x, top, bottom);
  if (choice.peak) curve(latest.peak, ink.peak, 1);
  curve(latest.mean, ink.mean, 1.5);
  context.restore();

  context.strokeStyle = ink.axis;
  context.lineWidth = Math.max(1, Math.round(scale));
  context.beginPath();
  context.moveTo(left, sharp(bottom));
  context.lineTo(left + width, sharp(bottom));
  context.stroke();
}

function drawMarker(context, x, from, to) {
  if (!marker) return;
  const at = Math.round(x(marker.frequency)) + 0.5;
  context.strokeStyle = ink.marker;
  context.lineWidth = Math.max(1, Math.round(sizes.scale));
  context.beginPath();
  context.moveTo(at, from);
  context.lineTo(at, to);
  context.stroke();
}

// One line of the waterfall into the picture, at the place of its frequencies on the axis that is shown now
function paintLine(target, line, axis) {
  if (!line) return target.fill(0);
  const own = axisOf(line), table = Uint32Array.from({length: 256}, (_, value) => COLORS[colorOf(line.low + line.step * value)]);
  if (own.first === axis.first && own.bins === axis.bins && own.bins <= target.length) {
    for (let column = 0; column < target.length; column++) target[column] = table[line.mean[Math.floor((column + 0.5) * own.bins / target.length)]];
    return undefined;
  }
  for (let column = 0; column < target.length; column++) {
    const bin = binAt(line, axis, column);
    target[column] = bin < 0 ? 0 : table[line.mean[bin]];
  }
  return undefined;
}

// A busy server may send less often than it was asked to
function secondsPerLine() {
  const end = lines.indexOf(null), last = Math.min(20, (end < 0 ? lines.length : end) - 1);
  return last > 0 ? Math.max(0.05, (lines[0].time - lines[last].time) / last) : 1 / choice.rate;
}

function drawWaterfall() {
  const context = $("waterfall").getContext("2d"), {scale, left, width, below, row, rows} = sizes, axis = axisOf(latest);
  const axisName = `${axis.first} ${axis.span}`;
  if (picture.width !== width || picture.height !== rows) [picture.width, picture.height, drawnLines] = [width, rows, -1];
  if (picture.axis !== axisName) [picture.axis, drawnLines] = [axisName, -1];
  const paint = picture.getContext("2d"), count = drawnLines < 0 ? rows : Math.min(rows, drawnLines);
  if (drawnLines < 0) paint.clearRect(0, 0, width, rows);
  else if (count) {
    paint.globalCompositeOperation = "copy";
    paint.drawImage(picture, 0, count);
    paint.globalCompositeOperation = "source-over";
  }
  const fill = Math.min(count, lines.length);
  if (fill) {
    const image = paint.createImageData(width, fill), pixels = new Uint32Array(image.data.buffer);
    for (let n = 0; n < fill; n++) paintLine(pixels.subarray(n * width, (n + 1) * width), lines[n], axis);
    paint.putImageData(image, 0, 0);
  }
  drawnLines = 0;

  context.fillStyle = ink.surface;
  context.fillRect(0, 0, context.canvas.width, context.canvas.height);
  context.fillStyle = ink.empty;
  context.fillRect(left, 0, width, below);
  context.imageSmoothingEnabled = false;
  context.drawImage(picture, left, 0, width, rows * row);

  // How long ago
  context.font = `${11 * scale}px ${ink.font}`;
  context.textAlign = "right";
  context.textBaseline = "middle";
  context.fillStyle = ink["ink-2"];
  context.strokeStyle = ink.axis;
  context.lineWidth = Math.max(1, Math.round(scale));
  const interval = secondsPerLine(), step = [1, 2, 5, 10, 20, 30, 60, 120, 300, 600].find(seconds => seconds / interval * row >= 44 * scale) || 600;
  let next = step, free = 0;
  for (let n = 0; n < Math.min(rows, lines.length); n++) {
    const at = Math.round((n + 0.5) * row), age = lines[n] ? latest.time - lines[n].time : 0;
    if (age < next - interval / 2 || at < free || at > below - 7 * scale) continue;
    // Behind a gap this is not one of the round numbers, but what is right for this line
    context.fillText(ageText(Math.round(age)), left - 8 * scale, at);
    context.fillRect(left - Math.round(5 * scale), at, Math.round(5 * scale), context.lineWidth);
    next = (Math.floor((age + interval / 2) / step) + 1) * step;
    free = at + 22 * scale;
  }

  if (!marker) return;
  // Bright on the dark colors of the map, whatever the page looks like
  const color = ink.marker;
  ink.marker = "#ffffff";
  drawMarker(context, frequency => left + (frequency - axis.first) / axis.span * width, 0, below);
  if (marker.y !== null) context.fillStyle = ink.marker, context.fillRect(left, Math.round(marker.y * scale), width, context.lineWidth);
  ink.marker = color;
}

// ---- Marker ----

function strongest() {
  let best = 0;
  latest.mean.forEach((value, n) => { if (value > latest.mean[best]) best = n; });
  return best;
}

const frequencyOf = (line, bin) => line.center + (bin - line.bins / 2) * line.rate / line.bins;

const lineAt = y => lines[Math.floor(y * sizes.scale / sizes.row)] || null;

function showReadout() {
  let line = latest, bin = -1, what = "Strongest", time = "";
  if (marker) {
    if (marker.y !== null) line = lineAt(marker.y);
    if (line) bin = Math.round((marker.frequency - line.center) / line.rate * line.bins + line.bins / 2);
    what = "Marker";
    if (marker.y !== null) time = line ? `${clock(line.time)} UTC` : "no samples";
  } else bin = strongest();
  const there = line && bin >= 0 && bin < line.bins, frequency = there ? frequencyOf(line, bin) : marker.frequency;
  setText($("read-what"), what);
  setText($("read-frequency"), `${(frequency / MHZ).toFixed(4)} MHz`);
  setText($("read-mean"), there ? `${levelText(line.low + line.step * line.mean[bin])} dB` : "–");
  setText($("read-peak"), there ? `${levelText(line.low + line.step * line.peak[bin])} dB` : "–");
  setText($("read-time"), time);
  const share = Math.min(100, Math.max(1, Math.round(100 * latest.seconds / secondsPerLine())));
  $("readout").title = `From about ${share} % of the samples, spread over all of the time. What is shorter than the time between them can be missing`;
}

function pointAt(event, stays) {
  if (!latest || !sizes) return;
  const box = $("spectrum").getBoundingClientRect(), lower = $("waterfall").getBoundingClientRect(), axis = axisOf(latest);
  const column = Math.floor((event.clientX - box.left) * sizes.scale) - sizes.left;
  if (column < 0 || column >= sizes.width) {
    if (!stays) marker = null;
  } else {
    const y = event.clientY >= lower.top ? Math.min(event.clientY - lower.top, lower.height - 1) : null, line = y === null ? latest : lineAt(y);
    let frequency = axis.first + (column + 0.5) / sizes.width * axis.span, best = -Infinity;
    // Nobody hits a carrier exactly: the strongest bin close by, more so with a finger. Then the marker stays on this frequency
    const reach = Math.round((stays ? 5 : 1) * sizes.scale);
    for (let near = -reach; line && near <= reach; near++) {
      const bin = binAt(line, axis, Math.min(sizes.width - 1, Math.max(0, column + near)));
      if (bin < 0 || line.mean[bin] < best || (line.mean[bin] === best && near > 0)) continue;
      best = line.mean[bin];
      frequency = frequencyOf(line, bin);
    }
    marker = {frequency, y};
  }
  draw();
}

function setUpPlot() {
  const plot = $("plot");
  let before = null, begin = null;
  plot.addEventListener("pointerdown", event => {
    if (event.pointerType === "mouse") return;
    // A finger covers what is below it: the marker stays when it is lifted. A tap on the marker takes it away
    before = marker;
    begin = event.clientX;
    pointAt(event, true);
  });
  plot.addEventListener("pointermove", event => {
    if (event.pointerType === "mouse" || begin !== null) pointAt(event, event.pointerType !== "mouse");
  });
  plot.addEventListener("pointerup", event => {
    if (begin !== null && Math.abs(event.clientX - begin) < 6 && before && sizes) {
      const axis = axisOf(latest), column = sizes.left + (before.frequency - axis.first) / axis.span * sizes.width;
      const at = $("spectrum").getBoundingClientRect().left + column / sizes.scale;
      // Not on the same frequency at another time in the waterfall, or in the other plot
      const same = marker.y === null || before.y === null ? marker.y === before.y : Math.abs(marker.y - before.y) < 14;
      if (same && Math.abs(event.clientX - at) < 14) marker = null;
    }
    begin = null;
    draw();
  });
  plot.addEventListener("pointercancel", () => {
    // It was a movement of the page
    if (begin !== null) marker = before;
    begin = null;
    draw();
  });
  plot.addEventListener("pointerleave", event => {
    if (event.pointerType !== "mouse") return;
    marker = null;
    draw();
  });
  plot.addEventListener("keydown", event => {
    if (!latest || event.ctrlKey || event.altKey || event.metaKey) return;
    const last = latest.bins - 1;
    let bin = marker ? Math.round((marker.frequency - latest.center) / latest.rate * latest.bins + latest.bins / 2) : strongest();
    const jump = event.shiftKey ? Math.round(latest.bins / 32) : 1;
    if (event.key === "ArrowLeft") bin -= marker ? jump : 0;
    else if (event.key === "ArrowRight") bin += marker ? jump : 0;
    else if (event.key === "Home") bin = 0;
    else if (event.key === "End") bin = last;
    else if (event.key.toLowerCase() === "p") bin = strongest();
    else if (event.key === "Escape") bin = -1;
    else return;
    event.preventDefault();
    marker = event.key === "Escape" ? null : {frequency: frequencyOf(latest, Math.min(last, Math.max(0, bin))), y: null};
    showReadout();
    const low = frequencyOf(latest, 0), high = frequencyOf(latest, last);
    plot.setAttribute("aria-valuemin", (low / MHZ).toFixed(4));
    plot.setAttribute("aria-valuemax", (high / MHZ).toFixed(4));
    plot.setAttribute("aria-valuenow", ((marker ? marker.frequency : low) / MHZ).toFixed(4));
    const [frequency, mean, peak] = ["read-frequency", "read-mean", "read-peak"].map(id => $(id).textContent);
    plot.setAttribute("aria-valuetext", marker ? `${frequency}, mean ${mean}, peak ${peak}` : "no marker");
    draw();
  });
  new ResizeObserver(resize).observe(plot);
  // The size in CSS stays the same when the window goes to another screen, or somebody zooms
  window.addEventListener("resize", resize);
  matchMedia("(prefers-color-scheme: dark)").addEventListener("change", () => {
    readColors();
    draw();
  });
}

// ---- What is shown ----

function showRange() {
  for (const [id, key] of [["range-low", "low"], ["range-high", "high"]]) {
    const input = $(id);
    input.disabled = choice.auto;
    if (document.activeElement === input) continue;
    input.value = minus(String(colorRange[key]));
    input.removeAttribute("aria-invalid");
  }
}

function takeRange(event) {
  const input = event.target, value = parseFloat(input.value.trim().replace("\u2212", "-")), right = value >= -200 && value <= 20;
  input.setAttribute("aria-invalid", String(!right));
  if (!right) return;
  let {low, high} = choice;
  const width = high - low;
  // Who moves both ends begins with one of them, and that may be beyond the other one. Then this one moves along
  if (input.id === "range-low") [low, high] = [value, value < high ? high : value + width];
  else [low, high] = [value > low ? low : value - width, value];
  Object.assign(choice, {low, high});
  saveChoice();
  setColors(low, high);
  draw();
}

function setUpOptions() {
  $("bins").value = String(choice.bins);
  $("rate").value = String(choice.rate);
  $("peak").checked = choice.peak;
  $("auto").checked = choice.auto;
  if (!choice.auto) Object.assign(colorRange, {low: choice.low, high: choice.high});
  $("bins").addEventListener("change", () => choose("bins", Number($("bins").value)));
  $("rate").addEventListener("change", () => choose("rate", Number($("rate").value)));
  const showPeak = () => { $("read-peak-part").hidden = !choice.peak; };
  $("peak").addEventListener("change", () => {
    choice.peak = $("peak").checked;
    saveChoice();
    showPeak();
    draw();
  });
  $("auto").addEventListener("change", () => {
    // The fixed range begins with what the automatic one was
    Object.assign(choice, {auto: $("auto").checked, low: colorRange.low, high: colorRange.high});
    saveChoice();
    if (choice.auto && colorRange.floor !== null) setColors(Math.round(colorRange.floor - 3), Math.round(colorRange.top));
    showRange();
    draw();
  });
  for (const id of ["range-low", "range-high"]) {
    $(id).addEventListener("change", takeRange);
    $(id).addEventListener("blur", showRange);
  }
  showPeak();
  showRange();
}

// ---- Settings ----

// known: what the server says. typed: what somebody has written into a field and not sent yet; nothing that the server says changes it.
// accepted: the server took the new settings, and what it says next has them
const settings = {known: {}, typed: {}, checked: {}, sending: false, accepted: false, answer: "", bad: false};
const NUMBERS = ["center", ...BANDS, "gain"];

function forget() {
  settings.typed = {};
  settings.checked = {};
}

// Whole Hz, or NaN
function hertz(text) {
  const match = /^(\d{1,5}(?:\.\d*)?)(?:\s*MHz)?$/i.exec(text.trim());
  return match ? Math.round(Number(match[1]) * MHZ) : NaN;
}

const toNumber = (field, text) => field === "gain" ? /^\d+(\.\d*)?(\s*dB)?$/i.test(text.trim()) ? parseFloat(text) : NaN : hertz(text);
const toText = (field, value) => !Number.isFinite(value) ? "" : field === "gain" ? String(value) : megahertz(value);

// What a field has now: what was typed, or what the server says. Subchannels that nobody typed move with the center
function valueOf(field) {
  if (settings.typed[field] !== undefined) return toNumber(field, settings.typed[field]);
  const known = settings.known[field];
  if (!BANDS.includes(field) || settings.typed.center === undefined) return known;
  const moved = valueOf("center") - settings.known.center;
  return Number.isFinite(moved) ? known + moved : known;
}

const rateOf = field => {
  const n = BANDS.indexOf(field);
  return radio && radio.mode === "bands" && radio.channels && radio.channels[n] ? radio.channels[n].rate : BAND_RATES[n];
};

// Lowest and highest value, or null if they are not known
function limits(field) {
  if (!radio) return null;
  if (field === "gain") return radio.gain_range || null;
  if (field === "center") return radio.center_range || null;
  const center = valueOf("center"), room = (radio.rate - rateOf(field)) / 2;
  return Number.isFinite(center) && Number.isFinite(room) ? [center - room, center + room] : null;
}

function wrong(field) {
  if (settings.typed[field] === undefined) return "";
  const value = valueOf(field), range = limits(field);
  if (!Number.isFinite(value)) return field === "gain" ? "A number of dB, such as 50" : "A number of MHz with a point, such as 1575.42";
  if (range && (value < range[0] || value > range[1])) {
    const [low, high] = range.map(limit => toText(field, limit));
    return `Has to be from ${low} to ${high} ${field === "gain" ? "dB" : BANDS.includes(field) ? "MHz with this center" : "MHz"}`;
  }
  return "";
}

const changed = field => settings.typed[field] !== undefined && valueOf(field) !== settings.known[field];

function showSettings() {
  const possible = Boolean(radio && radio.control), busy = settings.sending || settings.accepted || Boolean(radio && radio.changing);
  $("fields").disabled = !possible || settings.sending || settings.accepted;
  setText($("settings-note"), !radio || possible ? "Any change but the gain interrupts the samples, and programs that use them begin again."
    : radio.running ? "They can only be looked at from here." : "They cannot be changed while the radio does not run.");
  for (const field of NUMBERS) {
    const input = $(field), typed = settings.typed[field] !== undefined;
    // Never what somebody is writing, and not a field that somebody is just about to write into
    if (!typed && document.activeElement !== input) {
      const text = toText(field, valueOf(field));
      if (input.value !== text) input.value = text;
    }
    const error = settings.checked[field] ? wrong(field) : "";
    setText($(`${field}-error`), error);
    if (error) input.setAttribute("aria-invalid", "true");
    else input.removeAttribute("aria-invalid");
    input.classList.toggle("changed", changed(field));
    const range = limits(field);
    let help = range ? range.map(limit => toText(field, limit)).join("\u2013") : "";
    if (changed(field) && Number.isFinite(settings.known[field])) help = `now ${toText(field, settings.known[field])}`;
    else if (!typed && BANDS.includes(field) && changed("center") && Number.isFinite(valueOf("center"))) help = "moves along";
    else if (field === "gain" && highOrLow.includes("too high")) help = "too high: lower it";
    else if (field === "gain" && highOrLow.includes("very low")) help = "very low: raise it";
    setText($(`${field}-hint`), help);
  }
  const mode = settings.typed.mode || settings.known.mode;
  document.querySelectorAll("input[name=mode]").forEach(input => { input.checked = input.value === mode; });
  const anything = NUMBERS.some(changed) || (settings.typed.mode !== undefined && settings.typed.mode !== settings.known.mode);
  $("apply").disabled = !anything || busy || Boolean(lost);
  setText($("apply"), busy ? "Changing" : "Apply");
  $("undo").disabled = !Object.keys(settings.typed).length;
  setText($("answer"), settings.answer);
  $("answer").classList.toggle("bad", settings.bad);
}

function answer(text, bad = false) {
  Object.assign(settings, {answer: text, bad});
}

function setUpSettings() {
  for (const field of NUMBERS) {
    const input = $(field);
    input.addEventListener("input", () => {
      settings.typed[field] = input.value;
      // No error while somebody is still writing, but it goes away as soon as it is right
      if (settings.checked[field] && !wrong(field)) settings.checked[field] = false;
      answer("");
      showSettings();
    });
    input.addEventListener("blur", () => {
      if (settings.typed[field] !== undefined) {
        // Written back to what it was: as if nothing had been written. With a new center it means that this subchannel stays where it is
        if (valueOf(field) === settings.known[field] && !(BANDS.includes(field) && settings.typed.center !== undefined)) delete settings.typed[field];
        for (const other of NUMBERS) if (settings.typed[other] !== undefined) settings.checked[other] = true;
      }
      showSettings();
    });
    input.addEventListener("keydown", event => {
      if (event.key !== "Escape") return;
      delete settings.typed[field];
      settings.checked[field] = false;
      input.value = toText(field, valueOf(field));
      showSettings();
    });
  }
  document.querySelectorAll("input[name=mode]").forEach(input => input.addEventListener("change", () => {
    if (input.value === settings.known.mode) delete settings.typed.mode;
    else settings.typed.mode = input.value;
    answer("");
    showSettings();
  }));
  $("undo").addEventListener("click", () => {
    forget();
    answer("");
    showSettings();
  });
  $("gnss").addEventListener("click", () => {
    for (const [field, value] of Object.entries(GNSS_L1)) {
      settings.typed[field] = megahertz(value);
      $(field).value = settings.typed[field];
      settings.checked[field] = false;
    }
    if (NUMBERS.some(changed)) answer("Filled in. Apply sends it to the radio.");
    else {
      forget();
      answer("The radio is there already.");
    }
    showSettings();
  });
  $("form").addEventListener("submit", event => {
    event.preventDefault();
    send();
  });
}

// Whether the last event about the radio has these settings already. If a change took only some milliseconds, it comes before the answer to it
function isKnown(wanted) {
  const {known} = settings, same = (value, now) => value === undefined || value === null || value === now;
  return Boolean(radio) && !radio.changing && ["mode", "center", "gain"].every(name => same(wanted[name], known[name])) &&
    (wanted.bands || []).every((center, n) => same(center, known[BANDS[n]]));
}

// sure: also if it ends a recording
async function send(sure = false) {
  if ($("apply").disabled) return;
  for (const field of NUMBERS) settings.checked[field] = true;
  const first = NUMBERS.find(field => wrong(field));
  if (first) {
    showSettings();
    $(first).focus();
    return;
  }
  const wanted = {}, typed = field => settings.typed[field] !== undefined;
  if (settings.typed.mode) wanted.mode = settings.typed.mode;
  if (changed("gain")) wanted.gain = valueOf("gain");
  if (changed("center")) wanted.center = valueOf("center");
  // With a new center and some of the subchannels: all of them, as the fields show them. So nobody has to know what happens to the others
  if (BANDS.some(typed)) {
    const all = wanted.center !== undefined && BANDS.every(field => Number.isFinite(valueOf(field)));
    if (all || BANDS.some(changed)) wanted.bands = BANDS.map(field => all || changed(field) ? valueOf(field) : null);
  }
  if (!sure && recordings.askToEnd(wanted)) return;
  settings.sending = true;
  answer("");
  showState();
  showSettings();
  const way = recordings.makeWay();
  try {
    const response = await fetch("/set", {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(wanted)});
    const body = await response.json().catch(() => ({}));
    if (response.ok) {
      settings.accepted = !lost && !isKnown(wanted);
      if (!settings.accepted) forget();
      answer(`Changed at ${clock(Date.now() / 1000)} UTC.`);
    } else answer(typeof body.error === "string" && body.error ? asSentence(body.error) : `The server refused it (${response.status})`, true);
  } catch {
    answer("The server did not answer. Nobody knows if the settings were changed", true);
  }
  clearTimeout(way);
  settings.sending = false;
  showState();
  showSettings();
}

// ---- GPS ----

let gpsHeard = 0;  // when the last event came, or 0

// The server only sends these events when it was started with --gps
function missesGps(since) {
  if (!lost && !gpsHeard && performance.now() - since > 5000) setText($("gps-state"), "The server knows of no GPS receiver (its option --gps)");
}

function takeGps(event) {
  gpsHeard = performance.now();
  setText($("fact-oscillator"), Number.isFinite(event.oscillator) ? `${levelText(event.oscillator, 2)} ppm` : "–");
  const position = event.position, satellites = event.satellites || [], notes = [];
  if (!Number.isFinite(event.heard)) notes.push("Nothing heard from the receiver yet");
  else if (event.heard > 5) notes.push(`Nothing heard from the receiver for ${duration(event.heard)}`);
  else {
    if (!position) notes.push("The receiver has no position");
    if (!satellites.length) notes.push("It gives no list of satellites");
    else if (event.satellites_age > 10) notes.push(`The list of satellites is ${duration(event.satellites_age)} old`);
  }
  setText($("gps-state"), notes.join(". "));
  $("position").hidden = !position;
  if (position) {
    const {latitude, longitude} = position, number = (value, digits, unit) => Number.isFinite(value) ? `${levelText(value, digits)}${unit}` : "–";
    setText($("place"), `${latitude.toFixed(5)}, ${longitude.toFixed(5)}`);  // with a minus that other programs understand too
    const map = $("map");
    map.hidden = false;
    map.href = `https://www.openstreetmap.org/?mlat=${latitude.toFixed(5)}&mlon=${longitude.toFixed(5)}#map=17/${latitude.toFixed(5)}/${longitude.toFixed(5)}`;
    setText($("height"), number(position.height, 1, " m"));
    setText($("speed"), number(position.speed, 1, " m/s"));
    // Many receivers count only to 12 in the sentence with the position. The list has them all
    setText($("used"), number(satellites.filter(satellite => satellite.used).length || position.used, 0, ""));
    setText($("hdop"), number(position.hdop, 1, ""));
    setText($("gps-time"), position.time ? `${position.time.slice(0, 10)} ${position.time.slice(11, 19)} UTC` : "–");
  }
  showSatellites(satellites);
}

let rowsOf = "";

function showSatellites(satellites) {
  const place = satellite => (SYSTEMS.indexOf(satellite.system) + SYSTEMS.length + 1) % (SYSTEMS.length + 1);
  const number = satellite => Number(satellite.name.replace(/\D/g, ""));
  const sorted = [...satellites].sort((a, b) => place(a) - place(b) || number(a) - number(b));
  const table = $("satellites");
  table.hidden = !sorted.length;
  const names = sorted.map(satellite => `${satellite.system} ${satellite.name}`).join();
  // New rows only for other satellites: so nothing that somebody has marked or is reading goes away
  if (names !== rowsOf) {
    rowsOf = names;
    table.querySelectorAll("tbody").forEach(body => body.remove());
    const cell = (row, kind = "td", name = "") => {
      const element = document.createElement(kind);
      if (name) element.className = name;
      row.append(element);
      return element;
    };
    let system = null, body = null;
    for (const satellite of sorted) {
      if (satellite.system !== system) {
        system = satellite.system;
        body = table.createTBody();
        const row = body.insertRow(), head = cell(row, "th");
        row.className = "system";
        Object.assign(head, {colSpan: 5, scope: "rowgroup", textContent: system});
        head.append(document.createElement("span"));
      }
      const row = body.insertRow();
      row.dataset.name = satellite.name;
      cell(row).textContent = satellite.name;
      const strength = document.createElement("div"), track = document.createElement("div"), bar = document.createElement("div");
      strength.className = "strength";
      track.className = "track";
      bar.className = "bar";
      track.append(bar);
      strength.append(document.createElement("b"), track);
      cell(row).append(strength);
      cell(row, "td", "number");
      cell(row, "td", "number");
      cell(row);
    }
  }
  const rows = table.querySelectorAll("tbody tr[data-name]");
  sorted.forEach((satellite, n) => {
    const row = rows[n], heardIt = Number.isFinite(satellite.cn0);
    row.className = satellite.used ? "used" : heardIt ? "tracked" : "unheard";
    setText(row.querySelector("b"), heardIt ? satellite.cn0.toFixed(0) : "–");
    row.querySelector(".bar").style.width = heardIt ? `${Math.min(100, Math.max(0, satellite.cn0 / 55 * 100))}%` : "0";
    setText(row.cells[2], Number.isFinite(satellite.elevation) ? `${levelText(satellite.elevation, 0)}°` : "–");
    setText(row.cells[3], Number.isFinite(satellite.azimuth) ? `${levelText(satellite.azimuth, 0)}°` : "–");
    setText(row.cells[4], satellite.used ? "used" : heardIt ? "tracked" : "in view");
  });
  table.querySelectorAll("tr.system").forEach(row => {
    const own = sorted.filter(satellite => satellite.system === row.firstChild.firstChild.data);
    const used = own.filter(satellite => satellite.used).length, tracked = own.filter(satellite => Number.isFinite(satellite.cn0)).length;
    setText(row.querySelector("span"), `${used} used of ${tracked} tracked`);
  });
}

// ---- Begin ----

loadChoice();
readColors();
setUpOptions();
setUpPlot();
setUpSettings();
recordings.setUp();
connect();
