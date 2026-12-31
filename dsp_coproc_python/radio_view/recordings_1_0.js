// Copyright (c) 2026, Matthew Schiller
// SPDX-License-Identifier: BSD-2-Clause
//
// Recordings on the page of radio_view_1_0.py: the tabs, the bar while one runs, the panel that begins one, and the list with the downloads.
// radio_view_1_0.js and analysis_1_0.js come after this file and use only the last lines of it. What is used from the first: $, setText, the numbers as
// text, radio, lost, opened, connect, say, showState and send. From the other: show and take. The server can have no place for recordings, but Live and
// Status are always there.
"use strict";

const recordings = (() => {
  const RECORDER_AWAITED = 3000;         // ms after the connection was made. A server with places for recordings says so at once
  const FORCE_AFTER = 10000;             // ms after a stop. From then on the server takes a second one that waits for nothing
  const LEAST_SECONDS = 0.01, MOST_SECONDS = 1e6;
  const LITTLE = 60;                     // seconds that there is still room for
  const NEVER_ANSWERED = "The server did not answer";

  let state = null;                      // the last event of this name, or null if the server has no place for recordings
  let heard = -Infinity;                 // when it came, performance.now()
  let none = false;                      // the server has no such place, as far as anybody knows

  // ---- Numbers ----

  function sizeText(bytes) {
    const units = ["B", "kB", "MB", "GB", "TB"];
    let n = 0;
    for (; bytes >= 999.5 && n < units.length - 1; n++) bytes /= 1000;
    return `${bytes.toFixed(!n || bytes >= 99.95 ? 0 : bytes >= 9.995 ? 1 : 2)} ${units[n]}`;
  }

  const speedText = speed => `${speed.toFixed(speed < 99.95 && !Number.isInteger(speed) ? 1 : 0)} MB/s`;
  const lengthText = seconds => seconds < 59.95 ? `${Number(seconds.toFixed(1))} s` : duration(seconds + 0.05);
  const missingText = seconds => seconds < 0.9995 ? `${(seconds * 1000).toFixed(seconds < 0.00995 ? 1 : 0)} ms` : `${seconds.toFixed(1)} s`;

  // What is missing in a recording, or nothing
  function lossText(it) {
    const texts = [];
    if (it.gaps) texts.push(`radio lost ${missingText(it.lost_by_radio)} in ${it.gaps} ${it.gaps === 1 ? "gap" : "gaps"}`);
    if (it.lost_by_recorder) texts.push(`${it.place} was too slow: ${missingText(it.lost_by_recorder)} missing`);
    return texts.join(", ");
  }

  function timeText(utc) {
    const time = new Date(utc), two = number => String(number).padStart(2, "0");
    if (Number.isNaN(time.getTime())) return ["Time not known", ""];
    const day = [time.getFullYear(), two(time.getMonth() + 1), two(time.getDate())].join("-");
    const here = [time.getHours(), time.getMinutes(), time.getSeconds()].map(two).join(":"), [date, clockText] = time.toISOString().slice(0, 19).split("T");
    return [`${date} ${clockText} UTC`, time.getTimezoneOffset() ? `${day === date ? "" : `${day} `}${here} local time` : ""];
  }

  // Whether the samples were corrected, as a short text and a long one. Both are empty if nobody knows
  function clockText({clock_correction: it}) {
    if (!it) return ["", ""];
    if (it.mode === "off") return ["clock not corrected", "The samples have the error of the oscillator in the radio"];
    const [first, last] = [it.ppm_first, it.ppm_last].map(value => minus(givenPpm(value))), isSame = first === last;
    if (it.settled === false) {
      if (!it.ppm_first && !it.ppm_last) return ["clock not corrected", "GPS had not measured the oscillator yet"];
      // With the numbers, as only a mouse shows the long text
      return [`clock only partly corrected: ${isSame ? first : `${first} to ${last}`} ppm`, "The correction was still on its way to the value of GPS"];
    }
    const how = it.mode === "gps" ? "By GPS" : "With a fixed value";
    return ["clock corrected", `${how}: ${isSame ? `${first} ppm` : `${first} ppm at the beginning, ${last} ppm at the end`}`];
  }

  // Only if it was on: most recordings are without it
  const savingText = ({power_saving: it}) => it ? ["with power saving", "The FPGA of the radio saved power. That can make weak lines in the spectrum"] : ["", ""];

  function make(kind, name = "", text = "") {
    const element = document.createElement(kind);
    if (name) element.className = name;
    if (text) element.textContent = text;
    return element;
  }

  // A browser makes only 6 connections to one computer. If other pages and downloads have all of them, nothing that somebody presses here would get there.
  // So after a while this page gives back its own, and takes the next one that is free. Until clearTimeout()
  const makeWay = () => setTimeout(connect, 2000);

  // The answer as an object, or an error whose text is for the user
  async function ask(path, method, body, seconds = 60) {
    const options = {method, signal: AbortSignal.timeout(seconds * 1000)};
    if (body) Object.assign(options, {headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)});
    const way = method === "GET" ? 0 : makeWay();
    let response;
    try { response = await fetch(path, options); } catch { throw new Error(NEVER_ANSWERED); } finally { clearTimeout(way); }
    if (!response.ok) throw await refusal(response);
    return response.json().catch(() => ({}));
  }

  // Why the server has refused something, as an error
  async function refusal(response) {
    const answered = await response.json().catch(() => ({}));
    const problem = answered.error || decodeURIComponent(response.headers.get("Problem") || "");  // HEAD has only headers
    return new Error(typeof problem === "string" && problem ? asSentence(problem) : `The server refused it (${response.status})`);
  }

  // ---- Tabs ----

  const TABS = {live: "live-view", recordings: "list-view", analysis: "analysis-view", status: "status-view"};
  let shown = null;                      // the tab that is open, one of these names

  function tabNow() {
    if (location.hash === "#status") return "status";
    return none ? "live" : location.hash === "#recordings" ? "recordings" : /^#analysis(\/|\?|$)/.test(location.hash) ? "analysis" : "live";
  }

  const needsList = () => shown === "recordings" || shown === "analysis";

  function showTab() {
    const open = tabNow(), before = shown;
    if (open !== shown) {
      shown = open;
      for (const [name, view] of Object.entries(TABS)) {
        $(view).hidden = name !== open;
        if (name === open) $(`tab-${name}`).setAttribute("aria-current", "page");
        else $(`tab-${name}`).removeAttribute("aria-current");
      }
      // The server only makes spectra for Live, so a page that goes there or leaves it begins again. The list comes with the first event of the new connection
      if (before !== null && (open === "live") !== (before === "live")) connect();
      else if (before !== null) {
        showList();
        loadIfNew();                     // Status has none
      }
      // Its beginning, and not a place as far down as the one in the list where somebody has pressed Analyze. The way back leads there again
      if (before !== null && (open === "analysis" || open === "status")) scrollTo(0, 0);
    }
    // Also if only what is behind the name of the tab in the address is new
    analysis.show(open === "analysis");
  }

  // ---- The bar at the top ----

  let stopping = false;                  // somebody pressed Stop here, and the server has not answered yet
  let ends = 0;                          // since when it ends, as far as the server has said so. performance.now(), or 0
  let endsOf = "";                       // the folder of that recording

  const placeOf = name => state.places.find(place => place.name === name);
  const roomIn = (place, speed) => Number.isFinite(place.room) ? place.room / speed / MHZ : NaN;  // seconds

  function showBar() {
    const it = state, runs = Boolean(it && it.running);
    $("recording").hidden = !runs;
    if (!runs || it.folder !== endsOf) ends = 0;
    if (!runs) return;
    endsOf = it.folder;
    if (it.phase === "ends") ends = ends || performance.now();
    const force = ends && performance.now() - ends > FORCE_AFTER;
    setText($("recording-state"), it.phase === "begins" ? "Recording begins" : ends ? "Recording ends" : stopping ? "Stopping" : "Recording");
    const left = it.wanted === null ? roomIn(placeOf(it.place), it.rate) : NaN, little = left < LITTLE;
    const wanted = it.wanted === null ? little || Number.isNaN(left) ? "" : `, room for ${duration(left)} more`
      : ` of ${it.wanted < 1 ? lengthText(it.wanted) : duration(it.wanted)}`;
    setText($("recording-time"), `${duration(it.seconds || 0)}${wanted}`);
    setText($("recording-bytes"), sizeText(it.bytes || 0));
    const loss = lossText(it), far = Number.isFinite(it.behind) && it.behind > it.holds / 4;
    const near = far ? `${it.behind.toFixed(1)} s behind, and at ${it.holds.toFixed(1)} s samples are lost` : "";
    setText($("recording-lost"), [loss || "none lost", near, little ? `only room for ${Math.floor(left)} s more` : ""].filter(Boolean).join(", "));
    $("recording-lost").classList.toggle("losses", Boolean(loss || near || little));
    setText($("recording-place"), `on ${it.place}`);
    const button = $("recording-stop");
    button.hidden = !it.allowed;
    button.disabled = Boolean(lost) || stopping || (ends && !force);
    setText(button, force ? "Stop by force" : "Stop");
  }

  async function stop() {
    stopping = true;
    showBar();
    try {
      await ask("/record", "POST", {stop: true}, 20);
      ends = ends || performance.now();
    } catch (problem) {
      const why = problem.message === NEVER_ANSWERED ? ". If many of its pages and downloads are open in this browser, close some, and try again" : "";
      if (state && state.running) say(`${problem.message}${why}`);
    }
    stopping = false;
    showState();
  }

  function resultText(it) {
    if (it.state === "failed") return `Nothing was recorded: ${it.reason}`;
    const loss = lossText(it), what = `${lengthText(it.seconds)}, ${sizeText(it.bytes)} on ${it.place}${loss ? `, ${loss}` : ""}`;
    // One without a length is always complete. Then it is of interest what has ended it
    if (it.state === "complete") return `Recording complete${it.wanted === null ? ` (${it.reason})` : ""}: ${what}`;
    return `Recording ended early (${it.reason}): ${what}`;
  }

  // ---- The panel ----

  const wish = {place: "", length: "60", number: "2", unit: "60"};   // also for the next time
  let picked = null;                     // the subchannels that somebody has chosen, or null: what fits
  let begins = false, answered = "", failed = false;

  function loadWish() {
    let saved = {};
    try { saved = JSON.parse(localStorage.getItem("radio_view_recorder")) || {}; } catch { /* without a memory it begins with the usual ones */ }
    for (const key of Object.keys(wish)) if (typeof saved[key] === "string") wish[key] = saved[key];
    for (const [id, key] of [["record-length", "length"], ["record-unit", "unit"]]) {
      if (![...$(id).options].some(option => option.value === wish[key])) wish[key] = $(id).value;
      $(id).value = wish[key];
    }
    $("record-number").value = wish.number;
  }

  function takeWish() {
    Object.assign(wish, {length: $("record-length").value, number: $("record-number").value, unit: $("record-unit").value});
    try { localStorage.setItem("radio_view_recorder", JSON.stringify(wish)); } catch { /* works without */ }
    answered = "";
    showPanel();
  }

  // Of each stream that there is, in MB/s with 8 bits for I and for Q
  function speeds() {
    if (radio && radio.mode === "wide") return [2 * radio.rate / MHZ];
    return BAND_RATES.map((rate, n) => 2 * (radio && radio.channels && radio.channels[n] ? radio.channels[n].rate : rate) / MHZ);
  }

  const sum = values => values.reduce((all, value) => all + value, 0);
  const keptText = () => sizeText(state.keep).replace(".00", "");
  const fits = (place, channels) => place.rate === null || sum(channels.map(n => speeds()[n])) <= place.rate;

  // Those that somebody has chosen, or all if the place is fast enough, or the first one that is not too much
  function channelsNow() {
    const all = speeds().map((_, n) => n), place = placeOf(wish.place);
    if (all.length === 1) return all;
    if (picked) return picked;
    return !place || fits(place, all) ? all : all.filter(n => fits(place, [n])).slice(0, 1);
  }

  // Seconds, null: until it is stopped. NaN: not a number that is possible
  function secondsNow() {
    if (wish.length === "none") return null;
    if (wish.length !== "own") return Number(wish.length);
    // 1,000 is a thousand for some, and 1 for others
    const text = wish.number.trim(), right = /^(\d+[.,]?\d*|[.,]\d+)$/.test(text) && !/^\d{1,3},\d{3}$/.test(text);
    const seconds = right ? Number(text.replace(",", ".")) * Number(wish.unit) : NaN;
    return seconds >= LEAST_SECONDS && seconds <= MOST_SECONDS ? seconds : NaN;
  }

  // [whether it can begin, a line that says what it will be or why not]
  function plan() {
    const place = placeOf(wish.place), speed = sum(channelsNow().map(n => speeds()[n])), seconds = secondsNow();
    if (!state.allowed) return [false, "Nobody can record from here: the server was started with --view-only."];
    if (state.running) return [false, "One recording at a time: another one can begin when this one has ended."];
    if (!place.there) return [false, `${place.name} is away: ${place.problem || "it is not there"}.`];
    if (place.problem) return [false, `${place.name}: ${place.problem}.`];
    if (!radio || !radio.running) return [false, "There are no samples now."];
    if (!speed) return [false, "Choose at least one subchannel."];
    if (Number.isNaN(seconds)) return [false, `The length has to be a number above 0, up to ${Math.floor(MOST_SECONDS / 3600)} h, such as 90 or 1.5.`];
    if (!fits(place, channelsNow())) return [false, `This is ${speedText(speed)}, and ${place.name} takes only ${speedText(place.rate)}.`];
    if (!place.room) return [false, `${place.name} is full: the last ${keptText()} always stays free.`];
    const bytes = (seconds || 10) * speed * MHZ, only = `${place.name} has only room for`;   // as the server sees it: at least for 10 s
    if (bytes > place.room) {
      return [false, seconds ? `This is ${sizeText(bytes)}, and ${only} ${sizeText(place.room)}.` : `${only} ${lengthText(roomIn(place, speed))}.`];
    }
    if (seconds === null) return [true, `${speedText(speed)}, with room for ${lengthText(roomIn(place, speed))}`];
    return [true, `${speedText(speed)}, together ${sizeText(bytes)}`];
  }

  function showPlaces() {
    const select = $("record-place"), names = state.places.map(place => place.name);
    if (names.join("\n") !== [...select.options].map(option => option.value).join("\n")) {
      select.replaceChildren(...names.map(name => Object.assign(make("option"), {value: name})));
    }
    // One that was chosen stays, also while it is away
    if (!names.includes(wish.place)) wish.place = (state.places.find(place => place.there && !place.problem) || state.places[0]).name;
    if (select.value !== wish.place) select.value = wish.place;
    state.places.forEach((place, n) => setText(select.options[n], place.there ? place.name : `${place.name} (away)`));
    const {room} = placeOf(wish.place);
    setText($("record-free"), !Number.isFinite(room) ? "" : room ? `room for ${sizeText(room)}` : "no room");
    $("record-free").title = `Without the last ${keptText()}, which always stays free`;
  }

  function showChannelsToPick() {
    const box = $("record-channels"), wide = Boolean(radio && radio.mode === "wide"), now = channelsNow();
    if (box.dataset.mode !== String(wide)) {
      box.dataset.mode = String(wide);
      picked = null;
      setText($("record-channels-label"), wide ? "Channel" : "Subchannels");
      box.replaceChildren(...speeds().map((_, n) => {
        const label = make(wide ? "span" : "label"), input = make("input");
        Object.assign(input, {type: "checkbox", value: String(n)});
        input.addEventListener("change", () => {
          picked = [...box.querySelectorAll("input:checked")].map(each => Number(each.value));
          answered = "";
          showPanel();
        });
        if (!wide) label.append(input);
        label.append(make("span"));
        return label;
      }));
    }
    const centers = wide ? [radio.center] : BANDS.map(band => settings.known[band]);
    [...box.children].forEach((label, n) => {
      const input = label.querySelector("input"), center = Number.isFinite(centers[n]) ? megahertz(centers[n], wide ? 3 : 0) : "–";
      if (input) input.checked = now.includes(n);
      setText(label.querySelector("span"), wide ? `Full radio, ${center} MHz` : `${n}: ${center}`);
      label.title = `${wide ? "" : `Subchannel ${n}, ${center} MHz: `}${speedText(speeds()[n])}`;
    });
  }

  function showPanel() {
    if (!state || !state.places.length) return;
    showPlaces();
    showChannelsToPick();
    const [possible, text] = plan(), number = $("record-number");
    $("record-fields").disabled = !state.allowed || state.running || begins || Boolean(lost);
    $("record-own").hidden = wish.length !== "own";
    if (Number.isNaN(secondsNow())) number.setAttribute("aria-invalid", "true");
    else number.removeAttribute("aria-invalid");
    setText($("record-amount"), text);
    $("record-amount").classList.toggle("bad", !possible && !state.running && state.allowed);
    $("record-begin").disabled = !possible;
    setText($("record-begin"), begins || (state.running && state.phase === "begins") ? "Beginning" : "Record");
    const {last} = state;
    setText($("record-answer"), answered || (last && !state.running ? `${clock(last.ended)} UTC: ${resultText(last)}.` : ""));
    $("record-answer").classList.toggle("bad", failed && Boolean(answered));
  }

  async function begin() {
    if ($("record-begin").disabled || $("record-fields").disabled) return;
    begins = true;
    [answered, failed] = ["", false];
    const channels = radio.mode === "wide" ? ["wide"] : channelsNow(), wanted = {place: wish.place, channels, seconds: secondsNow()};
    showPanel();
    try { await ask("/record", "POST", wanted); } catch (problem) {
      [answered, failed] = [problem.message === NEVER_ANSWERED ? `${NEVER_ANSWERED}. Nobody knows if it records` : problem.message, true];
    }
    begins = false;
    showPanel();
  }

  // ---- A change of the settings that would end the recording ----

  // Another gain does not, and a preset also sends the connector that the radio has already
  const endsIt = ([name, value]) => name !== "gain" && value !== null && !(name === "connector" && value === settings.known.connector);

  // Places where somebody has started one by hand, which this server cannot stop, but does not disturb with downloads either
  const byHand = () => state.places.filter(place => place.others).map(place => place.name);
  const isAnyRunning = () => Boolean(state && (state.running || byHand().length));

  // name: of the question. There is one in the settings, and one where the tab Status has a setting
  function askToEnd(wanted, name = "end") {
    if (!isAnyRunning() || !Object.entries(wanted).some(endsIt)) return false;
    setText($(`${name}-text`), state.running ? "This ends the recording." : `This can end a recording that was started by hand, on ${byHand().join(" and ")}.`);
    $(`${name}-question`).hidden = false;
    $(`${name}-no`).focus();
    $(`${name}-question`).scrollIntoView({block: "nearest"});
    return true;
  }

  // button: gets the focus back
  function closeQuestion(name = "end", button = "") {
    if ($(`${name}-question`).hidden) return;
    $(`${name}-question`).hidden = true;
    if (button) $(button).focus();
  }

  // button: what was pressed before the question. go: does it in spite of the recording. fields: where another choice makes the question an old one
  function setUpQuestion(name, button, go, fields) {
    $(`${name}-no`).addEventListener("click", () => closeQuestion(name, button));
    $(`${name}-yes`).addEventListener("click", () => {
      closeQuestion(name);
      go();
    });
    $(`${name}-question`).addEventListener("keydown", event => { if (event.key === "Escape") closeQuestion(name, button); });
    $(fields).addEventListener("input", () => closeQuestion(name));
  }

  // ---- The list ----

  let list = null;                       // the last answer to GET /recordings
  let listOf = "", loading = false, again = false, listProblem = "", retry = 0;
  const entries = new Map();             // url of a recording -> {element, content}, so that nothing changes under somebody's finger

  async function load() {
    clearTimeout(retry);
    again = loading;                     // what has changed since then may not be in the answer that is on its way
    if (loading) return;
    loading = true;
    showList();
    try {
      list = await ask("/recordings", "GET", null, 30);
      listProblem = "";
    } catch (problem) {
      listProblem = problem.message;
      if (needsList()) retry = setTimeout(load, 5000);
      else listOf = "";                  // so that it is asked for again when somebody comes back
    }
    loading = false;
    if (again) return load();
    showList();
    return analysis.take(list, listProblem, state);
  }

  function loadIfNew() {
    const key = state && `${opened} ${state.list}`;
    if (!needsList() || !state || key === listOf) return;
    listOf = key;
    load();
  }

  function stateText(it) {
    const words = {complete: "Complete", stopped: "Ended early"};
    return `${words[it.state] || "Interrupted"}${it.reason ? `: ${it.reason}` : ""}`;
  }

  // A browser only says "failed" if the server refuses a download. So the page asks first, and says why
  async function download(event, link, it, tell) {
    if (!link.hasAttribute("href") || link.dataset.asked || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    tell("");
    const slow = setTimeout(() => tell(`Waiting for ${it.place}`, true), 700);
    let problem = "";
    try { await ask(link.href, "HEAD", null, 15); } catch (refused) { problem = `${refused.message}.`; }
    clearTimeout(slow);
    tell(problem);
    if (problem) return;
    link.dataset.asked = "yes";
    link.click();
    delete link.dataset.asked;
  }

  // While a recording runs, downloads come last: slowly, or not at all if the server was started so. Then its rate for them is 0
  const downloadsWait = () => isAnyRunning() && state.download_rate === 0;

  function linkTo(it, file, tell, text, short) {
    const link = make("a", "waits");
    Object.assign(link, {download: file.name, title: `Download ${file.name}`});
    link.dataset.url = file.url;         // showList() makes it a link that can be followed, or none
    link.setAttribute("aria-label", `Download ${file.name}`);
    link.append(make("span", "long", text));
    if (short) link.append(make("span", "short", short));   // for a phone
    link.addEventListener("click", event => download(event, link, it, tell));
    return link;
  }

  // It reads the file as a download does, so it waits in the same cases
  function linkToAnalysis(file) {
    const link = make("a", "button waits", "Analyze");
    link.dataset.url = analysis.addressOf(file.url);
    link.title = "Waterfall and FFT of this file, with a zoom in time and frequency";
    link.setAttribute("aria-label", `Analyze ${file.name}`);
    return link;
  }

  function askToDelete(it, element, button, tell) {
    if (element.querySelector(".question")) return;
    tell("");
    const question = make("div", "question"), size = it.bytes ? ` with ${sizeText(it.bytes)}` : "";
    const text = make("p", "", `Delete this recording${size}? Nobody can bring it back.`);
    const keep = make("button", "", "Keep"), really = make("button", "", "Delete");
    question.setAttribute("role", "group");
    question.setAttribute("aria-label", text.textContent);
    keep.type = really.type = "button";
    const close = () => {
      question.remove();
      button.disabled = false;
      button.focus();
    };
    keep.addEventListener("click", close);
    question.addEventListener("keydown", event => { if (event.key === "Escape" && !keep.disabled) close(); });
    really.addEventListener("click", async () => {
      keep.disabled = really.disabled = true;
      setText(really, "Deleting");
      try {
        const {kept} = await ask(it.url, "DELETE");
        const next = element.nextElementSibling || element.previousElementSibling;
        // Not in the old answer either, which is shown until the new one comes
        if (list) list.recordings = list.recordings.filter(each => each.url !== it.url);
        showList();
        say(`Deleted: ${timeText(it.utc)[0]} on ${it.place}${kept ? ". Other files are in its folder, so that is still there" : ""}`);
        showState();
        (next && next.querySelector("button, a") || $("list-title")).focus();
      } catch (problem) {
        close();
        tell(`${problem.message}.`);
      }
    });
    question.append(text, keep, really);
    button.disabled = true;
    element.append(question);
    keep.focus();
    question.scrollIntoView({block: "nearest"});
  }

  function entryOf(it) {
    const element = make("li"), about = make("div", "about"), head = make("h3"), [utc, local] = timeText(it.utc), said = make("p", "said");
    const tell = (text, waits = false) => {
      setText(said, text);
      said.classList.toggle("bad", !waits);
    };
    head.append(make("span", "", utc));
    if (local) head.append(make("small", "", local));
    if (it.state === "running") about.append(make("span", "runs", "Recording"));
    else about.append(make("span", "", lengthText(it.seconds)));
    about.append(make("span", "", it.place));
    if (it.state !== "running") about.append(make("span", it.state === "interrupted" ? "bad" : "", stateText(it)));
    if (lossText(it)) about.append(make("span", "bad", asSentence(lossText(it))));
    if (it.problem) about.append(make("span", "bad", asSentence(it.problem)));
    if (it.connector) about.append(make("span", "", connectorText(it.connector, it.antenna)));
    const [clockShort, clockLong] = clockText(it);
    if (clockShort) about.append(Object.assign(make("span", "", clockShort), {title: clockLong}));
    const [savingShort, savingLong] = savingText(it);
    if (savingShort) about.append(Object.assign(make("span", "", savingShort), {title: savingLong}));
    if (!it.clock_set) about.append(make("span", "bad", "No time server had set the clock of the computer, so this time may be wrong"));
    const info = make("div", "info");
    info.append(head, about);
    element.append(info);
    if (it.files) {
      const files = make("div", "files");
      for (const file of it.files) {
        const row = make("div", "file");
        row.append(make("span", "center", `${megahertz(file.center, 3)} MHz`), make("span", "rate", `${megahertz(file.rate, 2)} MSPS`),
                   make("span", "size", sizeText(file.bytes)), linkToAnalysis(file), linkTo(it, file, tell, file.name, "Download"));
        files.append(row);
      }
      element.append(files);
    }
    if (it.state !== "running") {
      const actions = make("div", "actions");
      if (it.description) actions.append(linkTo(it, it.description, tell, "Description", ""));
      const button = make("button", "", "Delete");
      Object.assign(button, {type: "button", hidden: !state.allowed});
      button.setAttribute("aria-label", `Delete the recording of ${utc}`);
      button.addEventListener("click", () => askToDelete(it, element, button, tell));
      actions.append(button);
      element.append(actions);
    }
    said.setAttribute("role", "status");
    element.append(said);
    return element;
  }

  function showList() {
    if (shown !== "recordings" || !state) return;
    const box = $("list"), found = list ? list.recordings : [], away = list ? list.away : [], texts = [];
    const now = new Map(found.map(it => [it.url, JSON.stringify([it, state.allowed])]));
    for (const [url, entry] of entries) {
      if (now.get(url) === entry.content) continue;
      entry.element.remove();
      entries.delete(url);
    }
    let at = box.firstElementChild;
    for (const it of found) {
      if (!entries.has(it.url)) entries.set(it.url, {element: entryOf(it), content: now.get(it.url)});
      const {element} = entries.get(it.url);
      // One that is in its place is not touched: it would lose the focus
      if (element === at) at = at.nextElementSibling;
      else box.insertBefore(element, at);
    }
    box.hidden = !found.length;
    // The one that runs has its numbers from the event
    const running = found.find(it => it.state === "running" && it.place === state.place && it.folder === state.folder);
    if (running) {
      setText(entries.get(running.url).element.querySelector(".runs"), `Recording: ${duration(state.seconds || 0)}, ${sizeText(state.bytes || 0)}`);
    }

    const wait = downloadsWait();
    for (const link of box.querySelectorAll("a[data-url]")) {
      if (link.hasAttribute("href") !== wait) continue;
      if (wait) link.removeAttribute("href");
      else link.setAttribute("href", link.dataset.url);
      link.classList.toggle("waits", wait);
    }

    if (listProblem) texts.push(`The list did not come: ${listProblem}. Trying again.`);
    else if (!list) texts.push("Looking for recordings.");
    for (const place of away) texts.push(`${place.name} is away: ${place.problem}. Its recordings are not in this list.`);
    if (list && !found.length && !away.length && !listProblem) {
      texts.push(`No recordings yet. ${state.allowed ? "To make one, choose a place and a length in Live, under Record." : "Nobody can make one from here."}`);
    }
    if (isAnyRunning() && found.some(it => it.files && it.files.length)) {
      texts.push(wait ? "Downloads wait until the recording has ended." : "Downloads are slow until the recording has ended, so that it loses nothing: " +
        `one after the other, with at most ${speedText(state.download_rate)}, and sometimes with a pause.`);
    }
    setText($("list-state"), texts.join(" "));
  }

  // ---- What radio_view_1_0.js uses ----

  function take(event) {
    const ran = state && state.running, last = !ran && state && state.last;
    state = event;
    state.last = state.last || last;     // A server that was started again does not know it
    heard = performance.now();
    none = false;
    if (state.running) answered = "";
    if (state.running && !ran) say("");  // how the one before has ended
    // The server knows nothing of a recording that has ended together with the one before it
    if (ran && !state.running) say(state.last ? resultText(state.last) : "The recording has ended: see Recordings");
    if (!isAnyRunning()) for (const name of ["end", "power-saving-end"]) closeQuestion(name);
    loadIfNew();
    showState();
  }

  function show() {
    if (heard < opened && radio && !lost && performance.now() - opened > RECORDER_AWAITED) {
      none = true;
      state = null;                      // also if it had one, and was started again without
    }
    showTab();
    $("tab-recordings").hidden = $("tab-analysis").hidden = $("record").hidden = !state;
    document.body.classList.toggle("records", Boolean(state));
    showBar();
    if (!state) return;
    showPanel();
    showList();
  }

  function setUp() {
    loadWish();
    showTab();
    window.addEventListener("hashchange", showTab);
    $("recording-stop").addEventListener("click", stop);
    $("record-form").addEventListener("submit", event => {
      event.preventDefault();
      begin();
    });
    $("record-place").addEventListener("change", () => {
      wish.place = $("record-place").value;
      // What somebody has chosen stays if this place is fast enough for it
      if (picked && !fits(placeOf(wish.place), picked)) picked = null;
      takeWish();
    });
    for (const id of ["record-length", "record-unit"]) $(id).addEventListener("change", takeWish);
    $("record-number").addEventListener("input", takeWish);
    setUpQuestion("end", "apply", () => send(true), "fields");
    for (const id of ["undo", "presets"]) $(id).addEventListener("click", () => closeQuestion());
  }

  return {take, show, askToEnd, setUpQuestion, makeWay, setUp, query: () => shown === "live" ? "" : "&spectra=0", NEVER_ANSWERED, refusal, make, timeText,
          lengthText, lossText, clockText, savingText, isAnyRunning};
})();
