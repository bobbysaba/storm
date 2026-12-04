// ARCHIVE's lidar scans, as the desktop's: places a lidar scanned from are
// marked while LIDAR is open, and picking one moves the clock to its first
// sweep and opens its scan window (ui/dialogs/lidar_scan_dialog.py). "draw on
// map" puts the sweep on the map as ui/map/lidar_overlay.py draws it. The
// build wrote each sweep's gates (web/replay/lidar.py); the drawing is here.
(function () {
  var cfg = window.STORM_WEB;
  var COLOR = "#9B8FFF";                // the location dots and the scanning strip
  var AX_BG = "#0f0f1a", GRID = "#2a2a3a", TEXT = "#e8eaf0", DIM = "#9a9ab8";
  var STEP = 0.001, STEPS = 60;         // the intensity slider (SNR + 1)
  var HOLD_S = 600;                     // a sweep stays on the map this long
  var MAP_PX = 768;
  var EARTH_M = 6378137, E2 = 0.00669437999014;   // WGS84
  var KEPT = 8;                         // sweeps held
  var FONT = '"Segoe UI", "Helvetica Neue", sans-serif';

  var data = null, asked = null;
  var sweeps = {}, order = [];
  var open = false;                     // LIDAR is open
  var place = null;                     // the picked location
  var clock = 0;
  var index = 0;                        // the window's sweep
  var field = "velocity", steps = 0, limits = null, follow = true, onMap = false;
  var drawn = "";                       // the sweep, field and threshold on the map
  var visible = false;                  // a sweep is on the map
  var shown = null;                     // the window's sweep, decoded
  var view = null;                      // [x0, x1, y0, y1] km on screen
  var mode = "zoom", drag = null;
  var plot = null;                      // where the plot is, for the pointer
  var drawer = {}, els = null;

  function el(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function button(text, tip, onClick, cls) {
    var b = el("button", cls, text);
    b.type = "button";
    b.title = tip;
    b.addEventListener("click", onClick);
    return b;
  }

  function call(fn, args) {
    if (typeof window[fn] === "function") window[fn].apply(null, args);
  }

  function get(path) {
    return fetch(cfg.base + path).then(function (r) {
      if (!r.ok) throw new Error(r.status);
      return r.json();
    });
  }

  function load() {
    if (!asked) {
      asked = get("/archive/lidar").then(function (found) { data = found; return found; });
      asked.catch(function () { asked = null; });
    }
    return asked;
  }

  function decode(text) {
    var bytes = atob(text), out = new Uint8Array(bytes.length);
    for (var i = 0; i < bytes.length; i++) out[i] = bytes.charCodeAt(i);
    return new Float32Array(out.buffer);
  }

  function sweep(token) {
    if (!sweeps[token]) {
      var wanted = sweeps[token] = get("/archive/sweep?i=" + token).then(function (found) {
        Object.keys(found.fields).forEach(function (name) {
          found.fields[name].data = decode(found.fields[name].data);
        });
        order.push(token);
        while (order.length > KEPT) delete sweeps[order.shift()];
        return found;
      });
      wanted.catch(function () { delete sweeps[token]; });
    }
    return sweeps[token];
  }

  // -- the drawer and the markers --------------------------------------------

  function controls() {
    drawer.place = button("Looking for lidar data…", "", function () {
      if (place) call("stormFlyTo", [place.lat, place.lon]);
    }, "sv-lidar-place");
    drawer.warn = el("span", "sv-lidar-warn", "⚠");
    drawer.warn.hidden = true;
    drawer.scans = button("SCANS", "The picked lidar's PPI and sector scans in their own window: field, " +
                          "intensity threshold, readout and zoom, and drawing on the map", showWindow);
    drawer.scans.disabled = true;
    return [drawer.place, drawer.warn, drawer.scans];
  }

  function status() {
    if (place || !data) return;
    var n = data.locations.length;
    drawer.place.textContent = "Pick a lidar on the map (" + n + " location" + (n === 1 ? "" : "s") + ")";
  }

  function markers() {
    var list = open && data ? data.locations : [];
    call("stormSetLidarLocations", [JSON.stringify({ type: "FeatureCollection", features: list.map(function (l) {
      var chosen = l === place;
      return { type: "Feature", geometry: { type: "Point", coordinates: [l.lon, l.lat] },
               properties: { key: l.key, label: l.label, selected: chosen,
                             hover: l.hover + "\n" + (chosen ? "Showing its scans" : "Click to show its scans") } };
    }) })]);
  }

  function setOpen(next) {
    if (next === open) return;
    open = next;
    if (!open) { markers(); return; }
    load().then(function () { status(); markers(); }, function () {
      drawer.place.textContent = "Couldn't load the lidars; close LIDAR and try again";
    });
  }

  function pick(key) {
    if (!data) return;
    var found = data.locations.filter(function (l) { return l.key === key; })[0];
    if (!found) return;
    place = found;
    drawer.place.textContent = place.title;
    drawer.place.title = place.details;
    drawer.scans.disabled = false;
    drawer.warn.hidden = !place.notice;
    if (place.notice) {
      drawer.warn.classList.toggle("error", !place.notice.estimated);
      drawer.warn.title = place.notice.text;
    }
    view = null;
    index = 0;
    follow = true;
    drawn = "";
    call("stormClearLidarImage", []);
    listed(false);
    // to its first sweep, so what was happening then is on screen
    window.StormArchive.jump(Math.ceil(place.scans[0].start));
    window.StormArchive.cover(place.spans, COLOR, place.short);
    markers();
    showWindow();
  }

  // the latest sweep begun by a time (the first before any)
  function indexAt(t) {
    var found = 0;
    place.scans.forEach(function (s, i) { if (s.start <= t) found = i; });
    return found;
  }

  function setTime(t) {
    clock = t;
    if (!place) return;
    if (els && !els.box.hidden && follow) {
      var i = indexAt(clock);
      if (i !== index) { index = i; show(); return; }
    }
    drawMap();
  }

  // -- the sweep on the map -------------------------------------------------

  // the sweep the map should have: the window's, else the clock's
  function mapSweep() {
    if (!place || !onMap) return null;
    if (els && !els.box.hidden) return place.scans[index];
    var best = null;
    place.scans.forEach(function (s) { if (s.start <= clock) best = s; });
    return best && clock - best.end <= HOLD_S ? best : null;
  }

  function threshold() { return steps ? 1 + steps * STEP : null; }

  // the layers pill lists the sweep while one is on the map
  function listed(on) {
    if (on === visible) return;
    visible = on;
    window.StormViewer.layers();
  }

  function drawMap() {
    var wanted = mapSweep();
    var key = wanted ? [wanted.token, field, steps].join() : "";
    if (key === drawn) return;
    drawn = key;
    if (!wanted) { call("stormClearLidarImage", []); listed(false); return; }
    sweep(wanted.token).then(function (s) {
      if (drawn !== key) return;
      var image = render(s);
      if (!image) { call("stormClearLidarImage", []); listed(false); return; }
      call("stormSetLidarImage", [image.url].concat(image.bounds));
      listed(true);
    }, function () { if (drawn === key) drawn = ""; });
  }

  // the field's values with the threshold applied; NaN where there's none
  function values(s, name) {
    var raw = s.fields[name].data, least = threshold();
    if (least === null || !s.fields.intensity) return raw;
    var snr = s.fields.intensity.data;
    return raw.map(function (v, i) { return snr[i] >= least ? v : NaN; });
  }

  function percentile(sorted, p) {
    var at = (sorted.length - 1) * p / 100, low = Math.floor(at);
    return sorted[low] + (at - low) * (sorted[Math.min(low + 1, sorted.length - 1)] - sorted[low]);
  }

  // +-30 m/s for velocity, else the 2nd to 98th percentile
  function defaultRange(name, found) {
    if (name.indexOf("vel") >= 0) return [-30, 30];
    var finite = found.filter(function (v) { return v === v; }).sort();
    if (!finite.length) return [0, 1];
    var low = percentile(finite, 2), high = percentile(finite, 98);
    return [low, high > low ? high : low + 1];
  }

  function palette(name) {
    var colors = data.colors[name.indexOf("vel") >= 0 ? "velocity" : "other"];
    return colors.map(function (c) { return "rgb(" + c + ")"; });
  }

  // gate edges in metres: halfway between centres
  function edges(range) {
    var n = range.length, out = [Math.max(0, range[0] - (range[1] - range[0]) / 2)];
    for (var i = 1; i < n; i++) out.push((range[i] + range[i - 1]) / 2);
    out.push(range[n - 1] + (range[n - 1] - range[n - 2]) / 2);
    return out;
  }

  // every measured cell as a quadrilateral in Web Mercator, each ray from its
  // own position (the truck can move during a sweep)
  function render(s) {
    var name = s.fields[field] ? field : "velocity";
    var found = values(s, name), range = defaultRange(name, found), colors = palette(name);
    var gates = s.range.length, spread = [];
    for (var r = 1; r < s.az.length; r++) {
      var turn = Math.abs(((s.az[r] - s.az[r - 1]) % 360 + 540) % 360 - 180);
      if (turn > 0.05 && turn < 5) spread.push(turn);
    }
    spread.sort(function (a, b) { return a - b; });
    var half = spread.length ? Math.min(spread[spread.length >> 1] / 2, 1) : 0;
    var along = edges(s.range), rays = [];
    var box = [Infinity, -Infinity, Infinity, -Infinity];
    s.az.forEach(function (az, i) {
      if (!s.placed[i] || !(s.el[i] >= 0 && s.el[i] < 89)) return;
      var lat = s.lat[i] * Math.PI / 180;
      // Mercator metres per ground metre, east and north, on the ellipsoid
      var w = 1 - E2 * Math.pow(Math.sin(lat), 2);
      var east = Math.sqrt(w) / Math.cos(lat), north = w * Math.sqrt(w) / (1 - E2) / Math.cos(lat);
      var x = EARTH_M * s.lon[i] * Math.PI / 180;
      var y = EARTH_M * Math.log(Math.tan(Math.PI / 4 + lat / 2));
      var flat = Math.cos(s.el[i] * Math.PI / 180);
      var sides = [az - half, az + half].map(function (b) {
        b *= Math.PI / 180;
        var dx = Math.sin(b) * flat * east, dy = Math.cos(b) * flat * north, end = along[gates];
        [[x + dx * along[0], y + dy * along[0]], [x + dx * end, y + dy * end]].forEach(function (p) {
          box[0] = Math.min(box[0], p[0]); box[1] = Math.max(box[1], p[0]);
          box[2] = Math.min(box[2], p[1]); box[3] = Math.max(box[3], p[1]);
        });
        return [x, y, dx, dy];
      });
      rays.push({ i: i, sides: sides });
    });
    if (!rays.length) return null;
    var span = Math.max(box[1] - box[0], box[3] - box[2], 1) * 1.02;
    var west = (box[0] + box[1] - span) / 2, south = (box[2] + box[3] - span) / 2;
    var canvas = document.createElement("canvas");
    canvas.width = canvas.height = MAP_PX;
    var c = canvas.getContext("2d");
    var px = function (v) { return (v - west) / span * (MAP_PX - 1); };
    var py = function (v) { return (south + span - v) / span * (MAP_PX - 1); };
    rays.forEach(function (ray) {
      var a = ray.sides[0], b = ray.sides[1];
      for (var g = 0; g < gates; g++) {
        var v = found[ray.i * gates + g];
        if (v !== v) continue;
        var color = colorIndex(v, range, name);
        // a clear cell also erases what's under it, as the desktop's does
        c.globalCompositeOperation = color < 0 ? "destination-out" : "source-over";
        c.fillStyle = c.strokeStyle = color < 0 ? "#000" : colors[color];
        c.beginPath();
        c.moveTo(px(a[0] + a[2] * along[g]), py(a[1] + a[3] * along[g]));
        c.lineTo(px(a[0] + a[2] * along[g + 1]), py(a[1] + a[3] * along[g + 1]));
        if (half) {
          c.lineTo(px(b[0] + b[2] * along[g + 1]), py(b[1] + b[3] * along[g + 1]));
          c.lineTo(px(b[0] + b[2] * along[g]), py(b[1] + b[3] * along[g]));
          c.fill();
        } else c.stroke();
      }
    });
    var lon = function (m) { return m / EARTH_M * 180 / Math.PI; };
    var latitude = function (m) { return (2 * Math.atan(Math.exp(m / EARTH_M)) - Math.PI / 2) * 180 / Math.PI; };
    return { url: canvas.toDataURL("image/png"),
             bounds: [lon(west), latitude(south), lon(west + span), latitude(south + span)] };
  }

  // -1: nothing drawn. The desktop's velocity map leaves values beyond its
  // range clear; the other fields take the end colours.
  function colorIndex(v, range, name) {
    if (v !== v || (name.indexOf("vel") >= 0 && (v < range[0] || v > range[1]))) return -1;
    return Math.max(0, Math.min(255, Math.floor((v - range[0]) / (range[1] - range[0]) * 256)));
  }

  // -- the scan window --------------------------------------------------------

  function build() {
    var box = el("div", "sv-window");
    box.id = "sv-scans";
    box.setAttribute("role", "dialog");
    box.setAttribute("aria-label", "Lidar scans");
    var head = el("div", "sv-window-head");
    var titles = el("div", "sv-window-titles");
    var title = el("div", "sv-window-title"), subtitle = el("div", "sv-window-sub");
    titles.append(title, subtitle);
    var shut = button("×", "Close", close, "sv-window-close");
    shut.setAttribute("aria-label", "Close lidar scans");
    head.append(titles, shut);

    var row = el("div", "sv-scan-row");
    var fields = el("select");
    fields.title = "The field shown, as the lidar recorded it";
    fields.setAttribute("aria-label", "Field");
    var intensity = el("label", "sv-intensity", "min intensity");
    intensity.title = "Hide gates whose intensity (the file's SNR + 1) is below this: the noise beyond the " +
      "aerosol layer. Noise sits near 1.000; about 1.005–1.02 usually clears it.";
    var slider = el("input");
    slider.type = "range";
    slider.min = 0;
    slider.max = STEPS;
    slider.value = steps;
    var level = el("span", "", "off");
    intensity.append(slider, level);
    var colours = el("label", "sv-intensity", "colours");
    var low = el("input"), high = el("input");
    [low, high].forEach(function (input, i) {
      input.type = "number";
      input.step = "any";
      input.title = i ? "Its high end" : "The colour scale's low end";
      input.setAttribute("aria-label", input.title);
      colours.appendChild(input);
    });
    var reset = button("RESET COLOURS", "Back to the field's usual colour range",
                       function () { limits = null; paint(); }, "sv-window-button");
    var map = el("label", "sv-check"), mapBox = el("input");
    mapBox.type = "checkbox";
    mapBox.checked = onMap;
    map.title = "Draw the scan shown here on the map, with this field and threshold";
    map.append(mapBox, document.createTextNode("draw on map"));
    row.append(fields, intensity, colours, reset, map);

    var stepper = el("div", "sv-scan-row");
    var before = button("◀", "The scan before", function () { step(-1); }, "sv-window-button");
    var list = el("select");
    list.title = "This lidar's scans from here";
    list.setAttribute("aria-label", "Scan");
    var after = button("▶", "The scan after", function () { step(1); }, "sv-window-button");
    var clocked = el("label", "sv-check"), followBox = el("input");
    followBox.type = "checkbox";
    clocked.title = "Show the scan at the archive clock as it moves";
    clocked.append(followBox, document.createTextNode("follow the clock"));
    var tools = el("span", "sv-scan-tools");
    var modes = {};
    ["zoom", "pan"].forEach(function (name) {
      modes[name] = button(name.toUpperCase(), name === "zoom" ? "Drag a box to zoom to it (the wheel zooms too)"
                           : "Drag to move the view", function () { mode = name; pressed(); }, "sv-window-button");
      tools.appendChild(modes[name]);
    });
    tools.appendChild(button("HOME", "Back to the whole scan (or double-click)",
                             function () { view = null; paint(); }, "sv-window-button"));
    stepper.append(before, list, after, clocked, tools);

    var area = el("div", "sv-winds-area");
    var canvas = el("canvas");
    canvas.setAttribute("role", "img");
    var note = el("div", "sv-series-note");
    area.append(canvas, note);
    var read = el("div", "sv-window-read sv-scan-read");
    box.append(head, row, stepper, area, read);
    document.body.appendChild(box);
    els = { box: box, title: title, subtitle: subtitle, fields: fields, slider: slider, level: level,
            low: low, high: high, map: mapBox, before: before, list: list, after: after, follow: followBox,
            modes: modes, canvas: canvas, note: note, read: read };

    fields.addEventListener("change", function () { field = fields.value; limits = null; paint(); drawMap(); });
    slider.addEventListener("input", function () {
      steps = +slider.value;
      level.textContent = steps ? threshold().toFixed(3) : "off";
      paint();
      drawMap();
    });
    [low, high].forEach(function (input) {
      input.addEventListener("change", function () {
        var from = parseFloat(low.value), to = parseFloat(high.value);
        if (to > from) { limits = [from, to]; paint(); }
      });
    });
    mapBox.addEventListener("change", function () { onMap = mapBox.checked; drawn = "-"; drawMap(); });
    list.addEventListener("change", function () { follow = false; index = +list.value; show(); });
    followBox.addEventListener("change", function () {
      follow = followBox.checked;
      if (follow) { index = indexAt(clock); show(); }
    });
    canvas.addEventListener("pointerdown", press);
    canvas.addEventListener("pointermove", move);
    canvas.addEventListener("pointerup", release);
    canvas.addEventListener("pointercancel", function () { drag = null; paint(); });
    canvas.addEventListener("dblclick", function () { view = null; paint(); });
    canvas.addEventListener("wheel", wheel, { passive: false });
    new ResizeObserver(paint).observe(area);
    pressed();
  }

  function pressed() {
    Object.keys(els.modes).forEach(function (name) {
      els.modes[name].classList.toggle("on", name === mode);
      els.modes[name].setAttribute("aria-pressed", name === mode);
    });
  }

  function showWindow() {
    if (!place) return;
    if (!els) build();
    els.box.hidden = false;
    els.list.textContent = "";
    place.scans.forEach(function (s, i) { els.list.add(new Option(s.describe, i)); });
    index = indexAt(clock);
    show();
  }

  function step(delta) {
    var next = Math.max(0, Math.min(place.scans.length - 1, index + delta));
    if (next === index) return;
    follow = false;                     // picking a scan stops following the clock
    index = next;
    show();
  }

  function show() {
    var scan = place.scans[index];
    els.list.value = index;
    els.follow.checked = follow;
    els.map.checked = onMap;
    els.before.disabled = index === 0;
    els.after.disabled = index === place.scans.length - 1;
    els.title.textContent = place.title + "  ·  " + scan.describe;
    var utc = function (t) { return new Date(t * 1000).toISOString(); };
    els.subtitle.textContent = utc(scan.start).slice(0, 10) + " " + utc(scan.start).slice(11, 19) + "–" +
      utc(scan.end).slice(11, 19) + "Z  ·  " + place.heading;
    els.note.textContent = "Loading…";
    els.note.hidden = false;
    els.read.textContent = "";
    shown = null;
    drawMap();
    paint();
    sweep(scan.token).then(function (s) {
      if (!place || place.scans[index] !== scan) return;
      shown = s;
      els.note.hidden = true;
      if (!s.fields[field]) field = s.fields.velocity ? "velocity" : Object.keys(s.fields)[0];
      els.fields.textContent = "";
      Object.keys(s.fields).forEach(function (name) {
        var label = name.replace(/_/g, " "), units = s.fields[name].units;
        label = label.charAt(0).toUpperCase() + label.slice(1);
        els.fields.add(new Option(units ? label + " (" + units + ")" : label, name));
      });
      els.fields.value = field;
      els.slider.disabled = !s.fields.intensity;
      paint();
    }, function () {
      if (place && place.scans[index] === scan) els.note.textContent = "Couldn't load this scan.";
    });
  }

  // -- the plot: km east and north of the lidar, north up ---------------------

  // cell corners, (rays + 1) by (gates + 1), as the desktop's scan_edges
  function corners(s) {
    if (s.corners) return s.corners;
    var along = edges(s.range), n = s.az.length;
    var az = [];
    s.az.forEach(function (a, i) {
      var v = a * Math.PI / 180;
      if (i) v -= 2 * Math.PI * Math.round((v - az[i - 1]) / (2 * Math.PI));
      az.push(v);
    });
    var one = Math.PI / 180;
    var first = n > 1 ? az[1] - az[0] : one, last = n > 1 ? az[n - 1] - az[n - 2] : one;
    var located = s.lat.every(function (v) { return v !== null; }) && s.lon.every(function (v) { return v !== null; });
    var x = [], y = [], outer = 0;
    for (var i = 0; i <= n; i++) {
      var bearing = i === 0 ? az[0] - first / 2 : i === n ? az[n - 1] + last / 2 : (az[i] + az[i - 1]) / 2;
      var r = Math.min(i, n - 1);
      var flat = Math.cos(s.el[r] * Math.PI / 180) / 1000;
      // the truck moves: each ray from where it was, against the first fix
      var east = located ? (s.lon[r] - s.lon[0]) * 111.32 * Math.cos(s.lat[0] * Math.PI / 180) : 0;
      var north = located ? (s.lat[r] - s.lat[0]) * 111.32 : 0;
      var xs = new Float32Array(along.length), ys = new Float32Array(along.length);
      along.forEach(function (d, g) {
        xs[g] = d * flat * Math.sin(bearing) + east;
        ys[g] = d * flat * Math.cos(bearing) + north;
      });
      outer = Math.max(outer, Math.hypot(xs[along.length - 1], ys[along.length - 1]));
      x.push(xs);
      y.push(ys);
    }
    s.corners = { x: x, y: y, outer: outer, along: along };
    return s.corners;
  }

  function paint() {
    if (!els || els.box.hidden) return;
    var canvas = els.canvas, ratio = window.devicePixelRatio || 1;
    var w = canvas.clientWidth, h = canvas.clientHeight;
    if (!w || !h) return;
    canvas.width = Math.round(w * ratio);
    canvas.height = Math.round(h * ratio);
    var c = canvas.getContext("2d");
    c.setTransform(ratio, 0, 0, ratio, 0, 0);
    c.clearRect(0, 0, w, h);
    plot = null;
    if (!shown) return;
    var found = values(shown, field), range = limits || defaultRange(field, found), colors = palette(field);
    if (document.activeElement !== els.low) els.low.value = +range[0].toPrecision(4);
    if (document.activeElement !== els.high) els.high.value = +range[1].toPrecision(4);
    var cells = corners(shown), gates = shown.range.length, n = shown.az.length;

    // equal scales both ways, the whole scan to start
    var left = 40, right = w - 66, top = 6, bottom = h - 32;
    // the whole range circle around the lidar, as the desktop opens
    var reach = cells.outer * 1.1;
    var home = view || [-reach, reach, -reach, reach];
    var scale = Math.min((right - left) / (home[1] - home[0] || 1), (bottom - top) / (home[3] - home[2] || 1));
    var cx = (home[0] + home[1]) / 2, cy = (home[2] + home[3]) / 2;
    var seen = [cx - (right - left) / 2 / scale, cx + (right - left) / 2 / scale,
                cy - (bottom - top) / 2 / scale, cy + (bottom - top) / 2 / scale];
    var X = function (km) { return left + (km - seen[0]) * scale; };
    var Y = function (km) { return bottom - (km - seen[2]) * scale; };
    c.fillStyle = AX_BG;
    c.fillRect(left, top, right - left, bottom - top);
    c.save();
    c.beginPath();
    c.rect(left, top, right - left, bottom - top);
    c.clip();
    c.lineWidth = 0.4;
    for (var r = 0; r < n; r++) {
      for (var g = 0; g < gates; g++) {
        var color = colorIndex(found[r * gates + g], range, field);
        if (color < 0) continue;
        c.fillStyle = c.strokeStyle = colors[color];
        c.beginPath();
        c.moveTo(X(cells.x[r][g]), Y(cells.y[r][g]));
        c.lineTo(X(cells.x[r][g + 1]), Y(cells.y[r][g + 1]));
        c.lineTo(X(cells.x[r + 1][g + 1]), Y(cells.y[r + 1][g + 1]));
        c.lineTo(X(cells.x[r + 1][g]), Y(cells.y[r + 1][g]));
        c.fill();
        c.stroke();                     // no seams between cells
      }
    }
    // range rings and bearings
    var outer = cells.outer;
    var every = [0.5, 1, 2, 5, 10].filter(function (s) { return outer / s <= 6; })[0] || 20;
    c.strokeStyle = GRID;
    c.lineWidth = 0.6;
    c.font = "10px " + FONT;
    c.textAlign = "center";
    c.fillStyle = DIM;
    for (var km = every; km <= outer + 1e-9; km += every) {
      c.beginPath();
      c.arc(X(0), Y(0), km * scale, 0, 2 * Math.PI);
      c.stroke();
      c.fillText(km + " km", X(0), Y(km) - 2);
    }
    for (var az = 0; az < 360; az += 45) {
      c.beginPath();
      c.moveTo(X(0), Y(0));
      c.lineTo(X(outer * Math.sin(az * Math.PI / 180)), Y(outer * Math.cos(az * Math.PI / 180)));
      c.stroke();
    }
    c.strokeStyle = TEXT;
    c.lineWidth = 1.2;
    c.beginPath();
    c.moveTo(X(0) - 4, Y(0)); c.lineTo(X(0) + 4, Y(0));
    c.moveTo(X(0), Y(0) - 4); c.lineTo(X(0), Y(0) + 4);
    c.stroke();
    if (drag && mode === "zoom") {
      c.setLineDash([4, 3]);
      c.strokeRect(drag.x, drag.y, drag.to[0] - drag.x, drag.to[1] - drag.y);
      c.setLineDash([]);
    }
    c.restore();

    c.strokeStyle = GRID;
    c.lineWidth = 1;
    c.strokeRect(left, top, right - left, bottom - top);
    c.fillStyle = TEXT;
    var tick = [0.1, 0.2, 0.5, 1, 2, 5, 10, 20].filter(function (s) { return s * scale >= 40; })[0] || 50;
    var written = function (v) { return +v.toFixed(1); };
    c.textAlign = "center";
    for (var tx = Math.ceil(seen[0] / tick) * tick; tx <= seen[1]; tx += tick)
      c.fillText(written(tx), X(tx), bottom + 12);
    c.fillText("km east", (left + right) / 2, bottom + 27);
    c.textAlign = "right";
    for (var ty = Math.ceil(seen[2] / tick) * tick; ty <= seen[3]; ty += tick)
      c.fillText(written(ty), left - 4, Y(ty) + 3);
    c.save();
    c.translate(10, (top + bottom) / 2);
    c.rotate(-Math.PI / 2);
    c.textAlign = "center";
    c.fillText("km north", 0, 0);
    c.restore();
    var bar = right + 8;
    for (var p = 0; p < bottom - top; p++) {
      c.fillStyle = colors[Math.max(0, Math.min(255, Math.floor((1 - p / (bottom - top)) * 256)))];
      c.fillRect(bar, top + p, 10, 1.5);
    }
    c.fillStyle = TEXT;
    c.textAlign = "left";
    var span = range[1] - range[0], decade = Math.pow(10, Math.floor(Math.log10(span / 7)));
    var each = [1, 2, 2.5, 5, 10].filter(function (m) { return m * decade >= span / 7; })[0] * decade;
    for (var value = Math.ceil(range[0] / each) * each; value <= range[1] + each * 1e-6; value += each) {
      var at = bottom - (value - range[0]) / span * (bottom - top);
      c.fillText(+value.toPrecision(4), bar + 13, Math.min(bottom, Math.max(top + 8, at + 3)));
    }
    var units = shown.fields[field].units;
    c.save();
    c.translate(w - 5, (top + bottom) / 2);
    c.rotate(-Math.PI / 2);
    c.textAlign = "center";
    c.fillText(units ? field + " (" + units + ")" : field, 0, 0);
    c.restore();
    canvas.setAttribute("aria-label", els.title.textContent + ", " + field);
    plot = { seen: seen, scale: scale, left: left, bottom: bottom, found: found, cells: cells };
  }

  function kmAt(px, py) {
    return [plot.seen[0] + (px - plot.left) / plot.scale, plot.seen[2] + (plot.bottom - py) / plot.scale];
  }

  // what's under the pointer, as the desktop words it
  function readout(x, y) {
    var s = shown, cells = plot.cells, along = cells.along, gates = s.range.length;
    var best = null, near = Infinity;
    for (var r = 0; r < s.az.length; r++) {
      for (var g = 0; g < gates; g++) {
        // the cell's centre
        var dx = (cells.x[r][g] + cells.x[r][g + 1] + cells.x[r + 1][g] + cells.x[r + 1][g + 1]) / 4 - x;
        var dy = (cells.y[r][g] + cells.y[r][g + 1] + cells.y[r + 1][g] + cells.y[r + 1][g + 1]) / 4 - y;
        var far = dx * dx + dy * dy;
        if (far < near) { near = far; best = [r, g]; }
      }
    }
    if (!best || near > Math.max(0.05, Math.pow(Math.hypot(x, y) * 0.03, 2))) return "";
    var ray = best[0], gate = best[1], at = ray * gates + gate, value = plot.found[at];
    var text = "range " + (s.range[gate] / 1000).toFixed(2) + " km  az " + ((s.az[ray] % 360 + 360) % 360).toFixed(1) +
      "°  height " + (s.range[gate] * Math.sin(s.el[ray] * Math.PI / 180)).toFixed(0) + " m  " +
      (s.lat[ray] === null ? "" : s.lat[ray].toFixed(4) + ", " + s.lon[ray].toFixed(4) + "  ") +
      (value !== value ? "masked" : field + " " + value.toFixed(2));
    if (s.fields.intensity) text += "  intensity " + s.fields.intensity.data[at].toFixed(4);
    return text;
  }

  function press(e) {
    if (e.button !== 0 || !plot) return;
    els.canvas.setPointerCapture(e.pointerId);
    drag = { x: e.offsetX, y: e.offsetY, to: [e.offsetX, e.offsetY], seen: plot.seen.slice(), scale: plot.scale };
  }

  function move(e) {
    if (!plot) return;
    if (!drag) {
      var at = kmAt(e.offsetX, e.offsetY);
      els.read.textContent = readout(at[0], at[1]);
      return;
    }
    drag.to = [e.offsetX, e.offsetY];
    if (mode === "pan") {
      var dx = (e.offsetX - drag.x) / drag.scale, dy = (e.offsetY - drag.y) / drag.scale;
      view = [drag.seen[0] - dx, drag.seen[1] - dx, drag.seen[2] + dy, drag.seen[3] + dy];
    }
    paint();
  }

  function release(e) {
    if (!drag) return;
    var moved = drag;
    drag = null;
    if (Math.abs(e.offsetX - moved.x) < 6 || Math.abs(e.offsetY - moved.y) < 6) {
      if (plot) {                       // a tap reads the point
        var at = kmAt(e.offsetX, e.offsetY);
        els.read.textContent = readout(at[0], at[1]);
      }
    } else if (mode === "zoom") {
      var a = kmAt(moved.x, moved.y), b = kmAt(e.offsetX, e.offsetY);
      view = [Math.min(a[0], b[0]), Math.max(a[0], b[0]), Math.min(a[1], b[1]), Math.max(a[1], b[1])];
    }
    paint();
  }

  function wheel(e) {
    if (!plot) return;
    e.preventDefault();
    var factor = e.deltaY < 0 ? 0.8 : 1.25, at = kmAt(e.offsetX, e.offsetY), seen = plot.seen;
    view = [at[0] - (at[0] - seen[0]) * factor, at[0] + (seen[1] - at[0]) * factor,
            at[1] - (at[1] - seen[2]) * factor, at[1] + (seen[3] - at[1]) * factor];
    paint();
  }

  function close() {
    if (!els || els.box.hidden) return false;
    els.box.hidden = true;
    drawn = "-";
    drawMap();                          // the map goes back to the clock's sweep
    return true;
  }

  window.StormLidar = {
    start: function () { if (cfg.lidar) load().then(status, function () {}); },
    controls: controls,
    setOpen: setOpen,
    setTime: setTime,
    pick: pick,
    close: close,
    isOpen: function () { return !!els && !els.box.hidden; },
    onMap: function () { return visible; },
  };
})();
