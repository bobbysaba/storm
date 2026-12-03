// The viewer: receives the server's map calls over /events and runs them on
// the page, and gives each visitor their own choice of layers.
(function () {
  var cfg = window.STORM_WEB;
  var EMPTY = '{"type":"FeatureCollection","features":[]}';

  // The only page functions a server message may call (web/relay.py sends
  // these); anything else is ignored. A test keeps this list and the server's
  // in step.
  var ALLOWED = [
    "stormSetSpcGeoJSON",
    "stormSetNwsWarningsGeoJSON",
    "stormSetSpcWatchesGeoJSON",
    "stormSetSpcMdsGeoJSON",
    "stormAddVehicle",
    "stormRemoveVehicle",
    "stormAddAnnotation",
    "stormRemoveAnnotation",
    "stormAddDrawing",
    "stormRemoveDrawing",
    "stormAddStormCone",
    "stormRemoveStormCone"
  ];
  // shared items: the call that draws one, and the call that takes it off
  var ITEMS = {
    stormAddAnnotation: "stormRemoveAnnotation",
    stormAddDrawing: "stormRemoveDrawing",
    stormAddStormCone: "stormRemoveStormCone"
  };
  var KINDS = { stormRemoveAnnotation: "annotation", stormRemoveDrawing: "drawing",
                stormRemoveStormCone: "cone" };

  var EMPTY_LAYERS = { stormSetSpcGeoJSON: 6, stormSetNwsWarningsGeoJSON: 1,
                       stormSetSpcWatchesGeoJSON: 1, stormSetSpcMdsGeoJSON: 1 };
  var vehicles = {};        // on the map, by id: what draws each where it is now
  var follow = false;       // vehicles follow the loop (VEH), off as on the desktop
  var past = false;         // the markers are showing where they were
  var details = {};         // what the panel shows for each
  var items = {};           // shared items on the map: [removing call, id]
  var info = {};            // what a click on each shared item shows
  var opened = "";          // the one on screen: "kind id"
  var selected = [];        // ids, in the order they were picked
  var panelOpen = false;
  var broker = "";          // "ok", "offline" or "none", from the server
  var frames = [];          // the recent scans, oldest first: label, time, meta, token
  var shownAt = "";         // the scan this visitor stepped to; "" follows the newest
  var looping = false;
  var speed = 1;            // index into SPEEDS
  var loopTimer = null;
  var fetched = {};         // textures asked for ahead of playing, by token
  var radarOn = true;       // this visitor's "show data"
  var radarDrawn = "";      // the token on the map
  var radarFailed = false;  // this browser couldn't draw it
  var linked = false;       // is the event stream open
  var els = {};

  function call(fn, args) {
    if (typeof window[fn] === "function") window[fn].apply(null, args);
  }

  // a new connection starts from nothing: what the server sends next is the
  // whole current picture
  function reset() {
    Object.keys(vehicles).forEach(function (id) { call("stormRemoveVehicle", [id]); });
    vehicles = {};
    details = {};
    updateVehicles();
    // one deleted while we weren't listening won't be sent again: clear them all
    Object.keys(items).forEach(function (k) { call(items[k][0], [items[k][1]]); });
    items = {};
    info = {};
    closeItem();
    Object.keys(EMPTY_LAYERS).forEach(function (fn) {
      var args = [];
      for (var i = 0; i < EMPTY_LAYERS[fn]; i++) args.push(EMPTY);
      call(fn, args);
    });
    broker = "";
    frames = [];
    shownAt = "";
    setLooping(false);
    drawRadar();
    setWarnings(EMPTY);
    updateStatus();
  }

  function handle(msg) {
    if (msg.reset) { reset(); return; }
    if (typeof msg.broker === "string") { broker = msg.broker; updateStatus(); return; }
    if (msg.radar) { setFrames(msg.radar.frames); return; }
    if (msg.vehicle) { details[msg.vehicle.id] = msg.vehicle; updateVehicles(); return; }
    if (msg.item) {
      var key = msg.item.kind + " " + msg.item.id;
      info[key] = msg.item;
      if (key === opened) fillItem(msg.item);
      return;
    }
    if (ALLOWED.indexOf(msg.fn) < 0 || !Array.isArray(msg.args)) return;
    if (ITEMS[msg.fn]) items[ITEMS[msg.fn] + " " + msg.args[0]] = [ITEMS[msg.fn], msg.args[0]];
    delete items[msg.fn + " " + msg.args[0]];
    if (KINDS[msg.fn]) {
      var gone = KINDS[msg.fn] + " " + msg.args[0];
      delete info[gone];
      if (gone === opened) closeItem();
    }
    if (msg.fn === "stormAddVehicle") {
      vehicles[msg.args[0]] = msg.args;
      // while the loop has the markers, a new report mustn't jump one to now
      if (past) { placeVehicle(msg.args[0]); updateStatus(); return; }
    }
    if (msg.fn === "stormRemoveVehicle") {
      delete vehicles[msg.args[0]];
      delete details[msg.args[0]];
      updateVehicles();
    }
    if (msg.fn === "stormSetNwsWarningsGeoJSON") setWarnings(msg.args[0]);
    else call(msg.fn, msg.args);
    updateStatus();
  }

  function el(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function button(label, onClick, cls) {
    var b = el("button", cls, label);
    b.type = "button";
    b.addEventListener("click", onClick);
    return b;
  }

  function press(b, on) {
    b.classList.toggle("on", on);
    b.setAttribute("aria-pressed", on ? "true" : "false");
  }

  // --- warnings: kept, so the legend can hide a kind of warning -------------
  var warnings = EMPTY, hidden = {};

  function features(json) {
    try { return JSON.parse(json).features || []; } catch (e) { return []; }
  }

  function phenom(f) {
    return String((f.properties || {}).phenom || "").toUpperCase();
  }

  function drawWarnings() {
    var shown = warnings;
    if (Object.keys(hidden).length) {
      shown = JSON.stringify({ type: "FeatureCollection",
        features: features(warnings).filter(function (f) { return !hidden[phenom(f)]; }) });
    }
    call("stormSetNwsWarningsGeoJSON", [shown]);
  }

  function setWarnings(json) {
    warnings = json;
    drawWarnings();
    updateLegend();
  }

  // --- vehicles following the loop, as the desktop's VEH ---------------------
  // the loop time on screen, or null when live
  function pastFrame() {
    return follow && radarOn && (looping || shownAt) ? current() : null;
  }

  function placeVehicle(id) {
    var frame = pastFrame(), now = vehicles[id];
    var was = frame && (frame.vehicles || {})[id];
    if (!frame) call("stormAddVehicle", now);
    else if (!was) call("stormRemoveVehicle", [id]);      // not heard from by then
    else {
      var at = new Date(frame.time).toISOString().slice(11, 16) + "Z";
      call("stormAddVehicle", [id, was[0], was[1], now[3], now[4], id + " \u00b7 " + at, true]);
    }
  }

  function placeVehicles() {
    var frame = pastFrame();
    if (!frame && !past) return;      // live: the server's calls have them right
    past = !!frame;
    Object.keys(vehicles).forEach(placeVehicle);
  }

  // --- radar: the server sends each scan, this browser draws it --------------
  function frameIndex() {
    for (var i = 0; i < frames.length; i++) if (frames[i].token === shownAt) return i;
    return frames.length - 1;
  }

  function current() { return frames[frameIndex()] || null; }

  function setFrames(next) {
    frames = next;
    radarFailed = false;
    // the scan a visitor is looking at has left the loop: show the oldest kept
    if (shownAt && !frames.some(function (f) { return f.token === shownAt; })) {
      shownAt = frames.length ? frames[0].token : "";
    }
    var keep = {};
    frames.forEach(function (f) { if (fetched[f.token]) keep[f.token] = fetched[f.token]; });
    var wanted = Object.keys(fetched).length > 0;
    fetched = keep;
    if (wanted) fetchFrames();
    drawRadar();
  }

  // The older scans are downloaded only once a visitor plays or steps, so a
  // quick look costs one scan.
  function fetchFrames() {
    frames.forEach(function (f) {
      if (fetched[f.token]) return;
      fetched[f.token] = ["data", "az", "lut"].map(function (name) {
        var img = new Image();
        img.crossOrigin = "anonymous";      // as the page's, so it reuses this download
        img.src = cfg.base + "/radar/gl/" + name + ".png?t=" + f.token;
        return img;
      });
    });
  }

  function showFrame(i) {
    // the newest is live: it keeps following new scans
    shownAt = i >= frames.length - 1 && !looping ? "" : frames[i].token;
    drawRadar();
  }

  function advance() {
    // not until the last one is up, so a slow connection doesn't skip frames
    if (!frames.length || window.stormRadarGLLoading()) return;
    shownAt = frames[(frameIndex() + 1) % frames.length].token;
    drawRadar();
  }

  function setLooping(on) {
    looping = on;
    clearInterval(loopTimer);
    if (on) {
      fetchFrames();
      shownAt = current().token;
      loopTimer = setInterval(advance, SPEEDS[speed][1]);
    }
  }

  function togglePlay() {
    setLooping(!looping);
    if (!looping) shownAt = "";     // stopping returns to the newest, as the desktop does
    drawRadar();
  }

  function step(delta) {
    fetchFrames();
    showFrame(Math.max(0, Math.min(frames.length - 1, frameIndex() + delta)));
  }

  function goLive() {
    setLooping(false);
    shownAt = "";
    drawRadar();
  }

  function drawRadar() {
    var frame = current();
    var want = frame && radarOn ? frame.token : "";
    if (want !== radarDrawn) {
      radarDrawn = want;
      radarFailed = false;      // trying again; the page says if this fails too
      if (want) call("stormSetRadarGL", [frame.meta, want]);
      else call("stormHideRadarGL", []);
    }
    placeVehicles();
    updateRadar();
  }

  function updateRadar() {
    var frame = current(), newest = frames[frames.length - 1];
    if (els.message) els.message.textContent = frame && radarOn && !radarFailed ? frame.label : "";
    // how old the data is shows on the toolbar button, as on the desktop:
    // it goes by the newest scan, whichever one is on screen
    var state = "";
    if (radarFailed) {
      state = "error";
    } else if (newest && radarOn) {
      var age = minutesSince(newest.time);
      if (age >= cfg.radarAge[1]) state = "stale";
      else if (age >= cfg.radarAge[0]) state = "warn";
    }
    if (els.radarButton) {
      els.radarButton.classList.toggle("dot-stale", state === "stale");
      els.radarButton.classList.toggle("dot-error", state === "error");
    }
    if (els.radarError) els.radarError.hidden = !radarFailed;
    updateTimeline();
  }

  function minutesSince(time) {
    return Math.max(0, Math.floor((Date.now() - new Date(time)) / 60000));
  }

  // --- time bar, bottom centre, as the desktop's (ui/widgets/loop_timeline.py) -
  var SPEEDS = [["0.5\u00d7", 1000], ["1\u00d7", 500], ["2\u00d7", 250], ["3\u00d7", 167]];
  var STRIP_PAD = 4;        // px kept clear at each end of the strip

  // first and last scan times, in ms
  function span() {
    var lo = Date.parse(frames[0].time), hi = Date.parse(frames[frames.length - 1].time);
    return hi > lo ? [lo, hi] : [lo - 60000, hi];
  }

  function placeAt(node, time) {
    var s = span();
    var frac = (Date.parse(time) - s[0]) / (s[1] - s[0]);
    node.style.left = "calc(" + STRIP_PAD + "px + (100% - " + 2 * STRIP_PAD + "px) * " + frac + ")";
  }

  var ticked = "";          // the scans the ticks were last built from

  function updateTimeline() {
    var bar = els.timeline;
    if (!bar) return;
    bar.hidden = !radarOn;
    if (bar.hidden) return;
    var frame = current(), live = !looping && !shownAt, several = frames.length > 1;
    [els.back, els.play, els.fwd].forEach(function (b) { b.disabled = !several; });
    var shows = looping ? "pause" : "play";
    if (els.play.dataset.icon !== shows) {
      els.play.dataset.icon = shows;
      els.play.innerHTML = icon(shows);
    }
    els.play.setAttribute("aria-label", looping ? "Pause the loop" : "Play the loop");
    press(els.live, live);

    var text = "--:--Z";
    if (frame) {
      text = new Date(frame.time).toISOString().slice(11, 16) + "Z";
      if (!live) text += " \u00b7 \u2212" + minutesSince(frame.time) + "m";
    }
    els.time.textContent = text;
    els.time.classList.toggle("looping", !!frame && !live);

    var now = frames.map(function (f) { return f.token; }).join();
    if (now !== ticked) {
      ticked = now;
      els.ticks.textContent = "";
      frames.forEach(function (f) {
        var tick = el("span", "sv-tick");
        placeAt(tick, f.time);
        els.ticks.appendChild(tick);
      });
    }
    els.cursor.hidden = !frame || live;
    if (!els.cursor.hidden && !scrubbing) placeAt(els.cursor, frame.time);
  }

  // click or drag on the strip: the cursor follows, the nearest scan is drawn on release
  var scrubbing = false;

  function stripFraction(e) {
    var r = els.strip.getBoundingClientRect();
    return Math.max(0, Math.min(1, (e.clientX - r.left - STRIP_PAD) / Math.max(1, r.width - 2 * STRIP_PAD)));
  }

  function drag(e) {
    els.cursor.hidden = false;
    els.cursor.style.left = "calc(" + STRIP_PAD + "px + (100% - " + 2 * STRIP_PAD + "px) * " + stripFraction(e) + ")";
  }

  function release(e) {
    if (!scrubbing) return;
    scrubbing = false;
    if (frames.length < 2) return updateTimeline();
    var s = span(), at = s[0] + (s[1] - s[0]) * stripFraction(e), best = 0;
    frames.forEach(function (f, i) {
      if (Math.abs(Date.parse(f.time) - at) < Math.abs(Date.parse(frames[best].time) - at)) best = i;
    });
    setLooping(false);
    fetchFrames();
    showFrame(best);
  }

  var ICONS = {
    play: "M8 5l11 7-11 7z",
    pause: "M7 5h4v14H7zM13 5h4v14h-4z",
    back: "M11 6v12l-8-6zM21 6v12l-8-6z",
    fwd: "M13 6l8 6-8 6zM3 6l8 6-8 6z"
  };

  function icon(name) {
    return '<svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="' + ICONS[name] + '"/></svg>';
  }

  // between the corner overlays, or above the status pill when it won't fit there
  function placeTimeline() {
    var bar = els.timeline, status = document.getElementById("sv-status");
    if (!bar || !status) return;
    var side = status.getBoundingClientRect().right + 8;
    var room = window.innerWidth - 2 * side;
    var narrowest = 420;
    var beside = room >= narrowest;
    bar.style.width = Math.min(720, beside ? room : Math.min(narrowest, window.innerWidth - 16)) + "px";
    bar.style.bottom = beside ? "8px" : (window.innerHeight - status.getBoundingClientRect().top + 6) + "px";
  }

  function buildTimeline() {
    var bar = els.timeline = el("div", "sv-pill");
    bar.id = "sv-timeline";
    function control(name, label, onClick) {
      var b = button("", onClick, "sv-step");
      b.innerHTML = icon(name);
      b.title = label;
      b.setAttribute("aria-label", label);
      return b;
    }
    els.back = control("back", "Step back one frame", function () { step(-1); });
    els.play = control("play", "Play / pause the loop", togglePlay);
    els.fwd = control("fwd", "Step forward one frame", function () { step(1); });

    els.strip = el("div", "sv-strip");
    els.ticks = el("div");
    els.cursor = el("span", "sv-cursor");
    els.strip.append(el("span", "sv-track"), els.ticks, els.cursor);
    els.strip.addEventListener("pointerdown", function (e) {
      if (e.button !== 0 || frames.length < 2) return;
      scrubbing = true;
      els.strip.setPointerCapture(e.pointerId);
      drag(e);
    });
    els.strip.addEventListener("pointermove", function (e) { if (scrubbing) drag(e); });
    els.strip.addEventListener("pointerup", release);
    els.strip.addEventListener("pointercancel", function () { scrubbing = false; updateTimeline(); });

    els.time = el("span", "sv-time-label");
    els.live = button("LIVE", goLive, "sv-live");
    els.live.title = "Back to the latest frame";

    var rate = el("select", "sv-speed");
    rate.title = "Playback speed";
    rate.setAttribute("aria-label", "Playback speed");
    SPEEDS.forEach(function (s, i) { rate.add(new Option(s[0], i)); });
    rate.value = speed;
    rate.addEventListener("change", function () {
      speed = Number(rate.value);
      if (looping) setLooping(true);
    });

    bar.append(els.back, els.play, els.fwd, els.strip, els.time, els.live, rate);
    document.body.appendChild(bar);
    window.addEventListener("resize", placeTimeline);
  }

  function ageText(minutes) {
    if (minutes < 60) return minutes + "m";
    var hours = Math.floor(minutes / 60);
    if (hours >= 24) return Math.floor(hours / 24) + "d";
    return hours + "h" + String(minutes % 60).padStart(2, "0") + "m";
  }

  function failed() {
    radarFailed = true;
    updateRadar();
  }

  function buildRadar() {
    var drawer = el("div", "sv-pill sv-drawer");
    drawer.id = "sv-radar";
    var row = el("div", "sv-row");
    var site = el("span", "sv-day", "Stations: " + cfg.radarSite);
    site.title = "The browser viewer shows " + cfg.radarSite;
    var product = el("span", "sv-day", "REFLECTIVITY (SR)");

    var show = el("label", "sv-check");
    var box = el("input");
    box.type = "checkbox";
    box.checked = radarOn;
    box.addEventListener("change", function () {
      radarOn = box.checked;
      if (!radarOn) { setLooping(false); shownAt = ""; }
      drawRadar();
    });
    show.append(box, document.createTextNode("show data"));

    var opacity = el("label", "sv-opacity", "OPACITY");
    var slider = el("input");
    slider.type = "range";
    slider.min = 10;          // as the desktop's: 0 would read as hidden
    slider.max = 100;
    slider.value = 75;
    slider.addEventListener("input", function () { call("stormSetRadarOpacity", [slider.value / 100]); });
    opacity.appendChild(slider);

    els.radarError = el("span", "sv-scan", "This browser couldn't draw the radar");
    els.radarError.hidden = true;
    row.append(site, product, show, opacity, els.radarError);
    drawer.appendChild(row);
    updateRadar();
    return drawer;
  }

  function buildSettings() {
    var gear = button("", function () {
      pill.hidden = !pill.hidden;
      press(gear, !pill.hidden);
    });
    gear.id = "sv-gear";
    gear.innerHTML = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" ' +
      'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' + cfg.icons.gear + "</svg>";
    gear.title = "Settings";
    gear.setAttribute("aria-label", "Settings");
    press(gear, false);

    var pill = el("div", "sv-pill");
    pill.id = "sv-settings";
    pill.hidden = true;
    var label = el("span", "sv-setting", "LOOP");
    label.title = "What follows the radar loop";
    var veh = button("VEH", function () {
      follow = !follow;
      press(veh, follow);
      placeVehicles();
    }, "sv-veh");
    veh.title = "Vehicles follow the loop, shown where they were";
    press(veh, follow);
    pill.append(label, veh);
    document.body.append(gear, pill);
  }

  // --- toolbar and hazards drawer, laid out as the desktop's ----------------
  // one SPC product at a time, and the rest on or off
  var SPC_PRODUCTS = [["outlook", "OUTLOOK"], ["tor", "TOR"], ["wind", "WIND"], ["hail", "HAIL"]];
  var CATEGORIES = ["MRGL", "SLGHT", "ENH", "MDT", "HIGH"];
  var PRODUCT_KEYS = ["tor", "wind", "hail", "prob", "sig"];
  // key, label, page function, and its legend entry
  var TOGGLES = [
    ["watches", "WATCHES", "stormSetSpcWatchesVisible", "spc-watches"],
    ["mds", "MDs", "stormSetSpcMdsVisible", "spc-mds"],
    ["warnings", "NWS WARNINGS", "stormSetNwsWarningsVisible", null],
    ["cwa", "NWS CWA", "stormSetCwaVisible", null]
  ];
  var mode = "outlook";
  var on = { warnings: true };

  function setSpcMode(next) {
    mode = next;
    CATEGORIES.forEach(function (k) { call("stormSetSpcCategoryVisible", [k, mode === "outlook"]); });
    PRODUCT_KEYS.forEach(function (k) { call("stormSetSpcProductVisible", [k, mode === k]); });
  }

  function swatch(color, label) {
    var box = el("span", "sv-swatch");
    box.style.color = color;
    return [box, document.createTextNode(label)];
  }

  function updateLegend() {
    var row = els.legend;
    if (!row) return;
    row.textContent = "";
    var keys = mode ? [mode === "outlook" ? "spc-cat" : "spc-" + mode] : [];
    TOGGLES.forEach(function (t) { if (t[3] && on[t[0]]) keys.push(t[3]); });
    keys.forEach(function (key) {
      (cfg.legend[key] || []).forEach(function (entry) {
        var item = el("span", "sv-entry");
        item.append.apply(item, swatch(entry[0], entry[1]));
        row.appendChild(item);
      });
    });
    if (on.warnings) {
      var present = {};
      features(warnings).forEach(function (f) { present[phenom(f)] = true; });
      var kinds = cfg.nwsLegend.filter(function (k) { return present[k[0]]; });
      if (kinds.length && row.children.length) row.appendChild(el("span", "sv-sep"));
      kinds.forEach(function (k) {
        var b = button("", function () {
          if (hidden[k[0]]) delete hidden[k[0]]; else hidden[k[0]] = true;
          drawWarnings();
          updateLegend();
        }, "sv-kind");
        b.append.apply(b, swatch(k[1], k[2]));
        b.style.color = k[1];
        b.title = "Toggle " + k[2] + " (click to show/hide)";
        press(b, !hidden[k[0]]);
        row.appendChild(b);
      });
    }
    row.hidden = !row.children.length;
  }

  function buildDrawer() {
    var drawer = el("div", "sv-pill sv-drawer");
    drawer.id = "sv-hazards";
    var row = el("div", "sv-row");

    var day = el("span", "sv-day", "Day 1");
    day.title = "The browser viewer shows the Day 1 outlook";
    row.appendChild(day);
    row.appendChild(el("span", "sv-sep"));

    var spcButtons = {};
    SPC_PRODUCTS.forEach(function (p) {
      var b = spcButtons[p[0]] = button(p[1], function () {
        setSpcMode(mode === p[0] ? "" : p[0]);      // click again to turn it off
        Object.keys(spcButtons).forEach(function (k) { press(spcButtons[k], k === mode); });
        updateLegend();
      });
      press(b, p[0] === mode);
      row.appendChild(b);
    });

    TOGGLES.forEach(function (t) {
      if (t[0] === "watches" || t[0] === "warnings") row.appendChild(el("span", "sv-sep"));
      var b = button(t[1], function () {
        on[t[0]] = !on[t[0]];
        press(b, on[t[0]]);
        call(t[2], [on[t[0]]]);
        updateLegend();
      });
      press(b, !!on[t[0]]);
      call(t[2], [!!on[t[0]]]);
      row.appendChild(b);
    });

    drawer.appendChild(row);
    els.legend = el("div", "sv-legend");
    drawer.appendChild(els.legend);
    return drawer;
  }

  // --- vehicle panel and details, as the desktop's ---------------------------
  var listed = "";          // what the rows were last built from

  function dot(color) {
    var d = el("span", "sv-dot", "●");
    d.style.color = color;
    return d;
  }

  function pick(id) {
    var at = selected.indexOf(id);
    if (at < 0) selected.push(id); else selected.splice(at, 1);
    call("stormFlyTo", [details[id].lat, details[id].lon, 13]);
    updateVehicles();
  }

  function vehicleRow(v) {
    var row = button("", function () { pick(v.id); }, "sv-vehicle");
    row.dataset.id = v.id;
    row.title = v.id;
    row.append(dot(v.color), el("span", "sv-name", v.id), el("span", "sv-mid", "·"),
               el("span", "sv-age", v.age + " old"));
    press(row, selected.indexOf(v.id) >= 0);
    return row;
  }

  // one column per kind of vehicle, freshest first. Rebuilt only when a row
  // would change, so a click or the keyboard focus isn't lost to each report
  function updateRows() {
    var all = Object.keys(details).map(function (id) { return details[id]; });
    all.sort(function (a, b) {
      return a.type.localeCompare(b.type) || a.tier - b.tier || a.id.localeCompare(b.id);
    });
    var now = JSON.stringify(all.map(function (v) {
      return [v.id, v.type, v.color, v.age, selected.indexOf(v.id) >= 0];
    }));
    if (now === listed) return;
    listed = now;
    var focused = document.activeElement && document.activeElement.dataset.id;
    els.total.textContent = all.length;
    els.empty.hidden = all.length > 0;
    els.columns.textContent = "";
    var column = null, type = null;
    all.forEach(function (v) {
      if (v.type !== type) {
        type = v.type;
        column = el("div", "sv-column");
        column.appendChild(el("div", "sv-type", type.toUpperCase()));
        els.columns.appendChild(column);
      }
      var row = vehicleRow(v);
      column.appendChild(row);
      if (v.id === focused) row.focus();
    });
  }

  function detailSection(v) {
    var box = el("div", "sv-section");
    var top = el("div", "sv-head");
    top.append(dot(v.color), el("span", "sv-name", v.id), el("span", "", v.age + " old"),
               el("span", "sv-space"), el("span", "", "lat"), el("span", "sv-value", v.lat.toFixed(4)),
               el("span", "", "lon"), el("span", "sv-value", v.lon.toFixed(4)));
    var grid = el("div", "sv-grid");
    [["Temp", v.temp], ["Dew", v.dew], ["Wind", v.wind], ["Pres", v.pres]].forEach(function (o) {
      grid.append(el("span", "", o[0]), el("span", "sv-value", o[1]));
    });
    box.append(top, el("div", "sv-time", v.time), grid);
    return box;
  }

  function updateVehicles() {
    if (!els.vehicles) return;
    updateRows();
    els.vehicles.hidden = !panelOpen;
    // a vehicle that has left the map keeps its pick, for when it reports again
    var shown = selected.filter(function (id) { return details[id]; });
    els.detail.hidden = !panelOpen || !shown.length;
    if (els.detail.hidden) return;
    els.picked.textContent = "DETAILS (" + shown.length + ")";
    els.sections.textContent = "";
    shown.forEach(function (id) { els.sections.appendChild(detailSection(details[id])); });
  }

  function buildVehicles() {
    els.vehicles = el("div", "sv-pill");
    els.vehicles.id = "sv-vehicles";
    var head = el("div", "sv-head");
    els.total = el("span", "sv-total", "0");
    head.append(el("span", "sv-title", "VEHICLES"), els.total);
    els.empty = el("div", "sv-empty", "AWAITING VEHICLES...");
    els.columns = el("div", "sv-columns");
    els.vehicles.append(head, els.empty, els.columns);
    els.detail = el("div", "sv-pill");
    els.detail.id = "sv-detail";
    els.picked = el("div", "sv-title");
    els.sections = el("div");
    els.detail.append(els.picked, els.sections);
    els.vehicles.hidden = els.detail.hidden = true;
  }

  function toolButton(icon, label, tip, onClick) {
    var b = button("", onClick, "sv-tool");
    b.innerHTML = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" ' +
      'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' + cfg.icons[icon] + "</svg>";
    b.appendChild(document.createTextNode(label));
    b.title = label + ": " + tip;
    press(b, false);
    return b;
  }

  function buildToolbar() {
    var top = el("div");
    top.id = "sv-top";
    var bar = el("div", "sv-pill");
    bar.id = "sv-toolbar";
    // one drawer at a time, as on the desktop
    var drawers = [];
    function drawerButton(icon, label, tip, drawer) {
      var b = toolButton(icon, label, tip, function () {
        var open = !drawer.classList.contains("open");
        drawers.forEach(function (d) {
          var on = open && d[1] === drawer;
          press(d[0], on);
          d[1].classList.toggle("open", on);
        });
      });
      drawers.push([b, drawer]);
      return b;
    }
    if (cfg.radarSite) {
      els.radarButton = drawerButton("radar", "RADAR", "Show/hide radar controls", buildRadar());
      updateRadar();
    }
    drawerButton("hazards", "HAZARDS", "Show/hide SPC and NWS hazard overlays", buildDrawer());
    var team = toolButton("vehicles", "VEHICLES", "Toggle vehicle panel", function () {
      panelOpen = !panelOpen;
      press(team, panelOpen);
      updateVehicles();
    });
    drawers.forEach(function (d) { bar.appendChild(d[0]); });
    bar.append(el("span", "sv-group"), team);
    buildVehicles();
    // stacked in the desktop's order; the vehicle panel stays open beside a drawer
    top.append(bar, els.vehicles, els.detail);
    drawers.forEach(function (d) { top.appendChild(d[1]); });
    document.body.appendChild(top);
    setSpcMode(mode);
    updateLegend();
    updateVehicles();
  }

  // --- a shared item's details, as the desktop's dialog, read only -------------
  function fillItem(item) {
    var box = els.item;
    box.textContent = "";
    var head = el("div", "sv-item-head");
    if (item.symbol) {
      var symbol = el("span", "sv-symbol", item.symbol);
      symbol.style.color = item.color;
      head.appendChild(symbol);
    }
    var title = el("h2", "", item.title);
    title.id = "sv-item-title";
    if (!item.symbol) title.style.color = item.color;
    head.appendChild(title);
    box.appendChild(head);
    if (item.place) box.appendChild(el("div", "sv-place", item.place));
    if (item.hint) box.appendChild(el("div", "sv-hint", item.hint));
    if (item.fields.length) {
      var list = el("dl");
      item.fields.forEach(function (f) { list.append(el("dt", "", f[0]), el("dd", "", f[1])); });
      box.appendChild(list);
    }
    var close = button("Close", closeItem, "sv-close");
    close.autofocus = true;
    box.appendChild(close);
  }

  function showItem(kind, id) {
    var item = info[kind + " " + id];
    if (!item || !els.item) return;
    opened = kind + " " + id;
    fillItem(item);
    if (!els.item.open) els.item.showModal();
  }

  function closeItem() {
    opened = "";
    if (els.item && els.item.open) els.item.close();
  }

  function buildItem() {
    els.item = el("dialog");
    els.item.id = "sv-item";
    els.item.setAttribute("aria-labelledby", "sv-item-title");
    // Esc closes it too; a click on the dimmed map around it does the same
    els.item.addEventListener("close", function () { if (!els.item.open) opened = ""; });
    els.item.addEventListener("click", function (e) {
      var r = els.item.getBoundingClientRect();
      if (e.target === els.item && (e.clientX < r.left || e.clientX > r.right ||
                                    e.clientY < r.top || e.clientY > r.bottom)) closeItem();
    });
    document.body.appendChild(els.item);
  }

  // --- status pill, bottom left, as the desktop's in VIEWER ------------------
  function line(parts) {
    var row = el("div", "sv-line");
    parts.forEach(function (p) { row.appendChild(p); });
    return row;
  }

  function divider() { return el("span", "sv-div"); }

  function buildStatus() {
    var pill = el("div");
    pill.id = "sv-status";
    els.message = el("span", "sv-label");
    els.coords = el("span", "sv-coords", "LAT: ---.----  LON: ---.----");
    els.count = el("span", "sv-count");
    els.mqtt = el("span", "sv-badge");
    els.net = el("span", "sv-badge");
    els.date = el("span");
    els.clock = el("span", "sv-clock");
    var space = el("span", "sv-space");
    pill.appendChild(line([el("span", "muted", "STORM v" + cfg.version), els.message]));
    pill.appendChild(line([el("span", "sv-badge mode_viewer", "● VIEWER"), divider(),
                           els.coords, divider(), els.count]));
    pill.appendChild(line([els.mqtt, divider(), els.net, space, els.date, divider(), els.clock]));
    document.body.appendChild(pill);
    tickClock();
    setInterval(tickClock, 1000);
    updateStatus();
  }

  var MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

  function tickClock() {
    var now = new Date();
    els.date.textContent = now.getUTCDate() + " " + MONTHS[now.getUTCMonth()] + " " + now.getUTCFullYear();
    els.clock.textContent = now.toISOString().slice(11, 19) + " UTC";
    updateRadar();
  }

  function badge(node, text, cls) {
    node.textContent = "● " + text;
    node.className = "sv-badge " + cls;
  }

  function updateStatus() {
    if (!els.count) return;
    els.count.textContent = "VEHICLES: " + Object.keys(vehicles).length;
    // what the server last said about its broker is stale while we can't hear it
    if (!linked || !broker) badge(els.mqtt, "MQTT —", "off");
    else if (broker === "ok") badge(els.mqtt, "MQTT OK", "ok");
    else if (broker === "none") badge(els.mqtt, "NO BROKER", "off");
    else badge(els.mqtt, "MQTT OFFLINE", "error");
    if (linked) badge(els.net, "NET OK", "ok");
    else badge(els.net, "RECONNECTING", "warn");
  }

  // right-padded as the desktop's "{lat:>9.4f}", so it doesn't jitter
  function pad(value, width) { return value.toFixed(4).padStart(width, " "); }

  function pointer(lat, lon) {
    if (els.coords) els.coords.textContent = "LAT: " + pad(lat, 9) + "  LON: " + pad(lon, 10);
  }

  var started = false;
  function start() {
    if (started) return;
    started = true;
    buildToolbar();
    buildStatus();
    if (cfg.radarSite) {
      buildTimeline();
      buildSettings();
      updateRadar();
      placeTimeline();
      // the status pill's size decides where the bar goes
      new ResizeObserver(placeTimeline).observe(document.getElementById("sv-status"));
    }
    buildItem();
    var source = new EventSource(cfg.base + "/events");
    source.onopen = function () { linked = true; updateStatus(); };
    source.onmessage = function (e) {
      try { handle(JSON.parse(e.data)); } catch (err) { console.error("viewer: bad message", err); }
    };
    // EventSource reconnects by itself; the server then starts with a reset
    source.onerror = function () { linked = false; updateStatus(); };
  }

  window.StormViewer = { start: start, pointer: pointer, item: showItem, radarFailed: failed };
  if (window._stormMapReady) start();
})();
