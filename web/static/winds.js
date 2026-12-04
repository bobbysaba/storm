// ARCHIVE's lidar wind profiles, as the desktop's VAD window
// (ui/dialogs/vad_dialog.py): a hodograph of one profile or every profile as
// time-height, with the minimum intensity slider and the parameters. The
// build worked the parameters out with core/vad.py for each slider position
// (web/replay/profiles.py); this filters levels and draws.
(function () {
  var cfg = window.STORM_WEB;
  // the dialog's own colors
  var AX_BG = "#0f0f1a", BORDER = "#2a2a40", MUTED = "#666688", TEXT = "#e8eaf0", ACCENT = "#ff6b35";
  var RING = "#556080", RING_TEXT = "#aaaacc", RM = "#ff6b6b";
  var LAYERS = [["#ff6b6b", 0, 3], ["#ffd700", 3, 6], ["#4fc3f7", 6, 9], ["#888899", 9, 99]];
  // the parameter table's rows: shear, SRH, GRW, SRW
  var ROWS = [["0-1 km", "shear_0_1", "srh_0_1", "grw_0_1", "srw_0_1"],
              ["0-3 km", "shear_0_3", "srh_0_3", "grw_0_3", "srw_0_3"],
              ["0-6 km", "bwd_0_6", null, "grw_0_6", "srw_0_6"]];
  var THRESHOLDS = { srh_0_1: [100, 200, 400], srh_0_3: [150, 300, 500], shear_0_1: [15, 25, 35],
                     shear_0_3: [20, 30, 45], bwd_0_6: [30, 40, 50], srw_0_1: [15, 25, 35],
                     srw_0_3: [15, 25, 35], srw_0_6: [15, 25, 35] };
  var LEVEL_COLORS = ["#f9ca24", "#f0932b", "#eb4d4b"];
  var FONT = '"Segoe UI", "Helvetica Neue", sans-serif';
  var MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

  var data = null, asked = null;
  var els = null, picker = null;
  var clock = 0;
  var source = null;            // the instrument shown
  var step = 0;                 // the intensity slider
  var floor = null;             // data.floors[step]
  var shown = [];               // profiles with levels left: {t, h, u, v, wd, ws}
  var at = 0;
  var view = "hodograph";
  var grid = null;
  var plot = null;              // where the axes are, for the pointer
  var hover = null;             // the level under it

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

  function load() {
    if (!asked) {
      asked = fetch(cfg.base + "/archive/winds").then(function (r) {
        if (!r.ok) throw new Error(r.status);
        return r.json();
      }).then(function (found) { data = found; return found; });
      asked.catch(function () { asked = null; });
    }
    return asked;
  }

  function hhmm(t) { return new Date(t * 1000).toISOString().slice(11, 16).replace(":", ""); }

  function dated(t) {
    var d = new Date(t * 1000);
    return hhmm(t) + "Z " + ("0" + d.getUTCDate()).slice(-2) + " " + MONTHS[d.getUTCMonth()] + " " +
      d.getUTCFullYear();
  }

  // -- which instrument -----------------------------------------------------

  function choose() {
    if (!picker) {
      picker = el("dialog", "sv-pick");
      picker.setAttribute("aria-label", "Lidar wind profiles");
      document.body.appendChild(picker);
    }
    picker.textContent = "";
    var form = el("form");
    form.method = "dialog";
    var label = el("label", "", "Instrument");
    var select = el("select");
    label.appendChild(select);
    var wrong = el("div", "sv-pick-wrong", "Loading…");
    var row = el("div", "sv-pick-row");
    var go = el("button", "sv-pick-go", "OK");
    go.type = "submit";
    go.value = "ok";
    go.disabled = true;
    row.append(button("Cancel", "Close", function () { picker.close(); }), go);
    form.append(label, wrong, row);
    picker.appendChild(form);
    picker.onclose = function () {
      if (picker.returnValue === "ok" && data) open(select.value);
    };
    picker.returnValue = "";
    picker.showModal();
    load().then(function (found) {
      Object.keys(found.sources).sort().forEach(function (key) {
        var s = found.sources[key];
        select.add(new Option(s.name + "  (" + s.profiles.length + " profiles)", key));
      });
      wrong.textContent = "";
      go.disabled = false;
    }, function () { wrong.textContent = "Couldn't load the wind profiles. Close this and try again."; });
  }

  // -- the window ------------------------------------------------------------

  function build() {
    var box = el("div", "sv-window");
    box.id = "sv-winds";
    box.setAttribute("role", "dialog");
    box.setAttribute("aria-label", "VAD wind profile");
    var head = el("div", "sv-window-head");
    var titles = el("div", "sv-window-titles");
    var title = el("div", "sv-window-title"), valid = el("div", "sv-window-sub");
    titles.append(title, valid);
    var scrub = el("div", "sv-scrub");
    var slider = el("input");
    slider.type = "range";
    slider.setAttribute("aria-label", "Profile time");
    var ticks = el("div", "sv-scrub-ticks");
    scrub.append(slider, ticks);
    var intensity = el("label", "sv-intensity", "min intensity");
    intensity.title = "Hide levels whose intensity (the lidar's SNR + 1) is below this: above the aerosol " +
      "layer a VAD fits noise. All the way left shows every level.";
    var floorSlider = el("input");
    floorSlider.type = "range";
    floorSlider.min = 0;
    var floorValue = el("span");
    intensity.append(floorSlider, floorValue);
    var views = el("div", "sv-views");
    var buttons = {
      hodograph: button("HODOGRAPH", "The chosen profile's hodograph", function () { setView("hodograph"); },
                        "sv-window-button"),
      time_height: button("TIME–HEIGHT", "Every profile: wind speed shaded, with barbs. Click to choose a profile.",
                          function () { setView("time_height"); }, "sv-window-button"),
    };
    views.append(buttons.hodograph, buttons.time_height);
    var save = button("SAVE", "Save the plot as a picture", savePlot, "sv-window-button");
    var shut = button("×", "Close", close, "sv-window-close");
    shut.setAttribute("aria-label", "Close wind profiles");
    head.append(titles, scrub, intensity, views, save, shut);
    var area = el("div", "sv-winds-area");
    var canvas = el("canvas");
    canvas.setAttribute("role", "img");
    area.appendChild(canvas);
    var read = el("div", "sv-window-read");
    var tables = el("div", "sv-params");
    box.append(head, area, read, tables);
    document.body.appendChild(box);
    els = { box: box, title: title, valid: valid, scrub: scrub, slider: slider, ticks: ticks,
            floor: floorSlider, floorValue: floorValue, intensity: intensity, views: views, buttons: buttons,
            canvas: canvas, read: read, tables: tables };
    slider.addEventListener("input", function () { select(+slider.value); });
    floorSlider.addEventListener("input", function () { setFloor(+floorSlider.value); });
    canvas.addEventListener("pointermove", point);
    canvas.addEventListener("pointerdown", function (e) {
      if (view !== "time_height" || !plot) return point(e);
      var t = plot.timeAt(e.offsetX);
      if (t === null) return;
      var best = 0;
      shown.forEach(function (p, i) { if (Math.abs(p.t - t) < Math.abs(shown[best].t - t)) best = i; });
      select(best);
    });
    canvas.addEventListener("pointerleave", function () { hover = null; read.textContent = ""; draw(); });
    new ResizeObserver(draw).observe(area);
  }

  function open(key) {
    if (!els) build();
    source = data.sources[key];
    els.title.textContent = "VAD  ·  " + source.name;
    els.box.hidden = false;
    els.floor.max = data.steps;
    els.floor.value = data.default;
    els.intensity.hidden = !source.profiles.some(function (p) { return p.i; });
    view = "hodograph";
    shown = [];
    setFloor(data.default);
  }

  // the latest profile at or before a time (the first when all are later)
  function indexAt(t) {
    var i = 0;
    while (i + 1 < shown.length && shown[i + 1].t <= t) i++;
    return i;
  }

  function setFloor(next) {
    var was = shown.length ? shown[at].t : clock;
    step = next;
    floor = source.floors[step];
    var least = step ? 1 + step * data.step : null;
    els.floorValue.textContent = least ? least.toFixed(3) : "off";
    shown = floor.profiles.map(function (n, k) {
      var p = source.profiles[n];
      var q = { t: p.t, h: [], u: [], v: [], wd: [], ws: [], params: source.params[floor.params[k]] };
      p.h.forEach(function (h, i) {
        if (least !== null && p.i && !(p.i[i] >= least)) return;
        var d = p.wd[i] * Math.PI / 180;
        q.h.push(h);
        q.u.push(-p.ws[i] * Math.sin(d));
        q.v.push(-p.ws[i] * Math.cos(d));
        q.wd.push(p.wd[i]);
        q.ws.push(p.ws[i]);
      });
      return q;
    });
    grid = null;
    hover = null;
    els.slider.max = Math.max(0, shown.length - 1);
    els.scrub.hidden = els.views.hidden = shown.length < 2;
    if (!shown.length) {
      els.valid.textContent = "No levels above this intensity";
      els.tables.textContent = "";
      draw();
      return;
    }
    select(indexAt(was));
  }

  function select(i) {
    at = i;
    hover = null;
    els.slider.value = i;
    els.valid.textContent = "Valid " + dated(shown[at].t);
    // the first, the last, the chosen and a few between
    var count = shown.length, every = Math.max(2, Math.floor(count / 4)), marks = {};
    for (var n = 0; n < count; n += count <= 5 ? 1 : every) marks[n] = true;
    marks[0] = marks[count - 1] = marks[at] = true;
    els.ticks.textContent = "";
    Object.keys(marks).map(Number).sort(function (a, b) { return a - b; }).forEach(function (n) {
      els.ticks.appendChild(el("span", n === at ? "on" : "", hhmm(shown[n].t) + "Z"));
    });
    tables();
    draw();
  }

  function setView(next) {
    view = next;
    hover = null;
    els.read.textContent = "";
    draw();
  }

  function tables() {
    var p = shown[at].params;
    var table = el("table");
    var head = table.insertRow();
    ["", "Shear", "SRH", "GRW", "SRW"].forEach(function (name) { head.appendChild(el("th", "", name)); });
    ROWS.forEach(function (row) {
      var tr = table.insertRow();
      tr.appendChild(el("th", "", row[0]));
      row.slice(1).forEach(function (key) {
        var value = key ? p[key] : null, cell = el("td", "", "—");
        if (value !== null && value !== undefined) {
          cell.textContent = value.toFixed(0) + (key.indexOf("srh") === 0 ? "" : " kt");
          var passed = (THRESHOLDS[key] || []).filter(function (limit) { return value >= limit; }).length;
          if (passed) cell.style.color = LEVEL_COLORS[passed - 1];
        }
        tr.appendChild(cell);
      });
    });
    var motion = el("div", "sv-bunkers");
    var known = p.bunkers_dir !== null && p.bunkers_spd !== null;
    motion.append(el("div", "sv-params-name", "Bunkers RM"),
                  el("div", known ? "sv-bunkers-value" : "",
                     known ? p.bunkers_dir.toFixed(0) + "° / " + p.bunkers_spd.toFixed(0) + " kt" : "—"));
    els.tables.textContent = "";
    els.tables.append(table, motion);
    els.canvas.setAttribute("aria-label", source.name + " winds, " + els.valid.textContent);
  }

  // -- drawing ----------------------------------------------------------------

  function draw() {
    if (!els || els.box.hidden) return;
    var canvas = els.canvas, ratio = window.devicePixelRatio || 1;
    var w = canvas.clientWidth, h = canvas.clientHeight;
    if (!w || !h) return;
    canvas.width = Math.round(w * ratio);
    canvas.height = Math.round(h * ratio);
    var c = canvas.getContext("2d");
    c.setTransform(ratio, 0, 0, ratio, 0, 0);
    c.clearRect(0, 0, w, h);
    c.font = "11px " + FONT;
    plot = null;
    var chosen = view === "time_height" && shown.length > 1 ? "time_height" : "hodograph";
    Object.keys(els.buttons).forEach(function (key) {
      els.buttons[key].classList.toggle("on", key === chosen);
      els.buttons[key].setAttribute("aria-pressed", key === chosen);
    });
    if (!shown.length) return;
    if (chosen === "time_height") timeHeight(c, w, h);
    else hodograph(c, w, h);
  }

  function dot(c, x, y, r, color) {
    c.fillStyle = color;
    c.beginPath();
    c.arc(x, y, r, 0, 2 * Math.PI);
    c.fill();
  }

  function hodograph(c, w, h) {
    var size = Math.max(10, Math.min(w - 52, h - 40));
    var left = Math.max(44, (w - size) / 2 + 10), top = (h - size) / 2 - 12;
    top = Math.max(6, top);
    var bound = floor.bound;
    var x = function (u) { return left + (u + bound) / (2 * bound) * size; };
    var y = function (v) { return top + (bound - v) / (2 * bound) * size; };
    c.fillStyle = AX_BG;
    c.fillRect(left, top, size, size);

    c.fillStyle = MUTED;
    c.strokeStyle = BORDER;
    c.lineWidth = 0.5;
    var every = bound > 100 ? 40 : 20;
    for (var tick = -Math.floor(bound / every) * every; tick <= bound; tick += every) {
      c.beginPath();
      c.moveTo(x(tick), top); c.lineTo(x(tick), top + size);
      c.moveTo(left, y(tick)); c.lineTo(left + size, y(tick));
      c.stroke();
      c.textAlign = "center";
      c.fillText(tick, x(tick), top + size + 13);
      c.textAlign = "right";
      c.fillText(tick, left - 5, y(tick) + 4);
    }
    c.textAlign = "center";
    c.fillText("U (kt)", left + size / 2, top + size + 28);
    c.save();
    c.translate(left - 34, top + size / 2);
    c.rotate(-Math.PI / 2);
    c.fillText("V (kt)", 0, 0);
    c.restore();

    c.save();
    c.beginPath();
    c.rect(left, top, size, size);
    c.clip();
    c.strokeStyle = RING;
    c.lineWidth = 0.9;
    c.setLineDash([4, 3]);
    c.textAlign = "left";
    c.fillStyle = RING_TEXT;
    for (var ring = 20; ring <= Math.ceil(bound / 20) * 20; ring += 20) {
      c.beginPath();
      c.arc(x(0), y(0), x(ring) - x(0), 0, 2 * Math.PI);
      c.stroke();
      c.fillText(ring, x(ring * 0.707), y(ring * 0.707));
    }
    c.setLineDash([]);

    var p = shown[at], n = p.h.length;
    c.lineWidth = 2.2;
    c.lineCap = c.lineJoin = "round";
    LAYERS.forEach(function (layer) {
      var inside = [];
      p.h.forEach(function (z, i) { if (z >= layer[1] * 1000 && z <= layer[2] * 1000) inside.push(i); });
      if (inside.length < 2) return;
      c.strokeStyle = layer[0];
      c.beginPath();
      // one point past each end, so the colors join
      for (var i = Math.max(0, inside[0] - 1); i <= Math.min(n - 1, inside[inside.length - 1] + 1); i++)
        c.lineTo(x(p.u[i]), y(p.v[i]));
      c.stroke();
    });
    c.font = "bold 12px " + FONT;
    [1, 3, 6, 9].forEach(function (km) {
      if (!n || km * 1000 > Math.max.apply(null, p.h)) return;
      var best = 0;
      p.h.forEach(function (z, i) { if (Math.abs(z - km * 1000) < Math.abs(p.h[best] - km * 1000)) best = i; });
      dot(c, x(p.u[best]), y(p.v[best]), 3.5, TEXT);
      c.fillText(km, x(p.u[best]) + 6, y(p.v[best]) - 6);
    });
    var motion = p.params;
    if (motion.bunkers_spd > 0 && motion.bunkers_dir !== null) {
      var d = motion.bunkers_dir * Math.PI / 180;
      var rx = x(-motion.bunkers_spd * Math.sin(d)), ry = y(-motion.bunkers_spd * Math.cos(d));
      c.fillStyle = RM;
      c.strokeStyle = "#fff";
      c.lineWidth = 0.8;
      c.fillRect(rx - 4.5, ry - 4.5, 9, 9);
      c.strokeRect(rx - 4.5, ry - 4.5, 9, 9);
    }
    c.strokeStyle = MUTED;
    c.lineWidth = 1.5;
    c.beginPath();
    c.moveTo(x(0) - 8, y(0)); c.lineTo(x(0) + 8, y(0));
    c.moveTo(x(0), y(0) - 8); c.lineTo(x(0), y(0) + 8);
    c.stroke();
    if (hover !== null && hover < n) dot(c, x(p.u[hover]), y(p.v[hover]), 5, ACCENT);
    c.restore();
    c.strokeStyle = BORDER;
    c.lineWidth = 1;
    c.beginPath();
    c.moveTo(left, top); c.lineTo(left, top + size); c.lineTo(left + size, top + size);
    c.stroke();
    plot = { kind: "hodograph", x: x, y: y };
  }

  // -- time-height, as core/vad.py's time_height_grid and column_edges --------

  function median(values) {
    var sorted = values.slice().sort(function (a, b) { return a - b; }), mid = sorted.length >> 1;
    return sorted.length % 2 ? sorted[mid] : (sorted[mid - 1] + sorted[mid]) / 2;
  }

  function makeGrid() {
    var profiles = shown.map(function (p, i) { return { p: p, i: i }; })
      .filter(function (e) { return e.p.h.length >= 2; });
    if (!profiles.length) return null;
    var low = Infinity, high = -Infinity, spacing = [];
    profiles.forEach(function (e) {
      var z = e.p.h.slice().sort(function (a, b) { return a - b; });
      low = Math.min(low, z[0]);
      high = Math.max(high, z[z.length - 1]);
      spacing.push(median(z.slice(1).map(function (v, i) { return v - z[i]; })));
    });
    var dz = Math.max(median(spacing), (high - low) / 500, 0.01);
    var heights = [];
    for (var z = low; z < high + dz / 2; z += dz) heights.push(z);
    var columns = profiles.map(function (e) {
      var p = e.p, order = p.h.map(function (_, i) { return i; }).sort(function (a, b) { return p.h[a] - p.h[b]; });
      var u = [], v = [], k = 0;
      heights.forEach(function (target) {
        while (k + 2 < order.length && p.h[order[k + 1]] < target) k++;
        var a = order[k], b = order[k + 1];
        if (target < p.h[order[0]] || target > p.h[order[order.length - 1]]) {
          u.push(NaN); v.push(NaN);
          return;
        }
        var share = p.h[b] > p.h[a] ? (target - p.h[a]) / (p.h[b] - p.h[a]) : 0;
        u.push(p.u[a] + share * (p.u[b] - p.u[a]));
        v.push(p.v[a] + share * (p.v[b] - p.v[a]));
      });
      return { t: p.t, u: u, v: v };
    });
    var steps = columns.slice(1).map(function (col, i) { return col.t - columns[i].t; });
    var half = steps.length ? median(steps) / 2 : 60;
    if (!(half > 0)) half = 60;
    columns.forEach(function (col, i) {
      col.left = col.t - Math.min(i ? steps[i - 1] / 2 : half, half);
      col.right = col.t + Math.min(i < steps.length ? steps[i] / 2 : half, half);
    });
    var speeds = [], last = 0;
    columns.forEach(function (col) {
      col.u.forEach(function (u, k) {
        if (u !== u) return;
        speeds.push(Math.hypot(u, col.v[k]));
        if (k > last) last = k;
      });
    });
    speeds.sort(function (a, b) { return a - b; });
    var fastest = speeds.length ? speeds[Math.floor(0.98 * (speeds.length - 1))] : 40;
    return { heights: heights, dz: dz, columns: columns, last: last, fastest: Math.max(10, fastest) };
  }

  function color(speed) {
    var colors = data.speedColors, i = Math.floor(speed / grid.fastest * colors.length);
    return "rgb(" + colors[Math.max(0, Math.min(colors.length - 1, i))] + ")";
  }

  // a wind barb at x, y: the staff points to where the wind comes from
  function barb(c, x, y, u, v) {
    var kt = 5 * Math.round(Math.hypot(u, v) / 5);
    if (!kt) {
      c.beginPath();
      c.arc(x, y, 2, 0, 2 * Math.PI);
      c.stroke();
      return;
    }
    var length = 17, full = 7, gap = 3;
    c.save();
    c.translate(x, y);
    c.rotate(Math.atan2(-u, -v));       // the staff drawn up is a north wind
    c.beginPath();
    c.moveTo(0, 0); c.lineTo(0, -length);
    var at = -length;
    for (; kt >= 50; kt -= 50) {
      c.moveTo(0, at); c.lineTo(full, at + 1); c.lineTo(0, at + gap + 1); c.closePath();
      at += gap + 2;
    }
    for (; kt >= 10; kt -= 10) {
      c.moveTo(0, at); c.lineTo(full, at - 3);
      at += gap;
    }
    if (kt >= 5) {
      if (at === -length) at += gap;          // a lone half barb sits off the end
      c.moveTo(0, at); c.lineTo(full / 2, at - 1.5);
    }
    c.fill();
    c.stroke();
    c.restore();
  }

  function timeHeight(c, w, h) {
    if (!grid) grid = makeGrid();
    var left = 52, right = w - 64, top = 10, bottom = h - 36;
    c.fillStyle = AX_BG;
    c.fillRect(left, top, right - left, bottom - top);
    if (!grid) {
      c.fillStyle = MUTED;
      c.textAlign = "center";
      c.fillText("No profiles with heights", w / 2, h / 2);
      return;
    }
    var cols = grid.columns, dz = grid.dz;
    var t0 = cols[0].left, t1 = cols[cols.length - 1].right;
    var z0 = grid.heights[0] - dz / 2, z1 = grid.heights[grid.last] + dz / 2;
    var x = function (t) { return left + (t - t0) / (t1 - t0) * (right - left); };
    var y = function (z) { return bottom - (z - z0) / (z1 - z0) * (bottom - top); };
    cols.forEach(function (col) {
      var from = Math.floor(x(col.left)), width = Math.max(1, Math.ceil(x(col.right)) - from);
      for (var k = 0; k <= grid.last; k++) {
        if (col.u[k] !== col.u[k]) continue;
        c.fillStyle = color(Math.hypot(col.u[k], col.v[k]));
        var upper = Math.floor(y(grid.heights[k] + dz / 2));
        c.fillRect(from, upper, width, Math.max(1, Math.ceil(y(grid.heights[k] - dz / 2)) - upper));
      }
    });
    // barbs thinned to about 40 columns by 18 levels, fewer where there's no room
    var across = Math.max(1, Math.ceil(cols.length / Math.min(40, Math.max(1, Math.floor((right - left) / 18)))));
    var up = Math.max(1, Math.ceil((grid.last + 1) / Math.min(18, Math.max(1, Math.floor((bottom - top) / 22)))));
    c.save();
    c.beginPath();
    c.rect(left, top, right - left, bottom - top);
    c.clip();
    c.strokeStyle = c.fillStyle = TEXT;
    c.lineWidth = 0.7;
    for (var i = 0; i < cols.length; i += across)
      for (var k = 0; k <= grid.last; k += up)
        if (cols[i].u[k] === cols[i].u[k]) barb(c, x(cols[i].t), y(grid.heights[k]), cols[i].u[k], cols[i].v[k]);
    c.restore();
    c.fillStyle = cfg.accent || "#00CFFF";
    c.fillRect(x(shown[at].t) - 0.7, top, 1.4, bottom - top);

    c.strokeStyle = BORDER;
    c.lineWidth = 1;
    c.beginPath();
    c.moveTo(left, top); c.lineTo(left, bottom); c.lineTo(right, bottom);
    c.stroke();
    c.fillStyle = MUTED;
    var metres = z1 < 1000;
    var span = (z1 - z0) / (metres ? 1 : 1000);
    var every = [0.1, 0.2, 0.5, 1, 2, 5, 10, 20, 50, 100, 200, 500].filter(function (s) { return span / s <= 8; })[0];
    c.textAlign = "right";
    for (var z = Math.ceil(z0 / (metres ? 1 : 1000) / every) * every; z <= z1 / (metres ? 1 : 1000); z += every)
      c.fillText(every < 1 ? z.toFixed(1) : Math.round(z), left - 5, y(z * (metres ? 1 : 1000)) + 4);
    var room = (right - left) / 52;
    var apart = [60, 300, 900, 1800, 3600, 7200, 10800, 21600].filter(function (s) { return (t1 - t0) / s <= room; })[0] || 43200;
    c.textAlign = "center";
    for (var t = Math.ceil(t0 / apart) * apart; t <= t1; t += apart) c.fillText(hhmm(t) + "Z", x(t), bottom + 13);
    c.fillText("Time (UTC) — click to choose a profile", (left + right) / 2, bottom + 28);
    c.save();
    c.translate(12, (top + bottom) / 2);
    c.rotate(-Math.PI / 2);
    c.fillText("Height (" + (metres ? "m" : "km") + " AGL)", 0, 0);
    c.restore();
    // the speed scale
    var bar = right + 8;
    for (var n = 0; n < bottom - top; n++) {
      c.fillStyle = color(grid.fastest * (1 - n / (bottom - top)));
      c.fillRect(bar, top + n, 10, 1.5);
    }
    c.fillStyle = MUTED;
    c.textAlign = "left";
    var gap = grid.fastest > 60 ? 20 : 10;
    for (var s = 0; s <= grid.fastest; s += gap)
      c.fillText(s, bar + 14, bottom - s / grid.fastest * (bottom - top) + 4);
    c.save();
    c.translate(w - 6, (top + bottom) / 2);
    c.rotate(-Math.PI / 2);
    c.textAlign = "center";
    c.fillText("Wind speed (kt)", 0, 0);
    c.restore();
    plot = {
      kind: "time_height", left: left, right: right, top: top, bottom: bottom,
      timeAt: function (px) { return px < left || px > right ? null : t0 + (px - left) / (right - left) * (t1 - t0); },
      heightAt: function (py) { return z0 + (bottom - py) / (bottom - top) * (z1 - z0); },
    };
  }

  // the cursor line, as the desktop words it
  function point(e) {
    if (!plot || !shown.length) return;
    var px = e.offsetX, py = e.offsetY;
    if (plot.kind === "hodograph") {
      var p = shown[at], best = null, near = Infinity;
      p.h.forEach(function (_, i) {
        var far = Math.hypot(plot.x(p.u[i]) - px, plot.y(p.v[i]) - py);
        if (far < near) { near = far; best = i; }
      });
      if (best === null) return;
      hover = best;
      var m = p.h[best], signed = function (v) { return (v < 0 ? "-" : "+") + Math.abs(v).toFixed(0); };
      els.read.textContent = m.toFixed(0) + " m (" + (m / 304.8).toFixed(1) + " kft)  ·  Wind " +
        p.wd[best].toFixed(0) + "° @ " + p.ws[best].toFixed(0) + " kt  ·  U " + signed(p.u[best]) +
        "  V " + signed(p.v[best]);
      draw();
      return;
    }
    var t = plot.timeAt(px);
    if (t === null || py < plot.top || py > plot.bottom) { els.read.textContent = ""; return; }
    var col = grid.columns.reduce(function (a, b) { return Math.abs(b.t - t) < Math.abs(a.t - t) ? b : a; });
    var z = plot.heightAt(py);
    var row = Math.max(0, Math.min(grid.heights.length - 1, Math.round((z - grid.heights[0]) / grid.dz)));
    var u = col.u[row], v = col.v[row];
    var when = new Date(col.t * 1000).toISOString().slice(11, 19) + "Z  ·  " + grid.heights[row].toFixed(0) + " m  ·  ";
    els.read.textContent = when + (u !== u || u === undefined ? "no wind" :
      "Wind " + ((Math.atan2(-u, -v) * 180 / Math.PI + 360) % 360).toFixed(0) + "° @ " +
      Math.hypot(u, v).toFixed(0) + " kt");
  }

  function savePlot() {
    if (!shown.length) return;
    // on the window's background, which the canvas leaves clear
    var out = document.createElement("canvas");
    out.width = els.canvas.width;
    out.height = els.canvas.height;
    var c = out.getContext("2d");
    c.fillStyle = "#0a0a0f";
    c.fillRect(0, 0, out.width, out.height);
    c.drawImage(els.canvas, 0, 0);
    var link = document.createElement("a");
    link.href = out.toDataURL("image/png");
    link.download = "storm_vad_" + hhmm(shown[at].t) + "Z.png";
    link.click();
  }

  function close() {
    if (!els || els.box.hidden) return false;
    els.box.hidden = true;
    return true;
  }

  window.StormWinds = {
    // time: the visitor's clock, which picks the profile shown first
    choose: function (time) { clock = time; choose(); },
    close: close,
    isOpen: function () { return !!(els && !els.box.hidden) || !!(picker && picker.open); },
  };
})();
