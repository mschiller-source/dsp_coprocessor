// Copyright (c) 2026, Matthew Schiller
// SPDX-License-Identifier: BSD-2-Clause
//
// The page of radio_view_1_0.py: spectrum and waterfall, and settings of the radio. What the server sends is in docs/radio_view.md.
// It asks nobody but its own server for anything. The other tabs are in recordings_1_0.js, analysis_1_0.js and status_1_0.js, which come before this file.
"use strict";

const MHZ = 1e6;
// Hz and dB. The center of the radio, where its own oscillator leaks in, is beside what each subchannel is there for. The gains are for an antenna without an amplifier
// waterfall: what this page then shows there. Signals that last some milliseconds are only seen in the peak
const PRESETS = {
  l1: {mode: "bands", center: 1582500000, band0: 1575420000, band1: 1561098000, band2: 1601718750, gain: 50, waterfall: "mean"},
  l2: {mode: "bands", center: 1234000000, band0: 1227600000, band1: 1207140000, band2: 1245781250, gain: 50, waterfall: "mean"},
  l5: {mode: "wide", center: 1191795000, gain: 50, waterfall: "mean"},
  zwave: {mode: "bands", center: 925000000, band0: 914200000, band1: 908400000, band2: 916000000, gain: 70, waterfall: "peak"},
  zigbee: {mode: "bands", center: 2431000000, band0: 2408000000, band1: 2450000000, band2: 2425000000, gain: 65, waterfall: "peak"},
  wifi: {mode: "wide", center: 2437000000, gain: 65, waterfall: "peak"},
};
const BANDS = ["band0", "band1", "band2"];
const BAND_RATES = [15360000, 5120000, 10240000];  // samples a second, for when the server does not say them (in the mode wide)
const TOO_HIGH = -12, TOO_LOW = -60;               // dB of full scale: above it the samples are cut off, below it they have too few bits
const SILENCE = 7000;                              // ms without any event, although there is one every 2 s: the connection is dead
const LINES = 1000;                                // of the waterfall that are kept
const DRAG = 8;                                    // pixels of CSS: what is shorter is a click
const REST = 200;                                  // ms that a range has to stay before the server is asked for it, while somebody still moves it

const $ = id => document.getElementById(id);

function setText(element, text) {
  if (element.textContent !== text) element.textContent = text;
}

// ---- Numbers ----

const minus = text => text.replace("-", "\u2212");
const asSentence = text => text.charAt(0).toUpperCase() + text.slice(1);  // the programs behind the server begin with a small letter
const levelText = (value, digits = 1) => minus(value.toFixed(digits));
const measuredPpm = value => `${levelText(value, 3)} ppm`;                // no more than that is known: README of usrp_source
const givenPpm = value => String(Number(value.toFixed(4)));              // as somebody types it
// Where the samples come into the radio, as on its front. antenna: its name with a _ for each space, or nothing
const portText = name => `RF ${name[0]} ${name.slice(2).replace("TXRX", "TX/RX")}`;
const connectorText = (name, antenna) => `${name ? portText(name) : ""}${name && antenna ? ` (${antenna.replace(/_/g, " ")})` : ""}`;
const clock = seconds => new Date(seconds * 1000).toISOString().slice(11, 19);

// Hz as MHz: every digit that is there, and at least so many
function megahertz(hertz, least = 0) {
  const [whole, part] = (hertz / MHZ).toFixed(6).split(".");
  const digits = part.replace(/0+$/, "").padEnd(least, "0");
  return digits ? `${whole}.${digits}` : whole;
}

// How many digits MHz need behind the point to show steps of so many Hz
const digitsFor = step => Math.max(0, 6 - Math.floor(Math.log10(step) + 1e-9));

function widthText(hertz) {
  const [size, unit] = hertz < 1e3 ? [1, "Hz"] : hertz < MHZ ? [1e3, "kHz"] : [MHZ, "MHz"], value = hertz / size;
  return `${value.toFixed(value < 10 ? 2 : value < 100 ? 1 : 0)} ${unit}`;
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

const choice = {channel: 0, bins: 1024, rate: 1, peak: true, waterfall: "mean", auto: true, low: -100, high: -50};

function loadChoice() {
  let saved = {};
  try { saved = JSON.parse(localStorage.getItem("radio_view")) || {}; } catch { /* without a memory it begins with the usual ones */ }
  const allowed = {channel: [0, 1, 2], bins: [256, 512, 1024, 2048, 4096], rate: [1, 2, 5, 10], peak: [true, false], waterfall: ["mean", "peak"],
    auto: [true, false]};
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
  sent = zoom;
  const part = zoom ? `&low=${zoom.low}&high=${zoom.high}` : "";
  const mine = source = new EventSource(`/events?channel=${choice.channel}&bins=${choice.bins}&rate=${choice.rate}${part}${recordings.query()}`);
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
  on("gps", radioStatus.takeGps);
  on("status", radioStatus.take);
  on("recording", recordings.take);
  on("lease", takeLease);
  opened = performance.now();
  mine.onerror = () => {
    if (mine !== source) return;
    // A browser that got an answer which is not a stream gives up. With anything else it would try again by itself, but does not say when
    const refused = mine.readyState === EventSource.CLOSED;
    disconnected(refused ? "The server refused the connection. It takes at most 8 viewers at a time" : "No connection to the server");
  };
}

// Another program has the radio, or somebody has interrupted it. See radio_lease_1_0.py
function takeLease(event) {
  const {active, interrupted, waiting} = event;
  document.getElementById("lease").hidden = !active && !interrupted;
  document.getElementById("lease-back").hidden = !active;
  const again = interrupted && waiting.includes(interrupted.name) ? " It gets the radio again 30 minutes after the last change or recording here." : "";
  setText(document.getElementById("lease-text"), active ? `“${active}” has borrowed the radio. You come first: change anything, and it is yours.`
    : interrupted ? `“${interrupted.name}” was interrupted at ${clock(interrupted.utc)} UTC: ${interrupted.why}.${again}` : "");
}

async function takeBack() {
  const button = document.getElementById("lease-back");
  button.disabled = true;
  try {
    const reply = await fetch("/take-back", {method: "POST", headers: {"Content-Type": "application/json"}, body: "{}"});
    if (!reply.ok) say((await reply.json()).error);
  } catch {
    say("No connection to the server");
  }
  button.disabled = false;
}

document.getElementById("lease-back").addEventListener("click", takeBack);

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

const ZOOM_ENDED = "The zoom has ended, because its range is not in the channel any more";
let saidUntil = 0, said = "";

function say(text) {
  said = text;
  saidUntil = performance.now() + 8000;
}

setInterval(() => {
  // A computer that was switched off, or a phone that slept, does not end a connection
  if (source && performance.now() - heard > SILENCE) disconnected("The server says nothing");
  if (source) radioStatus.missesGps(opened);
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
  if (!source || sent !== zoom) connect();
  draw();
});

// Browsers keep a page that somebody has left, for the way back, and its connection too. After some of those no new page would get anything
window.addEventListener("pagehide", () => {
  if (source) source.close();
  source = null;
});
window.addEventListener("pageshow", event => { if (event.persisted && !source) connect(); });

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
  if (mode !== radio.mode) {
    highOrLow.length = 0;
    // Who wants the full radio wants to see all of it
    if (zoom) {
      endZoom();
      connect();
    }
  }
  const bands = Array.isArray(radio.bands) ? radio.bands : radio.mode === "bands" && radio.channels ? radio.channels.map(channel => channel.center) : null;
  if (bands && bands.length === 3) bands.forEach((center, n) => { settings.known[BANDS[n]] = center; });
  settings.known.center = radio.center;
  settings.known.gain = radio.gain;
  settings.known.mode = radio.mode;
  settings.known.connector = radio.connector ? radio.connector.now : undefined;
  settings.known.correct = radio.correction ? radio.correction.mode : undefined;
  settings.known.ppm = settings.known.correct === "fixed" ? radio.correction.ppm : undefined;
  showState();
  showChannels();
  showSettings();
}

const isChanging = () => Boolean(settings.sending || (radio && radio.changing));

function showState() {
  const changing = isChanging();
  let state = "waiting", text = "Connecting";
  if (lost) [state, text] = ["lost", "No connection"];
  else if (radio && changing) text = "Changing the settings";
  else if (radio && radio.running) [state, text] = ["running", "Running"];
  else if (radio) text = "Waiting for the radio";
  $("state").dataset.state = state;
  setText($("state-text"), text);
  document.body.classList.toggle("old", Boolean(lost));
  document.body.classList.toggle("waits", Boolean(!lost && radio && (changing || !radio.running)));

  // What is too warm can stay so for hours, and must not hide the rest
  const passing = performance.now() < saidUntil ? said : "", wrong = lost ? "" : radioStatus.notice();
  const notice = lost ? `${lost}. Trying again` : [wrong, radio && radio.problem ? asSentence(radio.problem) : passing].filter(Boolean).join(". ");
  setText($("notice"), notice);
  $("notice").classList.toggle("wrong", Boolean(wrong));
  $("notice").hidden = !notice;
  recordings.show();
  radioStatus.show();

  if (!radio) return;
  showZoom();
  setText($("fact-connector"), nameOfConnector(settings.known.connector) || "–");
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
    if (!Number.isFinite(channel.level)) highOrLow[n] = "";      // New samples, and what was said about the old ones is not true any more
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
  if (key === "channel") endZoom();
  saveChoice();
  connect();
}

// ---- Zoom: a part of the channel with all of the bins. The server makes it from the samples, so there really is more to see ----

let zoom = null;         // the range in the plots, {low, high, span}, or null for the whole channel. low and high: what the server is asked for, whole Hz.
                         // span: how wide the plots are. That is more than from low to high if the server cannot make so little of it.
                         // hold, if a mouse or fingers have made it: {frequency, part}, what is below them and where that is, from 0 to 1
let wider = [];          // the ranges before it, for the way back
let sent = null;         // the range that the server was asked for
let shown = null;        // the range that the last spectrum was made for. While it is another one, the plots show what there is of theirs
let whole = null;        // the channel, {center, rate}, also while a spectrum has only a part of it
const needs = {};        // Hz: the narrowest range that was possible the last time, for each rate and number of bins
let isSlow = false;      // updates come clearly less often than chosen

const isComing = () => shown !== zoom;
const isInside = (range, {center, rate}) => range.low >= center - rate / 2 && range.high <= center + rate / 2;

// Hz: with less the server would show a wider range. It only says how much it needs when there is a zoom. It is never less than this
const narrowest = () => Math.ceil(needs[`${whole.rate} ${choice.bins}`] || 2 * choice.bins);

// A range with this middle, or as close to it as the ends of the channel allow
function rangeAt(middle, width, span = width) {
  const room = (whole.rate - span) / 2, least = whole.center - room, most = Math.max(least, whole.center + room - span / latest.bins / 2);
  const low = Math.round(Math.min(most, Math.max(least, middle)) - width / 2), high = low + Math.max(1, Math.round(width));
  return {low, high, span: Math.max(span, high - low)};
}

// Into the plots at once. The server gets it when it has not changed for so many ms. before: the range when this step began
function look(range, before, wait = REST) {
  if (range && range.span >= 0.95 * whole.rate) range = null;
  // The same as now, or as the server knows it: nothing to ask for
  const isSame = old => old && range && ["low", "high", "span"].every(name => old[name] === range[name]);
  zoom = [zoom, sent].find(isSame) || range;
  if (zoom && said === ZOOM_ENDED) saidUntil = 0;
  // One step back always shows more than now. To move the range is no step
  const span = range => range ? range.span : Infinity;
  if (!zoom) wider = [];
  while (wider.length && span(wider[wider.length - 1]) < 1.01 * span(zoom) + 1) wider.pop();
  if (zoom && span(before) > 1.01 * span(zoom) && wider[wider.length - 1] !== before) wider.push(before);
  ask(wait);
  showZoom();
  draw();
}

function ask(wait) {
  clearTimeout(retry);
  if (!source || sent !== zoom) retry = setTimeout(connect, wait);
}

function pan(from, hertz, wait) {
  look(rangeAt((from.low + from.high) / 2 + hertz, from.high - from.low, from.span), from, wait);
}

function zoomOut() {
  const back = wider[wider.length - 1], axis = axisNow();
  if (!back) return look(null, null, 0);
  // What is in the plots now stays there, also if somebody has moved it away from the range before
  const middle = axis.first + axis.span / 2, room = Math.max(0, back.span - axis.span) / 2;
  return look(rangeAt(Math.max(middle - room, Math.min(middle + room, (back.low + back.high) / 2)), back.high - back.low, back.span), zoom, 0);
}

const isSeen = axis => marker && marker.frequency >= axis.first && marker.frequency <= axis.first + axis.span;

// For the keyboard: around the marker, or else around the middle
function zoomBy(factor) {
  // What the marker is on can be anywhere in its bin, and has to stay in the picture. As soon as there are finer bins one can go on
  const axis = axisNow(), isThere = isSeen(axis), now = axis.span, end = Math.max(narrowest(), isThere ? 4 * marker.bin : 0);
  if (factor < 1 ? now < 1.1 * end : !zoom) return;
  look(rangeAt(isThere ? marker.frequency : zoom ? axis.first + axis.span / 2 : whole.center, Math.max(end, now * factor)), zoom);
}

function endZoom() {
  zoom = shown = drag = null;
  wider = [];
  showZoom();
}

const finger = matchMedia("(pointer: coarse)");

function showZoom() {
  if (!latest) return;
  const buttons = $("zoom-buttons"), isFinger = finger.matches, hasKeys = $("plot").matches(":focus-visible"), notes = [];
  const axis = axisNow(), end = axis.first + axis.span, isWide = radio && radio.mode === "wide";
  let resolution = `${widthText(axis.bin)} a bin`, text = `${isWide ? "Full radio" : `Subchannel ${latest.channel}`}, ${resolution}`;
  let help = hasKeys ? "Keys: P marks the strongest one, + zooms in around it" :
    isFinger ? "Drag sideways or spread two fingers to zoom in" : "Drag sideways or turn the wheel to zoom in";
  if (zoom) {
    const wanted = zoom.high - zoom.low, need = narrowest(), {center, rate} = whole;
    const [low, high] = [axis.first, end].map(place => (place / MHZ).toFixed(digitsFor(axis.span / 100)));
    if (isComing() && (lost || !radio || !radio.running || isChanging())) resolution = "not measured yet";
    else if (isComing() && latest.rate > 1.5 * axis.span) resolution = "finer in a moment";
    text = `${innerWidth > 480 ? "Zoom " : ""}${low} to ${high} MHz, ${resolution}`;     // A phone has no room for that word
    help = hasKeys ? "Keys: + and \u2212 zoom, comma and point move, 0 shows all, P marks the strongest one" :
      isFinger ? "Drag to move, two fingers to zoom" : "Drag to move, wheel to zoom, Shift and drag to select";
    if (axis.first < center - rate / 2 + axis.bin / 2 || end > center + rate / 2 - axis.bin) {
      notes.push(isWide ? "Edge of the radio's range" : "Edge of the subchannel");
    // The server finds out how narrow it can be while it works, so that is not always the same
    } else if (zoom.span > 1.12 * wanted) notes.push(`Wider than selected: ${choice.bins} bins need ${widthText(need)}`);
    else if (!isComing() && wanted < 1.1 * need) notes.push(`This is the narrowest with ${choice.bins} bins`);
  }
  if (!isComing() && isSlow) {
    const {period} = latest;
    notes.push(`${period < 1 ? `${(1 / period).toFixed(1)} updates a second` : `1 update in ${period.toFixed(1)} s`} to spare the processor`);
  }
  setText($("zoom-text"), text);
  setText($("zoom-help"), notes.length ? "" : help);
  setText($("zoom-notes"), notes.join(". "));
  $("zoom-notes").title = notes.join(". ");        // On a small screen the end of it can be cut off
  // A button that goes away must not take the keyboard with it
  if (!zoom && buttons.contains(document.activeElement)) $("plot").focus({preventScroll: true});
  buttons.hidden = !zoom;
  showCursor();
}

// ---- Spectrum and waterfall: what there is to draw ----

let latest = null;       // the spectrum that is shown, with mean and peak as bytes
let lines = [];          // of the waterfall, the newest first. null: a break, when the radio was changed or the connection lost
let linesOf = "";
const otherLines = {};   // the lines of the channels that are not shown, for when somebody goes back
let drawnLines = 0;      // how many of the newest lines the picture does not have yet, or -1 if it has to be made anew
const colorRange = {low: -100, high: -50, floor: null, top: null};
const levels = {low: -100, high: 0, since: 0};
let marker = null;       // {frequency, bin: how wide the bin was that it is on, y: of the pointer in the waterfall, in pixels of CSS, or null,
                         // isMouse: it goes where the mouse is}
let mouse = null;        // the last event of a mouse over the plots, for where it is
let drawn = {};          // the axis that was drawn last, and what was shown on it

function takeSpectrum(event) {
  const line = {...event, mean: decode(event.mean), peak: decode(event.peak)};
  if (line.mean.length !== line.bins || line.peak.length !== line.bins) return;
  // Only the other event knows the channel around a zoom
  const channel = line.zoom ? radio && radio.channels && radio.channels[line.channel] || whole || line : line;
  const isTuned = whole && whole.center !== channel.center || latest && latest.connector !== line.connector;
  const isLate = latest && line.time - latest.time > 3 * Math.max(line.period || 0, latest.period || 0, 1 / choice.rate) + 1;
  const isNew = shown !== sent;
  const key = `${line.channel} ${channel.rate}`;
  whole = {center: channel.center, rate: channel.rate};
  if (key !== linesOf) {
    if (linesOf) otherLines[linesOf] = lines;
    linesOf = key;
    lines = otherLines[key] || [];
    if (lines.length && lines[0]) lines.unshift(null);
    drawnLines = -1;
    marker = drag = null;
  } else if (isTuned || (isLate && !isNew)) endOfLines();
  // Other bins have another level of the noise. But who only moves the range should not see other colors each time
  if (!latest || isTuned || ["rate", "bins"].some(name => latest[name] !== line[name])) colorRange.floor = null;
  latest = line;
  shown = sent;
  if (line.narrowest) needs[`${channel.rate} ${line.bins}`] = line.narrowest;
  isSlow = line.period > (isSlow ? 1.1 : 1.3) / choice.rate;
  lines.unshift(line);
  if (lines.length > LINES) lines.length = LINES;
  if (drawnLines >= 0) drawnLines++;
  findLevels(line);
  if (zoom && !isComing() && !line.zoom) {
    // Else the range was nearly all of the channel
    if (!isInside(zoom, whole)) say(ZOOM_ENDED);
    endZoom();
    connect();
  } else {
    if (zoom && !isComing()) fitZoom(line);
    showZoom();
  }
  draw();
}

// The server makes a range up to 10 % wider than wanted, whose ends are not shown. If it is more than that, all of it is
function fitZoom(line) {
  const wanted = zoom.high - zoom.low, span = line.rate > 1.12 * wanted ? line.rate * (1 - 1 / line.bins) : wanted, {hold} = zoom;
  zoom.hold = null;      // Only the first answer counts. Later ones can be wider because others need the processor too
  if (span === zoom.span) return;
  // The server keeps the middle. Who zooms with the wheel or two fingers wants to keep what is below them
  if (hold && span > zoom.span) look(rangeAt(hold.frequency + (0.5 - hold.part) * span, span), zoom, 0);
  else Object.assign(zoom, rangeAt((zoom.low + zoom.high) / 2, wanted, span));
  if (drag && drag.kind === "pan") Object.assign(drag, {zoom, x: drag.now});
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

// What the waterfall shows of a line
const inWaterfall = line => choice.waterfall === "peak" ? line.peak : line.mean;

function findLevels(line) {
  const find = (values, shares) => quantiles(values, shares).map(value => line.low + value * line.step);
  const [least, highestMean] = find(line.mean, [0.02, 1]), highest = Math.max(highestMean, find(line.peak, [1])[0]);
  const [floor, most] = find(inWaterfall(line), [0.3, 1]);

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

function colorOf(level, {low, high} = colorRange) {
  return Math.round(Math.min(1, Math.max(0, (level - low) / (high - low))) * 255);
}

let ink = {};

function readColors() {
  const style = getComputedStyle(document.documentElement);
  const names = ["surface", "empty", "ink", "ink-2", "grid", "axis", "mean", "peak", "marker", "accent", "on-accent"];
  for (const name of names) ink[name] = style.getPropertyValue(`--${name}`).trim();
  ink.font = getComputedStyle(document.body).fontFamily;
}

// ---- Drawing. All in pixels of the screen, not of CSS, so that a bin is at the same pixels in both plots ----

const picture = document.createElement("canvas");  // the waterfall with one pixel in height for each line
let sizes = null;

// Bin n reaches from n to n + 1 bins above first. Its own frequency is in the middle of that
const axisOf = line => ({first: line.center - (line.bins + 1) / 2 * line.rate / line.bins, bin: line.rate / line.bins, bins: line.bins, span: line.rate});

// The axis of the plots. In a zoom it is that of the wanted range, whatever the last spectrum has. So nothing jumps when its first spectrum comes
function axisNow() {
  if (!zoom) return axisOf(isComing() ? {...whole, bins: latest.bins} : latest);
  // If the range has only moved, its bins are as wide as before
  const {low, high, span} = zoom, isSame = !isComing() || (latest.rate >= span && latest.rate < 1.12 * span);
  return {first: (low + high - span) / 2, span, bin: (isSame ? latest.rate : span) / latest.bins, bins: latest.bins};
}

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
    const axis = {...axisNow(), shown};
    if (!drag && Object.keys(axis).some(name => axis[name] !== drawn[name])) {
      drawn = axis;
      placeMarker(axis);
    }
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

// The bins that are on the axis, from the first one to the one behind the last
function binsOn(axis) {
  const own = axisOf(latest), place = frequency => (frequency - own.first) / own.bin;
  return [Math.max(0, Math.floor(place(axis.first))), Math.min(own.bins, Math.ceil(place(axis.first + axis.span)))];
}

// What a spectrum is drawn on: levels, frequencies, and the colors of the waterfall. first and span: of the frequencies, in Hz. range: of the colors
function drawGrid(context, {scale, left, width, top, bottom}, {first, span}, levels, range) {
  const x = frequency => left + (frequency - first) / span * width;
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
  const pixels = (bottom - top) / (levels.high - levels.low), levelStep = 10 * pixels >= 22 * scale ? 10 : 20 * pixels >= 16 * scale ? 20 : 40;
  context.beginPath();
  for (let level = Math.ceil(levels.low / levelStep) * levelStep; level <= levels.high; level += levelStep) {
    context.moveTo(left, sharp(y(level)));
    context.lineTo(left + width, sharp(y(level)));
    context.fillText(minus(String(level)), left - 10 * scale, Math.min(bottom - 5 * scale, y(level)));
  }

  // Frequencies, whole Hz so that nothing is rounded away
  context.textAlign = "center";
  context.textBaseline = "alphabetic";
  const step = Math.max(1, stepFor(span, width / (76 * scale))), digits = digitsFor(step);
  const unit = "MHz", unitWidth = context.measureText(unit).width;
  for (let n = Math.ceil(first / step); n * step <= first + span; n++) {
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
    const color = COLORS[colorOf(levels.high - (row - top) / (bottom - top) * (levels.high - levels.low), range)];
    const bytes = new Uint8Array(new Uint32Array([color]).buffer);
    context.fillStyle = `rgb(${bytes[0]} ${bytes[1]} ${bytes[2]})`;
    context.fillRect(left - Math.round(6 * scale), row, Math.round(5 * scale), 1);
  }
}

function drawSpectrum() {
  const context = $("spectrum").getContext("2d"), {scale, left, width, top, bottom} = sizes, axis = axisNow();
  const x = frequency => left + (frequency - axis.first) / axis.span * width;
  const y = level => bottom - (level - levels.low) / (levels.high - levels.low) * (bottom - top);
  const sharp = value => Math.round(value) + 0.5;
  drawGrid(context, sizes, axis, levels, colorRange);
  context.save();
  context.beginPath();
  context.rect(left, top, width, bottom - top);
  context.clip();
  context.lineJoin = "round";
  // With more bins than pixels the highest one of each pixel, so that no carrier gets lost
  const [from, to] = binsOn(axis);
  const curve = (values, color, thick) => {
    const height = value => y(latest.low + latest.step * value);
    context.beginPath();
    if (to - from > width) {
      for (let n = 0; n < width; n++) {
        const bin = binAt(latest, axis, n, values);
        if (bin >= 0) context.lineTo(left + n + 0.5, height(values[bin]));
      }
    } else for (let n = Math.max(0, from - 1); n < Math.min(latest.bins, to + 1); n++) context.lineTo(x(frequencyOf(latest, n)), height(values[n]));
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
  drawSelection(context, x, top, bottom, ink.surface, ink.accent);
  if (drag && drag.to !== null) nameSelection(context, x, axis);
}

// What is not selected gets paler
function drawSelection(context, x, from, to, shade, line) {
  if (!drag || drag.to === null) return;
  const {scale, left, width} = sizes, thick = Math.max(1, Math.round(scale)), [low, high] = [drag.from, drag.to].map(x).map(Math.round).sort((a, b) => a - b);
  context.fillStyle = shade;
  context.globalAlpha = 0.6;
  context.fillRect(left, from, low - left, to - from);
  context.fillRect(high, from, left + width - high, to - from);
  context.globalAlpha = 1;
  context.fillStyle = line;
  context.fillRect(low, from, thick, to - from);
  context.fillRect(high - thick, from, thick, to - from);
}

function nameSelection(context, x, axis) {
  const {scale, left, width, top} = sizes, [low, high] = [drag.from, drag.to].sort((a, b) => a - b), digits = digitsFor(axis.span / 1000);
  const text = `${(low / MHZ).toFixed(digits)} to ${(high / MHZ).toFixed(digits)} MHz, ${widthText(high - low)} wide`;
  context.font = `${12 * scale}px ${ink.font}`;
  context.textAlign = "center";
  context.textBaseline = "middle";
  const half = context.measureText(text).width / 2 + 6 * scale, at = Math.max(left + half, Math.min(left + width - half, x((low + high) / 2)));
  context.fillStyle = ink.accent;
  context.fillRect(at - half, top, 2 * half, 20 * scale);
  context.fillStyle = ink["on-accent"];
  context.fillText(text, at, top + 10.5 * scale);
}

function drawMarker(context, x, from, to) {
  const at = marker ? Math.round(x(marker.frequency)) + 0.5 : -1;
  if (at < sizes.left || at > sizes.left + sizes.width) return;
  context.strokeStyle = ink.marker;
  context.lineWidth = Math.max(1, Math.round(sizes.scale));
  context.beginPath();
  context.moveTo(at, from);
  context.lineTo(at, to);
  context.stroke();
}

// One line of the waterfall into the picture, at the place of its frequencies on the axis. from: the column that is the first one in target
function paintLine(target, line, axis, from = 0) {
  if (!line) return target.fill(0);
  // Noise is weaker in a narrower bin. So that it has the same color in all lines, those from before a zoom get as much darker as their bins are wider.
  // That is right for the mean. The peak of the noise is also lower with fewer transforms, so there old lines stay up to 4 dB brighter
  const own = axisOf(line), shift = line.low + 10 * Math.log10(latest.rate / latest.bins / own.bin);
  const table = Uint32Array.from({length: 256}, (_, value) => COLORS[colorOf(shift + line.step * value)]), values = inWaterfall(line);
  if (own.first === axis.first && own.span === axis.span && own.bins === axis.bins && own.bins <= target.length) {
    for (let column = 0; column < target.length; column++) target[column] = table[values[Math.floor((column + 0.5) * own.bins / target.length)]];
    return undefined;
  }
  for (let column = 0; column < target.length; column++) {
    const bin = binAt(line, axis, from + column, values);
    target[column] = bin < 0 ? 0 : table[values[bin]];
  }
  return undefined;
}

// A busy server may send less often than it was asked to
function secondsPerLine() {
  // Since the last break, and since it shows this range
  const end = lines.findIndex(line => !line || line.rate !== latest.rate || line.center !== latest.center);
  const last = Math.min(20, (end < 0 ? lines.length : end) - 1);
  return last > 0 ? Math.max(0.05, (lines[0].time - lines[last].time) / last) : latest.period || 1 / choice.rate;
}

function drawWaterfall() {
  const context = $("waterfall").getContext("2d"), {scale, left, width, below, row, rows} = sizes, axis = axisNow();
  const x = frequency => left + (frequency - axis.first) / axis.span * width;
  if (picture.width !== width || picture.height !== rows) [picture.width, picture.height, drawnLines] = [width, rows, -1];
  // If the range only moves, so does the picture, by whole pixels
  const bin = latest.rate / latest.bins, perPixel = axis.span / width, way = (picture.first - axis.first) / perPixel, moved = Math.round(way);
  if (picture.span !== axis.span || picture.bin !== bin || Math.abs(way - moved) > 0.25 || Math.abs(moved) >= width) {
    Object.assign(picture, {first: axis.first, span: axis.span, bin});
    drawnLines = -1;
  } else picture.first -= moved * perPixel;
  const paint = picture.getContext("2d"), count = drawnLines < 0 ? rows : Math.min(rows, drawnLines);
  const paintLines = (first, end, from, columns) => {
    if (end <= first || !columns) return;
    const image = paint.createImageData(columns, end - first), pixels = new Uint32Array(image.data.buffer);
    for (let n = first; n < end; n++) paintLine(pixels.subarray((n - first) * columns, (n - first + 1) * columns), lines[n], axis, from);
    paint.putImageData(image, from, first);
  };
  if (drawnLines < 0) paint.clearRect(0, 0, width, rows);
  else if (count || moved) {
    paint.globalCompositeOperation = "copy";
    paint.drawImage(picture, moved, count);
    paint.globalCompositeOperation = "source-over";
    paintLines(count, Math.min(rows, lines.length), moved > 0 ? 0 : width + moved, Math.abs(moved));
  }
  paintLines(0, Math.min(count, lines.length), 0, width);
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

  drawSelection(context, x, 0, Math.min(below, lines.length * row), "#000000", "#ffffff");
  if (!marker) return;
  // Bright on the dark colors of the map, whatever the page looks like
  const color = ink.marker;
  ink.marker = "#ffffff";
  drawMarker(context, x, 0, below);
  if (marker.y !== null) context.fillStyle = ink.marker, context.fillRect(left, Math.round(marker.y * scale), width, context.lineWidth);
  ink.marker = color;
}

// ---- Marker ----

function strongest() {
  const [from, to] = binsOn(axisNow());
  let best = -1;
  for (let n = from; n < to; n++) if (best < 0 || latest.mean[n] > latest.mean[best]) best = n;
  return best;
}

const frequencyOf = (line, bin) => line.center + (bin - line.bins / 2) * line.rate / line.bins;

const lineAt = y => lines[Math.floor(y * sizes.scale / sizes.row)] || null;

// For another range or other bins. If the mouse rests, there is something else below it now
function placeMarker(axis) {
  if (marker && marker.isMouse) pointAt(mouse, false);
  else if (marker && axis.bin < 0.7 * marker.bin && !isComing()) {
    // It is on the strongest one of all that was in its bin
    const own = axisOf(latest), [from, to] = [-0.5, 0.5].map(part => Math.floor((marker.frequency + part * marker.bin - own.first) / own.bin));
    let best = -1;
    for (let n = Math.max(0, from); n <= Math.min(to, latest.bins - 1); n++) if (best < 0 || latest.mean[n] > latest.mean[best]) best = n;
    if (best >= 0) Object.assign(marker, {frequency: frequencyOf(latest, best), bin: own.bin});
  }
}

function showReadout() {
  let line = latest, bin = -1, what = "Strongest", time = "";
  if (marker) {
    if (marker.y !== null) line = lineAt(marker.y);
    if (line) bin = Math.round((marker.frequency - line.center) / line.rate * line.bins + line.bins / 2);
    what = "Marker";
    if (!isSeen(axisNow())) time = "not in view";
    // At the same center nothing else tells two antennas apart
    else if (marker.y !== null) time = line ? `${clock(line.time)} UTC${line.connector ? `, ${portText(line.connector).replace(/ /g, "\u00a0")}` : ""}` : "no samples";
  } else bin = strongest();
  const there = line && bin >= 0 && bin < line.bins, isCoarse = line && line.rate / line.bins > 2 * axisNow().bin;
  const digits = Math.max(4, digitsFor(axisNow().bin)), frequency = marker && (isCoarse || !there) ? marker.frequency : there ? frequencyOf(line, bin) : NaN;
  setText($("read-what"), what);
  setText($("read-frequency"), Number.isFinite(frequency) ? `${(frequency / MHZ).toFixed(digits)} MHz` : "–");
  setText($("read-mean"), there ? `${levelText(line.low + line.step * line.mean[bin])} dB` : "–");
  setText($("read-peak"), there ? `${levelText(line.low + line.step * line.peak[bin])} dB` : "–");
  setText($("read-time"), time);
  const share = Math.min(100, Math.max(1, Math.round(100 * latest.seconds / secondsPerLine())));
  $("readout").title = `From about ${share} % of the samples, spread over all of the time. What is shorter than the time between them can be missing`;
}

function pointAt(event, stays) {
  if (!latest || !sizes) return;
  const box = $("spectrum").getBoundingClientRect(), lower = $("waterfall").getBoundingClientRect(), axis = axisNow();
  const column = Math.floor((event.clientX - box.left) * sizes.scale) - sizes.left;
  if (column < 0 || column >= sizes.width) {
    if (!stays) marker = null;
  } else {
    const y = event.clientY >= lower.top ? Math.min(event.clientY - lower.top, lower.height - 1) : null, line = y === null ? latest : lineAt(y);
    let frequency = axis.first + (column + 0.5) / sizes.width * axis.span, bin = axis.bin, best = -Infinity;
    // Nobody hits a carrier exactly: the strongest bin close by, more so with a finger. Then the marker stays on this frequency
    const reach = Math.round((stays ? 5 : 1) * sizes.scale), values = line && (y === null ? line.mean : inWaterfall(line));
    for (let near = -reach; line && near <= reach; near++) {
      const at = binAt(line, axis, Math.min(sizes.width - 1, Math.max(0, column + near)), values);
      if (at < 0 || values[at] < best || (values[at] === best && near > 0)) continue;
      best = values[at];
      // In a line from before the zoom a bin is so wide that its middle can be far from the pointer
      if (line.rate / line.bins <= 2 * axis.bin) [frequency, bin] = [frequencyOf(line, at), line.rate / line.bins];
    }
    marker = {frequency, bin, y, isMouse: !stays};
  }
}

// What a mouse or fingers do now, or null. kind: "click" as long as nothing has moved, "select", "pan" or "pinch". zoom and marker: as they were before
let drag = null;     // {kind, selects, x and now: where it began and is now, in pixels of CSS, from and to: Hz, zoom, marker}, and more for two fingers
let clicked = null;  // the last click, {time, x, y, before}
let isShift = false;
const pointers = new Map();  // that are down, {x, y} in pixels of CSS

// Where the pointer is on the axis. Beside it is at its end
function placeOf(event) {
  const width = sizes.width / sizes.scale, x = Math.max(0, Math.min(width, event.clientX - leftOfAxis())), axis = axisNow();
  return {x, frequency: axis.first + x / width * axis.span};
}

const leftOfAxis = () => $("spectrum").getBoundingClientRect().left + sizes.left / sizes.scale;

// The cursor says what a drag would do
function showCursor(shift = isShift) {
  isShift = shift;
  const pans = drag ? !drag.selects : Boolean(zoom) && !isShift;
  $("plot").classList.toggle("pans", pans);
  $("plot").classList.toggle("held", pans && Boolean(drag));
}

function click(event, before) {
  const isMouse = event.pointerType === "mouse", isSecond = clicked && event.timeStamp - clicked.time < 400 &&
    Math.hypot(event.clientX - clicked.x, event.clientY - clicked.y) < 30;
  if (zoom && isSecond) {
    if (!isMouse) marker = clicked.before;
    clicked = null;
    return look(null, null, 0);
  }
  clicked = {time: event.timeStamp, x: event.clientX, y: event.clientY, before};
  if (isMouse || !before || !marker) return;
  const axis = axisNow(), column = sizes.left + (before.frequency - axis.first) / axis.span * sizes.width;
  const at = $("spectrum").getBoundingClientRect().left + column / sizes.scale;
  // A tap on the marker takes it away. Not on the same frequency at another time in the waterfall, or in the other plot
  const same = marker.y === null || before.y === null ? marker.y === before.y : Math.abs(marker.y - before.y) < 14;
  if (same && Math.abs(event.clientX - at) < 14) marker = null;
}

// Two fingers: the frequency between them stays there, and the range gets narrower as they get further from each other
function holdOf() {
  const [a, b] = [...pointers.values()];
  return {x: (a.x + b.x) / 2 - leftOfAxis(), apart: Math.max(20, Math.hypot(a.x - b.x, a.y - b.y))};
}

// The place at x, in pixels of CSS, stays where it is, or goes to another x
function zoomAt(axis, x, to, span, before) {
  const width = sizes.width / sizes.scale;
  const range = rangeAt(axis.first + x / width * axis.span + (0.5 - to / width) * span, span);
  range.hold = {frequency: axis.first + x / width * axis.span, part: to / width};
  look(range, before);
}

function dragTo(event) {
  if (drag.kind === "pinch") {
    const {x, apart} = holdOf(), most = whole.rate, least = Math.min(drag.axis.span, narrowest());
    return zoomAt(drag.axis, drag.x, x, Math.max(least, Math.min(most, drag.axis.span * drag.apart / apart)), drag.zoom);
  }
  const isMouse = event.pointerType === "mouse", way = event.clientX - drag.x;
  if (drag.kind === "click" && Math.abs(way) >= (drag.selects || !isMouse ? DRAG : 3)) {
    drag.kind = drag.selects ? "select" : "pan";
    marker = isMouse && drag.selects ? null : drag.marker;
  }
  drag.now = event.clientX;
  // By whole pixels of the screen, so that the waterfall only has to be moved
  if (drag.kind === "pan") return pan(drag.zoom, -Math.round(way * sizes.scale) / sizes.width * drag.zoom.span);
  if (drag.kind === "select") drag.to = Math.abs(placeOf(event).x - placeOf({clientX: drag.x}).x) < DRAG ? null : placeOf(event).frequency;
  return draw();
}

function setUpPlot() {
  const plot = $("plot");
  const cancel = () => {
    if (!drag) return;
    const old = drag;
    drag = null;
    marker = old.marker;
    if (old.kind === "pan" || old.kind === "pinch") look(old.zoom, old.zoom, 0);
    showCursor();
    draw();
  };
  plot.addEventListener("pointerdown", event => {
    if (event.isPrimary) pointers.clear();
    if (event.button !== 0 || !latest || !sizes || pointers.size > 1) return;
    pointers.set(event.pointerId, {x: event.clientX, y: event.clientY});
    plot.setPointerCapture(event.pointerId);
    if (pointers.size > 1) {
      // The first finger has set the marker, or moved the range already
      if (drag) marker = drag.marker;
      drag = {kind: "pinch", to: null, zoom, marker, axis: axisNow(), ...holdOf()};
      return draw();
    }
    drag = {kind: "click", selects: !zoom || event.shiftKey, x: event.clientX, now: event.clientX, from: placeOf(event).frequency, to: null, zoom, marker};
    showCursor();
    // A finger covers what is below it: the marker stays when it is lifted
    if (event.pointerType !== "mouse") pointAt(event, true);
    return draw();
  });
  const letGo = event => {
    if (!pointers.delete(event.pointerId) || !drag) return;
    const {kind, from, to, zoom: before, marker: old} = drag;
    drag = null;
    if (kind === "click") click(event, old);
    else if (kind !== "select") ask(0);
    else if (to !== null) look(rangeAt((from + to) / 2, Math.abs(to - from), Math.max(Math.abs(to - from), narrowest())), before, 0);
    showCursor(event.shiftKey);
    draw();
  };
  plot.addEventListener("pointermove", event => {
    const pointer = pointers.get(event.pointerId);
    if (event.pointerType === "mouse") mouse = event;
    // The page may not hear that the button was let go, if something else was in front of it then
    if (pointer && event.pointerType === "mouse" && !event.buttons) letGo(event);
    else if (pointer) {
      Object.assign(pointer, {x: event.clientX, y: event.clientY});
      if (drag) dragTo(event);
    } else if (event.pointerType === "mouse") {
      showCursor(event.shiftKey);
      pointAt(event, false);
      draw();
    }
  });
  plot.addEventListener("pointerup", letGo);
  // A finger that moves up or down moves the page
  plot.addEventListener("pointercancel", event => {
    pointers.delete(event.pointerId);
    cancel();
  });
  // But two fingers never do
  plot.addEventListener("touchstart", event => { if (event.touches.length > 1 && event.cancelable) event.preventDefault(); }, {passive: false});

  // Of the wheel. Several steps one after the other are one step for the way back. zoom: as the last one has left it
  let turn = {time: -Infinity, zoom, before: null, span: 0};
  // When the page has moved. A turn of the wheel that moves it goes on with that, also when the plots come below the mouse
  let scrolled = -Infinity;
  window.addEventListener("scroll", event => { scrolled = event.timeStamp; }, {passive: true});
  plot.addEventListener("wheel", event => {
    // With Ctrl it makes the whole page larger
    if (!latest || !sizes || drag || event.ctrlKey) return;
    if (event.timeStamp - scrolled < 2 * REST) {
      scrolled = event.timeStamp;
      return;
    }
    const unit = [1, 33, 400][event.deltaMode], [x, y] = [event.deltaX * unit, event.deltaY * unit], axis = axisNow();
    const goesOn = event.timeStamp - turn.time < 2 * REST && turn.zoom === zoom, isSideways = Math.abs(x) > Math.abs(y);
    // Where there is nothing to do for it here, the wheel moves the page
    if (!zoom && !goesOn && (isSideways || y >= 0)) return;
    event.preventDefault();
    if (!goesOn) turn.before = zoom;
    if (isSideways) {
      if (zoom) pan(zoom, x * sizes.scale / sizes.width * zoom.span);
    } else {
      // Small steps have to add up before the first of them can be seen, because nearly all of the channel is all of it
      const now = goesOn && !zoom ? turn.span : axis.span, at = event.clientX - leftOfAxis();
      turn.span = Math.max(Math.min(axis.span, narrowest()), Math.min(whole.rate, now * 2 ** (y / 200)));
      zoomAt(axis, at, at, turn.span, turn.before);
    }
    Object.assign(turn, {time: event.timeStamp, zoom});
  }, {passive: false});

  document.addEventListener("keydown", event => {
    if (event.key === "Shift") showCursor(true);
    if (event.key !== "Escape" || !drag) return;
    event.stopPropagation();
    cancel();
  }, true);
  document.addEventListener("keyup", event => { if (event.key === "Shift") showCursor(false); });
  plot.addEventListener("pointerleave", event => {
    if (event.pointerType !== "mouse" || drag) return;
    marker = null;
    draw();
  });
  plot.addEventListener("keydown", event => {
    if (!latest || event.ctrlKey || event.altKey || event.metaKey) return;
    const factor = {"+": 0.5, "=": 0.5, "-": 2, "_": 2}[event.key], way = {",": -0.1, "<": -0.1, ".": 0.1, ">": 0.1}[event.key];
    if (factor || way || event.key === "0") {
      event.preventDefault();
      if (way && zoom) pan(zoom, way * zoom.span);
      if (way || event.repeat) return;
      if (factor) zoomBy(factor);
      else look(null);
      return;
    }
    const [least, end] = binsOn(axisNow()), last = end - 1;
    let bin = marker ? Math.round((marker.frequency - latest.center) / latest.rate * latest.bins + latest.bins / 2) : strongest();
    const jump = event.shiftKey ? Math.round(latest.bins / 32) : 1;
    if (event.key === "ArrowLeft") bin -= marker ? jump : 0;
    else if (event.key === "ArrowRight") bin += marker ? jump : 0;
    else if (event.key === "Home") bin = least;
    else if (event.key === "End") bin = last;
    else if (event.key.toLowerCase() === "p") bin = strongest();
    else if (event.key === "Escape") bin = -1;
    else return;
    event.preventDefault();
    marker = event.key === "Escape" ? null :
      {frequency: frequencyOf(latest, Math.min(last, Math.max(least, bin))), bin: latest.rate / latest.bins, y: null, isMouse: false};
    showReadout();
    const low = frequencyOf(latest, least), high = frequencyOf(latest, last), digits = Math.max(4, digitsFor(latest.rate / latest.bins));
    plot.setAttribute("aria-valuemin", (low / MHZ).toFixed(digits));
    plot.setAttribute("aria-valuemax", (high / MHZ).toFixed(digits));
    plot.setAttribute("aria-valuenow", ((marker ? marker.frequency : low) / MHZ).toFixed(digits));
    const [frequency, mean, peak] = ["read-frequency", "read-mean", "read-peak"].map(id => $(id).textContent);
    plot.setAttribute("aria-valuetext", marker ? `${frequency}, mean ${mean}, peak ${peak}` : "no marker");
    draw();
  });
  $("zoom-out").addEventListener("click", zoomOut);
  $("zoom-full").addEventListener("click", () => look(null, null, 0));
  finger.addEventListener("change", showZoom);
  for (const name of ["focus", "blur"]) plot.addEventListener(name, showZoom);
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

// The level of the peak is also needed without its line, if the waterfall shows it
function showPeak() {
  $("read-peak-part").hidden = !choice.peak && choice.waterfall !== "peak";
}

function chooseWaterfall(shows) {
  $("waterfall-shows").value = shows;
  if (choice.waterfall === shows) return;
  choice.waterfall = shows;
  saveChoice();
  showPeak();
  // The peak of the noise is higher than its mean: other colors at once, and all lines anew
  colorRange.floor = null;
  drawnLines = -1;
  if (latest) findLevels(latest);
  draw();
}

function setUpOptions() {
  $("waterfall-shows").value = choice.waterfall;
  $("waterfall-shows").addEventListener("change", () => {
    waterfallBefore = "";
    chooseWaterfall($("waterfall-shows").value);
  });
  $("bins").value = String(choice.bins);
  $("rate").value = String(choice.rate);
  $("peak").checked = choice.peak;
  $("auto").checked = choice.auto;
  if (!choice.auto) Object.assign(colorRange, {low: choice.low, high: choice.high});
  $("bins").addEventListener("change", () => choose("bins", Number($("bins").value)));
  $("rate").addEventListener("change", () => choose("rate", Number($("rate").value)));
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
const NUMBERS = ["center", ...BANDS, "gain"], FIELDS = [...NUMBERS, "ppm"];
const CORRECTED_RATE = 61440000;    // samples a second: with another one the FPGA makes no subchannels, and corrects nothing
const TOO_OLD = "usrp_source is too old for it: compile it again";

// Of a preset that is not sent yet: what the waterfall showed before it, for Undo, and its gain, or undefined
let waterfallBefore = "", presetGain;
let isFilled = false;       // the gain in its field is that of the antenna or of the preset, and nobody has typed another one since then

// all: otherwise the choice of the connector and of the correction stays, for the presets, which say nothing about them
function forget(all = true) {
  const kept = all ? [] : Object.entries(settings.typed).filter(([field]) => ["connector", "correct", "ppm"].includes(field));
  waterfallBefore = "";
  presetGain = undefined;
  isFilled = false;
  settings.typed = Object.fromEntries(kept);
  settings.checked = {};
}

// Whole Hz, or NaN
function hertz(text) {
  const match = /^(\d{1,5}(?:\.\d*)?)(?:\s*MHz)?$/i.exec(text.trim());
  return match ? Math.round(Number(match[1]) * MHZ) : NaN;
}

// Also with the minus that this page writes
const ppm = text => /^[-+]?(\d+(\.\d*)?|\.\d+)(\s*ppm)?$/i.test(text.trim().replace("\u2212", "-")) ? parseFloat(text.trim().replace("\u2212", "-")) : NaN;

function toNumber(field, text) {
  if (field === "ppm") return ppm(text);
  return field === "gain" ? /^\d+(\.\d*)?(\s*dB)?$/i.test(text.trim()) ? parseFloat(text) : NaN : hertz(text);
}

const toText = (field, value) => !Number.isFinite(value) ? "" : field === "ppm" ? givenPpm(value) : field === "gain" ? String(value) : megahertz(value);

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
  if (field === "ppm") return radio.correction ? [-radio.correction.most, radio.correction.most] : null;
  if (field === "center") return radio.center_range || null;
  const center = valueOf("center"), room = (radio.rate - rateOf(field)) / 2;
  return Number.isFinite(center) && Number.isFinite(room) ? [center - room, center + room] : null;
}

function wrong(field) {
  if (field === "ppm" ? !isFixed() : settings.typed[field] === undefined) return "";
  const value = valueOf(field), range = limits(field);
  if (!Number.isFinite(value)) {
    return {gain: "A number of dB, such as 50", ppm: "A number of ppm, such as \u22120.73"}[field] || "A number of MHz with a point, such as 1575.42";
  }
  if (range && (value < range[0] || value > range[1])) {
    const [low, high] = range.map(limit => minus(toText(field, limit)));
    return `Has to be from ${low} to ${high} ${{gain: "dB", ppm: "ppm"}[field] || (BANDS.includes(field) ? "MHz with this center" : "MHz")}`;
  }
  return "";
}

const changed = field => settings.typed[field] !== undefined && valueOf(field) !== settings.known[field] && (field !== "ppm" || isFixed());

// ---- Connector ----

const antennaAt = name => radio && radio.connector && radio.connector.connected[name] || {};
const nameOfConnector = name => connectorText(name, antennaAt(name).name);
// What is chosen here, or undefined. Another program with the radio can have fewer of them, or be too old for it
const chosenConnector = () => (radio && radio.connector && radio.connector.all || []).find(name => name === settings.typed.connector);
const connectorNow = () => chosenConnector() || settings.known.connector;
const isOtherConnector = () => connectorNow() !== settings.known.connector;

function wrongConnector() {
  const isPossible = (settings.typed.mode || settings.known.mode) !== "bands" || !radio.connector || radio.connector.bands_on_b !== false;
  return isPossible || connectorNow()[0] !== "B" ? "" : "RF B only with Full radio: this FPGA image makes the subchannels from RF A";
}

function showConnector() {
  const select = $("connector"), it = radio && radio.connector, names = it ? it.all || [it.now] : [""], error = wrongConnector();
  const options = names.map(name => [name, nameOfConnector(name) || "–"]), content = JSON.stringify(options);
  // Only if it is new, as this closes the list if somebody has it open
  if (select.dataset.content !== content) {
    select.dataset.content = content;
    select.replaceChildren(...options.map(([value, text]) => Object.assign(document.createElement("option"), {value, textContent: text})));
  }
  if (select.value !== (connectorNow() || "")) select.value = connectorNow() || "";
  select.disabled = !it;
  select.classList.toggle("changed", isOtherConnector());
  setText($("connector-hint"), isOtherConnector() ? `now ${portText(settings.known.connector)}` : !it && radio && Number.isFinite(radio.center) ? "the samples do not say it: is usrp_source too old?" : "");
  setText($("connector-error"), error);
  if (error) select.setAttribute("aria-invalid", "true");
  else select.removeAttribute("aria-invalid");
}

// For another connector or a preset. What an antenna needs goes before what the preset says. Without both, it is the gain of now or what somebody has typed.
// Back at the connector that is on, a gain that was typed for another antenna is not for this one if it needs one of its own. Then it is the one of now
function fillGain() {
  const isPreset = presetGain !== undefined, needed = antennaAt(connectorNow()).gain, own = isPreset || isOtherConnector() ? needed : null;
  if (Number.isFinite(own) || isPreset) settings.typed.gain = toText("gain", Number.isFinite(own) ? own : presetGain);
  else if (isFilled || Number.isFinite(needed)) delete settings.typed.gain;
  isFilled = Number.isFinite(own) || isPreset;
  settings.checked.gain = false;
  $("gain").value = settings.typed.gain || toText("gain", settings.known.gain);
}

// ---- Correction of the clock ----

// Why it cannot be switched in this mode, null: it can, "": it cannot, but that is said elsewhere
function whyNotCorrected(mode) {
  const it = radio && radio.correction;
  if (!it) return radio && Number.isFinite(radio.center) ? TOO_OLD : "";
  if (it.there === false) return radio.mode === "wide" && radio.rate !== CORRECTED_RATE ? "Only with 61.44 MSPS" : "This FPGA image cannot do it";
  if (mode === "wide") return "Not with Full radio";
  return it.there ? null : "Not known yet if this radio can do it";
}

const canCorrect = () => whyNotCorrected(settings.typed.mode || settings.known.mode) === null;
// What is chosen here, or what the radio has
const correctNow = () => canCorrect() && settings.typed.correct || settings.known.correct;
const isFixed = () => canCorrect() && correctNow() === "fixed";
const isOtherCorrection = () => canCorrect() && (correctNow() !== settings.known.correct || changed("ppm"));

function showCorrect() {
  const why = whyNotCorrected(settings.typed.mode || settings.known.mode), now = correctNow(), it = radio && radio.correction;
  document.querySelectorAll("input[name=correct]").forEach(input => {
    input.checked = input.value === now;
    input.disabled = why !== null;
  });
  $("ppm-value").hidden = now !== "fixed";
  $("ppm").disabled = why !== null;
  const inUse = now === "gps" && settings.known.correct === "gps" && Number.isFinite(it.ppm) ? measuredPpm(it.ppm) : "";
  setText($("ppm-hint"), why || (now === "fixed" ? "Error of the oscillator. Negative: too slow" : inUse));
}

function chooseCorrect(value) {
  const {correct, ppm: known} = settings.known, it = radio.correction;
  delete settings.typed.correct;
  delete settings.typed.ppm;
  settings.checked.ppm = false;
  if (value !== correct) settings.typed.correct = value;
  // Whoever goes on without GPS begins with what it has said. In the fast gear the value in use is only on its way to that
  if (value === "fixed" && !Number.isFinite(known)) {
    const best = [it.gear === "fast" ? null : it.ppm, it.known_ppm].find(Number.isFinite);
    if (best !== undefined) settings.typed.ppm = givenPpm(best);
  }
  $("ppm").value = settings.typed.ppm || toText("ppm", known);
  answer("");
  showSettings();
}

function showSettings() {
  const possible = Boolean(radio && radio.control), busy = settings.sending || settings.accepted || Boolean(radio && radio.changing);
  $("fields").disabled = !possible || settings.sending || settings.accepted;
  setText($("settings-note"), !radio || possible ? "Any change but the gain interrupts the samples, and programs that use them begin again."
    : radio.running ? "They can only be looked at from here." : "They cannot be changed while the radio does not run.");
  showConnector();
  showCorrect();
  for (const field of FIELDS) {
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
    if (field === "ppm") continue;
    const range = limits(field);
    let help = range ? range.map(limit => toText(field, limit)).join("\u2013") : "";
    if (field === "gain" && isFilled && presetGain !== undefined && valueOf("gain") !== presetGain) help = `preset: ${presetGain}`;
    else if (changed(field) && Number.isFinite(settings.known[field])) help = `now ${toText(field, settings.known[field])}`;
    else if (!typed && BANDS.includes(field) && changed("center") && Number.isFinite(valueOf("center"))) help = "moves along";
    else if (field === "gain" && highOrLow.includes("too high")) help = "too high: lower it";
    else if (field === "gain" && highOrLow.includes("very low")) help = "very low: raise it";
    setText($(`${field}-hint`), help);
  }
  const mode = settings.typed.mode || settings.known.mode;
  document.querySelectorAll("input[name=mode]").forEach(input => { input.checked = input.value === mode; });
  const anything = NUMBERS.some(changed) || isOtherConnector() || isOtherCorrection() || (settings.typed.mode !== undefined && settings.typed.mode !== settings.known.mode);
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
  // An error that appears moves the buttons below it, and one that is just being pressed would not get its click. They forget what was typed anyway
  let isPressing = false;
  addEventListener("mousedown", event => { isPressing = Boolean(event.target.closest("#presets, #undo")); }, true);
  addEventListener("mouseup", () => { isPressing = false; }, true);
  for (const field of FIELDS) {
    const input = $(field);
    input.addEventListener("input", () => {
      settings.typed[field] = input.value;
      if (field === "gain") [isFilled, presetGain] = [false, undefined];
      // No error while somebody is still writing, but it goes away as soon as it is right
      if (settings.checked[field] && !wrong(field)) settings.checked[field] = false;
      answer("");
      showSettings();
    });
    input.addEventListener("blur", () => {
      if (isPressing) return;
      if (settings.typed[field] !== undefined) {
        // Written back to what it was: as if nothing had been written. With a new center it means that this subchannel stays where it is
        if (valueOf(field) === settings.known[field] && !(BANDS.includes(field) && settings.typed.center !== undefined)) delete settings.typed[field];
        for (const other of FIELDS) if (settings.typed[other] !== undefined) settings.checked[other] = true;
      }
      showSettings();
    });
    input.addEventListener("keydown", event => {
      if (event.key !== "Escape") return;
      if (field === "ppm") return chooseCorrect("fixed");     // what it began with
      delete settings.typed[field];
      if (field === "gain") [isFilled, presetGain] = [false, undefined];
      settings.checked[field] = false;
      input.value = toText(field, valueOf(field));
      showSettings();
    });
  }
  $("connector").addEventListener("change", event => {
    if (event.target.value === settings.known.connector) delete settings.typed.connector;
    else settings.typed.connector = event.target.value;
    fillGain();
    answer("");
    showSettings();
  });
  document.querySelectorAll("input[name=mode]").forEach(input => input.addEventListener("change", () => {
    if (input.value === settings.known.mode) delete settings.typed.mode;
    else settings.typed.mode = input.value;
    answer("");
    showSettings();
  }));
  document.querySelectorAll("input[name=correct]").forEach(input => input.addEventListener("change", () => chooseCorrect(input.value)));
  $("undo").addEventListener("click", () => {
    const before = waterfallBefore;
    forget();
    if (before) chooseWaterfall(before);
    answer("");
    showSettings();
  });
  document.querySelectorAll("#presets button").forEach(button => button.addEventListener("click", () => {
    const {waterfall, gain, ...preset} = PRESETS[button.dataset.preset], before = waterfallBefore || choice.waterfall, connector = connectorNow();
    forget(false);
    waterfallBefore = before;
    chooseWaterfall(waterfall);
    for (const [field, value] of Object.entries(preset)) {
      settings.typed[field] = field === "mode" ? value : toText(field, value);
      if (field !== "mode") $(field).value = settings.typed[field];
    }
    // The mode and the connector stay typed even if the radio has them: somebody else can change them before this is sent
    if (connector) settings.typed.connector = connector;
    presetGain = gain;
    fillGain();
    if ((radio && radio.changing) || settings.typed.mode !== settings.known.mode || NUMBERS.some(changed) || isOtherConnector() || isOtherCorrection()) {
      answer(`Filled in: ${button.textContent}${connector ? `, on ${nameOfConnector(connector)}` : ""}. ${wrongConnector() || "Apply sends it to the radio"}.`);
    } else {
      forget();
      answer("The radio is there already.");
    }
    showSettings();
  }));
  $("form").addEventListener("submit", event => {
    event.preventDefault();
    send();
  });
}

// Whether the last event about the radio has these settings already. If a change took only some milliseconds, it comes before the answer to it
function isKnown(wanted) {
  const {known} = settings, same = (value, now) => value === undefined || value === null || value === now;
  return Boolean(radio) && !radio.changing && ["mode", "connector", "center", "gain", "correct", "ppm"].every(name => same(wanted[name], known[name])) &&
    (wanted.bands || []).every((center, n) => same(center, known[BANDS[n]]));
}

// Sends it to the radio, and whether that has taken it. say: gets what is there to say about it, and whether that is bad. What it changes is shown later
async function change(wanted, say) {
  let isTaken = false;
  settings.sending = true;
  say("");
  showState();
  showSettings();
  const way = recordings.makeWay();
  try {
    const response = await fetch("/set", {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(wanted)});
    const body = await response.json().catch(() => ({}));
    isTaken = response.ok;
    if (isTaken) say(`Changed at ${clock(Date.now() / 1000)} UTC.`);
    else say(typeof body.error === "string" && body.error ? asSentence(body.error) : `The server refused it (${response.status})`, true);
  } catch {
    say("The server did not answer. Nobody knows if the settings were changed", true);
  }
  clearTimeout(way);
  settings.sending = false;
  return isTaken;
}

// sure: also if it ends a recording
async function send(sure = false) {
  if ($("apply").disabled) return;
  for (const field of FIELDS) settings.checked[field] = true;
  const first = wrongConnector() ? "connector" : FIELDS.find(field => wrong(field));
  if (first) {
    showSettings();
    $(first).focus();
    return;
  }
  const wanted = {}, typed = field => settings.typed[field] !== undefined;
  if (settings.typed.mode && settings.typed.mode !== settings.known.mode) wanted.mode = settings.typed.mode;
  if (chosenConnector()) wanted.connector = chosenConnector();
  if (changed("gain")) wanted.gain = valueOf("gain");
  if (changed("center")) wanted.center = valueOf("center");
  // With a new center and some of the subchannels: all of them, as the fields show them. So nobody has to know what happens to the others
  if (BANDS.some(typed)) {
    const all = wanted.center !== undefined && BANDS.every(field => Number.isFinite(valueOf(field)));
    if (all || BANDS.some(changed)) wanted.bands = BANDS.map(field => all || changed(field) ? valueOf(field) : null);
  }
  if (isOtherCorrection()) Object.assign(wanted, {correct: correctNow()}, isFixed() ? {ppm: valueOf("ppm")} : {});
  if (!sure && recordings.askToEnd(wanted)) return;
  if (await change(wanted, answer)) {
    settings.accepted = !lost && !isKnown(wanted);
    if (!settings.accepted) forget();
  }
  showState();
  showSettings();
}

// ---- Begin ----

loadChoice();
readColors();
setUpOptions();
setUpPlot();
showZoom();
setUpSettings();
analysis.setUp();
recordings.setUp();
radioStatus.setUp();
connect();
