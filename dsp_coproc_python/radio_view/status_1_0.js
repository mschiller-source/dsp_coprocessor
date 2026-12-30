// Copyright (c) 2026, Matthew Schiller
// SPDX-License-Identifier: BSD-2-Clause
//
// The tab Status on the page of radio_view_1_0.py: temperatures, voltages, the image of the FPGA, what the correction of the clock does, and GPS.
// The place of the antenna only leaves this page when somebody clicks on the link to the map.
// radio_view_1_0.js comes after this file and uses only the last lines of it. What is used from there: $, setText, the numbers as text, radio, lost and
// whyNotCorrected.
"use strict";

const radioStatus = (() => {
  // Lowest and highest value, out of the data sheets that docs/radio_view.md names. That of the computer comes with the event
  const ROWS = [
    {name: "Radio chip", part: "radio", kind: "temperature", high: 110},
    {name: "FPGA", part: "fpga", kind: "temperature", low: 0, high: 85},
    {name: "Computer", part: "computer", kind: "temperature"},
    {name: "VCCINT", part: "fpga", kind: "vccint", low: 0.97, high: 1.03, wanted: "1.00 \u00b1 0.03 V"},
    {name: "VCCAUX", part: "fpga", kind: "vccaux", low: 1.71, high: 1.89, wanted: "1.80 \u00b1 0.09 V"},
    {name: "VCCBRAM", part: "fpga", kind: "vccbram", low: 0.97, high: 1.03, wanted: "1.00 \u00b1 0.03 V"},
  ];
  // For all that the radio would say
  const SILENT = {
    old_program: "usrp_source is older than this page, and says nothing about the radio. Compile it again.",
    away: "No program with a radio answers.",
    no_control: "Nobody can ask the radio: the server was started without --control.",
  };
  const NOT_MEASURED = {radio: "Not measured by this radio", fpga: "Not measured by this image", computer: "Not measured by this computer"};
  const HELD = 10000;                    // ms that a notice stays when the value is right again. New values come every 5 s, and one at the limit would let it blink
  const ARRIVED = 0.002;                 // ppm: a step of the correction in the fast gear
  const SYSTEMS = ["GPS", "Galileo", "GLONASS", "BeiDou", "QZSS", "SBAS"];

  let content = null;                    // the last event of this name

  // ---- Temperatures and voltages ----

  const isVoltage = row => row.kind !== "temperature";
  const textOf = (row, value) => !Number.isFinite(value) ? "\u2013" : isVoltage(row) ? `${levelText(value, 3)} V` : `${levelText(value)} °C`;
  const highestOf = row => row.part === "computer" ? content.computer.slows_down : row.high;

  function wantedText(row) {
    const high = highestOf(row);
    if (row.wanted) return row.wanted;
    return !Number.isFinite(high) ? "" : row.low === undefined ? `up to ${high} °C` : `${row.low} to ${high} °C`;
  }

  // What is wrong with this value, or nothing
  function judge(row, value) {
    if (!Number.isFinite(value)) return "";
    const highest = highestOf(row);
    if (Number.isFinite(highest) && value > highest) return isVoltage(row) ? "too high" : "too warm";
    return value < row.low ? isVoltage(row) ? "too low" : "too cold" : "";
  }

  const wrong = new Map();               // name of a row -> {text, until}

  function findWrong() {
    for (const row of ROWS) {
      const word = judge(row, content[row.part][row.kind].now), isOver = word === "too high" || word === "too warm";
      const limit = `${isOver ? `over ${highestOf(row)}` : `under ${row.low}`}\u00a0${isVoltage(row) ? "V" : "°C"}`;
      if (word) wrong.set(row.name, {text: `${row.name} ${word}: ${limit}`, until: performance.now() + HELD});
    }
  }

  // For the line at the top, on all tabs. Without the value, as a screen reader would read out each new one
  function notice() {
    if (content && !lost) findWrong();
    for (const [name, {until}] of wrong) if (performance.now() > until) wrong.delete(name);
    return ROWS.filter(row => wrong.has(row.name)).map(row => wrong.get(row.name).text).join(". ");
  }

  function makeRows() {
    for (const row of ROWS) {
      const line = $("sensors-rows").insertRow(), head = document.createElement("th");
      head.scope = "row";
      head.append(row.name, recordings.make("small"));
      line.append(head);
      line.classList.toggle("first", row.kind === "vccint");
      for (const when of ["now", "lowest", "highest"]) {
        const cell = line.insertCell();
        cell.className = `number ${when}`;
        cell.append(recordings.make("span", "value"), recordings.make("span", "word"));
      }
      line.insertCell().className = "number limits";
      Object.assign(line.insertCell(), {className: "why", colSpan: 4});
      row.line = line;
    }
  }

  function showSensors() {
    const silent = SILENT[content.radio.state], hasRange = content.fpga.state === "known";
    setText($("sensors-why"), silent || "");
    $("sensors-since").hidden = !hasRange;
    $("sensors").classList.toggle("only-now", !hasRange);
    for (const row of ROWS) {
      const {state} = content[row.part], values = content[row.part][row.kind], isKnown = state === "known", cells = row.line.cells;
      row.line.hidden = Boolean(silent) && row.part !== "computer" || isVoltage(row) && !isKnown;
      ["now", "lowest", "highest"].forEach((when, n) => {
        const cell = cells[n + 1], word = judge(row, values[when]);
        cell.hidden = !isKnown;
        // The others have no lowest and highest value, so there is nothing missing
        setText(cell.firstChild, when === "now" || row.part === "fpga" ? textOf(row, values[when]) : "");
        setText(cell.lastChild, word);
        cell.classList.toggle(when === "now" ? "wrong" : "past", Boolean(word));
      });
      setText(cells[0].lastChild, isKnown ? wantedText(row) : "");
      setText(cells[4], wantedText(row));
      cells[4].hidden = !isKnown;
      setText(cells[5], state === "none" ? NOT_MEASURED[row.part] : "Not known yet");
      cells[5].hidden = isKnown;
    }
  }

  // ---- The image ----

  function showImage() {
    const {state, text, made, changed} = content.version, isKnown = state === "known", lines = (text || "").trim().split("\n");
    $("image").hidden = Boolean(SILENT[state]);
    setText($("image-name"), isKnown ? lines[0] || "Without a name" : state === "none" ? "An old image: it does not say which version it is." : "Not known yet");
    $("image-name").classList.toggle("name", isKnown);
    $("image-about").hidden = !isKnown;
    setText($("image-made"), made ? `Made ${made.slice(0, 10)} ${made.slice(11, 19)} UTC` : "");
    $("image-changed").hidden = !changed;
    $("image-more").hidden = !isKnown || lines.length < 2;
    setText($("image-text"), lines.join("\n"));
  }

  // ---- What the correction of the clock does. It is chosen in Live ----

  function correctionNow() {
    const it = radio.correction, why = whyNotCorrected(radio.mode), facts = [];
    if (!it) return [why, facts];
    const isUsed = why === null && it.mode !== "off", names = {off: "Off", gps: "By GPS", fixed: "Fixed value"};
    const value = !Number.isFinite(it.ppm) ? "\u2013" : it.mode === "gps" ? measuredPpm(it.ppm) : `${minus(givenPpm(it.ppm))} ppm`;
    if (isUsed) facts.push(["In use", value]);
    const isKnown = Number.isFinite(it.known_ppm), isMeasured = Number.isFinite(oscillator);
    if (isUsed && it.mode === "gps") {
      facts.push(["Based on", it.seconds ? `${it.seconds} s of GPS` : "nothing measured yet"]);
      // Without pulses, as in a tunnel, it stays in its gear when it has arrived
      const arrives = it.gear === "fast" && !(isKnown && Math.abs(it.ppm - it.known_ppm) < ARRIVED);
      if (gpsHeard && !isMeasured && !arrives) facts.push(["New values", "none from GPS lately, so this one stays"]);
      else {
        const aim = !arrives ? "" : isKnown ? `, on its way to ${measuredPpm(it.known_ppm)}` : ", until the value is right";
        facts.push(["Gear", it.gear ? `${it.gear}${aim}` : "\u2013"]);
      }
    } else if (isKnown) {
      facts.push([isMeasured ? "GPS says" : "Last from GPS", `${measuredPpm(it.known_ppm)}${it.known_seconds ? `, mean of ${it.known_seconds} s` : ""}`]);
    }
    if (why === null || it.mode === "off" && it.there) return [names[it.mode], facts];
    if (it.there && radio.mode === "wide") facts.unshift(["With 3 subchannels", it.mode === "gps" ? "by GPS" : value]);
    return [why, facts];
  }

  function showCorrection() {
    const [now, facts] = radio ? correctionNow() : ["", []], list = $("correction-facts");
    // A program that is too old for all of it says so only once
    $("correction").hidden = !now || !radio.correction && Boolean(content && SILENT[content.radio.state]);
    setText($("correction-now"), now);
    const names = facts.map(([name]) => name).join();
    if (list.dataset.names !== names) {
      list.dataset.names = names;
      list.replaceChildren(...facts.map(([name]) => {
        const pair = recordings.make("div");
        pair.append(recordings.make("dt", "", name), recordings.make("dd"));
        return pair;
      }));
    }
    facts.forEach(([, text], n) => setText(list.children[n].lastChild, text));
    list.hidden = !facts.length;
  }

  // ---- GPS ----

  let gpsHeard = 0;  // when the last event came, or 0
  let oscillator;    // ppm, or null if nothing was measured in the last 30 s. Without these events nobody knows

  // The server only sends these events when it was started with --gps
  function missesGps(since) {
    if (!lost && !gpsHeard && performance.now() - since > 5000) setText($("gps-state"), "The server knows of no GPS receiver (its option --gps)");
  }

  function takeGps(event) {
    gpsHeard = performance.now();
    oscillator = event.oscillator;
    setText($("fact-oscillator"), Number.isFinite(oscillator) ? `${levelText(oscillator, 2)} ppm` : "–");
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

  // ---- What radio_view_1_0.js uses ----

  function take(event) {
    content = event;
    showState();
  }

  function show() {
    if ($("status-view").hidden) return;
    showCorrection();
    $("sensors").hidden = !content;
    if (!content) {
      $("image").hidden = true;
      return;
    }
    if (!$("sensors-rows").rows.length) makeRows();
    showSensors();
    showImage();
  }

  return {take, takeGps, missesGps, notice, show};
})();
