// Observation trails, ARCHIVE only: the controls at the bottom of the VEHICLES
// panel (ui/controls/trail_controls.py) and the trails themselves, as
// core/trails.py builds them. The server works out each quantity's values once
// (web/replay/archive.py); this windows them to the visitor's clock.
(function (root) {
  var cfg = root.STORM_WEB;
  var EMPTY = '{"type":"FeatureCollection","features":[]}';
  var GROUPS = [["Measured", ["temperature", "dewpoint", "rh", "pressure", "wind_speed"]],
                ["Thermodynamic", ["theta", "theta_v", "theta_e", "theta_w", "mixing_ratio"]],
                ["Kinematic", ["u", "v"]]];
  var MAX_POINTS = 600, BARBS_PER_TRAIL = 15, BIN_TARGET = 10, MS_TO_KT = 1.943844;
  var REBUILD_MS = 250;

  // -- building, with no page: a test runs these against the Python --------

  // the first row whose time is >= t (after: > t)
  function search(rows, t, after) {
    var lo = 0, hi = rows.length;
    while (lo < hi) {
      var mid = (lo + hi) >> 1;
      if (after ? rows[mid][0] <= t : rows[mid][0] < t) lo = mid + 1; else hi = mid;
    }
    return lo;
  }

  function median(list) {
    var s = list.slice().sort(function (a, b) { return a - b; }), n = s.length;
    return n % 2 ? s[(n - 1) / 2] : (s[n / 2 - 1] + s[n / 2]) / 2;
  }

  function percentile(sorted, p) {
    var at = (sorted.length - 1) * p / 100, lo = Math.floor(at), hi = Math.ceil(at);
    return sorted[lo] + (sorted[hi] - sorted[lo]) * (at - lo);
  }

  function valueRange(kind, values) {
    if (!values.length) return null;
    var s = values.slice().sort(function (a, b) { return a - b; });
    var lo = percentile(s, 2), hi = percentile(s, 98);
    if (kind === "diverging") {
      var edge = Math.max(Math.abs(lo), Math.abs(hi), 0.5);
      return [-edge, edge];
    }
    if (hi - lo < 1e-6) { lo -= 0.5; hi += 0.5; }
    return [lo, hi];
  }

  function niceStep(span, target) {
    var raw = span / Math.max(target, 1), magnitude = Math.pow(10, Math.floor(Math.log10(raw)));
    var steps = [1, 2, 2.5, 5, 10];
    for (var i = 0; i < steps.length; i++) if (steps[i] * magnitude >= raw) return steps[i] * magnitude;
    return 10 * magnitude;
  }

  function round(x, places) {
    var f = Math.pow(10, places);
    return Math.round(x * f) / f;
  }

  function binEdges(lo, hi, diverging) {
    var step, edges = [], k;
    if (diverging) {
      var edge = Math.max(Math.abs(lo), Math.abs(hi));
      step = niceStep(2 * edge, BIN_TARGET);
      var n = Math.ceil(edge / step - 0.5);
      for (k = -n - 1; k <= n; k++) edges.push(round((k + 0.5) * step, 10));
      return edges;
    }
    step = niceStep(hi - lo, BIN_TARGET);
    var first = Math.floor(lo / step) * step, last = Math.ceil(hi / step) * step;
    var count = Math.max(1, Math.round((last - first) / step));
    for (k = 0; k <= count; k++) edges.push(round(first + k * step, 10));
    return edges;
  }

  // MapLibre stops [v0, c0, v1, c1, ...] drawing the scale as bands
  function colorStops(kind, colors, lo, hi) {
    var edges = binEdges(lo, hi, kind === "diverging"), bands = edges.length - 1;
    var gap = (edges[bands] - edges[0]) * 1e-6, stops = [];
    for (var i = 0; i < bands; i++) {
      var c = colors[Math.round((i + 0.5) / bands * 100)];
      stops.push(edges[i] + (i ? gap : 0), c, edges[i + 1], c);
    }
    return { stops: stops, edges: edges };
  }

  function clockText(t) { return new Date(t * 1000).toISOString().slice(11, 19) + "Z"; }

  // rows are [time, lat, lon, value, wind m/s, wind direction], by vehicle
  function build(data, ids, start, end, barbs) {
    var features = [], shown = [];
    ids.forEach(function (id) {
      var all = data[id] || [];
      var lo = search(all, start, false), hi = search(all, end, true);
      if (hi - lo < 2) return;
      var rows = all.slice(lo, hi).filter(function (r) { return r[1] !== null && r[2] !== null; });
      if (rows.length > MAX_POINTS) {
        var every = (rows.length - 1) / (MAX_POINTS - 1), kept = [];
        for (var k = 0; k < MAX_POINTS; k++) kept.push(rows[Math.round(k * every)]);
        rows = kept;
      }
      if (rows.length < 2) return;
      if (barbs) {
        // the first wind at or after each multiple, so barbs stay put as the clock runs
        var spacingS = (end - start) / BARBS_PER_TRAIL, last = null;
        rows.forEach(function (r) {
          var slot = Math.floor(r[0] / spacingS);
          if (slot === last || r[4] === null || r[5] === null) return;
          last = slot;
          var kt = r[4] * MS_TO_KT;
          features.push({ type: "Feature", geometry: { type: "Point", coordinates: [r[2], r[1]] },
            properties: { kind: "barb", img: "barb-" + (kt >= 2.5 ? 5 * Math.round(kt / 5) : 0),
                          dir: r[5] % 360, kt: Math.round(kt), vehicle: id, sr: false, t: clockText(r[0]) } });
        });
      }
      var spacing = [];
      for (var i = 1; i < rows.length; i++) spacing.push(rows[i][0] - rows[i - 1][0]);
      var gap = Math.max(120, 5 * median(spacing));
      for (var j = 0; j < rows.length - 1; j++) {
        if (spacing[j] > gap) continue;        // don't bridge a gap in the data
        var a = rows[j], b = rows[j + 1];
        if (a[3] === null && b[3] === null) continue;
        var value = a[3] === null ? b[3] : b[3] === null ? a[3] : (a[3] + b[3]) / 2;
        shown.push(value);
        features.push({ type: "Feature",
          geometry: { type: "LineString", coordinates: [[a[2], a[1]], [b[2], b[1]]] },
          properties: { kind: "trail", v: round(value, 3), vehicle: id, t: clockText(b[0]) } });
      }
    });
    return { collection: { type: "FeatureCollection", features: features }, values: shown };
  }

  var lib = { build: build, valueRange: valueRange, colorStops: colorStops };
  if (typeof module === "object" && module.exports) { module.exports = lib; return; }

  // -- the controls -----------------------------------------------------------

  var meta = null;          // from the archive's index
  var source = null;        // time, selected: given by archive.js
  var on = false, quantity = "", minutes = 15, barbs = false;
  var data = {};            // by quantity, once fetched
  var asked = {};
  var edges = [], stops = [];
  var due = 0;
  var els = {};

  function el(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function check(label, changed, tip) {
    var wrap = el("label", "sv-check");
    var box = el("input");
    box.type = "checkbox";
    box.addEventListener("change", function () { changed(box.checked); });
    wrap.append(box, document.createTextNode(label));
    if (tip) wrap.title = tip;
    return wrap;
  }

  function buildControls() {
    var panel = els.panel = el("div", "sv-trails");
    var row = el("div", "sv-trail-row");
    var show = check("show trails", function (checked) {
      on = checked;
      els.quantity.hidden = els.window.hidden = els.options.hidden = !on;
      draw();
    }, "Each vehicle's recent path, colored by the chosen quantity");
    els.quantity = el("select", "sv-trail-quantity");
    els.quantity.setAttribute("aria-label", "What colors the trails");
    els.quantity.title = "What colors the trails (measured, or derived from each observation's own " +
      "pressure: nothing is assumed)";
    els.quantity.addEventListener("change", function () { quantity = els.quantity.value; draw(); });
    els.window = el("select");
    els.window.setAttribute("aria-label", "How far back the trails reach");
    els.window.title = "How far back the trails reach from the archive clock";
    els.window.addEventListener("change", function () { minutes = Number(els.window.value); draw(); });
    row.append(show, els.quantity, els.window);

    var options = els.options = el("div", "sv-trail-options");
    var checks = el("div", "sv-trail-row");
    checks.appendChild(check("wind barbs", function (checked) { barbs = checked; draw(); },
      "Measured wind along each trail (knots; half barb 5, full 10, flag 50)"));
    var scale = el("div", "sv-trail-row");
    els.bar = el("canvas", "sv-trail-bar");
    els.units = el("span", "sv-trail-units");
    scale.append(els.bar, els.units);
    els.status = el("div", "sv-trail-status");
    options.append(checks, scale, els.status);
    els.quantity.hidden = els.window.hidden = options.hidden = true;
    panel.hidden = true;
    panel.append(row, options);
    // the bar has no width until the panel is open
    new ResizeObserver(paintBar).observe(els.bar);
    return panel;
  }

  // the archive's index says what there is
  function setUp(trails, from) {
    meta = trails;
    source = from;
    if (!meta) return;
    var byKey = {};
    meta.quantities.forEach(function (q) { byKey[q[0]] = q; });
    meta.byKey = byKey;
    GROUPS.forEach(function (g) {
      var group = el("optgroup");
      group.label = g[0];
      g[1].forEach(function (key) {
        if (byKey[key]) group.appendChild(new Option(byKey[key][1], key));
      });
      els.quantity.appendChild(group);
    });
    quantity = els.quantity.value = meta.default;
    meta.windows.forEach(function (m) { els.window.add(new Option("last " + m + " min", m)); });
    els.window.value = minutes;
    els.panel.hidden = false;
  }

  function map(collection, colors, units, label) {
    if (typeof root.stormSetTrails === "function") root.stormSetTrails(collection, colors, units, label);
  }

  function fetchQuantity(key) {
    if (asked[key]) return;
    asked[key] = true;
    fetch(cfg.base + "/archive/trails?q=" + encodeURIComponent(key))
      .then(function (r) {
        if (!r.ok) throw new Error(r.status);
        return r.json();
      })
      .then(function (found) { data[key] = found; draw(); })
      .catch(function () {
        asked[key] = false;
        els.status.textContent = "Couldn't load the trails. Try again in a moment.";
      });
  }

  // at most one rebuild per REBUILD_MS while the clock runs
  function draw() {
    if (!meta || due) return;
    due = setTimeout(redraw, REBUILD_MS);
  }

  function redraw() {
    due = 0;
    if (!on) { map(EMPTY, [], "", ""); return; }
    var q = meta.byKey[quantity], found = data[quantity];
    if (!found) {
      fetchQuantity(quantity);
      els.status.textContent = "Loading…";
      return;
    }
    // the vehicles picked in the panel when any are, else all of them
    var picked = source.selected().filter(function (id) { return found[id]; });
    var end = source.time() / 1000;
    var built = build(found, picked.length ? picked : Object.keys(found), end - minutes * 60, end, barbs);
    var range = valueRange(q[3], built.values);
    var scale = range ? colorStops(q[3], meta.colors[q[3]], range[0], range[1]) : { stops: [], edges: [] };
    stops = scale.stops;
    edges = scale.edges;
    map(JSON.stringify(built.collection), stops, q[2], q[1]);
    els.units.textContent = stops.length ? q[2] : "";
    els.status.textContent = built.values.length ? ""
      : "No " + q[1].toLowerCase() + " in the last " + minutes + " min";
    paintBar();
  }

  // the scale's bands with each edge labeled, as many labels as fit
  function paintBar() {
    var canvas = els.bar, width = canvas.clientWidth, height = canvas.clientHeight;
    if (!width) return;
    var ratio = root.devicePixelRatio || 1;
    canvas.width = width * ratio;
    canvas.height = height * ratio;
    var paint = canvas.getContext("2d"), style = getComputedStyle(canvas);
    paint.scale(ratio, ratio);
    paint.clearRect(0, 0, width, height);
    if (stops.length < 4) return;
    var lo = edges[0], hi = edges[edges.length - 1];
    var x = function (value) { return (value - lo) / (hi - lo) * width; };
    for (var i = 0; i < edges.length - 1; i++) {
      paint.fillStyle = stops[i * 4 + 1];
      paint.fillRect(x(edges[i]), 0, x(edges[i + 1]) - x(edges[i]) + 0.5, 9);
    }
    var step = Math.abs(edges[1] - edges[0]), places = step >= 1 ? 0 : step >= 0.1 ? 1 : 2;
    var texts = edges.map(function (e) { return e.toFixed(places); });
    paint.font = "9px sans-serif";
    var widest = Math.max.apply(null, texts.map(function (t) { return paint.measureText(t).width; })) + 6;
    var every = 1;
    while (every < texts.length && width / Math.max(1, (texts.length - 1) / every) < widest) every++;
    paint.fillStyle = paint.strokeStyle = style.color;
    texts.forEach(function (text, n) {
      if (n % every && n !== texts.length - 1) return;
      var at = x(edges[n]), w = paint.measureText(text).width;
      paint.fillText(text, Math.min(Math.max(0, at - w / 2), width - w), height - 2);
      paint.fillRect(Math.min(at, width - 1), 9, 1, 2);
    });
  }

  root.StormTrails = { build: buildControls, setUp: setUp, draw: draw, lib: lib };
})(typeof window === "object" ? window : { STORM_WEB: {} });
