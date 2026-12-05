// The viewer: receives the server's map calls over /events and runs them on
// the page, and gives each visitor their own choice of layers.
(function () {
  var cfg = window.STORM_WEB;
  // ARCHIVE: the same day on this visitor's own clock (archive.js)
  var ARCHIVE = !!cfg.archive && /[?&]mode=archive(&|$)/.test(location.search);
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
    "stormRemoveStormCone",
    "stormSetScanSectors"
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
                       stormSetSpcWatchesGeoJSON: 1, stormSetSpcMdsGeoJSON: 1, stormSetScanSectors: 1 };
  var vehicles = {};        // on the map, by id: what draws each where it is now
  var stationPlots = true;  // this visitor's "station plots", as the desktop's
  var plots = {};           // each vehicle's plot, by id: the latest, and what is drawn
  var plotImages = {};      // plot images fetched, by token
  var stations = {};        // surface stations the server has, by id
  var asos = false;         // this visitor's ASOS button
  var asosBox = null;       // [west, south, east, north] they drew
  var asosDrawing = false;
  var surfacePlots = true;  // "show plots" in the surface drawer
  var surfaceDrawn = {};    // station plots on the map, by id: their token
  var surfaceDue = false;
  var asosNote = "";        // what the drawer says when there is no count to give
  var boxedAt = -1e9;       // when a box was last finished
  var sounding = false;     // SOUNDING is open
  var follow = false;       // vehicles follow the loop (VEH), off as on the desktop
  var past = false;         // the markers are showing where they were
  var details = {};         // what the panel shows for each
  var items = {};           // shared items on the map: [removing call, id]
  var info = {};            // what a click on each shared item shows
  var opened = "";          // the one on screen: "kind id"
  var selected = [];        // ids, in the order they were picked
  var panelOpen = false;
  var broker = "";          // "ok", "offline" or "none", from the server
  var scans = {};           // by radar product, oldest first: label, time, meta, token
  // ARCHIVE with Level 2 volumes: level2.js picks what is shown
  var LEVEL2 = ARCHIVE && !!cfg.level2;
  var product = LEVEL2 ? "level2" : cfg.radarProducts[0][0];       // this visitor's
  var frames = [];          // that product's scans
  var shownAt = "";         // the scan this visitor stepped to; "" follows the newest
  var looping = false;
  var satAt = "";           // with radar off: the satellite time stepped to, "" for newest
  var speed = { radar: 1, satellite: 1 };      // index into SPEEDS
  var loopTimer = null;
  var fetched = {};         // textures asked for ahead of playing, by token
  var radarOn = true;       // this visitor's "show data"
  var radarDrawn = "";      // the token on the map
  var radarFailed = false;  // this browser couldn't draw it
  var linked = false;       // is the event stream open
  var sat = {};             // satellite frames, oldest first, by "sector band"
  var night = {};           // is it dark over each MESO sector
  var satMode = "";         // "", "conus", "meso1" or "meso2": off until picked
  var satBand = "";         // this visitor's VIS or IR; "" is IR after dark
  var satOpacity = 0.7;     // as the desktop's
  var satDrawn = "";        // what is on the map
  var satFetched = {};      // images asked for ahead of the loop, by token
  var tilesSince = 0;       // when new CONUS tiles were asked for; 0 once in
  var els = {};
  var replayClock = null;   // a replay's time: {now, speed, at}; null when live
  var satModeDrawn = "";
  var scanCount = 0;        // scan sectors on the map
  var measuring = false;    // the MEASURE button
  var measured = 0;         // points placed so far
  var textScale = 100;      // this visitor's text size, %

  // what time it is for the data on screen: the server's clock in a replay
  function now() {
    if (ARCHIVE) return window.StormArchive.time();
    if (!replayClock) return Date.now();
    return replayClock.now + (performance.now() - replayClock.at) * replayClock.speed;
  }

  function call(fn, args) {
    if (typeof window[fn] === "function") window[fn].apply(null, args);
  }

  // a new connection starts from nothing: what the server sends next is the
  // whole current picture
  function reset() {
    Object.keys(vehicles).forEach(function (id) { call("stormRemoveVehicle", [id]); });
    vehicles = {};
    Object.keys(plots).forEach(removePlot);
    stations = {};
    drawSurface();
    if (window.StormTimeseries) window.StormTimeseries.reset();
    details = {};
    updateVehicles();
    // one deleted while we weren't listening won't be sent again: clear them all
    Object.keys(items).forEach(function (k) { call(items[k][0], [items[k][1]]); });
    items = {};
    info = {};
    closeItem();
    scanCount = 0;
    Object.keys(EMPTY_LAYERS).forEach(function (fn) {
      var args = [];
      for (var i = 0; i < EMPTY_LAYERS[fn]; i++) args.push(EMPTY);
      call(fn, args);
    });
    broker = "";
    scans = {};
    frames = [];
    stopLoop();
    updateProducts();
    drawRadar();
    sat = {};
    night = {};
    drawSatellite();
    setWarnings(EMPTY);
    updateStatus();
  }

  function handle(msg) {
    if (msg.reset) { reset(); return; }
    if (typeof msg.broker === "string") { broker = msg.broker; updateStatus(); return; }
    if (msg.clock) {
      replayClock = { now: msg.clock.now, speed: msg.clock.speed, at: performance.now() };
      return;
    }
    if (msg.radar) { setScans(msg.radar); return; }
    if (msg.satellite) { setSatellite(msg.satellite); return; }
    if (msg.vehicle) { details[msg.vehicle.id] = msg.vehicle; updateVehicles(); return; }
    if (msg.plot) { setPlot(msg.plot); return; }
    if (msg.surface) { setStation(msg.surface); return; }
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
      removePlot(msg.args[0]);
      updateVehicles();
    }
    if (msg.fn === "stormSetScanSectors") scanCount = features(msg.args[0]).length;
    if (msg.fn === "stormSetNwsWarningsGeoJSON") setWarnings(msg.args[0]);
    else call(msg.fn, msg.args);
    updateStatus();
    updateLayers();
  }

  // ARCHIVE going back in time: take off what a message of this key put up
  function unset(key) {
    var at = key.indexOf(":"), kind = at < 0 ? key : key.slice(0, at), id = key.slice(at + 1);
    var removes = { vehicle: "stormRemoveVehicle", annotation: "stormRemoveAnnotation",
                    drawing: "stormRemoveDrawing", cone: "stormRemoveStormCone" };
    var layers = { spc: "stormSetSpcGeoJSON", nws: "stormSetNwsWarningsGeoJSON",
                   watches: "stormSetSpcWatchesGeoJSON", mds: "stormSetSpcMdsGeoJSON",
                   scans: "stormSetScanSectors" };
    if (removes[kind]) handle({ fn: removes[kind], args: [id] });
    else if (layers[key]) {
      var args = [];
      for (var i = 0; i < EMPTY_LAYERS[layers[key]]; i++) args.push(EMPTY);
      handle({ fn: layers[key], args: args });
    } else if (kind === "plot") removePlot(id);
    else if (kind === "surface") { delete stations[id]; drawSurface(); }
    else if (kind === "satellite") {
      var part = id.split(":");
      setSatellite({ sector: part[0], band: part[1] || "vis", frames: [] });
    } else if (key.indexOf("radar ") === 0) setScans({ product: key.slice(6), frames: [] });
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
  // the loop's frame on screen, or null when live
  function pastFrame() {
    if (!follow || atLive()) return null;
    var list = driverFrames();
    return list[driverIndex(list)] || null;
  }

  function placeVehicle(id) {
    renderPlot(id);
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

  // --- vehicle station plots: the desktop's images, fetched by token ----------

  function plotImage(token) {
    if (plotImages[token]) return plotImages[token];
    var kept = Object.keys(plotImages);
    if (kept.length > 300) kept.slice(0, 150).forEach(function (k) { delete plotImages[k]; });
    var got = plotImages[token] = fetch(cfg.base + "/plot.png?t=" + token)
      .then(function (r) {
        if (!r.ok) throw new Error(r.status);
        return r.blob();
      })
      .then(function (blob) {
        return new Promise(function (done) {
          var reader = new FileReader();
          reader.onload = function () { done(reader.result.split(",")[1]); };
          reader.readAsDataURL(blob);
        });
      });
    got.catch(function () { delete plotImages[token]; });
    return got;
  }

  function setPlot(msg) {
    var plot = plots[msg.id] || (plots[msg.id] = { asked: 0, drawn: 0, shown: "", wanted: "" });
    plot.live = msg;
    renderPlot(msg.id);
  }

  // what a vehicle's plot should be: its latest, or with the loop in the past
  // the one it had then, where it was then
  function plotFor(id) {
    var frame = pastFrame();
    if (!frame) return plots[id].live;
    var was = (frame.vehicles || {})[id];
    return was && was[2] ? { lat: was[0], lon: was[1], token: was[2] } : null;
  }

  function renderPlot(id) {
    var plot = plots[id];
    if (!plot) return;
    var want = plotFor(id);
    plot.at = want;
    if (!want || want.token === plot.shown) {
      plot.drawn = plot.asked;        // nothing still on its way may replace this
      plot.wanted = plot.shown;
      if (want) call("stormMoveStationPlot", [id, want.lat, want.lon]);
      else {
        plot.shown = plot.wanted = "";
        call("stormRemoveStationPlot", [id]);
      }
      return;
    }
    call("stormMoveStationPlot", [id, want.lat, want.lon]);
    if (want.token === plot.wanted) return;
    plot.wanted = want.token;
    var order = ++plot.asked;
    plotImage(want.token).then(function (png) {
      // on a slow link an older image still beats none, but never replaces a newer one
      if (plots[id] !== plot || order <= plot.drawn || !plot.at) return;
      plot.drawn = order;
      plot.shown = want.token;
      call("stormAddStationPlot", [id, plot.at.lat, plot.at.lon, png]);
    }).catch(function () { if (plot.wanted === want.token) plot.wanted = ""; });
  }

  function removePlot(id) {
    delete plots[id];
    call("stormRemoveStationPlot", [id]);
  }

  // --- surface stations (ASOS): the visitor draws a box, as in ARCHIVE --------
  function setStation(msg) {
    stations[msg.id] = msg;
    if (surfaceDue) return;
    surfaceDue = true;                // one pass for a whole batch of messages
    setTimeout(drawSurface, 50);
  }

  function inBox(s) {
    return asosBox && s.lon >= asosBox[0] && s.lon <= asosBox[2] && s.lat >= asosBox[1] && s.lat <= asosBox[3];
  }

  function drawSurface() {
    surfaceDue = false;
    var add = [], wanted = {};
    Object.keys(stations).forEach(function (id) {
      var s = stations[id];
      if (!asos || !inBox(s)) return;
      wanted[id] = s.token;
      if (surfaceDrawn[id] !== s.token) {
        add.push({ id: id, lat: s.lat, lon: s.lon, name: s.name, token: ARCHIVE ? s.token : "" });
      }
    });
    var gone = Object.keys(surfaceDrawn).filter(function (id) { return !wanted[id]; });
    surfaceDrawn = wanted;
    if (gone.length) call("stormRemoveSurfaceStationPlotBatch", [gone]);
    if (add.length) call("stormAddSurfaceStationPlotBatch", [add]);
    updateSurface();
  }

  function boxMode(on) {
    if (on === asosDrawing) return;
    asosDrawing = on;
    document.body.classList.toggle("sv-boxing", on);
    call("stormSetAsosBoxMode", [on]);      // off also gives the map back
  }

  function drawBox() {
    setMeasure(false);
    asosBox = null;
    asosNote = "ASOS — drag a box on the map";
    boxMode(false);
    boxMode(true);
    drawSurface();
  }

  function setAsos(want) {
    asos = want;
    asosNote = "";
    if (asos && !asosBox) setMeasure(false);          // one tool has the clicks
    if (asos && !asosBox) { drawBox(); return; }
    boxMode(false);
    drawSurface();
  }

  function boxDrawn(west, south, east, north) {
    boxedAt = performance.now();
    boxMode(false);
    asosBox = [west, south, east, north];
    asosNote = "";
    drawSurface();
  }

  function boxCancelled() {
    boxMode(false);
    if (!asosBox) { asos = false; asosNote = "ASOS: box canceled"; }
    updateSurface();
  }

  // letting go of a box also clicks the map: that click opens nothing
  function boxing() { return asosDrawing || performance.now() - boxedAt < 600; }

  // the map page draws its box with the mouse; a finger stands in for one
  function touchAsMouse(e) {
    if (!asosDrawing || !e.target.closest || !e.target.closest(".maplibregl-canvas-container")) return;
    e.preventDefault();
    var finger = e.changedTouches[0];
    var type = { touchstart: "mousedown", touchmove: "mousemove", touchend: "mouseup" }[e.type];
    e.target.dispatchEvent(new MouseEvent(type, { bubbles: true, cancelable: true, button: 0,
                                                  clientX: finger.clientX, clientY: finger.clientY }));
  }

  function updateSurface() {
    updateLayers();
    if (!els.asos) return;
    press(els.asos, asos);
    els.newBox.hidden = !asos;
    var count = Object.keys(surfaceDrawn).length;
    var text = asosNote;
    if (!text) {
      if (!asos) text = asosBox ? "ASOS off" : "ASOS: turn on, then drag a box on the map";
      else if (count) text = "ASOS: " + count + (count === 1 ? " station" : " stations");
      else if (Object.keys(stations).length) text = "ASOS: no stations in that box. This replay has Nebraska and nearby.";
      else text = "ASOS: no reports yet";
    }
    els.surfaceStatus.textContent = text;
    // ARCHIVE's age key is there from the start, as the desktop's
    els.surfaceLegend.hidden = !asos && !ARCHIVE;
  }

  function buildSurface() {
    var drawer = el("div", "sv-pill sv-drawer");
    drawer.id = "sv-surface";
    var row = el("div", "sv-row");
    els.asos = button("ASOS", function () { setAsos(!asos); });
    els.asos.title = "Replay the ASOS stations inside a box you draw on the map";
    var column = el("div", "sv-column-tight");
    var show = el("label", "sv-check");
    var check = el("input");
    check.type = "checkbox";
    check.checked = surfacePlots;
    check.addEventListener("change", function () {
      surfacePlots = check.checked;
      call("stormSetSurfaceStationPlotsVisible", [surfacePlots]);
    });
    show.append(check, document.createTextNode("show plots"));
    els.newBox = button("new ASOS bbox", drawBox, "sv-link");
    els.newBox.title = "Draw another box (replaces these stations)";
    column.append(show, els.newBox);
    row.append(els.asos, el("span", "sv-sep"), column);
    els.surfaceStatus = el("div", "sv-surface-status");
    els.surfaceStatus.setAttribute("role", "status");
    var legend = els.surfaceLegend = el("div", "sv-surface-legend", "Report age at the clock: ");
    var ages = cfg.surfaceAge;
    ["≤ " + ages[0] + " min", "≤ " + ages[1] + " min", "> " + ages[1] + " min"].forEach(function (label, i) {
      var dot = el("span", "", "●");
      dot.style.color = cfg.ageColors[i];
      legend.append(dot, document.createTextNode(" " + label + "  "));
    });
    drawer.append(row, els.surfaceStatus, legend);
    ["touchstart", "touchmove", "touchend"].forEach(function (type) {
      document.addEventListener(type, touchAsMouse, { capture: true, passive: false });
    });
    updateSurface();
    return drawer;
  }

  // --- radar: the server sends each scan, this browser draws it --------------
  function frameIndex() {
    for (var i = 0; i < frames.length; i++) if (frames[i].token === shownAt) return i;
    return frames.length - 1;
  }

  function current() { return frames[frameIndex()] || null; }

  function setScans(msg) {
    scans[msg.product] = msg.frames;
    updateProducts();
    if (msg.product === product) setFrames(msg.frames);
  }

  // another product starts live, as on the desktop
  function setProduct(code) {
    stopLoop();
    product = code;
    frames = scans[code] || [];
    fetched = {};
    radarFailed = false;
    drawRadar();
  }

  // one with no scans can't be picked
  function updateProducts() {
    if (!els.product) return;
    [].forEach.call(els.product.options, function (o) {
      o.disabled = o.value !== product && !(scans[o.value] || []).length;
    });
  }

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

  // --- the loop: radar drives it while its data is on, else satellite ---------
  function driver() {
    if (ARCHIVE) return "";                   // the clock does it: no loop
    if (cfg.radarSite && radarOn) return "radar";
    return satMode ? "satellite" : "";
  }

  function driverFrames() {
    var d = driver();
    return d === "radar" ? frames : d ? satFrames() : [];
  }

  // satellite goes by time, so a change of band or sector keeps the place
  function satIndex(list) {
    if (!satAt) return list.length - 1;
    var found = 0;
    list.forEach(function (f, i) { if (Date.parse(f.time) <= Date.parse(satAt)) found = i; });
    return found;
  }

  function driverIndex(list) { return driver() === "radar" ? frameIndex() : satIndex(list); }

  function atLive() { return !looping && !(driver() === "radar" ? shownAt : satAt); }

  // draw frame i of the driving loop
  function showFrame(i) {
    var list = driverFrames();
    // the newest is live: it keeps following new frames
    var live = i >= list.length - 1 && !looping;
    if (driver() === "radar") shownAt = live ? "" : list[i].token;
    else satAt = live ? "" : list[i].time;
    drawRadar();
  }

  function fetchPastPlots() {
    if (!follow || !stationPlots) return;
    driverFrames().forEach(function (f) {
      Object.keys(f.vehicles || {}).forEach(function (id) {
        if (f.vehicles[id][2]) plotImage(f.vehicles[id][2]).catch(function () {});
      });
    });
  }

  function fetchLoop() {
    fetchPastPlots();
    if (driver() === "radar") fetchFrames();
    else fetchSatellite(true);
  }

  function advance() {
    var list = driverFrames();
    if (!list.length) return;
    var next = (driverIndex(list) + 1) % list.length;
    // not until the last one is up, so a slow connection doesn't skip frames
    if (driver() === "radar") {
      if (window.stormRadarGLLoading()) return;
    } else {
      var img = satFetched[list[next].token];
      if (img && !img.complete) return;
    }
    // nor ahead of CONUS tiles, waiting as long as the desktop does
    if (tilesSince && Date.now() - tilesSince < TILE_WAIT_MS) return;
    if (driver() === "radar") shownAt = list[next].token;
    else satAt = list[next].time;
    drawRadar();
  }

  function setLooping(on) {
    var list = driverFrames();
    looping = on && list.length > 1;
    clearInterval(loopTimer);
    if (!looping) return;
    var i = driverIndex(list);
    fetchLoop();
    if (driver() === "radar") shownAt = list[i].token;
    else satAt = list[i].time;
    loopTimer = setInterval(advance, SPEEDS[speed[driver()]][1][driver()]);
  }

  // back to live, whichever was driving
  function stopLoop() {
    setLooping(false);
    shownAt = "";
    satAt = "";
  }

  function togglePlay() {
    if (driverFrames().length < 2) return;
    var play = !looping;
    setLooping(play);
    if (!play) {
      // as the desktop: radar returns to the newest, satellite stays where it is
      if (driver() === "radar") shownAt = "";
      else if (satIndex(driverFrames()) === driverFrames().length - 1) satAt = "";
    }
    drawRadar();
  }

  function step(delta) {
    var list = driverFrames();
    if (list.length < 2) return;
    fetchLoop();
    showFrame(Math.max(0, Math.min(list.length - 1, driverIndex(list) + delta)));
  }

  function goLive() {
    stopLoop();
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
    drawSatellite();
    updateRadar();
  }

  function updateRadar() {
    var frame = current(), newest = frames[frames.length - 1];
    var label = frame && radarOn && !radarFailed ? frame.label : "";
    if (ARCHIVE) label = "Radar: " + (label || (radarFailed ? "couldn't draw" : radarOn ? "none yet" : "off"));
    if (els.message) els.message.textContent = label;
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
    updateLayers();
  }

  function minutesSince(time) {
    return Math.max(0, Math.floor((now() - new Date(time)) / 60000));
  }

  // --- satellite: CONUS tiles from nowCOAST, MESO images from the server ------
  var SECTORS = [["conus", "CONUS"], ["meso1", "MESO-1"], ["meso2", "MESO-2"]];
  // how far behind the loop time a frame may be (session/loop.py), and how
  // faint the last one goes when there is none (ui/app/main_window_loop.py)
  var TOLERANCE_S = { conus: 600, meso1: 180, meso2: 180 };
  var NO_FRAME_DIM = 0.3;
  var TILE_WAIT_MS = 1500;

  function bandOf(mode) {
    if (mode === "conus") return "vis";       // nowCOAST has only visible
    return satBand || (night[mode] ? "ir" : "vis");
  }

  function satFrames() {
    return satMode ? sat[satMode + " " + bandOf(satMode)] || [] : [];
  }

  function setSatellite(msg) {
    sat[msg.sector + " " + msg.band] = msg.frames;
    if (msg.sector !== "conus") night[msg.sector] = msg.night;
    var keep = {};
    Object.keys(sat).forEach(function (k) {
      sat[k].forEach(function (f) { if (satFetched[f.token]) keep[f.token] = satFetched[f.token]; });
    });
    satFetched = keep;
    drawMesoBoxes();
    drawSatellite();
  }

  function drawMesoBoxes() {
    var boxes = [];
    [["meso1", "MESO-1"], ["meso2", "MESO-2"]].forEach(function (s) {
      var list = sat[s[0] + " vis"] || sat[s[0] + " ir"];
      if (!list || !list.length) return;
      var b = list[list.length - 1].bbox;
      boxes.push({ label: s[1], west: b[0], south: b[1], east: b[2], north: b[3] });
    });
    call("stormSetMesoSectors", [JSON.stringify(boxes)]);
  }

  // the latest frame at or before the loop time, if close enough, as the desktop picks
  function frameAt(list, time, tolerance) {
    var at = Date.parse(time), found = null;
    list.forEach(function (f) { if (Date.parse(f.time) <= at) found = f; });
    return found && at - Date.parse(found.time) <= tolerance * 1000 ? found : null;
  }

  // the radar loop's time while it plays or is stepped back, else null for live
  function loopTime() {
    return radarOn && (looping || shownAt) && current() ? current().time : null;
  }

  function imageUrl(token) { return cfg.base + "/satellite/frame.webp?t=" + token; }

  // the images the loop will want, only once a visitor plays or steps: all of
  // them when satellite drives, else the one each radar scan will show
  function fetchSatellite(own) {
    var list = satFrames();
    var wanted = own ? list : frames.map(function (radar) {
      return frameAt(list, radar.time, TOLERANCE_S[satMode]);
    });
    wanted.forEach(function (f) {
      // live CONUS is map tiles, which have no token to ask for
      if (!f || !f.token || satFetched[f.token]) return;
      var img = satFetched[f.token] = new Image();
      img.crossOrigin = "anonymous";      // as the map's, so it reuses this download
      img.src = imageUrl(f.token);
    });
  }

  function drawSatellite() {
    var list = satFrames(), time = loopTime();
    var own = driver() === "satellite" && !atLive();      // its own loop, not radar's
    var frame = !list.length ? null
      : time ? frameAt(list, time, TOLERANCE_S[satMode])
      : list[own ? satIndex(list) : list.length - 1];
    if (!list.length) {
      // off, or nothing yet for this sector: don't leave another's image up
      if (satDrawn) { satDrawn = ""; call("stormSetSatelliteVisible", [false]); }
      tilesSince = 0;
    } else if (!frame) {
      // dim what is up if it is this sector's; never another's
      if (satDrawn.indexOf(satMode + " " + bandOf(satMode) + " ") !== 0) {
        satDrawn = "";
        call("stormSetSatelliteVisible", [false]);
      }
      call("stormSetSatelliteOpacity", [satOpacity * NO_FRAME_DIM]);
    } else {
      var want = satMode + " " + bandOf(satMode) + " " + (frame.token || frame.iso);
      call("stormSetSatelliteOpacity", [satOpacity]);
      if (want !== satDrawn) {
        satDrawn = want;
        // setting the mode again would clear a CONUS image before the next is in
        if (satMode !== satModeDrawn) call("stormSetSatelliteMode", [satModeDrawn = satMode]);
        call("stormSetSatelliteVisible", [true]);
        if (frame.iso) {
          if (time || own) tilesSince = Date.now();
          call("stormSetSatelliteTime", [frame.iso]);
        } else {
          var b = frame.bbox;
          call("stormSetSatelliteFrame", [imageUrl(frame.token), b[0], b[1], b[2], b[3]]);
        }
      }
    }
    if (time || own) fetchSatellite(own);
    updateSatellite(frame, time);
    updateTimeline();
    updateLayers();
    if (window.StormLayers) window.StormLayers.changed();
  }

  function updateSatellite(frame, time) {
    if (!els.satButton) return;
    SECTORS.forEach(function (s) {
      var b = els.sectors[s[0]];
      b.disabled = !(sat[s[0] + " vis"] || sat[s[0] + " ir"] || []).length;
      press(b, satMode === s[0]);
    });
    var band = bandOf(satMode || "meso1");
    ["vis", "ir"].forEach(function (key) {
      var b = els.bands[key];
      b.disabled = satMode === "conus";
      press(b, satMode !== "conus" && key === band);
    });
    els.irLegend.hidden = !(satMode.indexOf("meso") === 0 && band === "ir");

    // each frame's own scan time, so an old one is plain to see
    var text = "";
    if (satMode) {
      var name = "GOES " + satMode.toUpperCase().replace("MESO", "MESO-") + " " + bandOf(satMode).toUpperCase();
      if (frame) text = name + " " + new Date(frame.time).toISOString().slice(11, 16) + "Z";
      else text = name + (time ? " no frame" : " loading");
    }
    els.satLine.hidden = !text && !ARCHIVE;
    els.satMessage.textContent = ARCHIVE ? "Sat: " + (text || "off") : text;
    els.satTime.textContent = text && frame ? text.slice(-6) + ", " + ageText(minutesSince(frame.time)) + " old" : "";
    updateSatelliteAge();
  }

  function updateSatelliteAge() {
    if (!els.satButton) return;
    var list = satFrames();
    els.satButton.classList.toggle("dot-stale",
      !!list.length && minutesSince(list[list.length - 1].time) >= cfg.satelliteAge[1]);
  }

  // -90 to 50 °C in the IR colour table, with its step into colour at -30 °C
  function irLegend() {
    var lo = cfg.irRange[0], hi = cfg.irRange[1];
    var stops = cfg.irStops.map(function (s) {
      return "rgb(" + s[1].join(",") + ") " + (100 * (s[0] - lo) / (hi - lo)).toFixed(2) + "%";
    });
    var row = el("div", "sv-ir");
    var bar = el("span", "sv-irbar");
    bar.style.background = "linear-gradient(to right, " + stops.join(", ") + ")";
    bar.title = "Cloud-top temperature: grey above -30 °C, colors for colder tops";
    row.append(el("span", "", Math.round(lo - 273.15) + " °C"), bar,
               el("span", "", Math.round(hi - 273.15) + " °C"));
    return row;
  }

  function buildSatellite() {
    var drawer = el("div", "sv-pill sv-drawer");
    drawer.id = "sv-satellite";
    var row = el("div", "sv-row");
    els.sectors = {};
    SECTORS.forEach(function (s) {
      var b = els.sectors[s[0]] = button(s[1], function () {
        if (driver() === "satellite") stopLoop();     // another sector starts live
        satMode = satMode === s[0] ? "" : s[0];      // click again to turn it off
        if (!satMode) { satDrawn = ""; call("stormSetSatelliteVisible", [false]); }
        drawRadar();
      });
      if (s[0] !== "conus") {
        // hovering a MESO button outlines where its sector is
        b.addEventListener("pointerenter", function () {
          if (!b.disabled) call("stormPreviewMesoSector", [s[1]]);
        });
        b.addEventListener("pointerleave", function () { call("stormClearMesoPreview", []); });
      }
      row.appendChild(b);
    });
    row.appendChild(el("span", "sv-sep"));
    els.bands = {};
    [["vis", "VIS", "Visible (band 2) reflectance"], ["ir", "IR", "Infrared (band 13) cloud-top temperature"]]
      .forEach(function (band) {
        var b = els.bands[band[0]] = button(band[1], function () {
          satBand = band[0];
          drawSatellite();
        });
        b.title = band[2];
        row.appendChild(b);
      });
    row.appendChild(el("span", "sv-sep"));

    var opacity = el("label", "sv-opacity", "OPACITY");
    var slider = el("input");
    slider.type = "range";
    slider.min = 0;
    slider.max = 100;
    slider.value = satOpacity * 100;
    slider.addEventListener("input", function () {
      satOpacity = slider.value / 100;
      drawSatellite();
    });
    opacity.appendChild(slider);
    els.satTime = el("span", "sv-sattime");
    row.append(opacity, els.satTime);
    els.irLegend = irLegend();
    els.irLegend.hidden = true;
    drawer.append(row, els.irLegend);
    return drawer;
  }

  // --- time bar, bottom centre, as the desktop's (ui/widgets/loop_timeline.py) -
  // ms a frame, as the desktop's radar and satellite controls
  var SPEEDS = [["0.5\u00d7", { radar: 1000, satellite: 1200 }], ["1\u00d7", { radar: 500, satellite: 600 }],
                ["2\u00d7", { radar: 250, satellite: 300 }], ["3\u00d7", { radar: 167, satellite: 200 }]];
  var STRIP_PAD = 4;        // px kept clear at each end of the strip

  var stripSpan = null;     // first and last times on the strip, in ms

  function placeAt(node, time) {
    var s = stripSpan;
    var frac = (Date.parse(time) - s[0]) / (s[1] - s[0]);
    node.style.left = "calc(" + STRIP_PAD + "px + (100% - " + 2 * STRIP_PAD + "px) * " + frac + ")";
  }

  var ticked = "";          // the frames the ticks were last built from

  // a satellite frame with no radar scan close enough after it is never shown
  // by the radar loop, so it is drawn hollow
  function hollow(time, radar) {
    var at = Date.parse(time), reach = TOLERANCE_S[satMode] * 1000;
    return !!radar.length && !radar.some(function (r) {
      var gap = Date.parse(r.time) - at;
      return gap >= 0 && gap <= reach;
    });
  }

  // radar scans above the line, satellite frames below, as the desktop's strip.
  // While radar drives, the strip covers its scans only: satellite frames from
  // before or after them are left off
  function updateTicks() {
    var radar = driver() === "radar" ? frames : [], satellite = satFrames();
    var key = JSON.stringify([driver(), satMode, radar.map(function (f) { return f.time; }),
                              satellite.map(function (f) { return f.time; })]);
    if (key === ticked) return;
    ticked = key;
    els.ticks.textContent = "";
    var times = (driver() === "radar" ? radar : satellite).map(function (f) { return Date.parse(f.time); });
    if (!times.length) { stripSpan = null; return; }
    var lo = Math.min.apply(null, times), hi = Math.max.apply(null, times);
    stripSpan = hi > lo ? [lo, hi] : [lo - 60000, hi];
    function add(cls, f) {
      var tick = el("span", cls);
      placeAt(tick, f.time);
      els.ticks.appendChild(tick);
    }
    radar.forEach(function (f) { add("sv-tick", f); });
    satellite.forEach(function (f) {
      var at = Date.parse(f.time);
      if (at < lo || at > hi) return;
      add(hollow(f.time, radar) ? "sv-sattick hollow" : "sv-sattick", f);
    });
  }

  function updateTimeline() {
    var bar = els.timeline;
    if (!bar) return;
    var kind = driver();
    bar.hidden = !kind;
    if (bar.hidden) return;
    var list = driverFrames(), live = atLive(), several = list.length > 1;
    var frame = list[driverIndex(list)] || null;
    els.rate.value = speed[kind];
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

    updateTicks();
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
    var list = driverFrames();
    if (list.length < 2) return updateTimeline();
    var at = stripSpan[0] + (stripSpan[1] - stripSpan[0]) * stripFraction(e), best = 0;
    list.forEach(function (f, i) {
      if (Math.abs(Date.parse(f.time) - at) < Math.abs(Date.parse(list[best].time) - at)) best = i;
    });
    setLooping(false);
    fetchLoop();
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
    var narrowest = 450;      // leaves the strip the desktop's 120 px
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
    els.back = control("back", "Step back one frame ([)", function () { step(-1); });
    els.play = control("play", "Play / pause the loop (Space)", togglePlay);
    els.fwd = control("fwd", "Step forward one frame (])", function () { step(1); });

    els.strip = el("div", "sv-strip");
    els.ticks = el("div");
    els.cursor = el("span", "sv-cursor");
    els.strip.append(el("span", "sv-track"), els.ticks, els.cursor);
    els.strip.addEventListener("pointerdown", function (e) {
      if (e.button !== 0 || driverFrames().length < 2) return;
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

    var rate = els.rate = el("select", "sv-speed");
    rate.title = "Playback speed";
    rate.setAttribute("aria-label", "Playback speed");
    SPEEDS.forEach(function (s, i) { rate.add(new Option(s[0], i)); });
    rate.addEventListener("change", function () {
      if (!driver()) return;
      speed[driver()] = Number(rate.value);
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
    var picks;
    if (LEVEL2) picks = window.StormLevel2.build();
    else {
      var pick = els.product = el("select", "sv-day sv-product");
      pick.title = "Radar product";
      pick.setAttribute("aria-label", "Radar product");
      cfg.radarProducts.forEach(function (p) { pick.add(new Option(p[1], p[0])); });
      pick.value = product;
      pick.addEventListener("change", function () { setProduct(pick.value); });
      updateProducts();
      picks = [pick];
    }

    var show = el("label", "sv-check");
    var box = el("input");
    box.type = "checkbox";
    box.checked = radarOn;
    box.addEventListener("change", function () {
      stopLoop();                 // the loop changes hands, starting live
      radarOn = box.checked;
      if (LEVEL2) window.StormLevel2.setWanted(radarOn);
      drawRadar();
    });
    show.append(box, document.createTextNode(ARCHIVE ? "show on map" : "show data"));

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
    row.append(site);
    row.append.apply(row, picks);
    row.append(show, opacity);
    if (ARCHIVE && cfg.winds) {
      row.appendChild(button("VAD", function () { window.StormWinds.choose(now() / 1000); }, "sv-vad"));
      row.lastChild.title = "Lidar wind profiles from the lidar truck and the CLAMPS trailers";
    }
    row.appendChild(els.radarError);
    drawer.appendChild(row);
    updateRadar();
    return drawer;
  }

  // SOUNDING: in ARCHIVE, observed (radiosonde) soundings; the desktop's other
  // sources have nothing for the day
  function buildSounding() {
    var drawer = el("div", "sv-pill sv-drawer");
    drawer.id = "sv-sounding-drawer";
    var row = el("div", "sv-row");
    var obs = button("OBS", function () {}, "on");
    obs.title = "Observed radiosonde soundings: click a station on the map";
    press(obs, true);
    row.appendChild(obs);
    drawer.appendChild(row);
    return drawer;
  }

  // LIDAR: a lidar is picked on the map, like a radar station (lidar.js)
  function buildLidar() {
    var drawer = el("div", "sv-pill sv-drawer");
    drawer.id = "sv-lidar-drawer";
    var row = el("div", "sv-row");
    row.append.apply(row, window.StormLidar.controls());
    if (cfg.winds) {
      row.appendChild(button("WINDS", function () { window.StormWinds.choose(now() / 1000); }));
      row.lastChild.title = "The lidars' wind profiles for this date: hodograph and time-height";
    }
    drawer.appendChild(row);
    return drawer;
  }

  // --- the gear's pill, as the desktop's: text size, the loop's VEH, keys ------
  var SCALES = [100, 115, 130];
  var SCALE_KEY = "storm.textScale";

  function setScale(pct) {
    textScale = pct;
    document.documentElement.style.setProperty("--text-scale", pct / 100);
    try { localStorage.setItem(SCALE_KEY, pct); } catch (e) { /* until the page closes */ }
    Object.keys(els.scales).forEach(function (k) { press(els.scales[k], Number(k) === pct); });
  }

  function savedScale() {
    var kept = 100;
    try { kept = Number(localStorage.getItem(SCALE_KEY)); } catch (e) { /* none */ }
    return SCALES.indexOf(kept) >= 0 ? kept : 100;
  }

  function setSettingsOpen(open) {
    els.settings.hidden = !open;
    press(els.gear, open);
  }

  function settingRow(label, tip) {
    var row = el("div", "sv-setting-row");
    var name = el("span", "sv-setting", label);
    name.title = tip;
    row.appendChild(name);
    return row;
  }

  function buildSettings() {
    var gear = els.gear = button("", function () { setSettingsOpen(els.settings.hidden); });
    gear.id = "sv-gear";
    gear.innerHTML = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" ' +
      'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' + cfg.icons.gear + "</svg>";
    gear.title = "Settings";
    gear.setAttribute("aria-label", "Settings");
    press(gear, false);

    var pill = els.settings = el("div", "sv-pill");
    pill.id = "sv-settings";
    pill.hidden = true;
    var size = settingRow("TEXT SIZE", "Size of all interface text");
    els.scales = {};
    SCALES.forEach(function (pct) {
      var b = els.scales[pct] = button(pct + "%", function () { setScale(pct); }, "sv-set");
      b.title = "Interface text at " + pct + "%";
      size.appendChild(b);
    });
    pill.appendChild(size);
    if (!ARCHIVE && (cfg.radarSite || cfg.satellite)) {
      var loop = settingRow("LOOP", "What follows the radar loop");
      var veh = button("VEH", function () {
        follow = !follow;
        press(veh, follow);
        placeVehicles();
      }, "sv-set sv-veh");
      veh.title = "Vehicles follow the loop, shown where they were";
      press(veh, follow);
      loop.appendChild(veh);
      pill.appendChild(loop);
    }
    var last = el("div", "sv-setting-row");
    var keys = button("KEYBOARD SHORTCUTS", function () { setSettingsOpen(false); showKeys(true); }, "sv-set");
    keys.title = "Show the list of keys (?)";
    var reset = button("RESET LAYOUT", resetLayout, "sv-set");
    reset.title = "Close all drawers and 100% text";
    last.append(keys, reset);
    pill.appendChild(last);
    document.body.append(gear, pill);
    setScale(savedScale());
  }

  function resetLayout() {
    closeDrawers();
    if (panelOpen) els.team.click();
    setScale(100);
    setSettingsOpen(false);
  }

  // --- MAP: measure and the annotations, as the desktop's ----------------------
  function mapElement() { return document.getElementById("map"); }

  function prompt(text) {
    els.banner.hidden = !text;
    els.banner.textContent = text ? "▶  " + text : "";
  }

  function setMeasure(on) {
    if (!els.measure || on === measuring) return;
    if (on && asosDrawing) boxCancelled();
    if (on && sounding) closeDrawers();
    measuring = on;
    measured = 0;
    press(els.measure, on);
    mapElement().classList.toggle("measuring", on);
    if (on) {
      call("stormMeasureActivate", [true]);
      prompt("measure — click first point  ·  Esc to exit");
    } else {
      call("stormMeasureClear", []);
      prompt("");
    }
  }

  function mapClick(lat, lon) {
    if (!measuring || measured >= 2) return;
    call("stormMeasureClick", [lat, lon]);
    measured++;
    if (measured === 1) prompt("measure — click second point  ·  Esc to exit");
    else {
      // the line stays until MEASURE is turned off; clicks work as usual again
      mapElement().classList.remove("measuring");
      prompt("measure complete  ·  Esc to exit");
    }
  }

  function buildMap() {
    var drawer = el("div", "sv-pill sv-drawer");
    drawer.id = "sv-map";
    var row = el("div", "sv-row");
    els.measure = button("MEASURE", function () { setMeasure(!measuring); });
    els.measure.title = "Click two points to measure distance (M)";
    press(els.measure, false);
    var visible = true;
    var marks = button("ANNOTATIONS", function () {
      visible = !visible;
      press(marks, visible);
      call("stormSetAnnotationsVisible", [visible]);
    });
    marks.title = "Show or hide annotations: fronts, boundaries and other drawings, " +
      "annotation markers, and storm-motion cones";
    press(marks, visible);
    row.append(els.measure, marks);
    drawer.appendChild(row);
    return drawer;
  }

  // --- the layers pill: what is on ---------------------------------------------
  function updateLayers() {
    if (!window.StormLayers) return;
    var kinds = {};
    Object.keys(items).forEach(function (k) { kinds[k.split(" ")[0]] = true; });
    window.StormLayers.setActive({
      satellite: !!satDrawn,
      radar: !!(radarOn && current()),
      lidar: !!(window.StormLidar && window.StormLidar.onMap()),
      cwa: !!on.cwa,
      spc_outlook: mode === "outlook",
      spc_tor: mode === "tor",
      spc_wind: mode === "wind",
      spc_hail: mode === "hail",
      spc_watches: !!on.watches,
      spc_mds: !!on.mds,
      nws_warnings: !!on.warnings,
      scan_sectors: scanCount > 0,
      annotations: !!(kinds.stormRemoveAnnotation || kinds.stormRemoveDrawing),
      storm_cones: !!kinds.stormRemoveStormCone,
      asos: Object.keys(surfaceDrawn).length > 0
    });
  }

  // above the status pill, and above the time bar where that sits over it
  function placeLayers() {
    var pill = document.getElementById("sv-layers"), status = document.getElementById("sv-status");
    if (!pill || !status) return;
    var under = status.getBoundingClientRect();
    var bar = els.timeline && !els.timeline.hidden ? els.timeline.getBoundingClientRect() : null;
    var top = bar && bar.bottom <= under.top + 1 ? bar.top : under.top;
    pill.style.bottom = (window.innerHeight - top + 4) + "px";
  }

  // --- keys, as the desktop's ui/shortcuts.py, for what is here ----------------
  // a test keeps these in step with the desktop's table
  var KEYS = [
    ["Layers", "radar", "R", "Radar"],
    ["Layers", "satellite", "S", "Satellite"],
    ["Layers", "hazards", "H", "Hazards"],
    ["Layers", "surface", "O", "Surface obs"],
    ["Layers", "vehicles", "V", "Vehicles"],
    ["Map tools", "measure", "M", "Measure"],
    ["Map tools", "escape", "Esc", "Exit map mode / close drawer"],
    ["Playback", "loop", "Space", "Play / pause radar loop"],
    ["Playback", "frame_prev", "[", "Previous radar frame"],
    ["Playback", "frame_next", "]", "Next radar frame"],
    ["App", "help", "?", "Show / hide this list"]
  ];
  var ARCHIVE_KEYS = [
    ["Playback", "play", "Space", "Play / pause playback"],
    ["Playback", "step_back", "\u2190 / [ / A", "Step back"],
    ["Playback", "step_forward", "\u2192 / ] / D", "Step forward"],
    ["Playback", "skip_start", "Home", "Jump to start"],
    ["Playback", "skip_end", "End", "Jump to end"]
  ];
  var ARCHIVE_ACTIONS = { " ": "play", arrowleft: "step_back", "[": "step_back", a: "step_back",
                          arrowright: "step_forward", "]": "step_forward", d: "step_forward",
                          home: "skip_start", end: "skip_end" };

  function keyList() {
    if (!ARCHIVE) return KEYS;
    // no loop, and SURFACE has no key in ARCHIVE, as on the desktop
    var kept = KEYS.filter(function (k) { return k[0] !== "Playback" && k[1] !== "surface"; });
    return kept.slice(0, -1).concat(ARCHIVE_KEYS, kept.slice(-1));
  }

  function available(action) {
    if (action === "radar") return !!cfg.radarSite;
    if (action === "satellite") return !!cfg.satellite;
    if (action === "surface") return !!cfg.surface;
    if (action === "loop" || action.indexOf("frame_") === 0) return !!(cfg.radarSite || cfg.satellite);
    return true;
  }

  function showKeys(open) {
    els.keys.hidden = !open;
    if (open) els.keys.focus();
  }

  function buildKeys() {
    var box = els.keys = el("section");
    box.id = "sv-keys";
    box.tabIndex = -1;
    box.setAttribute("aria-label", "Keyboard shortcuts");
    var columns = el("div", "sv-key-columns");
    var group = "", list = null;
    keyList().forEach(function (k) {
      if (!available(k[1])) return;
      if (k[0] !== group) {
        group = k[0];
        var column = el("div");
        column.appendChild(el("h3", "", group.toUpperCase()));
        list = el("dl");
        column.appendChild(list);
        columns.appendChild(column);
      }
      list.append(el("dt", "", k[2]), el("dd", "", k[3]));
    });
    box.append(el("h2", "", "KEYBOARD SHORTCUTS"), columns,
               el("p", "", "Keys are off while typing in a text box. ? or Esc closes this."));
    box.hidden = true;
    box.addEventListener("click", function () { showKeys(false); });
    document.body.appendChild(box);
  }

  function escape() {
    if (!els.keys.hidden) showKeys(false);
    else if (!els.settings.hidden) setSettingsOpen(false);
    else if (!els.text.hidden) closeHazards();
    else if (measuring) setMeasure(false);
    else if (asosDrawing) return;               // the map page cancels its own box
    else closeDrawers();
  }

  function bindKeys() {
    var tabbed = false;     // focus got where it is by Tab, so Space belongs to it
    var drawerKeys = { r: "radar", s: "satellite", h: "hazards", v: "vehicles" };
    if (!ARCHIVE) drawerKeys.o = "surface";
    document.addEventListener("pointerdown", function () { tabbed = false; }, true);
    document.addEventListener("keydown", function (e) {
      if (e.key === "Tab") { tabbed = true; return; }
      // an open dialog or the timeseries window has the keyboard
      if (els.about && els.about.open) return;
      var series = document.getElementById("sv-series");
      if ((els.item && els.item.open) || (series && !series.hidden)) return;
      if (window.StormWinds.isOpen() || window.StormSoundings.isOpen() || window.StormLidar.isOpen()) {
        // Esc closes the window (a modal list closes itself)
        if (e.key === "Escape" && !window.StormSoundings.close() && !window.StormWinds.close())
          window.StormLidar.close();
        return;
      }
      if (e.key === "Escape") { escape(); return; }
      if ((e.ctrlKey || e.metaKey || e.altKey) && !e.getModifierState("AltGraph")) return;
      if (e.target.matches("textarea, input:not([type=checkbox]):not([type=range])")) return;
      var space = e.key === " ", letter = e.key.toLowerCase();
      if (ARCHIVE) {
        var action = ARCHIVE_ACTIONS[letter];
        if (action && !(els.jump && els.jump.open)) {
          // Space on a Tabbed-to button, and arrows on a slider or a list, are theirs
          if (space && tabbed && e.target !== document.body) return;
          if (e.target.matches("select, input[type=range]") && !space) return;
          e.preventDefault();
          if (!space || !e.repeat) window.StormArchive[action]();
          return;
        }
      }
      if (!ARCHIVE && (space || e.key === "[" || e.key === "]")) {
        if (!driver()) return;
        if (space && tabbed && e.target !== document.body) return;
        e.preventDefault();
        if (!space) step(e.key === "[" ? -1 : 1);
        else if (!e.repeat) togglePlay();
        return;
      }
      if (e.repeat || e.target.matches("select")) return;
      if (e.key === "?") showKeys(els.keys.hidden);
      else if (letter === "m") setMeasure(!measuring);
      else if (drawerKeys[letter] && els.tools[drawerKeys[letter]]) els.tools[drawerKeys[letter]].click();
      else return;
      e.preventDefault();
    }, true);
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
  // nothing is on until it is chosen, as on the desktop
  var mode = "";
  var on = {};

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
    updateLayers();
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

    setSpcMode(mode);                               // the page starts with the outlook up
    drawer.appendChild(row);
    els.legend = el("div", "sv-legend");
    drawer.appendChild(els.legend);
    return drawer;
  }

  // --- vehicle panel and details, as the desktop's ---------------------------
  var listed = "";          // what the rows were last built from
  var detailed = "";        // and the details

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
    if (ARCHIVE) window.StormTrails.draw();       // the picked vehicles' trails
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
    if (v.met) {
      var series = button("TIMESERIES", function () { openSeries(v.id); }, "sv-series-open");
      series.dataset.series = v.id;
      top.insertBefore(series, top.querySelector(".sv-space"));
    }
    box.append(top, el("div", "sv-time", v.time), grid);
    return box;
  }

  function openSeries(id) {
    var met = Object.keys(details).filter(function (k) { return details[k].met; }).sort();
    window.StormTimeseries.open(id, met);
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
    var focused = document.activeElement && document.activeElement.dataset.series;
    // rebuilt only when it reads differently, so a click on a button isn't lost
    var now = JSON.stringify(shown.map(function (id) { return details[id]; }));
    if (now === detailed) return;
    detailed = now;
    els.sections.textContent = "";
    shown.forEach(function (id) { els.sections.appendChild(detailSection(details[id])); });
    if (focused) {
      var again = els.sections.querySelector('[data-series="' + CSS.escape(focused) + '"]');
      if (again) again.focus();
    }
  }

  function buildVehicles() {
    els.vehicles = el("div", "sv-pill");
    els.vehicles.id = "sv-vehicles";
    var head = el("div", "sv-head");
    els.total = el("span", "sv-total", "0");
    var show = el("label", "sv-check sv-plots");
    var check = el("input");
    check.type = "checkbox";
    check.checked = stationPlots;
    check.addEventListener("change", function () {
      stationPlots = check.checked;
      call("stormSetStationPlotsVisible", [stationPlots]);
    });
    show.append(check, document.createTextNode("station plots"));
    head.append(el("span", "sv-title", "VEHICLES"), els.total, el("span", "sv-space"), show);
    els.empty = el("div", "sv-empty", "AWAITING VEHICLES...");
    els.columns = el("div", "sv-columns");
    els.vehicles.append(head, els.empty, els.columns);
    if (ARCHIVE) els.vehicles.appendChild(window.StormTrails.build());
    els.detail = el("div", "sv-pill");
    els.detail.id = "sv-detail";
    els.picked = el("div", "sv-title");
    els.sections = el("div");
    els.detail.append(els.picked, els.sections);
    els.vehicles.hidden = els.detail.hidden = true;
  }

  var closeDrawers = function () {};

  // the desktop picks its mode at launch; here each is the page loaded anew
  function buildModes() {
    var box = el("nav", "sv-pill");
    box.id = "sv-modes";
    box.setAttribute("aria-label", "Mode");
    var modes = cfg.archive ? [["MONITOR", false, "The day playing as if it were live"],
                               ["ARCHIVE", true, "The same day on your own clock"]] : [];
    modes.forEach(function (m) {
      var link = el("a", m[1] ? "archive" : "", m[0]);
      link.href = m[1] ? "?mode=archive" : location.pathname;
      link.title = m[2];
      if (m[1] === ARCHIVE) {
        link.className += " on";
        link.setAttribute("aria-current", "page");
      }
      box.appendChild(link);
    });
    if (cfg.about) {
      var about = button("ABOUT", function () { els.about.showModal(); });
      about.title = "What you are looking at";
      box.appendChild(about);
    }
    document.body.appendChild(box);
  }

  // a row lower when the centred toolbar would cover the modes, top left, or
  // the map's attribution, top right
  function placeToolbar() {
    var bar = document.getElementById("sv-toolbar"), modes = document.getElementById("sv-modes");
    var attribution = document.querySelector(".maplibregl-ctrl-top-right .maplibregl-ctrl-attrib");
    var left = (window.innerWidth - bar.offsetWidth) / 2, right = left + bar.offsetWidth;
    document.body.classList.toggle("sv-stack",
      !!(modes && left < modes.offsetLeft + modes.offsetWidth + 6) ||
      !!(attribution && attribution.offsetWidth && right > attribution.getBoundingClientRect().left - 6));
  }

  // what a visitor is looking at (--about): open on a first visit, then on ABOUT
  function buildAbout() {
    var box = els.about = el("dialog"), seen = "";
    box.id = "sv-about";
    box.setAttribute("aria-labelledby", "sv-about-title");
    var title = el("h2", "", cfg.about.title);
    title.id = "sv-about-title";
    box.append(title, el("p", "", cfg.about.intro));
    cfg.about.sections.forEach(function (s) { box.append(el("h3", "", s[0]), el("p", "", s[1])); });
    var close = button("Show the map", function () { box.close(); });
    close.autofocus = true;
    box.appendChild(close);
    box.addEventListener("close", function () {
      try { localStorage.setItem("storm.about", cfg.about.title); } catch (e) { /* private mode */ }
    });
    document.body.appendChild(box);
    try { seen = localStorage.getItem("storm.about"); } catch (e) { /* shown again, then */ }
    if (seen !== cfg.about.title) box.showModal();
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
    els.tools = {};
    closeDrawers = function () {
      drawers.forEach(function (d) {
        press(d[0], false);
        d[1].classList.remove("open");
      });
      syncSounding();
      syncLidar();
    };
    // the places lidars scanned from are marked while LIDAR is open
    function syncLidar() {
      if (els.lidarDrawer) window.StormLidar.setOpen(els.lidarDrawer.classList.contains("open"));
    }
    // the sites are on the map and clickable while SOUNDING is open
    function syncSounding() {
      if (!els.soundingDrawer) return;
      var open = els.soundingDrawer.classList.contains("open");
      if (open === sounding) return;
      sounding = open;
      if (open) setMeasure(false);
      window.StormSoundings.setActive(open);
    }
    function drawerButton(icon, label, tip, drawer) {
      var b = toolButton(icon, label, tip, function () {
        var open = !drawer.classList.contains("open");
        drawers.forEach(function (d) {
          var on = open && d[1] === drawer;
          press(d[0], on);
          d[1].classList.toggle("open", on);
        });
        syncSounding();
        syncLidar();
      });
      drawers.push([b, drawer]);
      els.tools[icon] = b;
      return b;
    }
    if (cfg.radarSite) {
      els.radarButton = drawerButton("radar", "RADAR", "Show/hide radar controls", buildRadar());
      updateRadar();
    }
    if (ARCHIVE && cfg.lidar) {                 // next to RADAR, as a team lidar's
      els.lidarDrawer = buildLidar();
      drawerButton("lidar", "LIDAR", "Doppler lidar: the lidar truck", els.lidarDrawer);
    }
    if (cfg.satellite) {
      els.satButton = drawerButton("satellite", "SATELLITE", "Show/hide GOES satellite imagery overlay",
                                   buildSatellite());
    }
    drawerButton("hazards", "HAZARDS", "Show/hide SPC and NWS hazard overlays", buildDrawer());
    if (cfg.surface) {
      drawerButton("surface", "SURFACE", "Show/hide ASOS replay (stations inside a box you draw)",
                   buildSurface());
    }
    if (ARCHIVE && cfg.soundings) {
      els.soundingDrawer = buildSounding();
      drawerButton("sounding", "SOUNDING", "Observed radiosonde soundings", els.soundingDrawer);
    }
    var team = els.team = els.tools.vehicles = toolButton("vehicles", "VEHICLES", "Toggle vehicle panel", function () {
      panelOpen = !panelOpen;
      press(team, panelOpen);
      updateVehicles();
    });
    // SOUNDING starts the desktop's analysis group
    drawers.forEach(function (d) {
      if (d[1] === els.soundingDrawer) bar.appendChild(el("span", "sv-group"));
      bar.appendChild(d[0]);
    });
    var tools = drawerButton("map", "MAP", "Map tools", buildMap());
    bar.append(el("span", "sv-group"), team, el("span", "sv-group"), tools);
    buildVehicles();
    // stacked in the desktop's order; the vehicle panel stays open beside a drawer
    top.append(bar, els.vehicles, els.detail);
    drawers.forEach(function (d) { top.appendChild(d[1]); });
    els.banner = el("div", "sv-banner");
    els.banner.setAttribute("role", "status");
    els.banner.hidden = true;
    top.appendChild(els.banner);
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

  // --- clicked hazards' text, as the desktop's panel on the right -------------
  var asked = 0;            // the last click: replies to an earlier one are dropped

  function showTab(tab) {
    els.textTitle.textContent = tab.title;
    els.textBody.textContent = tab.text;
    els.textBody.scrollTop = 0;
    els.textTabs.childNodes.forEach(function (b) { press(b, b === tab.button); });
  }

  // features: every hazard under the click, as the map page sends them
  function showHazards(features) {
    var tabs = [], seen = {};
    features.forEach(function (f) {
      var key = f.properties.text_key;
      if (!key || seen[key]) return;
      seen[key] = true;
      tabs.push({ key: key, name: f.properties.text_tab, title: f.properties.text_tab,
                  text: "Loading…" });
    });
    if (!tabs.length) return;
    var click = ++asked, current = tabs[0];
    els.textTabs.textContent = "";
    els.textTabs.hidden = tabs.length < 2;
    tabs.forEach(function (tab) {
      tab.button = button(tab.name, function () { current = tab; showTab(tab); });
      els.textTabs.appendChild(tab.button);
      var when = ARCHIVE ? "&t=" + Math.floor(now() / 1000) : "";
      fetch(cfg.base + "/hazard/text?k=" + encodeURIComponent(tab.key) + when)
        .then(function (r) {
          if (r.status === 404) return { title: tab.name, text: "This product is no longer active." };
          if (!r.ok) throw new Error(r.status);
          return r.json();
        })
        .catch(function () {
          return { title: tab.name, text: "Couldn't load this text. Try again in a moment." };
        })
        .then(function (found) {
          if (click !== asked) return;
          tab.title = found.title;
          tab.text = found.text;
          if (tab === current) showTab(tab);
        });
    });
    els.text.hidden = false;
    showTab(current);
  }

  function closeHazards() {
    asked++;
    els.text.hidden = true;
  }

  function buildHazardText() {
    els.text = el("section");
    els.text.id = "sv-text";
    els.text.setAttribute("aria-labelledby", "sv-text-title");
    var head = el("div", "sv-text-head");
    els.textTitle = el("h2");
    els.textTitle.id = "sv-text-title";
    var close = button("×", closeHazards, "sv-text-close");
    close.setAttribute("aria-label", "Close");
    head.append(els.textTitle, close);
    els.textTabs = el("div", "sv-text-tabs");
    els.textBody = el("div", "sv-text-body");
    els.textBody.tabIndex = 0;       // scrolls from the keyboard
    els.text.append(head, els.textTabs, els.textBody);
    els.text.hidden = true;
    document.body.appendChild(els.text);
  }

  // --- status pill, bottom left, as the desktop's in VIEWER ------------------
  function line(parts) {
    var row = el("div", "sv-line");
    parts.forEach(function (p) { row.appendChild(p); });
    return row;
  }

  function divider() { return el("span", "sv-div"); }

  function buildArchiveStatus() {
    var chip = el("button");
    chip.type = "button";
    chip.id = "sv-status";
    chip.className = "chip";
    els.coords = el("span", "sv-coords", "---.----, ---.----");
    els.health = el("span", "ok", "\u25cf");
    chip.append(els.coords, els.health);

    var pop = el("section");
    pop.id = "sv-popover";
    pop.setAttribute("aria-label", "Archive status");
    pop.hidden = true;
    els.message = el("div", "sv-label");
    els.satMessage = el("div", "sv-label");
    els.satLine = els.satMessage;
    els.obs = el("div", "sv-label", "OBS: loading");
    els.count = el("div", "sv-label");
    els.activity = el("div", "muted", "Loading the day…");
    pop.append(el("div", "sv-head-title", "DATA"), els.message, els.satMessage, els.obs, els.count,
               el("div", "sv-head-title", "ACTIVITY"), els.activity,
               el("div", "muted sv-version", "STORM v" + cfg.version));
    // the chip has no clock, badges or date: the playback bar does
    els.mqtt = els.net = els.date = els.clock = null;

    function setOpen(open) {
      pop.hidden = !open;
      chip.setAttribute("aria-expanded", open ? "true" : "false");
      pop.style.bottom = (window.innerHeight - chip.getBoundingClientRect().top + 6) + "px";
    }
    chip.title = "Click for archive status";
    chip.addEventListener("click", function () { setOpen(pop.hidden); });
    document.addEventListener("pointerdown", function (e) {
      if (!pop.hidden && !pop.contains(e.target) && !chip.contains(e.target)) setOpen(false);
    });
    document.body.append(chip, pop);
    updateStatus();
  }

  // what ARCHIVE is waiting on or couldn't get, "" when neither
  function activity(text, failed) {
    if (!els.activity) return;
    els.activity.textContent = text || "Nothing loading";
    els.health.className = failed ? "error" : text ? "warn" : "ok";
  }

  function buildStatus() {
    var pill = el("div");
    pill.id = "sv-status";
    els.message = el("span", "sv-label");
    els.coords = el("span", "sv-coords", "LAT: ---.----  LON: ---.----");
    els.count = el("span", "sv-count");
    els.mqtt = el("span", "sv-badge");
    els.net = el("span", "sv-badge");
    els.date = el("span");
    els.satMessage = el("span", "sv-label");
    els.satLine = line([els.satMessage]);
    els.satLine.hidden = true;
    els.clock = el("span", "sv-clock");
    var space = el("span", "sv-space");
    pill.appendChild(line([el("span", "muted", "STORM v" + cfg.version), els.message]));
    pill.appendChild(els.satLine);
    var badges = [el("span", "sv-badge mode_viewer", "● VIEWER")];
    if (cfg.replay) {
      var replay = el("span", "sv-badge warn", "● REPLAY");
      replay.title = "A recorded day playing back, not current weather";
      badges.push(replay);
      pill.classList.add("replay");        // wider, for the second badge
    }
    pill.appendChild(line(badges.concat([divider(),
                           els.coords, divider(), els.count])));
    pill.appendChild(line([els.mqtt, divider(), els.net, space, els.date, divider(), els.clock]));
    document.body.appendChild(pill);
    tickClock();
    setInterval(tickClock, 1000);
    updateStatus();
  }

  var MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

  function tickClock() {
    var time = new Date(now());
    // a replay has no date to show until the server has said
    if (cfg.replay && !replayClock) return;
    els.date.textContent = time.getUTCDate() + " " + MONTHS[time.getUTCMonth()] + " " + time.getUTCFullYear();
    els.clock.textContent = time.toISOString().slice(11, 19) + " UTC";
    updateRadar();
    if (satMode && time.getUTCSeconds() === 0) drawSatellite();     // ages move on
    else updateSatelliteAge();
  }

  // ARCHIVE's clock is somewhere new: ages move on
  function clockMoved(back) {
    // a timeseries holds later reports than the clock now says
    if (back && window.StormTimeseries) window.StormTimeseries.reset();
    updateRadar();
    if (satMode) drawSatellite();
    else updateSatelliteAge();
  }

  function selectedVehicles() { return selected; }

  function badge(node, text, cls) {
    node.textContent = "● " + text;
    node.className = "sv-badge " + cls;
  }

  function updateStatus() {
    if (!els.count) return;
    els.count.textContent = "VEHICLES: " + Object.keys(vehicles).length;
    if (ARCHIVE) return;          // no broker or connection to speak of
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
    if (!els.coords) return;
    els.coords.textContent = ARCHIVE ? lat.toFixed(4) + ", " + lon.toFixed(4)
      : "LAT: " + pad(lat, 9) + "  LON: " + pad(lon, 10);
  }

  var started = false;
  function start() {
    if (started) return;
    started = true;
    buildToolbar();
    if (cfg.archive || cfg.about) buildModes();
    var toolbar = new ResizeObserver(function () { requestAnimationFrame(placeToolbar); });
    toolbar.observe(document.getElementById("sv-toolbar"));
    var credit = document.querySelector(".maplibregl-ctrl-top-right");
    if (credit) toolbar.observe(credit);
    window.addEventListener("resize", placeToolbar);
    map.on("idle", placeToolbar);     // the attribution is empty until the base map is in
    if (ARCHIVE) buildArchiveStatus();
    else buildStatus();
    drawSatellite();       // once the drawer and the pill it writes to exist
    buildSettings();
    window.StormLayers.create(cfg.layers);
    updateLayers();
    if (!ARCHIVE && (cfg.radarSite || cfg.satellite)) {
      buildTimeline();
      updateRadar();
      placeTimeline();
    }
    // the status pill's size decides where the bar and the layers pill go
    // placing the bar resizes what is watched, so not in the same frame
    var placing = new ResizeObserver(function () {
      requestAnimationFrame(function () {
        if (els.timeline) placeTimeline();
        placeLayers();
      });
    });
    placing.observe(document.getElementById("sv-status"));
    if (els.timeline) placing.observe(els.timeline);
    window.addEventListener("resize", placeLayers);
    placeLayers();
    buildItem();
    buildHazardText();
    buildKeys();
    bindKeys();
    if (cfg.about) buildAbout();
    if (ARCHIVE) {
      window.StormSoundings.start({ prompt: prompt });
      window.StormLidar.start();
      window.StormArchive.start({ handle: handle, unset: unset, activity: activity, els: els,
                                  refresh: clockMoved, selected: selectedVehicles,
                                  placeLayers: placeLayers });
      return;
    }
    listen();
  }

  function listen() {
    var source = new EventSource(cfg.base + "/events");
    source.onopen = function () { linked = true; updateStatus(); };
    source.onmessage = function (e) {
      try { handle(JSON.parse(e.data)); } catch (err) { console.error("viewer: bad message", err); }
    };
    // EventSource reconnects by itself, and the server then starts with a reset;
    // but not after being turned away (a full server), so ask again later
    source.onerror = function () {
      linked = false;
      updateStatus();
      if (source.readyState === EventSource.CLOSED) setTimeout(listen, 15000 + Math.random() * 15000);
    };
  }

  window.StormViewer = { start: start, pointer: pointer,
                         lidar: function (key) { window.StormLidar.pick(key); },
                         layers: updateLayers,
                         // a click that also hit a hazard or an item belongs to the site
                         station: function (id) {
                           window.StormSoundings.open(id, now() / 1000);
                         },
                         item: function (kind, id) { if (!boxing() && !sounding) showItem(kind, id); },
                         hazards: function (found) { if (!boxing() && !sounding) showHazards(found); },
                         radarFailed: failed, asosBox: boxDrawn, asosCancelled: boxCancelled,
                         mapClick: mapClick,
                         satelliteIdle: function () { tilesSince = 0; } };
  if (window._stormMapReady) start();
})();
