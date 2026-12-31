// Copyright (c) 2026, Matthew Schiller
// SPDX-License-Identifier: BSD-2-Clause
//
// The tab Analysis on the page of radio_view_1_0.py: a recorded file as a waterfall that one can zoom into, in time and in frequency, and the FFT of any
// moment in it. What the server sends for that is in docs/radio_view.md.
// recordings_1_0.js, which knows the list, uses only the last lines of this file. What is used from there is behind recordings., and from radio_view_1_0.js:
// $, setText, the numbers as text, quantiles, the colors with ink, stepFor, finger, DRAG and REST.
"use strict";

const analysis = (() => {
  const LEAST_SAMPLES = 64;              // that can be shown, and the shortest FFT
  const MOST_POINTS = 262144;            // of the longest one
  const MOST_ROWS = 2048, MOST_COLUMNS = 4096;
  const KEPT = 10;                       // pictures, so that the way back is there at once
  const STEPS = 100;                     // of the way back
  const JUMP = 10;                       // rows or columns, with Shift
  const NEAR = 10;                       // dB: what is stronger by so much and close by is what somebody wanted to click on
  const NO_SAMPLES = "#808080";          // where the recording has a gap, in both looks of the page: none of the colors of the levels is a gray

  let isOpen = false;                    // this tab
  let list = null, listProblem = "", recorder = null;   // the answer to GET /recordings, why there is none, and the last event about recordings
  const files = new Map();               // url -> {url, recording, center, rate, samples, low, high, begin}, so that a new list changes nothing that is open

  let view = null;                       // what is shown: {file, first, count, low, high}, in whole samples and whole Hz. A new object for each change
  let before = [];                       // the views for the way back
  let marker = null;                     // {at, hertz, cell}: the middle of a cell of the picture, in samples and Hz. cell: {first, count, low, high}, all that
                                         // it stood for when somebody has put it there
  let mouse = null;                      // {plot, x, y} in pixels of CSS, while it is over a plot and nothing is dragged
  let gone = "";                         // why the recording that is open cannot be read any more, as far as the list says

  // Only the look is for the next time too. With a long FFT or without the box, the next recording would only be hard to understand
  const choice = {drag: "zoom", points: 0, shows: "peak", auto: true, low: -100, high: -50};

  // ---- Numbers ----

  const limit = (value, least, most) => Math.min(most, Math.max(least, value));
  const short = (value, digits) => String(Number(value.toPrecision(digits)));
  const least = file => Math.min(file.high - file.low, Math.max(10, Math.ceil(8 * file.rate / MOST_POINTS)));   // Hz that can be shown: some bins of the longest FFT

  function timeText(seconds, digits = 3) {
    if (seconds >= 99.95) return recordings.lengthText(seconds);
    const [size, unit] = seconds < 0.9995e-3 ? [1e-6, "µs"] : seconds < 0.9995 ? [1e-3, "ms"] : [1, "s"];
    return `${short(seconds / size, digits)} ${unit}`;
  }

  function bandText(hertz, digits = 3) {
    const [size, unit] = hertz < 999.5 ? [1, "Hz"] : hertz < 999.5e3 ? [1e3, "kHz"] : [MHZ, "MHz"];
    return `${short(hertz / size, digits)} ${unit}`;
  }

  // How many digits a second needs behind the point to show steps of so many seconds
  const digitsOf = seconds => limit(Math.ceil(-Math.log10(seconds) - 1e-9), 0, 9);
  const secondsText = (samples, step) => (samples / view.file.rate).toFixed(digitsOf(step / view.file.rate));
  const utcText = samples => new Date(view.file.begin + samples / view.file.rate * 1000).toISOString().slice(11, 23);
  const pointsText = (points, rate) => `${timeText(points / rate, 2)}, ${bandText(rate / points, 2)}`;

  // ---- Views ----

  const isSame = (a, b) => Boolean(a && b) && a.file === b.file && ["first", "count", "low", "high"].every(name => a[name] === b[name]);
  const all = file => ({file, first: 0, count: file.samples, low: file.low, high: file.high});

  // With these middles, or as close to them as the ends of the file allow. Only look() makes whole numbers of it, so that many small steps of a wheel are one large one
  function viewAt(file, middle, count, hertz, width) {
    const samples = limit(count, LEAST_SAMPLES, file.samples), span = limit(width, least(file), file.high - file.low);
    const low = limit(hertz - span / 2, file.low, file.high - span);
    return {file, first: limit(middle - samples / 2, 0, file.samples - samples), count: samples, low, high: low + span};
  }

  function whole({file, first, count, low, high}) {
    const samples = Math.round(count), span = Math.round(high - low), from = Math.round(Math.min(low, file.high - span));
    return {file, first: Math.round(Math.min(first, file.samples - samples)), count: samples, low: from, high: from + span};
  }

  const middleOf = ({first, count, low, high}) => [first + count / 2, count, (low + high) / 2, high - low];

  // The place that is at this part of the plot, from 0 to 1, stays there. time and band: so many times more is shown
  function zoomAt(from, {x, y}, time, band) {
    const {file, first, count, low, high} = from;
    const samples = limit(count * time, LEAST_SAMPLES, file.samples), width = limit((high - low) * band, least(file), file.high - file.low);
    return viewAt(file, first + y * count + (0.5 - y) * samples, samples, low + x * (high - low) + (0.5 - x) * width, width);
  }

  function remember(old) {
    if (!old || isSame(old, view) || isSame(old, before[before.length - 1])) return;
    before.push(old);
    if (before.length > STEPS) before.shift();
  }

  // Into the plots at once, with what is known of it. The server is asked when nothing has changed for so many ms. isStep: Back leads to what is shown now
  function look(range, wait = REST, isStep = true) {
    const next = whole(range), old = view;
    if (isSame(next, view)) return;
    view = next;
    if (isStep) remember(old);
    if (!old || old.file !== view.file) {
      takeMarkerAlong(old);
      showChoice();
    }
    findColors();
    ask(wait);
    draw();
  }

  // To the same moment in another file of the recording, if that has this frequency
  function takeMarkerAlong(old) {
    if (!marker || !old) return;
    const {file} = view, {at, hertz, cell} = marker, part = file.rate / old.file.rate;
    marker = hertz > file.low && hertz < file.high ? {...marker, at: at * part, cell: {...cell, first: cell.first * part, count: cell.count * part}} : null;
  }

  function goBack() {
    while (before.length) {
      const last = before.pop();
      if (!isSame(last, view)) return look(last, 0, false);
    }
    return draw();
  }

  // For the buttons and the keyboard. The marker gets into the middle, as in Live, but only of what is zoomed in. Without one, the middle stays there
  function zoomBy(time, band) {
    if (!marker || !isSeen()) return look(zoomAt(view, {x: 0.5, y: 0.5}, time, band), 0);
    // What the marker is on can be anywhere in its cell, and has to stay in the picture. As soon as there is a finer one, one can go on
    const {cell} = marker, room = (now, times, size) => times < 1 ? Math.min(1, Math.max(times, 4 * size / now)) : times;
    const parts = [room(view.count, time, cell.count), room(view.high - view.low, band, cell.high - cell.low)];
    // To go on with only one of the two would give up the picture that the other one waits for, again with each key
    if ((requests.picture || waits) && [time, band].some((times, n) => times < 1 && parts[n] > 0.99)) return undefined;
    if (Math.max(time, band) > 1) return look(zoomAt(view, placeOf(marker.at, marker.hertz), ...parts), 0);
    const [at, count, hertz, width] = middleOf(view);
    return look(viewAt(view.file, time < 1 ? marker.at : at, count * parts[0], band < 1 ? marker.hertz : hertz, width * parts[1]), 0);
  }

  function move(time, band, wait = 0) {
    const [middle, count, hertz, width] = middleOf(view);
    look(viewAt(view.file, middle + time * count, count, hertz + band * width, width), wait);
  }

  const placeOf = (at, hertz) => ({x: (hertz - view.low) / (view.high - view.low), y: (at - view.first) / view.count});
  const isInTime = () => marker.at >= view.first && marker.at <= view.first + view.count;
  const isSeen = () => isInTime() && marker.hertz >= view.low && marker.hertz <= view.high;

  // ---- What the server is asked ----

  const requests = {picture: null, fft: null};    // {key, size, control, begun}, what is on its way
  const problems = {picture: "", fft: ""};
  const pictures = new Map();            // key -> what takePicture() makes, the last ones that were shown at the end
  let fft = null;                        // at the marker, from the server: what fftOf() makes, with key and cell
  let waits = 0;

  const keyOf = (part, more = "") => `${part.file.url} ${part.first} ${part.count} ${part.low} ${part.high} ${choice.points}${more}`;
  const pictureNow = () => pictures.get(keyOf(view));

  function giveUp(name) {
    if (requests[name]) requests[name].control.abort();
    requests[name] = null;
    problems[name] = "";
  }

  // Each complete picture of an answer goes to take(). One comes after the other, and each is better than those before
  async function receive(address, signal, take) {
    const response = await fetch(address, {signal}), ended = new Error("The answer of the server has ended too early");
    if (!response.ok) throw Object.assign(await recordings.refusal(response), {isSaid: true});
    const reader = response.body.getReader();
    let piece = new Uint8Array(0), isDone = false;
    const next = async size => {
      const whole = new Uint8Array(size);
      for (let at = 0; at < size;) {
        if (!piece.length) {
          const {value, done} = await reader.read();
          if (done && !at) return null;
          if (done) throw ended;
          piece = value;
        }
        const part = piece.subarray(0, size - at);
        whole.set(part, at);
        at += part.length;
        piece = piece.subarray(part.length);
      }
      return whole;
    };
    for (;;) {
      const size = await next(4), text = size && await next(new DataView(size.buffer).getUint32(0, true));
      if (!size) break;
      if (!text) throw ended;
      const head = JSON.parse(new TextDecoder().decode(text)), mean = await next(head.rows * head.columns), peak = await next(head.rows * head.columns);
      if (!mean || !peak) throw ended;
      isDone = head.done;
      take({...head, mean, peak});
    }
    if (!isDone) throw ended;
  }

  async function request(name, key, part, size, take) {
    giveUp(name);
    const control = new AbortController(), mine = requests[name] = {key, size, control, begun: performance.now()}, {file, first, count, low, high} = part;
    const query = new URLSearchParams({first, count, low, high, ...size});
    draw();
    try {
      await receive(`/analysis${file.url.slice("/recordings".length)}?${query}`, control.signal, picture => { if (requests[name] === mine) take(picture); });
    } catch (problem) {
      if (requests[name] !== mine) return;
      problems[name] = problem.isSaid || problem instanceof TypeError === false ? problem.message : recordings.NEVER_ANSWERED;
    }
    if (requests[name] !== mine) return;
    requests[name] = null;
    draw();
  }

  // What is asked no more is given up at once, and the rest is asked when nobody has moved anything for so many ms
  function ask(wait) {
    clearTimeout(waits);
    const key = keyOf(view);
    if (!requests.picture || requests.picture.key !== key) giveUp("picture");
    giveUp("fft");
    waits = setTimeout(() => {
      waits = 0;
      if (!isOpen || !view) return;
      showAddress();
      askForPicture();
      askForFft();
    }, wait);
  }

  function askForPicture() {
    const key = keyOf(view), known = pictures.get(key), size = sizeWanted();
    if (!size || gone) return;
    // A window that has got a little larger or smaller is no reason to read all of it again
    const isEnough = is => ["rows", "columns"].every(name => is[name] >= 0.8 * size[name] && is[name] <= 1.5 * size[name]);
    if (known) keep(known);
    if ((known && known.done && isEnough(known)) || (requests.picture && requests.picture.key === key && isEnough(requests.picture.size))) return;
    request("picture", key, view, {...size, points: choice.points}, picture => takePicture(picture, key));
  }

  function keep(picture) {
    pictures.delete(picture.key);
    pictures.set(picture.key, picture);
    for (const key of pictures.keys()) if (pictures.size > KEPT) pictures.delete(key);
  }

  function takePicture(picture, key) {
    const old = pictures.get(key);
    // One that was given up before, or that was made for another size of the window, can be better still
    if (old && old.seen > picture.seen) return;
    const {file} = view, rows = new Uint8Array(picture.rows);
    for (const [first, count] of picture.missing) rows.fill(1, first, first + count);
    keep({...picture, key, file, isMissing: rows, low: picture.frequency - picture.column / 2, span: picture.column * picture.columns, canvas: null});
    findColors();
    followMarker();
    askForFft();
    draw();
  }

  // The FFT at the marker with more columns than the row has, and of all frequencies that are shown, wherever the marker is. Only when there is a picture of what
  // is shown, as the row belongs to that
  function askForFft() {
    const picture = pictureNow(), size = sizeWanted();
    if (!marker || !picture || !size || gone || (marker.isRough && !picture.done)) return;
    const {file} = view, moment = momentOf(picture);
    // For one short row the server would choose a short FFT. But this is to be as fine as the picture at least
    const points = choice.points || (moment.count > picture.points ? 0 : picture.points), part = {file, ...moment.samples, low: view.low, high: view.high};
    const key = keyOf(part, ` ${points}`);
    if (fft && fft.key === key && fft.done || requests.fft && requests.fft.key === key) return;
    const columns = Math.min(MOST_COLUMNS, 2 * sizes.width);
    request("fft", key, part, {rows: 1, columns, points}, answer => {
      fft = {...fftOf(answer, 0), key, file, ...moment, done: answer.done, isMissing: answer.missing.length > 0};
      draw();
    });
  }

  // The row that the marker is in: {first, count, samples}, where samples are those that the server takes for it. If the marker is at another time than what is
  // shown, the FFT stays one of the same moment as before
  function momentOf(picture) {
    if (!isInTime() && isAtMarker(fft)) return {first: fft.first, count: fft.count, samples: fft.samples};
    if (!isInTime()) {
      const {samples} = view.file, {first, count} = marker.cell, from = limit(Math.round(first), 0, samples - 1);
      return {first, count, samples: {first: from, count: limit(Math.round(count), 1, samples - from)}};
    }
    const {row, first, count} = cellAt(picture, marker.at, marker.hertz), [from, to] = [row, row + 1].map(n => Math.floor(picture.count * n / picture.rows));
    return {first, count, samples: {first: picture.first + from, count: Math.max(1, to - from)}};
  }

  const isAtMarker = part => Boolean(part) && part.file === view.file && marker.at >= part.first && marker.at <= part.first + part.count;

  // ---- What is in a picture ----

  const shownOf = picture => choice.shows === "peak" ? picture.peak : picture.mean;
  const levelOf = (picture, value) => picture.low_level + picture.step * value;

  // The cell at this place: {row, column, first, count, low, high}
  function cellAt(picture, at, hertz) {
    const row = limit(Math.floor((at - picture.first) / picture.count * picture.rows), 0, picture.rows - 1), count = picture.count / picture.rows;
    const column = limit(Math.floor((hertz - picture.low) / picture.column), 0, picture.columns - 1), low = picture.low + column * picture.column;
    return {row, column, first: picture.first + row * count, count, low, high: low + picture.column};
  }

  const covers = (picture, {first, count, low, high}) => picture.first <= first && picture.first + picture.count >= first + count &&
    picture.low <= low + picture.column && picture.low + picture.span >= high - picture.column;
  // The rows or columns that have a part of this range: the first one, and the last one
  const cellsIn = (from, to, begin, size, count) =>
    [Math.floor((from - begin) / size + 1e-6), Math.ceil((to - begin) / size - 1e-6) - 1].map(cell => limit(cell, 0, count - 1));
  const rowsIn = (picture, {first, count}) => cellsIn(first, first + count, picture.first, picture.count / picture.rows, picture.rows);
  const touches = (picture, {first, count, low, high}) => picture.first < first + count && picture.first + picture.count > first &&
    picture.low < high && picture.low + picture.span > low;
  const coarseness = picture => picture.count / picture.rows * picture.column;

  // What there is to draw of this range, the finest at the end: its own picture, or else those from before that show a part of it
  function layers() {
    const own = pictureNow();
    if (own) return [own];
    const some = [...pictures.values()].filter(picture => picture.file === view.file && touches(picture, view)).sort((a, b) => coarseness(b) - coarseness(a));
    return some.slice(Math.max(0, some.findLastIndex(picture => covers(picture, view))));
  }

  // The one that values are read from, where there is no better one. It has all of the range, if there is one that has
  const pictureAt = (at, hertz) => layers().findLast(({first, count, low, span, column}) => at >= first && at <= first + count && hertz >= low - column &&
    hertz <= low + span + column);

  // The strongest cell in a part of a picture, as a place for the marker
  function strongestIn(picture, part) {
    const values = shownOf(picture), [top, bottom] = rowsIn(picture, part), [from, to] = cellsIn(part.low, part.high, picture.low, picture.column, picture.columns);
    let best = -1, place = null;
    for (let row = top; row <= bottom; row++) {
      if (picture.isMissing[row]) continue;
      for (let column = from; column <= to; column++) {
        const value = values[row * picture.columns + column];
        if (value > best) [best, place] = [value, [row, column]];
      }
    }
    if (!place) return null;
    const row = place[0], isBest = (n, column) => values[n * picture.columns + column] === best;
    const along = middleOfRun(column => column <= to && isBest(row, column), place[1]);
    const down = middleOfRun(n => n <= bottom && !picture.isMissing[n] && isBest(n, along), row);
    const cell = cellAt(picture, picture.first + (down + 0.5) * picture.count / picture.rows, picture.low + (along + 0.5) * picture.column);
    return {...middle(cell), cell, value: best};
  }

  // Of all from this one on for which it is true. The levels have steps of about half a dB, so the top of a carrier is some cells that are all the same
  function middleOfRun(isIn, first) {
    let last = first;
    while (isIn(last + 1)) last++;
    return Math.floor((first + last) / 2);
  }

  const middle = cell => ({at: cell.first + cell.count / 2, hertz: (cell.low + cell.high) / 2});

  // One row, in dB
  function fftOf(picture, row) {
    const part = values => Float32Array.from(values.subarray(row * picture.columns, (row + 1) * picture.columns), value => levelOf(picture, value));
    return {low: picture.low ?? picture.frequency - picture.column / 2, column: picture.column, mean: part(picture.mean), peak: part(picture.peak), each: picture.each,
            points: picture.points, seen: picture.seen};
  }

  // All rows of a picture in this time together, in dB, or null if none of them has samples
  function fftOver(picture, part) {
    const [from, to] = rowsIn(picture, part), {columns, mean, peak, isMissing} = picture;
    if (picture.sum && picture.sum.from === from && picture.sum.to === to) return picture.sum;
    const power = Float64Array.from({length: 256}, (_, value) => 10 ** (levelOf(picture, value) / 10));
    const powers = new Float64Array(columns), most = new Uint8Array(columns);
    let rows = 0;
    for (let row = from; row <= to; row++) {
      if (isMissing[row]) continue;
      rows++;
      for (let column = 0, at = row * columns; column < columns; column++, at++) {
        powers[column] += power[mean[at]];
        if (peak[at] > most[column]) most[column] = peak[at];
      }
    }
    picture.sum = {low: picture.low, column: picture.column, mean: Float32Array.from(powers, sum => 10 * Math.log10(sum / Math.max(1, rows))),
                   peak: Float32Array.from(most, value => levelOf(picture, value)), each: picture.each * rows, points: picture.points, seen: picture.seen,
                   count: rows * picture.count / picture.rows, isMissing: !rows, from, to};
    return picture.sum;
  }

  // The one that the plot above shows, or null if there is nothing yet
  function fftNow() {
    if (!marker) {
      const picture = layers().findLast(each => covers(each, view)) || layers().pop();
      return picture ? fftOver(picture, view) : null;
    }
    // What the server has made of this moment is finer than the row. But not if the row is another one now, or if it has only a part of the frequencies
    const own = isInTime() ? pictureNow() : null;
    if (isAtMarker(fft) && (!own || Math.abs(fft.count * own.rows / own.count - 1) < 0.3 && isAcross(fft))) return fft;
    const picture = own || [...pictures.values()].filter(isAtMarker).sort((a, b) => coarseness(b) - coarseness(a)).pop();
    if (!picture) return null;
    const {row, first, count} = cellAt(picture, marker.at, marker.hertz);
    return {...fftOf(picture, row), first, count, isMissing: Boolean(picture.isMissing[row])};
  }

  // An FFT has all of the frequencies that are shown
  const isAcross = ({low, column, mean}) => low <= view.low + column && low + mean.length * column >= view.high - column;

  // ---- Marker ----

  function mark(place, wait = 0) {
    marker = place && {at: place.at, hertz: place.hertz, cell: place.cell, isRough: false};
    clearTimeout(markWaits);
    giveUp("fft");
    if (marker) markWaits = setTimeout(() => { if (isOpen && view) askForFft(); }, wait);
    draw();
  }

  let markWaits = 0;

  // In a finer picture the marker goes to the strongest place of all that was in its cell. So it stays on a packet that was only a dot
  function followMarker() {
    const picture = pictureNow();
    if (!marker || !picture || !isSeen()) return;
    const {cell} = marker, own = cellAt(picture, marker.at, marker.hertz);
    if (cell.count < 1.5 * own.count && cell.high - cell.low < 1.5 * picture.column) return;
    const part = {first: Math.max(cell.first, view.first), low: Math.max(cell.low, view.low), high: Math.min(cell.high, view.high)};
    part.count = Math.min(cell.first + cell.count, view.first + view.count) - part.first;
    const best = strongestIn(picture, part);
    if (best) marker = {at: best.at, hertz: best.hertz, cell: picture.done ? best.cell : cell, isRough: !picture.done};
  }

  // By rows and columns. At the end of what is shown the view moves along
  function step(rows, columns) {
    const picture = pictureNow() || layers().pop();
    if (!picture) return;
    if (!marker || !isSeen()) return markStrongest();
    const {file} = view, high = picture.count / picture.rows, wide = picture.column;
    const at = limit(marker.at + rows * high, high / 2, file.samples - high / 2), hertz = limit(marker.hertz + columns * wide, file.low + wide / 2, file.high - wide / 2);
    const cell = {first: at - high / 2, count: high, low: hertz - wide / 2, high: hertz + wide / 2};
    mark({at, hertz, cell}, REST);
    const {x, y} = placeOf(at, hertz), way = part => part < 0 ? Math.min(-0.25, part) : part > 1 ? Math.max(0.25, part - 1) : 0;
    if (way(x) || way(y)) move(way(y), way(x), REST);
  }

  function markStrongest() {
    const picture = pictureNow() || layers().pop(), best = picture && strongestIn(picture, view);
    if (best) mark(best);
  }

  // Nobody hits a dot of two pixels: something much stronger close by is meant
  function markAt({x, y}, isMouse) {
    const [at, hertz] = [view.first + limit(y, 0, 1) * view.count, view.low + limit(x, 0, 1) * (view.high - view.low)], picture = pictureAt(at, hertz);
    if (!picture) return;
    const own = cellAt(picture, at, hertz), reach = isMouse ? 5 : 12, high = reach * sizes.scale / sizes.height * view.count;
    const wide = reach * sizes.scale / sizes.width * (view.high - view.low), first = Math.max(view.first, at - high), low = Math.max(view.low, hertz - wide);
    const best = strongestIn(picture, {first, count: Math.min(view.first + view.count, at + high) - first, low, high: Math.min(view.high, hertz + wide)});
    const value = shownOf(picture)[own.row * picture.columns + own.column], isNear = best && !picture.isMissing[own.row] && (best.value - value) * picture.step >= NEAR;
    mark(isNear ? best : {...middle(own), cell: own});
  }

  // A click on the FFT chooses the frequency: at the time of the marker, or else at the time when it was strongest
  function markFrequency(x, isMouse) {
    const picture = pictureNow() || layers().pop(), reach = (isMouse ? 5 : 12) * sizes.scale / sizes.width;
    if (!picture) return;
    const [low, high] = [x - reach, x + reach].map(part => view.low + limit(part, 0, 1) * (view.high - view.low)), row = marker && cellAt(picture, marker.at, low);
    const best = strongestIn(picture, {...row || view, low, high});
    if (best) mark(best);
  }

  // ---- Colors ----

  const colors = {low: -100, high: -50, floor: -100, key: ""};    // floor: the level of the noise in the picture that they were made for

  // How many dB what is above 30 % of the noise is higher or lower than its mean, if each value is the highest or the mean of so many FFTs
  const NOISE = {
    peak: count => 10 * Math.log10(-Math.log(1 - 0.3 ** (1 / count))),
    mean: count => 30 * Math.log10(1 - 1 / (9 * count) - 0.524 / (3 * Math.sqrt(count))),
  };

  const withoutGaps = (picture, values) => picture.missing.length ? values.filter((_, at) => !picture.isMissing[Math.floor(at / picture.columns)]) : values;

  function floorOf(picture) {
    const name = `floor ${choice.shows}`;
    if (picture[name]) return picture[name];
    const values = withoutGaps(picture, shownOf(picture));
    const [floor, most] = values.length ? quantiles(values, [0.3, 0.999]).map(value => levelOf(picture, value)) : [-100, -100];
    picture[name] = {floor, most};
    return picture[name];
  }

  // The noise gets brighter with each better picture. The colors are at once those that fit at the end, so that only the noise changes and no signal
  function findColors(isNew = false) {
    const picture = pictureNow();
    if (!picture) return;
    const {floor, most} = floorOf(picture), inColumn = choice.shows === "peak" ? Math.max(1, picture.column * picture.points / view.file.rate) : 1;
    const count = share => Math.max(1, picture.each * inColumn * share), rises = NOISE[choice.shows](count(1)) - NOISE[choice.shows](count(picture.seen));
    // The brightest color is not far above what one cell in a thousand has: so a few weak dots are bright too, and strong ones only cannot get brighter
    const end = floor + rises, low = Math.round(end - 3), high = Math.round(limit(most + 8, end + 15, end + 40));
    colors.floor = floor;
    if (!choice.auto || (colors.key === picture.key && !isNew && Math.abs(low - colors.low) <= 3 && Math.abs(high - colors.high) <= 4)) return;
    Object.assign(colors, {low, high, key: picture.key});
  }

  // The picture with one pixel for each cell. shift: dB, so that the noise of one from before looks as it does in the last one
  function painted(picture, shift) {
    const how = `${choice.shows} ${colors.low} ${colors.high} ${shift}`;
    if (picture.canvas && picture.how === how) return picture.canvas;
    const {rows, columns, isMissing} = picture, canvas = picture.canvas || document.createElement("canvas"), values = shownOf(picture);
    if (!picture.canvas) [canvas.width, canvas.height] = [columns, rows];
    const table = Uint32Array.from({length: 256}, (_, value) => COLORS[colorOf(levelOf(picture, value) + shift, colors)]);
    const context = canvas.getContext("2d"), image = context.createImageData(columns, rows), pixels = new Uint32Array(image.data.buffer);
    for (let at = 0; at < pixels.length; at++) pixels[at] = table[values[at]];
    const gray = new Uint32Array(new Uint8Array([0x80, 0x80, 0x80, 0xff]).buffer)[0];
    for (let row = 0; row < rows; row++) if (isMissing[row]) pixels.fill(gray, row * columns, (row + 1) * columns);
    context.putImageData(image, 0, 0);
    return Object.assign(picture, {canvas, how}).canvas;
  }

  // ---- Drawing, in pixels of the screen ----

  let sizes = null;                      // left, width: of the axis with the frequencies. right: what is free beside it. top, bottom: of the FFT.
                                         // height: of the waterfall. row: pixels of one
  const levels = {low: -100, high: 0, key: ""};   // the axis of the FFT, and the picture that it was made for

  function sizeWanted() {
    if (!sizes) measure();
    if (!sizes) return null;
    fitAxis();                           // or else there would be a column for each pixel of a width that changes with the next drawing
    const {width, height, row, column} = sizes;
    return {rows: limit(Math.round(height / row), 1, MOST_ROWS), columns: limit(Math.round(width / column), 16, MOST_COLUMNS)};
  }

  function measure() {
    if (!$("analysis-plots").offsetParent) return false;           // another tab is open
    const scale = window.devicePixelRatio || 1;
    const fit = canvas => {
      const box = canvas.parentElement.getBoundingClientRect(), width = Math.round(box.width * scale), height = Math.round(box.height * scale);
      if (canvas.width !== width) canvas.width = width;
      if (canvas.height !== height) canvas.height = height;
      return height;
    };
    const bottom = fit($("analysis-fft")), height = fit($("analysis-waterfall")), left = Math.round(58 * scale), right = Math.round(10 * scale);
    // Rows of two pixels, as in the other waterfall: a packet of some milliseconds is only one of them in the whole of a recording
    sizes = {scale, right, left, width: Math.max(1, $("analysis-fft").width - left - right), top: Math.round(18 * scale), bottom: bottom - Math.round(20 * scale),
             height: Math.max(1, height), row: Math.max(1, Math.round(2 * scale)), column: Math.max(1, Math.round(scale / 1.5))};
    return true;
  }

  function resize() {
    if (!measure() || !view) return;
    if (!waits) ask(REST);
    draw();
  }

  let asked = 0;

  function draw() {
    if (!asked) asked = requestAnimationFrame(() => {
      asked = 0;
      if (!isOpen || !view) return;
      if (!sizes) measure();
      const now = fftNow();
      showTexts(now);
      if (!sizes) return;
      fitAxis();
      drawFft(now);
      drawWaterfall();
    });
  }

  // The marks of the axis of the time, in seconds since the file begins: every so many, and with so many digits
  function marksOfTime() {
    const by = stepFor(view.count / view.file.rate, sizes.height / (44 * sizes.scale));
    return {by, digits: digitsOf(by)};
  }

  // Deep in a long recording the times have many digits, and their first ones are not less important. The room grows in steps, and is the same for both plots
  function fitAxis() {
    const context = $("analysis-waterfall").getContext("2d"), {scale, right} = sizes;
    const longest = ((view.first + view.count) / view.file.rate).toFixed(marksOfTime().digits);
    context.font = `${11 * scale}px ${ink.font}`;
    const room = context.measureText(longest).width / scale + 18;           // with the mark, and the unit at the left
    sizes.left = Math.round((58 + 12 * Math.max(0, Math.ceil((room - 58) / 12))) * scale);
    sizes.width = Math.max(1, $("analysis-waterfall").width - sizes.left - right);
  }

  const xOf = hertz => sizes.left + (hertz - view.low) / (view.high - view.low) * sizes.width;
  const yOf = at => (at - view.first) / view.count * sizes.height;
  const lineWidth = () => Math.max(1, Math.round(sizes.scale));

  // The level that nearly nothing in a picture is below, and the highest one. Some cells are too weak for a byte, and nobody has to see that
  function endsOf(picture) {
    if (!picture.ends) {
      const [mean, peak] = [picture.mean, picture.peak].map(values => withoutGaps(picture, values));
      picture.ends = [levelOf(picture, quantiles(mean, [0.02])[0]), levelOf(picture, quantiles(peak, [1])[0])];
    }
    return picture.ends;
  }

  // One axis for each picture, whatever is clicked on, so that one can compare: from its noise to its strongest cell, and larger only if an FFT does not fit
  function findLevels(now) {
    const picture = pictureNow(), key = picture ? `${picture.key} ${picture.done}` : levels.key, sorted = Float32Array.from(now.mean).sort();
    let weakest = sorted[Math.floor(0.02 * sorted.length)], most = now.peak.reduce((a, b) => Math.max(a, b));
    if (picture) [weakest, most] = [Math.min(weakest, endsOf(picture)[0]), Math.max(most, endsOf(picture)[1])];
    const low = Math.floor((weakest - 4) / 10) * 10, high = Math.max(low + 40, Math.ceil((most + 4) / 10) * 10);
    // For another picture it gets smaller only if it is clearly too large
    if (low < levels.low || key !== levels.key && low > levels.low + 10) levels.low = low;
    if (high > levels.high || key !== levels.key && high < levels.high - 10) levels.high = high;
    levels.key = key;
  }

  function drawFft(now) {
    const context = $("analysis-fft").getContext("2d"), {scale, left, width, top, bottom} = sizes;
    const y = level => bottom - (level - levels.low) / (levels.high - levels.low) * (bottom - top);
    if (now && !now.isMissing) findLevels(now);
    drawGrid(context, sizes, {first: view.low, span: view.high - view.low}, levels, colors);
    context.save();
    context.beginPath();
    context.rect(left, top, width, bottom - top);
    context.clip();
    if (marker && !(now && now.isMissing)) line(context, ink.marker, [xOf(marker.hertz), top], [xOf(marker.hertz), bottom]);
    if (mouse && mouse.plot === "fft") line(context, ink.axis, [left + mouse.x * width, top], [left + mouse.x * width, bottom]);
    if (now && !now.isMissing) {
      if (now.each > 1) curve(context, now, now.peak, y, ink.peak, 1);
      curve(context, now, now.mean, y, ink.mean, 1.5);
    }
    context.restore();
    if (now && now.isMissing) {
      context.fillStyle = ink["ink-2"];
      context.textAlign = "center";
      context.font = `${13 * scale}px ${ink.font}`;
      context.fillText("No samples: the recording has a gap here", left + width / 2, (top + bottom) / 2);
    }
    line(context, ink.axis, [left, bottom], [left + width, bottom]);
    if (drag && drag.box && drag.box.kind !== "time") {
      const [from, to] = [drag.box.low, drag.box.high].map(xOf);
      shade(context, ink.surface, ink.accent, from, to, top, bottom, top, bottom);
      if (drag.plot === "fft") label(context, bandText(drag.box.high - drag.box.low), (from + to) / 2, top + 10 * scale);
    }
  }

  function line(context, color, [x0, y0], [x1, y1]) {
    context.strokeStyle = color;
    context.lineWidth = lineWidth();
    context.beginPath();
    context.moveTo(Math.round(x0) + 0.5, Math.round(y0) + 0.5);
    context.lineTo(Math.round(x1) + 0.5, Math.round(y1) + 0.5);
    context.stroke();
  }

  // The highest value of each pixel if there are more, so that no carrier gets lost
  function curve(context, {low, column}, values, y, color, thick) {
    const perPixel = (view.high - view.low) / sizes.width / column, first = (view.low - low) / column;
    context.beginPath();
    if (perPixel > 1) {
      for (let n = 0; n < sizes.width; n++) {
        const at = highest(values, first + n * perPixel, first + (n + 1) * perPixel);
        if (at >= 0) context.lineTo(sizes.left + n + 0.5, y(values[at]));
      }
    } else {
      const to = Math.min(values.length, Math.ceil(first + sizes.width * perPixel) + 1);
      for (let n = Math.max(0, Math.floor(first) - 1); n < to; n++) context.lineTo(xOf(low + (n + 0.5) * column), y(values[n]));
    }
    context.lineJoin = "round";
    context.strokeStyle = color;
    context.lineWidth = thick * sizes.scale;
    context.stroke();
  }

  // The column with the highest value of those that begin in this part, or the one that covers it, or -1
  function highest(values, from, to) {
    let best = -1;
    const first = Math.floor(from), end = Math.min(values.length, Math.max(first + 1, Math.floor(to)));
    for (let n = Math.max(0, first); n < end; n++) if (best < 0 || values[n] > values[best]) best = n;
    return best;
  }

  function drawWaterfall() {
    const context = $("analysis-waterfall").getContext("2d"), {scale, left, width, height} = sizes, {file} = view;
    context.fillStyle = ink.surface;
    context.fillRect(0, 0, context.canvas.width, context.canvas.height);
    context.save();
    context.beginPath();
    context.rect(left, 0, width, height);
    context.clip();
    context.fillStyle = ink.empty;
    context.fillRect(left, 0, width, height);
    context.imageSmoothingEnabled = false;
    const own = pictureNow();
    for (const picture of layers()) drawPicture(context, picture, painted(picture, picture === own ? 0 : Math.round(colors.floor - floorOf(picture).floor)));
    if (own) nameGaps(context, own);
    if (marker) {
      // Open in the middle, so that they do not cover what they show
      const [x, y] = [xOf(marker.hertz), yOf(marker.at)], room = 14 * scale;
      line(context, "#ffffff", [x, -1], [x, y - room]);
      line(context, "#ffffff", [x, y + room], [x, height + 1]);
      line(context, "#ffffff", [left - 1, y], [x - room, y]);
      line(context, "#ffffff", [x + room, y], [left + width + 1, y]);
    }
    if (mouse && mouse.plot === "fft") line(context, "#ffffff80", [left + mouse.x * width, 0], [left + mouse.x * width, height]);
    if (drag && drag.box) drawBox(context, drag.box);
    context.restore();

    const {by, digits} = marksOfTime();
    context.font = `${11 * scale}px ${ink.font}`;
    context.textAlign = "right";
    context.textBaseline = "middle";
    context.fillStyle = ink["ink-2"];
    for (let n = Math.ceil(view.first / file.rate / by - 1e-9); n * by * file.rate <= view.first + view.count; n++) {
      const y = yOf(n * by * file.rate);
      context.fillStyle = ink.axis;
      context.fillRect(left - Math.round(5 * scale), Math.min(height - lineWidth(), Math.round(y)), Math.round(5 * scale), lineWidth());
      context.fillStyle = ink["ink-2"];
      if (y > 20 * scale && y < height - 7 * scale) context.fillText((n * by).toFixed(digits), left - 8 * scale, y);
      else if (y <= 20 * scale && y >= 0 && y < 6 * scale) context.fillText((n * by).toFixed(digits), left - 8 * scale, 7 * scale);
    }
    context.textAlign = "left";
    context.fillText("s", 2 * scale, 7 * scale);
  }

  // Only the cells that are in the range, or else one that is a thousand times too large would have to be cut out by the canvas
  function drawPicture(context, picture, canvas) {
    const {rows, columns, first, count, low, column} = picture, high = count / rows;
    const row = at => limit((at - first) / high, 0, rows), cell = hertz => limit((hertz - low) / column, 0, columns);
    const [top, bottom] = [Math.floor(row(view.first)), Math.ceil(row(view.first + view.count))], [from, to] = [Math.floor(cell(view.low)), Math.ceil(cell(view.high))];
    if (bottom <= top || to <= from) return;
    // The ends of its own picture are those of the plot, whatever the rounding of whole Hz says
    const [x0, x1, y0, y1] = [xOf(low + from * column), xOf(low + to * column), yOf(first + top * high), yOf(first + bottom * high)].map(Math.round);
    context.drawImage(canvas, from, top, to - from, bottom - top, x0, y0, Math.max(1, x1 - x0), Math.max(1, y1 - y0));
  }

  function nameGaps(context, picture) {
    const {scale, left, width} = sizes;
    context.font = `${12 * scale}px ${ink.font}`;
    context.textAlign = "center";
    context.textBaseline = "middle";
    context.fillStyle = "#ffffff";
    for (const [first, count] of picture.missing) {
      const [from, to] = [first, first + count].map(row => limit(yOf(picture.first + row * picture.count / picture.rows), 0, sizes.height));
      if (to - from >= 16 * scale) context.fillText("No samples", left + width / 2, (from + to) / 2);
    }
  }

  // What is not selected gets paler. top and bottom: of the selection, y0 and y1: of the plot
  function shade(context, color, edge, from, to, top, bottom, y0, y1) {
    const {left, width} = sizes, thick = lineWidth(), [x0, x1, above, below] = [from, to, top, bottom].map(Math.round);
    context.fillStyle = color;
    context.globalAlpha = 0.6;
    context.fillRect(left, y0, width, above - y0);
    context.fillRect(left, below, width, y1 - below);
    context.fillRect(left, above, x0 - left, below - above);
    context.fillRect(x1, above, left + width - x1, below - above);
    context.globalAlpha = 1;
    context.fillStyle = edge;
    context.fillRect(x0, above, thick, below - above);
    context.fillRect(x1 - thick, above, thick, below - above);
    context.fillRect(x0, above, x1 - x0, thick);
    context.fillRect(x0, below - thick, x1 - x0, thick);
  }

  // The sides of the selection say how long and how wide it is
  function drawBox(context, box) {
    const {scale, left, width, height} = sizes, [from, to] = [box.low, box.high].map(xOf), [top, bottom] = [box.first, box.first + box.count].map(yOf);
    shade(context, "#000000", "#ffffff", from, to, top, bottom, 0, height);
    const tall = 22 * scale, wide = bandText(box.high - box.low), long = timeText(box.count / view.file.rate);
    if (box.kind === "frequency") label(context, wide, (from + to) / 2, limit(drag.now.y * height, tall, height - tall));
    else if (box.kind === "time") label(context, long, (from + to) / 2, (top + bottom) / 2);
    else {
      // Above it and at its right, or where there is room
      label(context, wide, (from + to) / 2, top >= tall ? top - tall / 2 : bottom + tall <= height ? bottom + tall / 2 : top + tall / 2);
      const half = label(context, long), away = half + 4 * scale, isRight = to + away + half <= left + width, isLeft = from - away - half >= left;
      label(context, long, isRight ? to + away : isLeft ? from - away : (from + to) / 2, (top + bottom) / 2);
    }
  }

  // Returns half of its width. Without a place it is only measured
  function label(context, text, x = null, y = 0) {
    const {scale, left, width} = sizes;
    context.font = `${12 * scale}px ${ink.font}`;
    const half = context.measureText(text).width / 2 + 6 * scale;
    if (x === null) return half;
    const at = limit(x, left + half, left + width - half);
    context.textAlign = "center";
    context.textBaseline = "middle";
    context.fillStyle = ink.accent;
    context.fillRect(at - half, y - 10 * scale, 2 * half, 20 * scale);
    context.fillStyle = ink["on-accent"];
    context.fillText(text, at, y + 0.5 * scale);
    return half;
  }

  // ---- Texts ----

  function showTexts(now) {
    const {file, first, count, low, high} = view, picture = pictureNow(), {picture: asks, fft: asksFft} = requests;
    const digits = digitsFor((high - low) / 100), [from, to] = [first, first + count].map(at => secondsText(at, count / 1000));
    setText($("analysis-times"), `${from} to ${to} s (${timeText(count / file.rate)}),`);
    setText($("analysis-frequencies"), `${(low / MHZ).toFixed(digits)} to ${(high / MHZ).toFixed(digits)} MHz (${bandText(high - low)})`);

    let progress = "";
    if (picture && !picture.done) {
      const part = Math.floor(100 * picture.seen), isSlow = asks && picture.slow;
      if (innerWidth > 480) progress = `Looked at ${part} % of the samples${isSlow ? ", slowly while a recording runs" : ""}`;
      else progress = `${part} % looked at${isSlow ? ", slowly" : ""}`;   // A phone has no room for more
    } else if (!picture && (asks || (waits && !gone))) {
      const isLate = asks && performance.now() - asks.begun > 1000;
      progress = !isLate ? "Looking" : recordings.isAnyRunning() ? "Waiting: a recording goes first" : "Waiting for the server";
    }
    const problem = gone || problems.picture || problems.fft;
    setText($("analysis-progress"), progress);
    $("analysis-problem").hidden = !problem;
    setText($("analysis-why"), problem ? `${problem}.` : "");
    $("analysis-again").hidden = Boolean(gone);
    $("analysis-help").hidden = Boolean(problem);
    setText($("analysis-help"), helpText());

    enable("analysis-back", before.length > 0);
    enable("analysis-all", !isSame(view, all(file)));
    enable("analysis-time-out", count < file.samples);
    enable("analysis-time-in", count > LEAST_SAMPLES);
    enable("analysis-frequency-out", high - low < file.high - file.low);
    enable("analysis-frequency-in", high - low > least(file));
    showPoints(picture);
    showColors();
    showFft(now, picture, asksFft);
    showCursor();
  }

  function helpText() {
    if ($("analysis-plots").matches(":focus-visible:not(.pointed)")) {
      return "Keys: P marks the strongest signal, arrows move the marker, T and F zoom in around it, Shift T and Shift F out, Backspace goes back, 0 shows all";
    }
    const isMove = choice.drag === "move";
    if (finger.matches) return isMove ? "Drag to move, two fingers to zoom" : "Draw a box around a signal to zoom in. Tap it to see its FFT. Two fingers zoom too";
    if (isMove) return "Drag to move, Shift and drag to zoom. The wheel zooms the time, with Shift the frequency";
    return "Drag a box around a signal to zoom in. Click on it to see its FFT. The wheel zooms the time, with Shift the frequency";
  }

  // A button that goes off must not take the keyboard with it
  function enable(id, isPossible) {
    const button = $(id);
    if (!isPossible && document.activeElement === button) $("analysis-plots").focus({preventScroll: true});
    button.disabled = !isPossible;
  }

  function showPoints(picture) {
    const select = $("analysis-points"), {rate, samples} = view.file;
    if (!select.options.length) {
      select.append(Object.assign(recordings.make("option"), {value: "0"}));
      for (let points = LEAST_SAMPLES; points <= MOST_POINTS; points *= 2) select.append(Object.assign(recordings.make("option"), {value: String(points)}));
    }
    for (const option of select.options) {
      const points = Number(option.value);
      if (points) setText(option, `${points}: ${pointsText(points, rate)}`);
      // What it was the last time stays until the next one is known, so that the choice does not change its width all the time
      else if (picture && !choice.points) setText(option, `Auto, ${picture.points}: ${pointsText(picture.points, rate)}`);
      else if (!option.textContent) setText(option, "Auto");
      option.disabled = points > samples;
    }
    if (select.value !== String(choice.points)) select.value = String(choice.points);
  }

  function showFft(now, picture, asksFft) {
    // No digits that nobody can know: a frequency is not much better known than a tenth of a bin
    const {file} = view, bin = now ? file.rate / now.points : 0;
    const hertzText = (hertz, column) => `${(hertz / MHZ).toFixed(Math.max(3, digitsFor(column)))} MHz`;
    $("analysis-unmark").hidden = !marker;
    let moment = "FFT of all of the shown time", detail = "";
    if (marker) {
      const row = now && now.count || marker.cell.count;
      moment = `FFT at ${secondsText(marker.at, row / 2)} s, ${utcText(marker.at)} UTC`;
      if (!isSeen()) moment += ", not in view";
    }
    if (!now) detail = asksFft || requests.picture || waits ? "Not known yet" : marker && !isSeen() ? "Zoom out to see it, or remove the marker" : "";
    else if (now.isMissing) detail = "No samples there: the recording has a gap";
    else {
      // An FFT can be much longer than what is shown. Then it has signals too that were before or after that
      const one = timeText(now.points / file.rate), length = timeText(now.count / file.rate), points = innerWidth > 480 ? `, ${now.points} points` : "";   // as above
      detail = now.each <= 1 ? `One FFT of ${one}` : `Mean and peak of ${length}${now.points > now.count ? `, but each FFT sees ${one}` : ""}`;
      detail += isAcross(now) ? `${points}, ${bandText(bin)} a bin` : ", known for a part of these frequencies";
      if (marker && now.seen < 0.995) detail += `, looked at ${Math.floor(100 * now.seen)} %`;
    }
    setText($("analysis-moment"), moment);
    setText($("analysis-detail"), detail);

    const there = now && !now.isMissing, values = there && (choice.shows === "peak" ? now.peak : now.mean), column = there ? now.column : 1;
    const range = there ? [view.low, view.high].map(hertz => Math.round((hertz - now.low) / column)) : [0, 0], frequencyOf = at => now.low + (at + 0.5) * column;
    const best = there && isAcross(now) ? highest(values, range[0], range[1]) : -1, fine = Math.max(column, bin / 10);
    const top = best < 0 ? -1 : middleOfRun(at => at < range[1] && values[at] === values[best], best);
    setText($("analysis-most"), top < 0 ? "–" : `${hertzText(frequencyOf(top), fine)}, ${levelText(values[top])} dB`);

    // What is at the mouse, or else at the marker
    let what = "Marker", place = "", mean = NaN, peak = NaN, isOne = Boolean(now) && now.each <= 1;
    if (mouse && there && mouse.plot === "fft") {
      const width = (view.high - view.low) / sizes.width, hertz = view.low + mouse.x * (view.high - view.low);
      const at = highest(values, (hertz - width - now.low) / column, (hertz + 2 * width - now.low) / column);
      what = "Mouse";
      if (at >= 0) [place, mean, peak] = [hertzText(column > width ? frequencyOf(at) : hertz, width), now.mean[at], now.peak[at]];
    } else if (mouse && mouse.plot === "waterfall") {
      const at = view.first + mouse.y * view.count, hertz = view.low + mouse.x * (view.high - view.low), below = pictureAt(at, hertz);
      what = "Mouse";
      place = `${secondsText(at, view.count / sizes.height)} s, ${hertzText(hertz, (view.high - view.low) / sizes.width)}`;
      if (below) {
        isOne = below.each <= 1;
        const cell = cellAt(below, at, hertz), n = cell.row * below.columns + cell.column;
        if (below.isMissing[cell.row]) place += ", no samples";
        else [mean, peak] = [below.mean, below.peak].map(all => levelOf(below, all[n]));
      }
    } else if (marker) {
      const at = there && isSeen() ? highest(values, (marker.cell.low - now.low) / column, (marker.cell.high - now.low) / column) : -1;
      place = hertzText(marker.hertz, there ? fine : marker.cell.high - marker.cell.low);
      if (at >= 0) [mean, peak] = [now.mean[at], now.peak[at]];
    }
    for (const id of ["analysis-there", "analysis-levels"]) $(id).classList.toggle("nothing", !place);
    setText($("analysis-mean-name"), isOne ? "level" : "mean");
    $("analysis-peak-part").classList.toggle("nothing", isOne);
    setText($("analysis-what"), what);
    setText($("analysis-place"), place || "–");
    setText($("analysis-mean"), Number.isFinite(mean) ? `${levelText(mean)} dB` : "–");
    setText($("analysis-peak"), Number.isFinite(peak) ? `${levelText(peak)} dB` : "–");
  }

  function showColors() {
    $("analysis-auto").checked = choice.auto;
    for (const name of ["low", "high"]) {
      const input = $(`analysis-${name}`);
      input.disabled = choice.auto;
      if (document.activeElement === input) continue;
      const text = minus(String(colors[name]));
      if (input.value !== text) input.value = text;
      input.removeAttribute("aria-invalid");
    }
  }

  // ---- Mouse, fingers and wheel ----

  // What they do now, or null. {kind: "click", "box", "move" or "pinch", plot, view, marker: as they were, start and now: places in the plot, from 0 to 1}.
  // box: what is selected, {kind: "box", "time" or "frequency", first, count, low, high}
  let drag = null;
  let isShift = false;
  const pointers = new Map();            // that are down, {x, y} in pixels of CSS

  // The place in a plot, from 0 to 1. What is beside it is at its end
  function placeAt({x, y}, plot) {
    const box = $(plot === "fft" ? "analysis-fft" : "analysis-waterfall").getBoundingClientRect(), {scale, left, width, height} = sizes;
    return {x: limit((x - box.left - left / scale) * scale / width, 0, 1), y: limit((y - box.top) * scale / height, 0, 1)};
  }

  const isMoving = (shift = isShift) => (choice.drag === "move") !== shift;

  // The cursor says what a drag would do
  function showCursor(shift = isShift) {
    isShift = shift;
    const moves = drag ? drag.moves : isMoving();
    $("analysis-plots").classList.toggle("pans", moves);
    $("analysis-plots").classList.toggle("held", moves && Boolean(drag));
  }

  // Which part a drag selects. If it is nearly only sideways, all of the time is meant, and if it is nearly only up or down, all frequencies
  function boxOf({start, now, plot}, isMouse) {
    const wide = Math.abs(now.x - start.x) * sizes.width / sizes.scale, high = plot === "fft" ? 0 : Math.abs(now.y - start.y) * sizes.height / sizes.scale;
    // A long line is not quite straight, least of all that of a finger. But a small box around a dot on a phone is still a box, and a wide and flat one is what
    // somebody draws around a packet when much more time is shown. So the mouse has to be straighter sideways than up and down
    const thin = (long, slope) => Math.max(DRAG, long / 50, Math.min(2 * DRAG, long / (isMouse ? slope : 4)));
    if (Math.max(wide, high) < DRAG) return null;
    const kind = high < thin(wide, 50) ? "frequency" : wide < thin(high, 20) ? "time" : "box";
    const [y0, y1] = kind === "frequency" ? [0, 1] : [start.y, now.y].sort((a, b) => a - b), {first, count, low} = view, band = view.high - low;
    const [x0, x1] = kind === "time" ? [0, 1] : [start.x, now.x].sort((a, b) => a - b);
    return {kind, first: first + y0 * count, count: (y1 - y0) * count, low: low + x0 * band, high: low + x1 * band};
  }

  // Two fingers: how far they are from each other, sideways and up and down, and the place between them. Closer than this they say nothing about one of the two
  function holdOf() {
    const [a, b] = [...pointers.values()], apart = name => Math.max(50, Math.abs(a[name] - b[name]));
    return {middle: {x: (a.x + b.x) / 2, y: (a.y + b.y) / 2}, wide: apart("x"), high: apart("y")};
  }

  function dragTo(event) {
    const isMouse = event.pointerType === "mouse", {scale, width, height} = sizes;
    if (drag.kind === "pinch") {
      const {middle: between, wide, high} = holdOf(), {hold} = drag;
      const sideways = (between.x - hold.middle.x) * scale / width, down = (between.y - hold.middle.y) * scale / height;
      const next = zoomAt(drag.view, hold.place, hold.high / high, hold.wide / wide), [middle, count, hertz, band] = middleOf(next);
      return look(viewAt(view.file, middle - down * count, count, hertz - sideways * band, band), REST, false);
    }
    const [x, y] = [event.clientX - drag.x, event.clientY - drag.y];
    if (drag.kind === "click" && Math.hypot(x, y) >= (isMouse && drag.moves ? 3 : DRAG)) drag.kind = drag.moves ? "move" : "box";
    if (drag.kind === "click") return undefined;
    if (drag.kind === "move") {
      const [middle, count, hertz, band] = middleOf(drag.view), down = drag.plot === "fft" ? 0 : Math.round(y * scale) / height;
      return look(viewAt(view.file, middle - down * count, count, hertz - Math.round(x * scale) / width * band, band), REST, false);
    }
    drag.now = placeAt({x: event.clientX, y: event.clientY}, drag.plot);
    drag.box = boxOf(drag, isMouse);
    return draw();
  }

  // As if nothing had been dragged
  function cancel() {
    if (!drag) return;
    const old = drag;
    drag = null;
    if (old.kind === "move" || old.kind === "pinch") look(old.view, 0, false);
    draw();
  }

  function letGo(event) {
    if (!pointers.delete(event.pointerId) || !drag) return;
    const {kind, box, plot, view: old, start} = drag, isMouse = event.pointerType === "mouse";
    drag = null;
    if (kind === "click") {
      // A tap on the marker takes it away, as in Live
      if (!isMouse && plot === "waterfall" && marker && isSeen()) {
        const place = placeOf(marker.at, marker.hertz), {scale, width, height} = sizes;
        if (Math.hypot((place.x - start.x) * width, (place.y - start.y) * height) < 14 * scale) return mark(null);
      }
      if (plot === "fft") markFrequency(start.x, isMouse);
      else markAt(start, isMouse);
    } else if (box) look(viewAt(view.file, box.first + box.count / 2, box.count, (box.low + box.high) / 2, box.high - box.low), 0);
    else if (kind === "move" || kind === "pinch") {
      remember(old);
      ask(0);
    }
    return draw();
  }

  function setUpPlots() {
    const plots = $("analysis-plots"), plotOf = event => $("analysis-fft-box").contains(event.target) ? "fft" : "waterfall";
    plots.addEventListener("pointerdown", event => {
      if (event.isPrimary) pointers.clear();
      plots.classList.add("pointed");
      if (event.button !== 0 || !view || !sizes || pointers.size > 1) return;
      pointers.set(event.pointerId, {x: event.clientX, y: event.clientY});
      plots.setPointerCapture(event.pointerId);
      mouse = null;
      if (pointers.size > 1) {
        // If the first finger has moved something already, that is the beginning of this
        const hold = holdOf(), from = drag ? drag.view : view;
        drag = {kind: "pinch", plot: "waterfall", view: from, moves: true, hold};
        look(from, REST, false);
        hold.place = placeAt(hold.middle, "waterfall");
        return draw();
      }
      const plot = plotOf(event), start = placeAt({x: event.clientX, y: event.clientY}, plot);
      drag = {kind: "click", plot, view, moves: isMoving(event.shiftKey), x: event.clientX, y: event.clientY, start, now: start, box: null};
      return draw();
    });
    plots.addEventListener("pointermove", event => {
      const pointer = pointers.get(event.pointerId), isMouse = event.pointerType === "mouse";
      if (!view || !sizes) return;
      // The page may not hear that the button was let go, if something else was in front of it then
      if (pointer && isMouse && !event.buttons) letGo(event);
      else if (pointer) {
        Object.assign(pointer, {x: event.clientX, y: event.clientY});
        if (drag) dragTo(event);
      } else if (isMouse) {
        const plot = plotOf(event), box = $("analysis-fft").getBoundingClientRect(), x = (event.clientX - box.left) * sizes.scale - sizes.left;
        mouse = x >= 0 && x < sizes.width ? {plot, ...placeAt({x: event.clientX, y: event.clientY}, plot)} : null;
        isShift = event.shiftKey;
        draw();
      }
    });
    plots.addEventListener("pointerup", letGo);
    // Over the FFT a finger that moves up or down moves the page
    plots.addEventListener("pointercancel", event => {
      pointers.delete(event.pointerId);
      cancel();
    });
    plots.addEventListener("pointerleave", event => {
      if (event.pointerType !== "mouse" || drag) return;
      mouse = null;
      draw();
    });

    // Several steps of the wheel one after the other are one step for the way back. When a turn has moved the page, it goes on with that.
    // range: where the turn has got to, not in whole numbers. view: what is shown of that. isShown: it has changed something already
    let turn = null, turned = -Infinity, scrolled = -Infinity;
    window.addEventListener("scroll", event => { scrolled = event.timeStamp; }, {passive: true});
    plots.addEventListener("wheel", event => {
      // With Ctrl it makes the whole page larger
      if (!view || !sizes || drag || event.ctrlKey) return;
      const goesOn = event.timeStamp - turned < 2 * REST && turn.view === view;
      if (!goesOn && event.timeStamp - scrolled < 2 * REST) {
        scrolled = event.timeStamp;
        return;
      }
      const unit = [1, 33, 400][event.deltaMode], plot = plotOf(event), place = placeAt({x: event.clientX, y: event.clientY}, plot), from = goesOn ? turn.range : view;
      let [x, y] = [event.deltaX * unit, event.deltaY * unit];
      // Most browsers turn the wheel sideways for Shift
      if (event.shiftKey && !y) [x, y] = [0, x];
      const isSideways = Math.abs(x) > Math.abs(y), factor = 2 ** (y / 120), isBand = event.shiftKey || plot === "fft";
      const [middle, count, hertz, band] = middleOf(from), range = isSideways ? viewAt(view.file, middle, count, hertz + x * sizes.scale / sizes.width * band, band) :
        isBand ? zoomAt(from, place, 1, factor) : zoomAt(from, place, factor, 1);
      // Where there is nothing to do for it here, the wheel moves the page
      if (isSame(range, from) && !goesOn && (isSideways || y >= 0)) return;
      event.preventDefault();
      const old = view, isShown = goesOn && turn.isShown;
      look(range, REST, !isShown);
      turn = {range, view, isShown: isShown || view !== old};
      turned = event.timeStamp;
    }, {passive: false});

    document.addEventListener("keydown", event => {
      if (!isOpen) return;
      // These are used together with the mouse. With all others somebody works with the keyboard
      if (!["Escape", "Shift", "Control", "Alt", "Meta"].includes(event.key)) plots.classList.remove("pointed");
      if (event.key === "Shift") showCursor(true);
      if (event.key !== "Escape") return;
      // Also when a button has the focus, but not in a field: there it means something else
      if (!drag) return marker && !event.target.closest("input:not([type]), select") ? mark(null) : undefined;
      event.stopPropagation();
      event.preventDefault();
      cancel();
    }, true);
    document.addEventListener("keyup", event => { if (isOpen && event.key === "Shift") showCursor(false); });
    plots.addEventListener("keydown", press);
    for (const name of ["focus", "blur"]) plots.addEventListener(name, draw);
    new ResizeObserver(resize).observe(plots);
    window.addEventListener("resize", resize);
    // The browser may keep a page that somebody has left, for the way back. The server should not go on for it
    window.addEventListener("pagehide", () => ["picture", "fft"].forEach(giveUp));
    window.addEventListener("pageshow", event => { if (event.persisted && isOpen && view) ask(0); });
    for (const query of ["(prefers-color-scheme: dark)", "(pointer: coarse)"]) matchMedia(query).addEventListener("change", draw);
  }

  function press(event) {
    if (!view || drag || event.ctrlKey || event.altKey || event.metaKey) return;
    const by = event.shiftKey ? JUMP : 1, factor = event.shiftKey ? 2 : 0.5;
    const actions = {
      ArrowUp: () => step(-by, 0), ArrowDown: () => step(by, 0), ArrowLeft: () => step(0, -by), ArrowRight: () => step(0, by),
      p: markStrongest, t: () => zoomBy(factor, 1), f: () => zoomBy(1, factor),
      "+": () => zoomBy(0.5, 0.5), "=": () => zoomBy(0.5, 0.5), "-": () => zoomBy(2, 2), _: () => zoomBy(2, 2),
      PageUp: () => move(-0.5, 0, REST), PageDown: () => move(0.5, 0, REST), ",": () => move(0, -0.1, REST), "<": () => move(0, -0.1, REST),
      ".": () => move(0, 0.1, REST), ">": () => move(0, 0.1, REST), Backspace: goBack, 0: () => look(all(view.file), 0),
    };
    const action = actions[event.key.length === 1 ? event.key.toLowerCase() : event.key];
    if (!action) return;
    event.preventDefault();
    action();
  }

  // ---- The choice of a recording ----

  const nameOf = it => `${recordings.timeText(it.utc)[0]}, ${recordings.lengthText(it.seconds)}, ${it.place}`;
  const canBeRead = file => file.samples >= LEAST_SAMPLES;

  // What the list says about a file, always as the same object
  function fileOf(entry, recording) {
    const samples = entry.bytes / 2, old = files.get(entry.url);
    const isOld = old && old.samples === samples && old.rate === entry.rate && old.center === entry.center && old.recording.utc === recording.utc;
    if (isOld) return Object.assign(old, {recording});
    const file = {url: entry.url, recording, samples, center: entry.center, rate: entry.rate, low: Math.ceil(entry.center - entry.rate / 2),
                  high: Math.floor(entry.center + entry.rate / 2), begin: Date.parse(recording.utc)};
    files.set(entry.url, file);
    return file;
  }

  const filesOf = it => (it.files || []).map(entry => fileOf(entry, it));

  function open(file, next = all(file)) {
    const isOther = !view || view.file.recording.url !== file.recording.url;
    if (isOther) [before, marker, view] = [[], null, null];
    gone = "";
    if (view && isSame(whole(next), view)) ask(0);
    else look(next, 0);
    showChoice();
  }

  // Another file of the same recording: the same time, and the frequencies as far as they are there
  function openBeside(file) {
    const {first, count, low, high, file: old} = view, part = file.rate / old.rate, [from, to] = [Math.max(low, file.low), Math.min(high, file.high)];
    const [hertz, width] = to - from >= least(file) ? [(from + to) / 2, to - from] : [(file.low + file.high) / 2, file.high - file.low];
    open(file, viewAt(file, (first + count / 2) * part, count * part, hertz, width));
  }

  function openRecording(url) {
    const it = list.recordings.find(each => each.url === url), own = filesOf(it).filter(canBeRead);
    // The same subchannel, if it has one
    open(own.find(file => view && file.center === view.file.center && file.rate === view.file.rate) || own[0]);
  }

  // ---- The address: #analysis/PLACE/FOLDER/FILE?first=..&count=..&low=..&high=.. ----

  const addressOf = url => `#analysis${url.slice("/recordings".length)}`;

  function showAddress() {
    const {file, first, count, low, high} = view, isAll = isSame(view, all(file));
    const address = `${addressOf(file.url)}${isAll ? "" : `?first=${first}&count=${count}&low=${low}&high=${high}`}`;
    $("tab-analysis").setAttribute("href", address);
    if (address === location.hash) return;
    // No step for the browser: its way back leads to the list. Some allow only so many changes in a minute
    try { history.replaceState(null, "", address); } catch { /* the next one will do */ }
    addressed = location.hash;
  }

  function readAddress() {
    const [, path = "", query = ""] = /^#analysis\/?([^?]*)\??(.*)$/.exec(location.hash) || [], values = new URLSearchParams(query);
    const plain = text => { try { return decodeURIComponent(text); } catch { return text; } };
    const numbers = ["first", "count", "low", "high"].map(name => /^-?\d{1,16}$/.test(values.get(name) || "") ? Number(values.get(name)) : NaN);
    return {path: plain(path), url: `/recordings/${plain(path)}`, numbers, plain};
  }

  let addressed = null;                  // the address that belongs to what is shown. If it is another one, somebody has followed a link or written it

  function followAddress() {
    const {path, url, numbers: [first, count, low, high], plain} = readAddress();
    if (!list || !recorder) return showState(listProblem ? `The list of recordings did not come: ${listProblem}. Trying again.` : "Looking for recordings.");
    addressed = location.hash;
    if (!path) {
      if (view) {
        ask(0);
        return showState("");
      }
      const newest = list.recordings.find(it => filesOf(it).some(canBeRead));
      if (newest) openRecording(newest.url);
      return showState(newest ? "" : nothingText());
    }
    const it = list.recordings.find(each => url.startsWith(`${plain(each.url)}/`)), file = it && filesOf(it).find(each => plain(each.url) === url);
    if (file && canBeRead(file)) {
      const hasTime = first >= 0 && count >= 1, hasBand = low < high && high > file.low && low < file.high, whole = all(file);
      const [from, to] = hasBand ? [Math.max(low, file.low), Math.min(high, file.high)] : [whole.low, whole.high];
      const samples = hasTime ? Math.min(count, file.samples) : file.samples;
      open(file, viewAt(file, (hasTime ? first : 0) + samples / 2, samples, (from + to) / 2, to - from));
      return showState("");
    }
    view = marker = null;
    before = [];
    let text = `This recording is not there any more, or has no such file: ${path}.`;
    if (it && it.state === "running") text = `The recording of ${recordings.timeText(it.utc)[0]} still runs. It can be opened here when it has ended.`;
    else if (it && file) text = "This file has no samples.";
    else if (it && it.problem) text = `This file cannot be opened: ${it.problem}.`;
    else for (const place of list.away) if (path.startsWith(`${place.name}/`)) text = `${place.name} is away: ${place.problem}. So this recording cannot be opened now.`;
    showState(`${text}${list.recordings.some(each => filesOf(each).some(canBeRead)) ? " Choose another one above." : ` ${nothingText()}`}`);
    return showChoice();
  }

  // Why there is nothing to choose
  function nothingText() {
    const runs = list.recordings.some(it => it.state === "running");
    if (runs) return "The recording that runs can be opened here when it has ended.";
    if (list.recordings.length) return "None of the recordings has a file that can be opened.";
    const away = list.away.map(place => `${place.name} is away: ${place.problem}.`).join(" ");
    return `${away || "No recordings yet."} ${recorder.allowed ? "To make one, choose a place and a length in Live, under Record." : "Nobody can make one from here."}`;
  }

  function showState(text) {
    setText($("analysis-state"), text);
    $("analysis-state").hidden = !text;
    $("analysis-work").hidden = !view;
  }

  function showChoice() {
    if (!list) return;
    const select = $("analysis-recording"), box = $("analysis-files"), own = view ? filesOf(view.file.recording) : [];
    const options = list.recordings.map(it => {
      const isPossible = filesOf(it).some(canBeRead);
      const text = it.state === "running" ? `${recordings.timeText(it.utc)[0]}, ${it.place}, still recording` : `${nameOf(it)}${isPossible ? "" : ", no file"}`;
      return {url: it.url, text, isPossible};
    });
    const shown = view && view.file.recording;
    if (view && !options.some(({url}) => url === shown.url)) options.unshift({url: shown.url, text: nameOf(shown), isPossible: true});
    if (!view) options.unshift({url: "", text: "Choose one", isPossible: true});
    const content = JSON.stringify(options);
    if (select.dataset.content !== content) {
      select.dataset.content = content;
      select.replaceChildren(...options.map(({url, text, isPossible}) => Object.assign(recordings.make("option", "", text), {value: url, disabled: !isPossible})));
    }
    select.value = view ? view.file.recording.url : "";
    $("analysis-choice").hidden = !list.recordings.length && !view;

    const names = own.map(file => file.url).join("\n");
    if (box.dataset.names !== names) {
      box.dataset.names = names;
      box.replaceChildren(...own.map(file => {
        const label = recordings.make("label"), input = recordings.make("input"), text = recordings.make("span");
        Object.assign(input, {type: "radio", name: "analysis-file", value: file.url, disabled: !canBeRead(file)});
        input.addEventListener("change", () => openBeside(files.get(file.url)));
        text.append(recordings.make("b", "", `${megahertz(file.center, 3)} MHz`), recordings.make("small", "", `${megahertz(file.rate, 2)} MSPS`));
        label.append(input, text);
        return label;
      }));
    }
    for (const input of box.querySelectorAll("input")) input.checked = Boolean(view) && input.value === view.file.url;

    const it = view && view.file.recording, notes = [];
    if (it && recordings.lossText(it)) notes.push(asSentence(recordings.lossText(it)));
    if (it && !it.clock_set) notes.push("No time server had set the clock, so UTC may be wrong");
    setText($("analysis-note"), notes.join(". "));
    setText($("analysis-connector"), it ? connectorText(it.connector, it.antenna) : "");
    const [clockShort, clockLong] = it ? recordings.clockText(it) : ["", ""];
    setText($("analysis-clock"), clockShort);
    $("analysis-clock").title = clockLong;
    const [savingShort, savingLong] = it ? recordings.savingText(it) : ["", ""];
    setText($("analysis-power-saving"), savingShort);
    $("analysis-power-saving").title = savingLong;
  }

  // ---- What recordings_1_0.js uses ----

  // A new list, or why there is none
  function take(newList, problem, state) {
    [list, listProblem, recorder] = [newList || list, newList && !problem ? "" : problem, state];
    if (!isOpen) return;
    if (!view || !list) return followAddress();
    const it = list.recordings.find(each => each.url === view.file.recording.url), file = it && filesOf(it).find(each => each.url === view.file.url);
    const away = list.away.find(place => place.name === view.file.recording.place), wasGone = gone;
    gone = file === view.file || problem ? "" : away ? `${away.name} is away: ${away.problem}` : "This recording is not there any more";
    // What has failed only because the server or the place was away
    if (!gone && (wasGone || problems.picture || problems.fft)) ask(0);
    showChoice();
    draw();
  }

  function show(open) {
    if (!open) {
      if (!isOpen) return;
      cancel();
      isOpen = false;
      clearTimeout(waits);
      clearTimeout(markWaits);
      giveUp("picture");
      giveUp("fft");
      [mouse, sizes, addressed] = [null, null, null];
      return;
    }
    const isNew = !isOpen;
    isOpen = true;
    if (isNew || addressed !== location.hash) followAddress();
    // It says when the server has kept somebody waiting for more than a second
    else if (requests.picture || requests.fft) draw();
  }

  function choose(name, value) {
    choice[name] = value;
    const {shows, auto, low, high} = choice;
    try { localStorage.setItem("radio_view_analysis", JSON.stringify({shows, auto, low, high})); } catch { /* works without */ }
    if (view) draw();
  }

  const LEVELS = [-200, 20];             // that the ends of the colors can be, in dB
  const areEnds = (low, high) => [low, high].every(Number.isInteger) && low >= LEVELS[0] && low < high && high <= LEVELS[1];

  function takeRange(event) {
    const input = event.target, value = Math.round(parseFloat(input.value.trim().replace("\u2212", "-"))), width = colors.high - colors.low;
    const right = input.id === "analysis-low" ? areEnds(value, LEVELS[1]) : areEnds(LEVELS[0], value);
    input.setAttribute("aria-invalid", String(!right));
    if (!right) return;
    // Who moves both ends begins with one of them, and that may be beyond the other one. Then this one moves along
    if (input.id === "analysis-low") Object.assign(colors, {low: value, high: value < colors.high ? colors.high : Math.min(LEVELS[1], value + width)});
    else Object.assign(colors, {low: value > colors.low ? colors.low : Math.max(LEVELS[0], value - width), high: value});
    choose("low", colors.low);
    choose("high", colors.high);
  }

  function setUp() {
    let saved = {};
    try { saved = JSON.parse(localStorage.getItem("radio_view_analysis")) || {}; } catch { /* without a memory it begins with the usual ones */ }
    if (["peak", "mean"].includes(saved.shows)) choice.shows = saved.shows;
    if (saved.auto === false && areEnds(saved.low, saved.high)) {
      Object.assign(choice, {auto: false, low: saved.low, high: saved.high});
      Object.assign(colors, {low: saved.low, high: saved.high});
    }
    $("analysis-shows").value = choice.shows;
    $("analysis-recording").addEventListener("change", event => {
      openRecording(event.target.value);
      showState("");
    });
    $("analysis-back").addEventListener("click", goBack);
    $("analysis-all").addEventListener("click", () => look(all(view.file), 0));
    for (const [id, time, band] of [["time-out", 2, 1], ["time-in", 0.5, 1], ["frequency-out", 1, 2], ["frequency-in", 1, 0.5]]) {
      $(`analysis-${id}`).addEventListener("click", () => zoomBy(time, band));
    }
    document.querySelectorAll("input[name=analysis-drag]").forEach(input => input.addEventListener("change", () => choose("drag", input.value)));
    $("analysis-points").addEventListener("change", () => {
      choose("points", Number($("analysis-points").value));
      findColors();
      ask(0);
    });
    $("analysis-shows").addEventListener("change", () => {
      choose("shows", $("analysis-shows").value);
      findColors(true);
    });
    $("analysis-auto").addEventListener("change", () => {
      choose("auto", $("analysis-auto").checked);
      // The fixed range begins with what the automatic one was
      for (const name of ["low", "high"]) choose(name, colors[name]);
      findColors(true);
    });
    for (const name of ["low", "high"]) {
      $(`analysis-${name}`).addEventListener("change", takeRange);
      $(`analysis-${name}`).addEventListener("blur", showColors);
    }
    $("analysis-unmark").addEventListener("click", () => {
      mark(null);
      $("analysis-plots").focus({preventScroll: true});
    });
    $("analysis-again").addEventListener("click", () => ask(0));
    setUpPlots();
  }

  return {take, show, setUp, addressOf};
})();
