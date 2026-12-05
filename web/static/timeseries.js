// The vehicle timeseries window, drawn as the desktop's
// (ui/dialogs/vehicle_timeseries_dialog.py): temperature and dewpoint, wind
// speed and direction, and pressure, for up to three vehicles.
(function () {
  var cfg = window.STORM_WEB;
  // the dialog's own colors
  var AX_BG = "#0f0f1a", BORDER = "#2a2a40", MUTED = "#666688";
  var TEMP = "#ff5555", DEWP = "#55cc66", WSPD = "#4fc3f7", WDIR = "#ffa040", PRES = "#ce93d8";
  var VEHICLE_COLORS = ["#ff6b6b", "#4fc3f7", "#81c784", "#ffd54f", "#ce93d8",
                        "#ff8a65", "#4db6ac", "#f06292", "#aed581", "#4dd0e1"];
  var MOST = 3;
  var DASHES = [[], [6, 3], [2, 3]];            // by the slot a vehicle holds
  var GLYPHS = ["━━", "╌╌", "┈┈"];
  var GAP_S = 30;                               // a longer silence breaks the line
  var POLL_MS = 2000;
  var FONT = '"Segoe UI", "Helvetica Neue", sans-serif';

  var box, head, pills, canvas, readout, note;
  var ids = [];             // vehicles with data, in first-seen order
  var enabled = {};         // id -> slot
  var primary = "";
  var data = {};            // id -> rows [epoch, temp, dew, kt, direction, mb]
  var asked = {};           // id -> a request is out
  var tempUnit = "°F";
  var localClock = null;
  var generation = 0;       // a reply for the data before a reset is dropped
  var timer = null;
  var view = null;          // [from, to] epoch seconds when zoomed, else null
  var cursor = null;        // epoch seconds under the pointer
  var drag = null;          // [from, to] of a zoom being dragged out
  var plot = null;          // where the panels are: {left, right, w, h}

  function el(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function build() {
    box = el("div");
    box.id = "sv-series";
    box.setAttribute("role", "dialog");
    box.setAttribute("aria-label", "Vehicle timeseries");
    var top = el("div", "sv-series-head");
    head = el("span", "sv-series-title");
    var shut = el("button", "sv-series-close", "×");
    shut.type = "button";
    shut.setAttribute("aria-label", "Close timeseries");
    shut.addEventListener("click", close);
    top.append(head, shut);
    pills = el("div", "sv-series-pills");
    var area = el("div", "sv-series-area");
    canvas = el("canvas");
    readout = [el("div", "sv-series-read"), el("div", "sv-series-read"), el("div", "sv-series-read")];
    note = el("div", "sv-series-note");
    area.append(canvas, readout[0], readout[1], readout[2], note);
    box.append(top, pills, area);
    box.hidden = true;
    document.body.appendChild(box);
    new ResizeObserver(draw).observe(area);
    canvas.addEventListener("pointermove", move);
    canvas.addEventListener("pointerleave", function () {
      if (drag) return;
      cursor = null;
      draw();
    });
    canvas.addEventListener("pointerdown", function (e) {
      var t = timeAt(e);
      if (e.button !== 0 || t === null) return;
      canvas.setPointerCapture(e.pointerId);
      drag = [t, t];
      cursor = t;
      draw();
    });
    canvas.addEventListener("pointerup", release);
    canvas.addEventListener("pointercancel", function () { drag = null; draw(); });
    canvas.addEventListener("dblclick", function () { view = null; draw(); });
    canvas.addEventListener("wheel", wheel, { passive: false });
    if (window.StormShell) window.StormShell.escapers.push(close);
    else document.addEventListener("keydown", function (e) { if (e.key === "Escape") close(); });
  }

  // vehicle: the one asked for, selected alone. met: every vehicle with data.
  function open(vehicle, met) {
    if (!box) build();
    reset();
    met = Array.from(new Set([vehicle].concat(met)));
    ids = ids.filter(function (id) { return met.indexOf(id) >= 0; });
    met.forEach(function (id) { if (ids.indexOf(id) < 0) ids.push(id); });
    primary = vehicle;
    enabled = {};
    enabled[vehicle] = 0;
    view = cursor = drag = null;
    box.hidden = false;
    shutFocus();
    buildPills();
    clearInterval(timer);
    timer = setInterval(poll, POLL_MS);
    poll();
    draw();
  }

  function shutFocus() { box.querySelector(".sv-series-close").focus({ preventScroll: true }); }

  function close() {
    if (!box || box.hidden) return false;
    box.hidden = true;
    clearInterval(timer);
    data = {};
    asked = {};
    generation++;
    return true;
  }

  // the server is starting its picture over: what was fetched is out of date
  function reset() {
    data = {};
    asked = {};
    generation++;
    view = cursor = drag = null;
    if (box && !box.hidden) draw();
  }

  function poll() {
    Object.keys(enabled).forEach(function (id) {
      if (asked[id]) return;
      asked[id] = true;
      var from = generation, have = data[id] || [];
      var since = have.length ? have[have.length - 1][0] : 0;
      // ARCHIVE: nothing later than the visitor's clock.
      var when = window.StormArchive ? window.StormArchive.time() : localClock;
      var query = new URLSearchParams({ id: id, since: since });
      if (when != null) query.set("until", when / 1000);
      if (window.StormShell) query.set("format", "series");
      fetch(cfg.base + "/vehicle/history?" + query)
        .then(function (r) { return r.ok ? r.json() : null; })
        .then(function (found) {
          if (from !== generation) return;
          asked[id] = false;
          if (!found) return;
          tempUnit = found.temp;
          var fresh = !data[id];
          data[id] = (data[id] || []).concat(found.rows);
          if (fresh || found.rows.length) draw();
        })
        .catch(function () { if (from === generation) asked[id] = false; });
    });
  }

  function colorOf(id) { return VEHICLE_COLORS[ids.indexOf(id) % VEHICLE_COLORS.length]; }

  function buildPills() {
    pills.textContent = "";
    var full = Object.keys(enabled).length >= MOST;
    ids.forEach(function (id) {
      var on = id in enabled, color = colorOf(id);
      var b = el("button", "sv-series-pill", id);
      b.type = "button";
      b.setAttribute("aria-pressed", on ? "true" : "false");
      b.style.borderColor = on ? color : color + "55";
      b.style.background = on ? color : "transparent";
      b.style.color = on ? "#0a0a0f" : color;
      b.disabled = !on && full;
      b.addEventListener("click", function () { toggle(id); });
      pills.appendChild(b);
    });
  }

  function toggle(id) {
    if (id in enabled) delete enabled[id];
    else {
      var taken = Object.keys(enabled).map(function (k) { return enabled[k]; });
      for (var slot = 0; slot < MOST; slot++) {
        if (taken.indexOf(slot) < 0) { enabled[id] = slot; break; }
      }
      poll();
    }
    buildPills();
    draw();
  }

  function shown() {
    return ids.filter(function (id) { return id in enabled && (data[id] || []).length; });
  }

  function bounds(list) {
    var lo = Infinity, hi = -Infinity;
    list.forEach(function (id) {
      lo = Math.min(lo, data[id][0][0]);
      hi = Math.max(hi, data[id][data[id].length - 1][0]);
    });
    return [lo, hi > lo ? hi : lo + 60];
  }

  function clock(t, seconds) {
    return new Date(t * 1000).toISOString().slice(11, seconds ? 19 : 16);
  }

  // round tick values covering lo..hi
  function ticks(lo, hi, most) {
    var raw = (hi - lo) / most, power = Math.pow(10, Math.floor(Math.log10(raw)));
    var step = [1, 2, 2.5, 5, 10].map(function (m) { return m * power; })
      .filter(function (s) { return s >= raw; })[0];
    var out = [];
    for (var v = Math.ceil(lo / step) * step; v <= hi + step * 1e-6; v += step) out.push(+v.toFixed(6));
    return out;
  }

  // the values' range over the whole series, with a margin, as matplotlib's
  function range(list, columns) {
    var lo = Infinity, hi = -Infinity;
    list.forEach(function (id) {
      data[id].forEach(function (row) {
        columns.forEach(function (c) {
          if (row[c] === null) return;
          if (row[c] < lo) lo = row[c];
          if (row[c] > hi) hi = row[c];
        });
      });
    });
    if (lo > hi) return [0, 1];
    var pad = (hi - lo) * 0.05 || 0.5;
    return [lo - pad, hi + pad];
  }

  function draw() {
    if (!box || box.hidden) return;
    var wide = canvas.parentNode.clientWidth, high = canvas.parentNode.clientHeight;
    var dpr = window.devicePixelRatio || 1;
    if (!wide || !high) return;
    canvas.width = Math.round(wide * dpr);
    canvas.height = Math.round(high * dpr);
    var g = canvas.getContext("2d");
    g.setTransform(dpr, 0, 0, dpr, 0, 0);
    var list = shown();
    note.hidden = list.length > 0;
    note.textContent = Object.keys(enabled).length ? "Loading…" : "Pick a vehicle above";
    readout.forEach(function (r) { r.hidden = !list.length; });
    plot = null;
    if (!list.length) { head.textContent = ""; return; }

    var anchor = list.indexOf(primary) >= 0 ? primary : list[0];
    var rows = data[anchor];
    head.textContent = anchor + "  ·  " + rows.length + " obs  ·  " + clock(rows[0][0]) + " – " +
      clock(rows[rows.length - 1][0]) + " UTC" + (list.length > 1 ? "  ·  +" + (list.length - 1) + " more" : "");

    var span = view || bounds(list);
    var left = Math.max(46, wide * 0.08), right = wide - Math.max(46, wide * 0.08);
    // three panels with a gap for each one's readout, and the time axis below
    var top = 6, bottom = 58, gap = Math.max(26, high * 0.07);
    var h = (high - top - bottom - 2 * gap) / 3;
    plot = { left: left, right: right, top: top, end: top + 3 * h + 2 * gap };
    var x = function (t) { return left + (t - span[0]) / (span[1] - span[0]) * (right - left); };

    var every = [60, 120, 300, 600, 900, 1800, 3600, 7200]
      .filter(function (s) { return (span[1] - span[0]) / s <= Math.max(3, (right - left) / 90); })[0] || 10800;
    var times = [];
    for (var t = Math.ceil(span[0] / every) * every; t <= span[1]; t += every) times.push(t);

    var panels = [
      { columns: [1, 2], colors: [TEMP, DEWP], unit: tempUnit },
      { columns: [3], colors: [WSPD], unit: "kt" },
      { columns: [5], colors: [PRES], unit: "mb" }
    ];
    panels.forEach(function (panel, p) {
      var y0 = top + p * (h + gap), found = range(list, panel.columns);
      var y = function (v) { return y0 + h - (v - found[0]) / (found[1] - found[0]) * h; };
      g.fillStyle = AX_BG;
      g.fillRect(left, y0, right - left, h);
      g.lineWidth = 0.7;
      g.strokeStyle = BORDER;
      g.fillStyle = MUTED;
      g.font = "11px " + FONT;
      g.textBaseline = "middle";
      g.textAlign = "right";
      ticks(found[0], found[1], Math.max(2, Math.floor(h / 30))).forEach(function (v) {
        line(g, left, y(v), right, y(v));
        g.fillText(String(v), left - 5, y(v));
      });
      times.forEach(function (t) { line(g, x(t), y0, x(t), y0 + h); });
      g.strokeRect(left, y0, right - left, h);
      side(g, panel.unit, 10, y0 + h / 2);
      if (p === 1) {                        // direction, on its own axis at the right
        g.textAlign = "left";
        [0, 90, 180, 270, 360].forEach(function (v) {
          g.fillText(String(v), right + 5, y0 + h - v / 360 * h);
        });
        side(g, "deg", wide - 8, y0 + h / 2);
      }

      g.save();
      g.beginPath();
      g.rect(left, y0, right - left, h);
      g.clip();
      list.forEach(function (id) {
        var slot = enabled[id], series = data[id];
        panel.columns.forEach(function (c, i) {
          g.setLineDash(DASHES[slot]);
          g.strokeStyle = panel.colors[i];
          g.lineWidth = (list.length === 1 ? 1.9 : 1.6) * (i ? 0.85 : 1);
          g.globalAlpha = i ? 0.85 : 1;
          g.beginPath();
          var pen = false, last = 0;
          series.forEach(function (row) {
            if (row[c] === null) { pen = false; return; }
            if (pen && row[0] - last <= GAP_S) g.lineTo(x(row[0]), y(row[c]));
            else g.moveTo(x(row[0]), y(row[c]));
            pen = true;
            last = row[0];
          });
          g.stroke();
          dots(g, series, c, x, y, (list.length === 1 ? 4.8 : 3.4) * (i ? 0.8 : 1));
        });
        g.setLineDash([]);
        g.globalAlpha = 0.75;
        if (p === 1) {
          g.fillStyle = WDIR;
          series.forEach(function (row) {
            if (row[4] === null) return;
            marker(g, slot, x(row[0]), y0 + h - row[4] / 360 * h);
          });
        }
        g.globalAlpha = 1;
      });
      if (drag) {
        g.fillStyle = "rgba(255,255,255,0.12)";
        g.fillRect(x(Math.min(drag[0], drag[1])), y0, Math.abs(x(drag[1]) - x(drag[0])), h);
      }
      g.restore();
    });

    g.fillStyle = MUTED;
    g.font = "11px " + FONT;
    g.textAlign = "center";
    g.textBaseline = "top";
    times.forEach(function (t) { g.fillText(clock(t), x(t), plot.end + 5); });
    g.fillText("Time (UTC)", (left + right) / 2, plot.end + 20);

    var snap = cursor === null ? null : nearest(data[anchor], cursor)[0];
    if (snap !== null && snap >= span[0] && snap <= span[1]) {
      g.strokeStyle = "rgba(255,255,255,0.4)";
      g.lineWidth = 1;
      for (var p = 0; p < 3; p++) line(g, x(snap), top + p * (h + gap), x(snap), top + p * (h + gap) + h);
    }
    // under each panel's own readout: the first two in the gaps, pressure at the bottom
    [top + h + gap / 2, top + 2 * h + 1.5 * gap, high - 10].forEach(function (y, i) {
      readout[i].style.top = y + "px";
    });
    fillReadouts(list);
  }

  // a dot at every observation: one path of round-capped points
  function dots(g, series, c, x, y, size) {
    g.setLineDash([]);
    g.lineCap = "round";
    g.lineWidth = size;
    g.beginPath();
    series.forEach(function (row) {
      if (row[c] === null) return;
      var px = x(row[0]), py = y(row[c]);
      g.moveTo(px, py);
      g.lineTo(px + 0.01, py);
    });
    g.stroke();
    g.lineCap = "butt";
  }

  function line(g, x0, y0, x1, y1) {
    g.beginPath();
    g.moveTo(x0, y0);
    g.lineTo(x1, y1);
    g.stroke();
  }

  function side(g, text, x, y) {
    g.save();
    g.translate(x, y);
    g.rotate(-Math.PI / 2);
    g.textAlign = "center";
    g.fillStyle = MUTED;
    g.font = "12px " + FONT;
    g.fillText(text, 0, 0);
    g.restore();
  }

  // direction's marker: circle, triangle, square, by slot
  function marker(g, slot, x, y) {
    g.beginPath();
    if (slot === 0) g.arc(x, y, 1.9, 0, 7);
    else if (slot === 1) { g.moveTo(x, y - 2.4); g.lineTo(x + 2.2, y + 1.6); g.lineTo(x - 2.2, y + 1.6); }
    else g.rect(x - 1.7, y - 1.7, 3.4, 3.4);
    g.fill();
  }

  function nearest(rows, t) {
    var lo = 0, hi = rows.length - 1;
    while (hi - lo > 1) {
      var mid = (lo + hi) >> 1;
      if (rows[mid][0] < t) lo = mid; else hi = mid;
    }
    return t - rows[lo][0] <= rows[hi][0] - t ? rows[lo] : rows[hi];
  }

  function addSpan(node, text, color) {
    var s = el("span", "", text);
    s.style.color = color;
    node.appendChild(s);
  }

  // each vehicle's values at the cursor, or "--" without one
  function fillReadouts(list) {
    readout.forEach(function (r) { r.textContent = ""; });
    var anchor = list.indexOf(primary) >= 0 ? primary : list[0];
    if (cursor !== null) addSpan(readout[0], clock(nearest(data[anchor], cursor)[0], true) + " UTC", MUTED);
    list.forEach(function (id) {
      var row = cursor === null ? null : nearest(data[id], cursor);
      var value = function (c, digits, unit) {
        return !row || row[c] === null ? "--" : row[c].toFixed(digits) + unit;
      };
      var color = function (c) { return row ? c : MUTED; };
      var parts = [
        [[" T:" + value(1, 0, tempUnit), color(TEMP)], [" Td:" + value(2, 0, tempUnit), color(DEWP)]],
        [[" " + value(3, 0, "kt"), color(WSPD)], [" ● " + value(4, 0, "°"), color(WDIR)]],
        [[" " + value(5, 1, "mb"), color(PRES)]]
      ];
      parts.forEach(function (values, i) {
        var group = el("span");
        addSpan(group, GLYPHS[enabled[id]] + " " + id, colorOf(id));
        values.forEach(function (v) { addSpan(group, v[0], v[1]); });
        readout[i].appendChild(group);
      });
    });
  }

  function timeAt(e) {
    if (!plot) return null;
    var r = canvas.getBoundingClientRect();
    var px = e.clientX - r.left, py = e.clientY - r.top;
    if (px < plot.left || px > plot.right || py < plot.top || py > plot.end) return null;
    var span = view || bounds(shown());
    return span[0] + (px - plot.left) / (plot.right - plot.left) * (span[1] - span[0]);
  }

  function move(e) {
    var t = timeAt(e);
    if (t === null) {
      if (!drag && cursor !== null) { cursor = null; draw(); }
      return;
    }
    cursor = t;
    if (drag) drag[1] = t;
    draw();
  }

  function release() {
    if (!drag) return;
    var span = view || bounds(shown());
    var from = Math.min(drag[0], drag[1]), to = Math.max(drag[0], drag[1]);
    drag = null;
    if (to - from >= (span[1] - span[0]) * 0.01) view = [from, to];
    draw();
  }

  function wheel(e) {
    var t = timeAt(e);
    if (t === null) return;
    e.preventDefault();
    var all = bounds(shown()), span = view || all;
    var scale = e.deltaY < 0 ? 0.8 : 1.25;
    var from = Math.max(all[0], t - (t - span[0]) * scale), to = Math.min(all[1], t + (span[1] - t) * scale);
    if (to - from < 20) return;
    view = from <= all[0] && to >= all[1] ? null : [from, to];
    draw();
  }

  function setClock(when) {
    var rewind = localClock != null && when < localClock;
    localClock = when;
    if (rewind && box && !box.hidden) {
      reset();
      poll();
    }
  }

  window.StormTimeseries = { open: open, close: close, reset: reset, setClock: setClock };
})();
