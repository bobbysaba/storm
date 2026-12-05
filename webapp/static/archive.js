// ARCHIVE browser UI (plan step 8): connects ArchiveRuntime over Hub SSE
// and /cmd to the map page, ArchiveControls bar, loading indicator, drawers,
// lidar scans/stares modals, VAD wind profiles modal, trails, track editor,
// soundings, timeseries, and case package open/export dialogs.
(function () {
  "use strict";
  var web = window.STORM_WEB || {};
  var arc = web.archive;
  var Shell = window.StormShell;
  if (!arc || !Shell) return;

  var ALLOWED_FN = {
    stormAddVehicle: 1, stormRemoveVehicle: 1, stormFlyTo: 1,
    stormFollowMove: 1, stormSetFollow: 1,
    stormAddAnnotation: 1, stormRemoveAnnotation: 1, stormSetAnnotationsVisible: 1,
    stormSetAnnotationDraggable: 1,
    stormAddDrawing: 1, stormRemoveDrawing: 1, stormSetDrawingDraggable: 1,
    stormAddStormCone: 1, stormRemoveStormCone: 1, stormSetStormConeDraggable: 1,
    stormSetScanSectors: 1,
    stormSetTrackGeoJSON: 1, stormSetTrackEditMode: 1, stormSetTrackLayersVisible: 1, stormSetTrackMarker: 1,
    stormAddSurfaceStationPlotBatch: 1, stormRemoveSurfaceStationPlotBatch: 1, stormSetSurfaceStationPlotsVisible: 1,
    stormAddStationPlot: 1, stormMoveStationPlot: 1, stormRemoveStationPlot: 1, stormSetStationPlotsVisible: 1,
    stormAddPrivatePin: 1,
    stormSetAsosBoxMode: 1,
    stormMeasureActivate: 1, stormMeasureClick: 1, stormMeasureClear: 1,
    stormSetSpcGeoJSON: 1, stormSetSpcCategoryVisible: 1, stormSetSpcProductVisible: 1,
    stormSetNwsWarningsGeoJSON: 1, stormSetNwsWarningsVisible: 1,
    stormSetSpcWatchesGeoJSON: 1, stormSetSpcWatchesVisible: 1,
    stormSetSpcMdsGeoJSON: 1, stormSetSpcMdsVisible: 1, stormSetCwaVisible: 1,
    stormSetDamagePaths: 1,
    stormSetRadarGL: 1, stormHideRadarGL: 1, stormSetRadarOpacity: 1,
    stormSetRadarStations: 1, stormSetRadarStationsVisible: 1,
    stormSetRadarPNG: 1, stormHideRadarPNG: 1,
    stormSetSatelliteFrame: 1, stormClearSatelliteFrame: 1, stormSetSatelliteTime: 1,
    stormSetSatelliteVisible: 1, stormSetSatelliteMode: 1, stormSetSatelliteOpacity: 1,
    stormSetMesoSectors: 1,
    stormSetNlcdVisible: 1, stormSetNlcdOpacity: 1, stormSetSatelliteBasemapVisible: 1,
    stormSetSourceOverlay: 1, stormSetSourceOverlayVisible: 1,
    stormSetTrails: 1,
    stormSetLidarLocations: 1, stormSetLidarImage: 1, stormClearLidarImage: 1,
    stormSetSoundingStations: 1, stormClearSoundingStations: 1
  };

  window.stormSetRadarPNG = function (url, west, south, east, north) {
    var m = window._stormMap;
    if (!m) return;
    if (window.stormHideRadarGL) window.stormHideRadarGL();
    var coords = [[west, north], [east, north], [east, south], [west, south]];
    var src = m.getSource("radar-overlay");
    if (src) {
      src.setCoordinates(coords);
      if (src.updateImage) src.updateImage({ url: url, coordinates: coords });
    } else {
      m.addSource("radar-overlay", { type: "image", url: url, coordinates: coords });
      m.addLayer({ id: "radar-overlay", type: "raster", source: "radar-overlay",
        paint: { "raster-opacity": window._stormRadarOpacity || 0.75, "raster-fade-duration": 0 } });
    }
    if (m.getLayer("radar-overlay")) m.setLayoutProperty("radar-overlay", "visibility", "visible");
  };
  window.stormHideRadarPNG = function () {
    var m = window._stormMap;
    if (m && m.getLayer("radar-overlay")) m.setLayoutProperty("radar-overlay", "visibility", "none");
  };

  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  }
  function btn(label, cls, onClick) {
    var b = el("button", "st-btn" + (cls ? " " + cls : ""), label);
    b.type = "button";
    if (onClick) b.addEventListener("click", onClick);
    return b;
  }
  function cmd(name, args) {
    return Shell.command(name, args).catch(function (e) { Shell.status.message(e.message || String(e)); throw e; });
  }
  function decodeF32(b64) {
    var bin = atob(b64 || ""), buf = new Uint8Array(bin.length);
    for (var i = 0; i < bin.length; i++) buf[i] = bin.charCodeAt(i);
    return new Float32Array(buf.buffer);
  }
  function colorRamp(t, diverging) {
    t = Math.max(0, Math.min(1, t));
    if (diverging) {
      if (t < 0.5) {
        var k = t * 2;
        return [Math.round(30 + 210 * k), Math.round(180 + 60 * k), Math.round(90 + 150 * k)];
      }
      var k2 = (t - 0.5) * 2;
      return [Math.round(240 + 15 * k2), Math.round(240 - 180 * k2), Math.round(240 - 180 * k2)];
    }
    return [Math.round(40 + 210 * t), Math.round(60 + 150 * (1 - Math.abs(t - 0.5) * 2)), Math.round(220 * (1 - t))];
  }

  var ui = { providers: {} };
  var state = {
    clock: null,
    status: { radar: "Radar: waiting", satellite: "Sat: off", obs: "OBS: probing" },
    vehicles: [],
    track: null,
    trails: { enabled: false, quantity: "temperature", windowMin: 15, timeToSpace: false, barbs: false, trackAvailable: false },
    radarState: { enabled: !!arc.radar.enabled, site: arc.radar.site || "KTLX", product: "reflectivity",
                  tiltIndex: 0, tilts: [], dealias: false, opacity: 0.75, stations: false,
                  vadAvailable: !!arc.radar.vadAvailable },
    satState: { mode: "", band: "vis", visible: false, opacity: 0.75 },
    hazards: { day: 1, mode: "outlook", watches: false, mds: false, nws: false, cwa: false, phenoms: [], damagePaths: false },
    surfaceAsos: false
  };

  function vdiv() { return el("span", "st-vdiv"); }

  function syncActiveLayers() {
    if (!Shell.layerOrder || !Shell.layerOrder.setActive) return;
    var h = state.hazards;
    Shell.layerOrder.setActive({
      satellite: !!(state.satState && state.satState.mode),
      radar: !!(state.radarState && state.radarState.enabled),
      cwa: !!h.cwa,
      spc_outlook: h.mode === "outlook",
      spc_tor: h.mode === "tor",
      spc_wind: h.mode === "wind",
      spc_hail: h.mode === "hail",
      spc_prob: h.mode === "prob",
      spc_sig: h.mode === "sig",
      spc_watches: !!h.watches,
      spc_mds: !!h.mds,
      nws_warnings: !!h.nws,
      asos: !!state.surfaceAsos
    });
    Shell.layerOrder.changed();
  }

  // --- ARCHIVE playback bar & loading indicator ------------------------------------------------
  function buildArchiveBar() {
    var bar = ui.bar = el("div", "st-pill");
    bar.id = "ar-controls";
    var top = el("div", "ar-top-row");
    var skipB = btn("⏮", "", function () { cmd("archive", { action: "skip_start" }); }); skipB.title = "Skip back (Home)";
    var stepB = btn("◀", "", function () { cmd("archive", { action: "step_back" }); }); stepB.title = "Step back (Left / [ / A)";
    var playB = ui.playBtn = btn("▶", "", function () { cmd("archive", { action: "play" }); }); playB.title = "Play / Pause (Space)";
    var stepF = btn("▶", "", function () { cmd("archive", { action: "step_forward" }); }); stepF.title = "Step forward (Right / ] / D)";
    var skipF = btn("⏭", "", function () { cmd("archive", { action: "skip_end" }); }); skipF.title = "Skip forward (End)";
    var scanP = btn("|◀", "", function () { cmd("archive", { action: "scan_prev" }); }); scanP.title = "Previous radar scan";
    var scanN = btn("▶|", "", function () { cmd("archive", { action: "scan_next" }); }); scanN.title = "Next radar scan";

    var strip = ui.strip = el("canvas");
    strip.id = "ar-timeline";
    strip.height = 34;

    var speedB = ui.speedBtn = btn("10x", "", function () {
      var c = state.clock;
      if (!c) return;
      cmd("archive", { action: "speed", value: (c.speedIndex + 1) % c.speeds.length });
    });
    speedB.title = "Playback speed";

    var precB = ui.precBtn = btn("1s", "st-toggle", function () {
      var cur = !!(state.clock && state.clock.precise);
      cmd("archive", { action: "precision", value: !cur });
    });
    precB.title = "1-second precision step mode";

    var clockEl = ui.clockEl = el("div");
    clockEl.id = "ar-clock";
    clockEl.textContent = "--:--:--Z";

    top.append(skipB, stepB, playB, stepF, skipF, scanP, scanN, strip, speedB, precB, clockEl);

    var srow = el("div", "ar-status-row");
    ui.stRadar = el("span", "", "Radar: waiting");
    ui.stSat = el("span", "", "Sat: off");
    ui.stObs = el("span", "", "OBS: probing");
    var openBtn = el("button", "st-btn", "CASE…"); openBtn.style.height = "20px"; openBtn.style.fontSize = "10px";
    openBtn.addEventListener("click", openCasePackage);
    var expBtn = el("button", "st-btn", "EXPORT…"); expBtn.style.height = "20px"; expBtn.style.fontSize = "10px";
    expBtn.addEventListener("click", exportCasePackage);
    var dayBtn = el("button", "st-btn", "CHANGE DAY"); dayBtn.style.height = "20px"; dayBtn.style.fontSize = "10px";
    dayBtn.addEventListener("click", function () { Shell.run("change_day"); });
    srow.append(ui.stRadar, ui.stSat, ui.stObs, el("span", "ar-status-spacer"), openBtn, expBtn, dayBtn);

    bar.append(top, srow);
    document.body.appendChild(bar);

    var dragging = false;
    function secAt(e) {
      var c = state.clock, r = strip.getBoundingClientRect();
      if (!c || !c.span) return null;
      var f = Math.max(0, Math.min(1, (e.clientX - r.left) / Math.max(1, r.width)));
      return Math.round((f * (c.span[1] - c.span[0])) / 1000);
    }
    strip.addEventListener("pointerdown", function (e) { dragging = true; strip.setPointerCapture(e.pointerId); });
    strip.addEventListener("pointerup", function (e) {
      if (!dragging) return;
      dragging = false;
      var sec = secAt(e);
      if (sec != null) cmd("archive", { action: "scrub", seconds: sec });
    });
    window.addEventListener("resize", drawTimeline);
  }

  function renderClock(c) {
    state.clock = c;
    if (!ui.bar) return;
    ui.playBtn.textContent = c.playing ? "❚❚" : "▶";
    ui.playBtn.classList.toggle("on", !!c.playing);
    ui.speedBtn.textContent = (c.speeds && c.speeds[c.speedIndex]) || "10x";
    ui.precBtn.classList.toggle("active", !!c.precise);
    var dt = new Date(c.time);
    var utc = dt.toISOString().slice(11, 19) + "Z";
    var local = dt.toLocaleTimeString([], { hour12: false });
    ui.clockEl.innerHTML = "";
    ui.clockEl.appendChild(document.createTextNode(utc + " "));
    ui.clockEl.appendChild(el("small", "", dt.toISOString().slice(0, 10) + " · " + local));
    drawTimeline();
  }

  function drawTimeline() {
    var c = state.clock, canvas = ui.strip;
    if (!c || !canvas || !c.span) return;
    var w = canvas.width = Math.max(100, Math.floor(canvas.getBoundingClientRect().width));
    var h = canvas.height, g = canvas.getContext("2d");
    var t0 = c.span[0], t1 = Math.max(t0 + 1000, c.span[1]);
    function xOf(ms) { return 6 + (w - 12) * Math.max(0, Math.min(1, (ms - t0) / (t1 - t0))); }
    g.clearRect(0, 0, w, h);

    // Lidar coverage strip along bottom
    if (c.coverage && c.coverage.spans && c.coverage.spans.length) {
      g.fillStyle = "rgba(155,143,255,0.2)";
      g.fillRect(6, h - 5, w - 12, 4);
      g.fillStyle = c.coverage.color || "#9B8FFF";
      c.coverage.spans.forEach(function (sp) {
        var xA = xOf(sp[0]), xB = Math.max(xA + 2, xOf(sp[1]));
        g.fillRect(xA, h - 5, xB - xA, 4);
      });
    }

    // Hour ticks along bottom
    var firstHour = Math.ceil(t0 / 3600000) * 3600000;
    g.font = "9px monospace";
    g.fillStyle = "#808A9F";
    var spanH = (t1 - t0) / 3600000;
    var labelStepH = spanH > 18 ? 3 : (spanH > 10 ? 2 : 1);
    for (var ht = firstHour; ht <= t1; ht += 3600000) {
      var hx = Math.round(xOf(ht));
      var hr = new Date(ht).getUTCHours();
      g.fillStyle = hr === 0 ? "#9BA3B2" : "#3C4664";
      g.fillRect(hx, 14, 1, hr % labelStepH === 0 ? 5 : 3);
      if (hr % labelStepH === 0) {
        g.fillStyle = hr === 0 ? "#E8EAF0" : "#808A9F";
        g.fillText(String(hr).padStart(2, "0") + "Z", Math.min(w - 22, Math.max(2, hx - 9)), 27);
      }
    }

    // Radar scan ticks along top
    g.fillStyle = "#5E6276";
    (c.scans || []).forEach(function (ms) {
      if (ms >= t0 && ms <= t1) g.fillRect(Math.round(xOf(ms)), 1, 2, 5);
    });

    // Groove & progress & thumb
    g.fillStyle = "rgba(128,138,159,0.35)";
    g.fillRect(6, 9, w - 12, 3);
    var curX = xOf(c.time);
    g.fillStyle = "#FF9F1C";
    g.fillRect(6, 9, Math.max(0, curX - 6), 3);
    g.beginPath();
    g.arc(curX, 10.5, 5, 0, Math.PI * 2);
    g.fillStyle = "#EFF3FF";
    g.fill();
  }

  function renderLoading(l) {
    if (!ui.loading) {
      ui.loading = el("div", "st-pill");
      ui.loading.id = "ar-loading";
      document.body.appendChild(ui.loading);
    }
    var acts = l.activities || [];
    if (!l.pending && !acts.length) { ui.loading.hidden = true; return; }
    ui.loading.hidden = false;
    ui.loading.textContent = "";
    ui.loading.appendChild(el("b", "", l.pending ? "LOADING ARCHIVE" : "BACKGROUND TASK"));
    (l.tasks || []).forEach(function (t) {
      var mark = t.state === "done" ? "✓" : (t.state === "error" ? "!" : "…");
      var row = el("div", "ar-load-item " + t.state, mark + " " + t.name);
      ui.loading.appendChild(row);
    });
    if (l.status) ui.loading.appendChild(el("div", "st-muted", l.status));
    acts.forEach(function (a) { ui.loading.appendChild(el("div", "st-muted", "… " + a.text)); });
  }

  function renderArchiveStatus(s) {
    state.status = s;
    if (!ui.stRadar) return;
    ui.stRadar.textContent = s.radar || "";
    ui.stRadar.className = s.radarError ? "err" : "";
    ui.stSat.textContent = s.satellite || "";
    ui.stSat.className = s.satError ? "err" : "";
    ui.stObs.textContent = s.obs || "";
    ui.stObs.className = s.obsActive ? "ok" : "";
  }

  // --- RADAR drawer (matches ui/controls/radar_controls.py) -------------------------------------
  Shell.drawers.register("radar", {
    build: function (panel) {
      var r1 = el("div", "st-row");
      var site = (state.radarState && state.radarState.site) || arc.radar.site || "KTLX";
      var stBtn = btn("Stations: " + site, "st-btn st-radar-btn", function () {
        var next = !stBtn.classList.contains("active");
        stBtn.classList.toggle("active", next);
        cmd("radar", { action: "stations", value: next });
      });
      stBtn.title = "Show radar station picker on the map";

      var prodSel = el("select", "st-select st-radar-select");
      prodSel.title = "Level II radar product";
      [["reflectivity", "REFLECTIVITY"], ["velocity", "VELOCITY"], ["cc", "CORR COEFF"],
       ["zdr", "DIFF REFL"], ["sw", "SPEC WIDTH"], ["kdp", "SPEC DIFF PHASE"]].forEach(function (p) {
        var o = el("option", "", p[1]); o.value = p[0]; prodSel.appendChild(o);
      });
      prodSel.addEventListener("change", function () { cmd("radar", { action: "product", value: prodSel.value }); });

      var tiltSel = el("select", "st-select st-radar-select");
      tiltSel.title = "Elevation tilt";
      tiltSel.style.minWidth = "72px";
      tiltSel.addEventListener("change", function () { cmd("radar", { action: "tilt", value: parseInt(tiltSel.value, 10) }); });

      var dealiasBtn = btn("DEALIAS", "st-toggle", function () {
        var next = !dealiasBtn.classList.contains("active");
        dealiasBtn.classList.toggle("active", next);
        cmd("radar", { action: "dealias", value: next });
      });
      dealiasBtn.title = "Dealias Level II radial velocity";
      dealiasBtn.hidden = true;

      var showLbl = el("label", "st-check");
      showLbl.title = "Show or hide radar sweep on the map";
      var showChk = el("input");
      showChk.type = "checkbox";
      showChk.checked = !!(state.radarState && state.radarState.enabled);
      showChk.addEventListener("change", function () {
        cmd("radar", { action: "enable", value: showChk.checked });
      });
      showLbl.append(showChk, document.createTextNode("show on map"));

      var vadBtn = btn("VAD", "st-btn", function () { openVadModal(); });
      vadBtn.style.width = "48px";
      vadBtn.style.height = "22px";
      vadBtn.hidden = !(state.radarState && state.radarState.vadAvailable);
      vadBtn.title = "View VAD wind profiles";

      var opWrap = el("label", "st-slider-wrap", "OPACITY");
      var op = el("input", "st-slider");
      op.type = "range"; op.min = "10"; op.max = "100"; op.step = "5"; op.value = "75";
      op.title = "Radar opacity";
      op.addEventListener("input", function () { cmd("radar", { action: "opacity", value: Number(op.value) / 100 }); });
      opWrap.appendChild(op);

      var tag = el("span", "st-muted", "");
      r1.append(stBtn, prodSel, tiltSel, dealiasBtn, showLbl, vadBtn, opWrap, tag);
      panel.appendChild(r1);
      ui.radar = {
        stBtn: stBtn, prodSel: prodSel, tiltSel: tiltSel,
        dealiasBtn: dealiasBtn, showChk: showChk, vadBtn: vadBtn, op: op, tag: tag
      };
      if (state.radarState) updateRadarUI(state.radarState);
    }
  });

  function updateRadarUI(s) {
    state.radarState = s;
    if (ui.radar) {
      ui.radar.showChk.checked = !!s.enabled;
      ui.radar.stBtn.classList.toggle("active", !!s.stations);
      if (s.site) ui.radar.stBtn.textContent = "Stations: " + s.site;
      ui.radar.dealiasBtn.classList.toggle("active", !!s.dealias);
      ui.radar.dealiasBtn.hidden = s.product !== "velocity";
      ui.radar.vadBtn.hidden = !s.vadAvailable;
      if (s.opacity != null) ui.radar.op.value = String(Math.round(Number(s.opacity) * 100));
      if (s.products && s.products.length) {
        ui.radar.prodSel.textContent = "";
        s.products.forEach(function (p) {
          var o = el("option", "", (p.label || p.code).toUpperCase());
          o.value = p.code;
          ui.radar.prodSel.appendChild(o);
        });
        ui.radar.prodSel.value = s.product || s.products[0].code;
      } else if (s.product) {
        ui.radar.prodSel.value = s.product;
      }
      if (s.tilts && s.tilts.length) {
        ui.radar.tiltSel.textContent = "";
        s.tilts.forEach(function (t, i) {
          var o = el("option", "", Number(t).toFixed(1) + "°");
          o.value = String(i);
          ui.radar.tiltSel.appendChild(o);
        });
        ui.radar.tiltSel.value = String(s.tiltIndex || 0);
        ui.radar.tiltSel.hidden = false;
      } else {
        ui.radar.tiltSel.hidden = true;
      }
      ui.radar.tag.textContent = s.scanTime ? s.scanTime : "";
    }
    syncActiveLayers();
  }

  // --- LIDAR drawer & Scans / Stares modals ----------------------------------------------------
  Shell.drawers.register("lidar", {
    build: function (panel) {
      var r = el("div", "st-row");
      var locBtn = btn("Pick a lidar on the map", "", function () { cmd("lidar", { action: "center" }); });
      var warn = el("span", "st-chip", "⚠"); warn.hidden = true; warn.title = "Heading estimated from vehicle compass";
      var scansBtn = btn("SCANS", "", openLidarScansModal); scansBtn.disabled = true;
      var staresBtn = btn("STARES", "", openLidarStaresModal); staresBtn.disabled = true;
      var windsBtn = btn("WINDS", "", openVadModal);
      r.append(locBtn, warn, scansBtn, staresBtn, windsBtn);
      panel.appendChild(r);
      ui.lidar = { locBtn: locBtn, warn: warn, scansBtn: scansBtn, staresBtn: staresBtn, windsBtn: windsBtn };
      if (arc.lidar) updateLidarUI(arc.lidar);
    },
    open: function () { cmd("lidar", { action: "drawer", value: true }); },
    close: function () { cmd("lidar", { action: "drawer", value: false }); }
  });

  function updateLidarUI(s) {
    if (!ui.lidar) return;
    ui.lidar.locBtn.textContent = s.hasLocation ? s.place : (s.status || "Pick a lidar on the map");
    if (s.details) ui.lidar.locBtn.title = s.details;
    ui.lidar.warn.hidden = !s.headingWarning;
    ui.lidar.scansBtn.disabled = !s.hasLocation;
    ui.lidar.windsBtn.disabled = !s.vadAvailable;
  }

  function openLidarScansModal(initial) {
    (initial && initial.open ? Promise.resolve(initial) : cmd("lidar", { action: "scans" })).then(function (info) {
      if (!info || !info.open) { Shell.status.message("Pick a lidar on the map first"); return; }
      var dlg = el("dialog", "st-dialog wide");
      dlg.appendChild(el("h2", "", info.place));
      var sub = el("p", "st-muted", info.heading || "");
      var bar = el("div", "st-row");
      var prevB = btn("◀", "", function () { if (idx > 0) loadSweep(idx - 1); });
      var sel = el("select", "st-select");
      (info.scans || []).forEach(function (s) { var o = el("option", "", s.label); o.value = s.index; sel.appendChild(o); });
      var nextB = btn("▶", "", function () { if (idx < (info.scans || []).length - 1) loadSweep(idx + 1); });
      var fldSel = el("select", "st-select");
      var drawChk = el("input"); drawChk.type = "checkbox"; drawChk.checked = !!info.drawOnMap;
      var drawLbl = el("label", "st-chip"); drawLbl.append(drawChk, document.createTextNode("Draw on map"));
      var intSl = el("input", "st-slider"); intSl.type = "range"; intSl.min = 0; intSl.max = 60;
      intSl.value = info.minIntensity != null ? Math.round((info.minIntensity - 1.0) * 1000) : 0;
      var intLbl = el("span", "st-muted", intSl.value > 0 ? (1 + intSl.value / 1000).toFixed(3) : "All");
      bar.append(prevB, sel, nextB, fldSel, intSl, intLbl, drawLbl);

      var wrap = el("div", "st-canvas-wrap");
      var cv = el("canvas"); cv.width = 760; cv.height = 420;
      wrap.appendChild(cv);
      var readout = el("p", "st-muted", "Move cursor over sweep for gate readout");
      var foot = el("div", "st-actions");
      var closeB = btn("Close", "primary", function () { dlg.close(); });
      foot.appendChild(closeB);
      dlg.append(sub, bar, wrap, readout, foot);

      var idx = info.index || 0, curField = info.field || "velocity", curSweep = null;
      function curMinInt() { var v = parseInt(intSl.value, 10); return v > 0 ? (1.0 + v / 1000) : null; }

      function drawSweep(sw) {
        curSweep = sw;
        var ctx = cv.getContext("2d"), W = cv.width, H = cv.height;
        ctx.fillStyle = "#0f0f1a"; ctx.fillRect(0, 0, W, H);
        if (!sw) return;
        if (!fldSel.options.length || fldSel.options.length !== sw.fields.length) {
          fldSel.textContent = "";
          sw.fields.forEach(function (f) { var o = el("option", "", f); o.value = f; fldSel.appendChild(o); });
        }
        fldSel.value = sw.field;
        curField = sw.field;

        var ranges = decodeF32(sw.rangeB64), az = decodeF32(sw.azB64);
        var dx = decodeF32(sw.dxB64), dy = decodeF32(sw.dyB64), val = decodeF32(sw.valB64);
        var maxR = (ranges[ranges.length - 1] || 3000) / 1000.0;
        var pad = 28, cx = W / 2, cy = H / 2, scale = Math.min(W - pad * 2, H - pad * 2) / (2 * Math.max(0.5, maxR));

        // Range rings
        ctx.strokeStyle = "#2a2a3a"; ctx.lineWidth = 1;
        [0.25, 0.5, 0.75, 1.0].forEach(function (fr) {
          ctx.beginPath(); ctx.arc(cx, cy, maxR * fr * scale, 0, Math.PI * 2); ctx.stroke();
          ctx.fillStyle = "#9a9ab8"; ctx.font = "10px monospace";
          ctx.fillText((maxR * fr).toFixed(1) + " km", cx + 4, cy - maxR * fr * scale + 10);
        });

        var dv = sw.vmax - sw.vmin || 1, div = sw.field === "velocity";
        var nR = sw.nRays, nG = sw.nGates;
        for (var r = 0; r < nR; r++) {
          var aRad = (az[r] * Math.PI) / 180.0;
          var rx0 = dx[r] || 0, ry0 = dy[r] || 0;
          var sinA = Math.sin(aRad), cosA = Math.cos(aRad);
          for (var g = 0; g < nG; g++) {
            var v = val[r * nG + g];
            if (!isFinite(v)) continue;
            var rKm = ranges[g] / 1000.0;
            var px = cx + (rx0 + rKm * sinA) * scale;
            var py = cy - (ry0 + rKm * cosA) * scale;
            var rgb = colorRamp((v - sw.vmin) / dv, div);
            ctx.fillStyle = "rgb(" + rgb[0] + "," + rgb[1] + "," + rgb[2] + ")";
            var sz = Math.max(2, ((ranges[1] - ranges[0]) / 1000.0) * scale * 1.4);
            ctx.fillRect(px - sz / 2, py - sz / 2, sz, sz);
          }
        }
        ctx.fillStyle = "#e8eaf0"; ctx.font = "11px sans-serif";
        ctx.fillText(sw.describe + " · " + sw.field + " (" + sw.units + ") [" + sw.vmin.toFixed(1) + " .. " + sw.vmax.toFixed(1) + "]", 10, 18);
      }

      function loadSweep(nextIdx) {
        idx = nextIdx;
        sel.value = String(idx);
        cmd("lidar", { action: "sweep", index: idx, field: curField, min_intensity: curMinInt() }).then(drawSweep);
      }
      sel.addEventListener("change", function () { loadSweep(parseInt(sel.value, 10)); });
      fldSel.addEventListener("change", function () {
        curField = fldSel.value;
        cmd("lidar", { action: "field", value: curField });
        loadSweep(idx);
      });
      intSl.addEventListener("input", function () {
        var m = curMinInt();
        intLbl.textContent = m != null ? m.toFixed(3) : "All";
        cmd("lidar", { action: "min_intensity", value: m });
        loadSweep(idx);
      });
      drawChk.addEventListener("change", function () { cmd("lidar", { action: "draw_map", value: drawChk.checked }); });
      cv.addEventListener("mousemove", function (e) {
        if (!curSweep) return;
        var rect = cv.getBoundingClientRect();
        var sx = ((e.clientX - rect.left) / rect.width) * cv.width - cv.width / 2;
        var sy = cv.height / 2 - ((e.clientY - rect.top) / rect.height) * cv.height;
        var ranges = decodeF32(curSweep.rangeB64);
        var maxR = (ranges[ranges.length - 1] || 3000) / 1000.0;
        var scale = Math.min(cv.width - 56, cv.height - 56) / (2 * Math.max(0.5, maxR));
        var xKm = sx / scale, yKm = sy / scale, distKm = Math.hypot(xKm, yKm);
        var azDeg = ((Math.atan2(xKm, yKm) * 180) / Math.PI + 360) % 360;
        readout.textContent = "Range " + distKm.toFixed(2) + " km · Az " + azDeg.toFixed(1) + "°";
      });
      dlg.addEventListener("close", function () { dlg.remove(); });
      document.body.appendChild(dlg);
      dlg.showModal();
      loadSweep(idx);
    });
  }

  function openLidarStaresModal() {
    cmd("lidar", { action: "stares_info" }).then(function (info) {
      if (!info || !info.available) { Shell.status.message("No lidar stares for this date"); return; }
      var dlg = el("dialog", "st-dialog wide");
      dlg.appendChild(el("h2", "", "Doppler Lidar Vertical Stares"));
      var bar = el("div", "st-row");
      var instSel = el("select", "st-select");
      (info.lidars || []).forEach(function (l) { var o = el("option", "", l.label); o.value = l.id; instSel.appendChild(o); });
      if (info.picked) instSel.value = info.picked;
      var fldSel = el("select", "st-select");
      [["velocity", "velocity"], ["intensity", "intensity"], ["backscatter", "backscatter"]].forEach(function (f) {
        var o = el("option", "", f[1]); o.value = f[0]; fldSel.appendChild(o);
      });
      var intSl = el("input", "st-slider"); intSl.type = "range"; intSl.min = 0; intSl.max = 60; intSl.value = 10;
      var intLbl = el("span", "st-muted", "1.010");
      var stStatus = el("span", "st-muted", "Loading…");
      bar.append(instSel, fldSel, intSl, intLbl, stStatus);
      var wrap = el("div", "st-canvas-wrap");
      var cv = el("canvas"); cv.width = 760; cv.height = 380;
      wrap.appendChild(cv);
      var foot = el("div", "st-actions"); foot.appendChild(btn("Close", "primary", function () { dlg.close(); }));
      dlg.append(bar, wrap, foot);

      function curMinInt() { var v = parseInt(intSl.value, 10); return v > 0 ? (1.0 + v / 1000) : null; }
      function fetchAndDraw() {
        cmd("lidar", { action: "stare_data", instrument: instSel.value, field: fldSel.value, min_intensity: curMinInt() })
          .then(function (st) {
            if (!st) { stStatus.textContent = "Loading stare…"; return; }
            stStatus.textContent = st.field + " (" + st.units + ")";
            var ctx = cv.getContext("2d"), W = cv.width, H = cv.height;
            ctx.fillStyle = "#0f0f1a"; ctx.fillRect(0, 0, W, H);
            var hts = decodeF32(st.heightsB64), means = decodeF32(st.meansB64);
            var maxH = hts[hts.length - 1] || 3000, minH = hts[0] || 0, padL = 48, padB = 26, padT = 16;
            var pw = W - padL - 12, ph = H - padT - padB;
            var dv = st.vmax - st.vmin || 1, div = st.field === "velocity";
            var colW = pw / Math.max(1, st.nCols);
            for (var c = 0; c < st.nCols; c++) {
              for (var g = 0; g < st.nGates; g++) {
                var val = means[c * st.nGates + g];
                if (!isFinite(val)) continue;
                var y = padT + ph * (1 - (hts[g] - minH) / Math.max(1, maxH - minH));
                var gh = ph / Math.max(1, st.nGates);
                var rgb = colorRamp((val - st.vmin) / dv, div);
                ctx.fillStyle = "rgb(" + rgb[0] + "," + rgb[1] + "," + rgb[2] + ")";
                ctx.fillRect(padL + c * colW, y - gh, colW + 0.6, gh + 0.6);
              }
            }
            if (st.cloudBase && st.cloudBase.length) {
              ctx.fillStyle = "#39D98A";
              st.cloudBase.forEach(function (pt) {
                var x = padL + ((pt.t - st.t0) / (st.nCols * st.width)) * pw;
                var y = padT + ph * (1 - (pt.h - minH) / Math.max(1, maxH - minH));
                ctx.fillRect(x, y, 2, 2);
              });
            }
            if (state.clock) {
              var ct = state.clock.time / 1000;
              var cx = padL + ((ct - st.t0) / (st.nCols * st.width)) * pw;
              if (cx >= padL && cx <= padL + pw) {
                ctx.save(); ctx.setLineDash([4, 4]); ctx.strokeStyle = "#FFD166"; ctx.lineWidth = 1.5;
                ctx.beginPath(); ctx.moveTo(cx, padT); ctx.lineTo(cx, padT + ph); ctx.stroke(); ctx.restore();
              }
            }
          });
      }
      ui.onStareReady = function (msg) {
        if (msg.instrument === instSel.value) {
          if (msg.status === "ready") fetchAndDraw();
          else stStatus.textContent = msg.text || msg.status;
        }
      };
      instSel.addEventListener("change", function () {
        stStatus.textContent = "Loading…";
        cmd("lidar", { action: "stare_load", instrument: instSel.value });
        fetchAndDraw();
      });
      fldSel.addEventListener("change", fetchAndDraw);
      intSl.addEventListener("input", function () {
        var m = curMinInt();
        intLbl.textContent = m != null ? m.toFixed(3) : "All";
        fetchAndDraw();
      });
      dlg.addEventListener("close", function () { ui.onStareReady = null; dlg.remove(); });
      document.body.appendChild(dlg);
      dlg.showModal();
      fetchAndDraw();
    });
  }

  // --- VAD Wind Profiles modal -----------------------------------------------------------------
  function openVadModal() {
    cmd("vad", { action: "fetch" });
    if (ui.vadDlg) return;
    var dlg = ui.vadDlg = el("dialog", "st-dialog wide");
    dlg.appendChild(el("h2", "", "Lidar Wind Profiles (VAD)"));
    var bar = el("div", "st-row");
    var srcSel = el("select", "st-select");
    var viewMode = "hodograph";
    var viewH = btn("HODOGRAPH", "st-toggle active", function () { viewMode = "hodograph"; syncView(); draw(); });
    var viewT = btn("TIME-HEIGHT", "st-toggle", function () { viewMode = "time_height"; syncView(); draw(); });
    function syncView() { viewH.classList.toggle("active", viewMode === "hodograph"); viewT.classList.toggle("active", viewMode === "time_height"); }
    var idxSl = el("input", "st-slider"); idxSl.type = "range"; idxSl.min = 0; idxSl.max = 0; idxSl.value = 0;
    var timeLbl = el("span", "st-chip", "--:--Z");
    var intWrap = el("label", "st-slider-wrap"); intWrap.appendChild(document.createTextNode("SNR "));
    var intSl = el("input", "st-slider"); intSl.type = "range"; intSl.min = 0; intSl.max = 30; intSl.value = 2;
    var intLbl = el("span", "st-muted", "1.002");
    intWrap.append(intSl, intLbl);
    bar.append(srcSel, viewH, viewT, idxSl, timeLbl, intWrap);

    var wrap = el("div", "st-canvas-wrap");
    var cv = el("canvas"); cv.width = 760; cv.height = 360; wrap.appendChild(cv);
    var tbl = el("table", "st-vad-table");
    var foot = el("div", "st-actions"); foot.appendChild(btn("Close", "primary", function () { dlg.close(); }));
    dlg.append(bar, wrap, tbl, foot);

    var curData = null;
    function draw() {
      var d = curData, ctx = cv.getContext("2d"), W = cv.width, H = cv.height;
      ctx.fillStyle = "#0f0f1a"; ctx.fillRect(0, 0, W, H);
      if (!d || d.empty || !d.profiles || !d.profiles.length) {
        ctx.fillStyle = "#9a9ab8"; ctx.font = "12px sans-serif";
        ctx.fillText(d && d.empty ? "No profiles available" : "Fetching VAD wind profiles…", 20, 40);
        tbl.textContent = "";
        return;
      }
      var i = Math.max(0, Math.min(d.profiles.length - 1, parseInt(idxSl.value, 10) || 0));
      var p = d.profiles[i];
      timeLbl.textContent = p.label || "";
      if (viewMode === "hodograph") {
        var bnd = d.boundKt || 60, cx = W / 2, cy = H / 2, R = Math.min(W, H) * 0.42;
        ctx.strokeStyle = "#2a2a40"; ctx.lineWidth = 1;
        for (var r = 20; r <= bnd; r += 20) {
          ctx.beginPath(); ctx.arc(cx, cy, (r / bnd) * R, 0, Math.PI * 2); ctx.stroke();
          ctx.fillStyle = "#666688"; ctx.font = "10px sans-serif"; ctx.fillText(r + "kt", cx + (r / bnd) * R + 3, cy - 2);
        }
        ctx.beginPath(); ctx.moveTo(cx - R, cy); ctx.lineTo(cx + R, cy); ctx.moveTo(cx, cy - R); ctx.lineTo(cx, cy + R); ctx.stroke();
        var bands = [["#ff6b6b", 0, 3000], ["#ffd700", 3000, 6000], ["#4fc3f7", 6000, 9000], ["#888899", 9000, 99999]];
        for (var k = 1; k < p.heightsM.length; k++) {
          var hm = p.heightsM[k];
          var band = bands.find(function (b) { return hm >= b[1] && hm < b[2]; }) || bands[3];
          ctx.strokeStyle = band[0]; ctx.lineWidth = 2.4;
          ctx.beginPath();
          ctx.moveTo(cx + (p.uKt[k - 1] / bnd) * R, cy - (p.vKt[k - 1] / bnd) * R);
          ctx.lineTo(cx + (p.uKt[k] / bnd) * R, cy - (p.vKt[k] / bnd) * R);
          ctx.stroke();
        }
        if (p.params && p.params.bunkers_u_kt != null) {
          var rx = cx + (p.params.bunkers_u_kt / bnd) * R, ry = cy - (p.params.bunkers_v_kt / bnd) * R;
          ctx.strokeStyle = "#ff6b6b"; ctx.lineWidth = 1.5;
          ctx.beginPath(); ctx.arc(rx, ry, 5, 0, Math.PI * 2); ctx.stroke();
          ctx.fillStyle = "#ff6b6b"; ctx.fillText("RM", rx + 7, ry + 4);
        }
      } else if (d.timeHeight) {
        var th = d.timeHeight, edges = th.edges, cols = th.columns, hts = th.heightsM;
        var t0 = edges[0], tSpan = Math.max(1, edges[edges.length - 1] - t0);
        var h0 = hts[0] || 0, hSpan = Math.max(1, hts[hts.length - 1] - h0);
        var padL = 44, padT = 14, padB = 22, pw = W - padL - 12, ph = H - padT - padB;
        var rowH = ph / Math.max(1, hts.length);
        for (var ci = 0; ci < cols.length; ci++) {
          var gcol = cols[ci]; if (gcol < 0) continue;
          var x0 = padL + ((edges[ci] - t0) / tSpan) * pw, x1 = padL + ((edges[ci + 1] - t0) / tSpan) * pw;
          for (var hi = 0; hi < hts.length; hi++) {
            var spd = th.spdKt[hi][gcol]; if (spd == null) continue;
            var y = padT + ph * (1 - (hts[hi] - h0) / hSpan);
            var rgb = colorRamp(spd / 70, false);
            ctx.fillStyle = "rgb(" + rgb[0] + "," + rgb[1] + "," + rgb[2] + ")";
            ctx.fillRect(x0, y - rowH, Math.max(2, x1 - x0), rowH + 0.6);
          }
        }
      }
      var pr = p.params || {};
      function fv(x) { return x == null ? "—" : Math.round(x); }
      tbl.innerHTML =
        "<tr><th>Layer</th><th>Shear (kt)</th><th>SRH (m²/s²)</th><th>GRW (kt)</th><th>SRW (kt)</th></tr>" +
        "<tr><td>0–1 km</td><td>" + fv(pr.shear_0_1) + "</td><td>" + fv(pr.srh_0_1) + "</td><td>" + fv(pr.grw_0_1) + "</td><td>" + fv(pr.srw_0_1) + "</td></tr>" +
        "<tr><td>0–3 km</td><td>" + fv(pr.shear_0_3) + "</td><td>" + fv(pr.srh_0_3) + "</td><td>" + fv(pr.grw_0_3) + "</td><td>" + fv(pr.srw_0_3) + "</td></tr>" +
        "<tr><td>0–6 km</td><td>" + fv(pr.bwd_0_6) + "</td><td>—</td><td>" + fv(pr.grw_0_6) + "</td><td>" + fv(pr.srw_0_6) + "</td></tr>";
    }

    ui.updateVad = function (data) {
      curData = data;
      if (data.sources) {
        srcSel.textContent = "";
        data.sources.forEach(function (s) { var o = el("option", "", s.label); o.value = s.id; srcSel.appendChild(o); });
        srcSel.value = data.selected || "";
      }
      intWrap.hidden = !data.hasIntensity;
      if (data.profiles) {
        idxSl.max = Math.max(0, data.profiles.length - 1);
        idxSl.value = String(data.activeIndex || 0);
      }
      draw();
    };
    srcSel.addEventListener("change", function () { cmd("vad", { action: "select", id: srcSel.value }); });
    idxSl.addEventListener("input", draw);
    intSl.addEventListener("input", function () {
      var val = parseInt(intSl.value, 10) > 0 ? (1.0 + parseInt(intSl.value, 10) / 1000) : null;
      intLbl.textContent = val != null ? val.toFixed(3) : "All";
      cmd("vad", { action: "min_intensity", value: val });
    });
    dlg.addEventListener("close", function () { ui.vadDlg = null; ui.updateVad = null; dlg.remove(); });
    document.body.appendChild(dlg);
    dlg.showModal();
  }

  // --- Provider drawers (e.g. NSSL) ------------------------------------------------------------
  (arc.providers || []).forEach(function (p) {
    Shell.drawers.register(p.key, {
      build: function (panel) {
        var row = el("div", "st-row");
        var vehB = btn("VEHICLES", "st-toggle" + (p.vehiclesOn ? " active" : ""), function () {
          var next = !vehB.classList.contains("active");
          vehB.classList.toggle("active", next);
          cmd("provider_drawer", { action: "toggle", key: p.key, item: "vehicles", value: next });
        });
        var lidB = btn("LIDAR", "st-toggle", function () { Shell.drawers.open("lidar"); });
        var sndB = btn("SOUNDING", "", function () { cmd("provider_drawer", { action: "request", key: p.key, item: "sounding" }); });
        var uasB = btn("UAS", "", function () { cmd("provider_drawer", { action: "request", key: p.key, item: "uas" }); });
        var uasSel = el("select", "st-select"); uasSel.hidden = true;
        uasSel.addEventListener("change", function () {
          cmd("provider_drawer", { action: "uas_select", key: p.key, value: uasSel.value });
        });
        var retB = btn("RETRIEVALS", "", function () { cmd("provider_drawer", { action: "request", key: p.key, item: "retrievals" }); });
        row.append(vehB, lidB, sndB, uasB, uasSel, retB);
        panel.appendChild(row);
        ui.providers[p.key] = { vehB: vehB, lidar: lidB, sounding: sndB, uas: uasB, uasSel: uasSel, retrievals: retB };
        updateProviderDrawerUI(p);
      }
    });
  });

  function updateProviderDrawerUI(p) {
    var box = ui.providers[p.key];
    if (!box) return;
    box.vehB.classList.toggle("active", !!p.vehiclesOn);
    var av = p.availability || {};
    [["lidar", box.lidar], ["sounding", box.sounding], ["uas", box.uas], ["retrievals", box.retrievals]].forEach(function (pair) {
      if (pair[0] in av) pair[1].disabled = av[pair[0]] === false;
    });
    if (p.uasSites && p.uasSites.length) {
      box.uasSel.hidden = false;
      box.uasSel.textContent = "";
      p.uasSites.forEach(function (s) { var o = el("option", "", s.label); o.value = s.id; box.uasSel.appendChild(o); });
    }
  }

  // --- SATELLITE, HAZARDS (+ Damage Paths), SURFACE (ASOS), SOUNDING ---------------------------
  function buildIrLegendRow() {
    var stops = Shell.config.irStops || [];
    var range = Shell.config.irRange || [170, 315];
    var wrap = el("div", "st-ir");
    wrap.hidden = true;
    var bar = el("div", "st-irbar");
    var c0 = range[0], span = Math.max(1, range[1] - c0);
    var grad = stops.map(function (st) {
      return st[1] + " " + Math.round(((st[0] - c0) / span) * 100) + "%";
    }).join(", ");
    if (grad) bar.style.background = "linear-gradient(90deg, " + grad + ")";
    var labels = el("div", "st-irlabels");
    [-90, -70, -50, -30, -10, 10, 30].forEach(function (c) {
      var k = c + 273.15;
      var s = el("span", "", (c > 0 ? "+" : "") + c + "°C");
      s.style.left = (((k - c0) / span) * 100).toFixed(1) + "%";
      labels.appendChild(s);
    });
    wrap.append(bar, labels);
    return wrap;
  }

  Shell.drawers.register("satellite", {
    build: function (panel) {
      var r1 = el("div", "st-row"), modeBtns = {}, bandBtns = {};
      [["conus", "CONUS", "GOES CONUS sector"], ["meso1", "MESO-1", "GOES Mesoscale sector 1"], ["meso2", "MESO-2", "GOES Mesoscale sector 2"]].forEach(function (m) {
        var b = btn(m[1], "st-toggle" + (state.satState.mode === m[0] ? " active" : ""), function () {
          var next = state.satState.mode === m[0] ? "" : m[0];
          state.satState.mode = next;
          Object.keys(modeBtns).forEach(function (k) { modeBtns[k].classList.toggle("active", k === next); });
          cmd("satellite", { action: "mode", value: next });
          syncActiveLayers();
        });
        b.title = m[2];
        modeBtns[m[0]] = b;
        r1.appendChild(b);
      });
      r1.appendChild(vdiv());
      [["vis", "VIS"], ["ir", "IR"]].forEach(function (bd) {
        var b = btn(bd[1], "st-toggle" + ((state.satState.band || "vis") === bd[0] ? " active" : ""), function () {
          state.satState.band = bd[0];
          Object.keys(bandBtns).forEach(function (k) { bandBtns[k].classList.toggle("active", k === bd[0]); });
          if (ui.sat && ui.sat.irRow) ui.sat.irRow.hidden = bd[0] !== "ir";
          cmd("satellite", { action: "band", value: bd[0] });
        });
        bandBtns[bd[0]] = b;
        r1.appendChild(b);
      });
      r1.appendChild(vdiv());
      var opWrap = el("label", "st-slider-wrap", "OPACITY");
      var op = el("input", "st-slider");
      op.type = "range"; op.min = "0"; op.max = "100"; op.step = "5"; op.value = "75";
      op.title = "Satellite image opacity";
      op.addEventListener("input", function () { cmd("satellite", { action: "opacity", value: Number(op.value) / 100 }); });
      opWrap.appendChild(op);
      r1.appendChild(opWrap);

      var irRow = buildIrLegendRow();
      panel.append(r1, irRow);
      ui.sat = { modeBtns: modeBtns, bandBtns: bandBtns, op: op, irRow: irRow };
      if (state.satState) updateSatUI(state.satState);
    }
  });

  function updateSatUI(s) {
    state.satState = s;
    if (ui.sat) {
      var mode = s.mode || "";
      Object.keys(ui.sat.modeBtns).forEach(function (k) { ui.sat.modeBtns[k].classList.toggle("active", k === mode); });
      var band = s.band || "vis";
      Object.keys(ui.sat.bandBtns).forEach(function (k) { ui.sat.bandBtns[k].classList.toggle("active", k === band); });
      if (ui.sat.irRow) ui.sat.irRow.hidden = band !== "ir";
      if (s.opacity != null && ui.sat.op) ui.sat.op.value = String(Math.round(Number(s.opacity) * 100));
    }
    syncActiveLayers();
  }

  var DAY_PRODUCTS = { 1: ["outlook", "tor", "wind", "hail"], 2: ["outlook", "tor", "wind", "hail"], 3: ["outlook", "prob"] };
  var SPC_BUTTONS = [["outlook", "OUTLOOK"], ["tor", "TOR"], ["wind", "WIND"], ["hail", "HAIL"], ["prob", "PROB"]];

  Shell.drawers.register("hazards", {
    build: function (panel) {
      var r1 = el("div", "st-row");
      var daySel = el("select", "st-select");
      [1, 2, 3].forEach(function (d) {
        var o = el("option", "", "Day " + d); o.value = String(d); daySel.appendChild(o);
      });
      daySel.value = String(state.hazards.day || 1);

      var spcBtns = {};
      function syncDayProducts() {
        var day = parseInt(daySel.value, 10) || 1;
        var allowed = DAY_PRODUCTS[day] || [];
        Object.keys(spcBtns).forEach(function (k) {
          var ok = allowed.indexOf(k) >= 0;
          spcBtns[k].hidden = !ok;
          spcBtns[k].disabled = !ok;
        });
        if (state.hazards.mode && allowed.indexOf(state.hazards.mode) < 0) {
          state.hazards.mode = "";
          Object.keys(spcBtns).forEach(function (k) { spcBtns[k].classList.remove("active"); });
          cmd("hazards", { action: "spc_mode", value: "" });
        }
      }

      daySel.addEventListener("change", function () {
        state.hazards.day = parseInt(daySel.value, 10) || 1;
        syncDayProducts();
        cmd("hazards", { action: "spc_day", value: state.hazards.day });
        renderHazardLegend();
      });
      r1.append(daySel, vdiv());

      SPC_BUTTONS.forEach(function (spec) {
        var b = spcBtns[spec[0]] = btn(spec[1], "st-toggle" + (state.hazards.mode === spec[0] ? " active" : ""), function () {
          var next = state.hazards.mode === spec[0] ? "" : spec[0];
          state.hazards.mode = next;
          Object.keys(spcBtns).forEach(function (k) { spcBtns[k].classList.toggle("active", k === next); });
          cmd("hazards", { action: "spc_mode", value: next });
          renderHazardLegend();
          syncActiveLayers();
        });
        r1.appendChild(b);
      });

      function toggle(label, prop, action) {
        var b = btn(label, "st-toggle" + (state.hazards[prop] ? " active" : ""), function () {
          var next = !state.hazards[prop];
          state.hazards[prop] = next;
          b.classList.toggle("active", next);
          cmd("hazards", { action: action, value: next });
          renderHazardLegend();
          syncActiveLayers();
        });
        r1.appendChild(b);
        return b;
      }

      r1.appendChild(vdiv());
      var wB = toggle("WATCHES", "watches", "watches");
      var mB = toggle("MDs", "mds", "mds");
      r1.appendChild(vdiv());
      var nB = toggle("NWS WARNINGS", "nws", "nws");
      var cwaB = toggle("NWS CWA", "cwa", "cwa");
      var dmgB = toggle("DAMAGE PATHS", "damagePaths", "damage_paths");

      var legendRow = el("div", "st-legend");
      legendRow.hidden = true;
      panel.append(r1, legendRow);
      ui.hazards = {
        daySel: daySel, spcBtns: spcBtns, wB: wB, mB: mB, nB: nB, cwaB: cwaB,
        dmgB: dmgB, legendRow: legendRow, syncDayProducts: syncDayProducts
      };
      syncDayProducts();
      renderHazardLegend();
    }
  });

  function renderHazardLegend() {
    if (!ui.hazards) return;
    var row = ui.hazards.legendRow;
    row.textContent = "";
    var legend = Shell.config.legend || {};
    var h = state.hazards;
    var keys = [];
    if (h.mode) keys.push(h.mode === "outlook" ? "spc-cat" : "spc-" + h.mode);
    if (h.watches) keys.push("spc-watches");
    if (h.mds) keys.push("spc-mds");
    keys.forEach(function (k) {
      (legend[k] || []).forEach(function (entry) {
        var item = el("span", "st-legend-entry");
        var sw = el("span", "st-legend-swatch");
        sw.style.color = entry[0];
        item.append(sw, document.createTextNode(entry[1]));
        row.appendChild(item);
      });
    });
    if (h.nws) {
      var present = {};
      (h.phenoms || []).forEach(function (p) { present[String(p).toUpperCase()] = true; });
      var kinds = (Shell.config.nwsLegend || []).filter(function (k) { return present[k[0]]; });
      if (kinds.length && row.children.length) row.appendChild(vdiv());
      kinds.forEach(function (k) {
        var item = el("span", "st-legend-entry");
        var sw = el("span", "st-legend-swatch");
        sw.style.color = k[1];
        item.append(sw, document.createTextNode(k[2]));
        row.appendChild(item);
      });
    }
    row.hidden = !row.children.length;
  }

  function updateHazardsUI(h) {
    if (!h) return;
    var dmg = state.hazards.damagePaths;
    state.hazards = Object.assign({ damagePaths: dmg }, h);
    if (ui.hazards) {
      ui.hazards.daySel.value = String(h.day || 1);
      ui.hazards.syncDayProducts();
      Object.keys(ui.hazards.spcBtns).forEach(function (k) {
        ui.hazards.spcBtns[k].classList.toggle("active", k === (h.mode || ""));
      });
      ui.hazards.wB.classList.toggle("active", !!h.watches);
      ui.hazards.mB.classList.toggle("active", !!h.mds);
      ui.hazards.nB.classList.toggle("active", !!h.nws);
      ui.hazards.cwaB.classList.toggle("active", !!h.cwa);
      renderHazardLegend();
    }
    syncActiveLayers();
  }

  Shell.drawers.register("surface", {
    build: function (panel) {
      var r = el("div", "st-row");
      var asosB = btn("ASOS", "st-toggle" + (state.surfaceAsos ? " active" : ""), function () {
        var next = !asosB.classList.contains("active");
        state.surfaceAsos = next;
        asosB.classList.toggle("active", next);
        boxLink.hidden = !next;
        cmd("surface", { action: "asos", value: next });
        syncActiveLayers();
      });
      asosB.title = "ASOS stations inside a box you draw on the map";
      r.append(asosB, vdiv());

      var col = el("div", "st-col-tight");
      var plotsLbl = el("label", "st-check");
      var plotsChk = el("input"); plotsChk.type = "checkbox"; plotsChk.checked = true;
      plotsChk.addEventListener("change", function () { cmd("surface", { action: "plots", value: plotsChk.checked }); });
      plotsLbl.append(plotsChk, document.createTextNode("show plots"));
      var boxLink = el("button", "st-link", "new ASOS bbox");
      boxLink.type = "button";
      boxLink.hidden = !state.surfaceAsos;
      boxLink.addEventListener("click", function () { cmd("surface", { action: "asos_box" }); });
      col.append(plotsLbl, boxLink);
      r.appendChild(col);

      var st = el("div", "st-surface-status", "ASOS: turn on, then drag a box on the map");
      panel.append(r, st);
      ui.surface = { asosB: asosB, boxLink: boxLink, st: st };
    }
  });

  Shell.drawers.register("sounding", {
    build: function (panel) {
      var r = el("div", "st-row"), modes = {};
      [["obs", "RADIOSONDE"]].concat(arc.sounding.providerLabel ? [["provider", arc.sounding.providerLabel.toUpperCase()]] : [])
        .concat([["off", "OFF"]]).forEach(function (m) {
          var b = btn(m[1], "st-toggle" + (m[0] === "off" ? " active" : ""), function () {
            Object.keys(modes).forEach(function (k) { modes[k].classList.toggle("active", k === m[0]); });
            if (m[0] === "off") cmd("sounding", { action: "deactivate" });
            else if (m[0] === "provider") cmd("sounding", { action: "provider" });
            else cmd("sounding", { action: "activate", value: m[0] });
          });
          modes[m[0]] = b; r.appendChild(b);
        });
      panel.appendChild(r);
      ui.sounding = { modes: modes };
    },
    open: function () { cmd("sounding", { action: "activate", value: "obs" }); },
    close: function () { cmd("sounding", { action: "deactivate" }); }
  });

  function showSoundingModal(data) {
    var dlg = el("dialog", "st-dialog"); dlg.style.maxWidth = "700px";
    dlg.append(el("h2", "", data.title || "Sounding"), el("p", "st-muted", (data.time || "") + (data.lat != null ? " · " + data.lat.toFixed(2) + ", " + data.lon.toFixed(2) : "")));
    var slots = data.soundings || [], curIdx = 0;
    var tabs = el("div", "st-row");
    var cv = el("canvas"); cv.width = 650; cv.height = 350; cv.style.width = "100%"; cv.style.background = "#0b0f17"; cv.style.borderRadius = "6px";
    var paramLine = el("p", "st-muted", "");
    function drawSlot(idx) {
      curIdx = idx;
      var s = slots[idx] || { p_hpa: [], temp_c: [], dwpt_c: [] };
      var ctx = cv.getContext("2d");
      ctx.fillStyle = "#0b0f17"; ctx.fillRect(0, 0, cv.width, cv.height);
      function yOf(p) { return 20 + ((Math.log(1050) - Math.log(Math.max(100, Math.min(1050, p)))) / (Math.log(1050) - Math.log(100))) * 310; }
      function xOf(t, p) { return 320 + t * 5.2 + (Math.log(1000) - Math.log(Math.max(100, p))) * 52; }
      ctx.strokeStyle = "#233044"; ctx.lineWidth = 1;
      [1000, 850, 700, 500, 300, 200, 100].forEach(function (l) {
        var y = yOf(l); ctx.beginPath(); ctx.moveTo(36, y); ctx.lineTo(620, y); ctx.stroke();
        ctx.fillStyle = "#7a8aa0"; ctx.font = "10px monospace"; ctx.fillText(String(l), 4, y + 3);
      });
      function curve(arr, col) {
        ctx.strokeStyle = col; ctx.lineWidth = 2; ctx.beginPath(); var started = false;
        for (var i = 0; i < s.p_hpa.length; i++) {
          if (arr[i] == null || s.p_hpa[i] == null) continue;
          var x = xOf(arr[i], s.p_hpa[i]), y = yOf(s.p_hpa[i]);
          if (!started) { ctx.moveTo(x, y); started = true; } else ctx.lineTo(x, y);
        }
        ctx.stroke();
      }
      curve(s.temp_c || [], "#ff5c5c");
      curve(s.dwpt_c || [], "#39d98a");
      var par = s.params || {};
      paramLine.textContent = "CAPE " + (par.sbcape != null ? Math.round(par.sbcape) : "—") + " J/kg · SRH 0–1 " + (par.srh01 != null ? Math.round(par.srh01) : "—");
    }
    slots.forEach(function (s, i) {
      tabs.appendChild(btn(s.label || ("Slot " + (i + 1)), "st-toggle" + (i === 0 ? " active" : ""), function () {
        Array.prototype.forEach.call(tabs.children, function (c, ci) { c.classList.toggle("active", ci === i); });
        drawSlot(i);
      }));
    });
    var foot = el("div", "st-actions"); foot.appendChild(btn("Close", "primary", function () { dlg.close(); }));
    dlg.append(tabs, cv, paramLine, foot);
    dlg.addEventListener("close", function () { dlg.remove(); });
    document.body.appendChild(dlg);
    dlg.showModal();
    drawSlot(0);
  }

  // --- TRACK drawer ----------------------------------------------------------------------------
  Shell.drawers.register("track", {
    build: function (panel) {
      var r1 = el("div", "st-row");
      var editB = btn("EDIT TRACK", "st-toggle", function () { cmd("track", { action: "editing", value: !editB.classList.contains("active") }); });
      var lineB = btn("LINE", "st-toggle active", function () { cmd("track", { action: "layers", line: !lineB.classList.contains("active") }); });
      var ptsB = btn("POINTS", "st-toggle active", function () { cmd("track", { action: "layers", points: !ptsB.classList.contains("active") }); });
      var keepB = btn("KEEP AFTER", "st-toggle", function () { cmd("track", { action: "layers", keep: !keepB.classList.contains("active") }); });
      var undoB = btn("UNDO", "", function () { cmd("track", { action: "undo" }); });
      var redoB = btn("REDO", "", function () { cmd("track", { action: "redo" }); });
      var tblB = btn("TABLE…", "", openTrackTableModal);
      var clrB = btn("CLEAR", "danger", function () { cmd("track", { action: "clear" }); });
      var info = el("span", "st-chip", "0 pts");
      r1.append(editB, lineB, ptsB, keepB, undoB, redoB, tblB, clrB, info);
      panel.appendChild(r1);
      ui.track = { editB: editB, lineB: lineB, ptsB: ptsB, keepB: keepB, undoB: undoB, redoB: redoB, info: info };
      if (state.track) updateTrackUI(state.track);
    }
  });

  function updateTrackUI(t) {
    state.track = t;
    if (!ui.track) return;
    ui.track.editB.classList.toggle("active", !!t.editing);
    ui.track.lineB.classList.toggle("active", !!t.line);
    ui.track.ptsB.classList.toggle("active", !!t.points);
    ui.track.keepB.classList.toggle("active", !!t.keep);
    ui.track.undoB.disabled = !t.canUndo;
    ui.track.redoB.disabled = !t.canRedo;
    var mot = t.meanMotion ? (" · " + Math.round(t.meanMotion.heading) + "° " + Math.round(t.meanMotion.speed_kts) + " kt") : "";
    ui.track.info.textContent = t.count + " pts" + mot;
  }

  function openTrackTableModal() {
    cmd("track", { action: "state" }).then(function (t) {
      var dlg = el("dialog", "st-dialog wide");
      dlg.appendChild(el("h2", "", "Storm Track Points"));
      var wrap = el("div", "st-table-wrap"), tbl = el("table", "st-track-table");
      tbl.innerHTML = "<thead><tr><th>Time (UTC)</th><th>Lat</th><th>Lon</th><th></th></tr></thead>";
      var body = el("tbody"); tbl.appendChild(body); wrap.appendChild(tbl);
      function addRow(r) {
        var tr = el("tr"); tr.dataset.pid = r.point_id == null ? "" : String(r.point_id);
        ["time", "lat", "lon"].forEach(function (k) {
          var td = el("td"), inp = el("input"); inp.value = r[k] || ""; td.appendChild(inp); tr.appendChild(td);
        });
        var del = el("td"); del.appendChild(btn("✕", "danger", function () { tr.remove(); })); tr.appendChild(del);
        body.appendChild(tr);
      }
      (t.rows || []).forEach(addRow);
      var bar = el("div", "st-row");
      bar.append(
        btn("+ ROW", "", function () { addRow({}); }),
        btn("EXPORT CSV", "", function () {
          cmd("track", { action: "export_csv" }).then(function (res) {
            var a = document.createElement("a");
            a.href = URL.createObjectURL(new Blob([res.csv], { type: "text/csv" }));
            a.download = res.filename || "track.csv";
            a.click();
          });
        })
      );
      var foot = el("div", "st-actions");
      var applyB = btn("Apply", "primary", function () {
        var rows = Array.prototype.map.call(body.querySelectorAll("tr"), function (tr) {
          var inps = tr.querySelectorAll("input");
          return { point_id: tr.dataset.pid ? parseInt(tr.dataset.pid, 10) : null, time: inps[0].value, lat: inps[1].value, lon: inps[2].value };
        });
        cmd("track", { action: "apply_rows", rows: rows }).then(function (res) {
          if (res.ok) dlg.close();
          else Shell.dialog.error("Track Table", (res.errors || []).map(function (e) { return "Row " + e[0] + ": " + e[2]; }).join("\n"));
        });
      });
      foot.append(btn("Close", "", function () { dlg.close(); }), applyB);
      dlg.append(wrap, bar, foot);
      dlg.addEventListener("close", function () { dlg.remove(); });
      document.body.appendChild(dlg);
      dlg.showModal();
    });
  }

  // --- VEHICLES & TRAILS drawer ----------------------------------------------------------------
  Shell.drawers.register("vehicles", {
    build: function (panel) {
      var head = el("div", "st-row");
      var plotsB = btn("STATION PLOTS", "st-toggle active", function () {
        var next = !plotsB.classList.contains("active");
        plotsB.classList.toggle("active", next);
        cmd("vehicles", { action: "plots", value: next });
      });
      var list = el("div");
      head.appendChild(plotsB);

      // Trails section
      var tSep = el("hr"); tSep.style.borderColor = "#2e2e4e";
      var tRow = el("div", "st-row");
      var tOn = btn("SHOW TRAILS", "st-toggle", function () {
        cmd("trails", { enabled: !tOn.classList.contains("active") });
      });
      var qSel = el("select", "st-select");
      (arc.trailGroups || []).forEach(function (grp) {
        var og = document.createElement("optgroup"); og.label = grp.label;
        grp.items.forEach(function (it) {
          var o = el("option", "", it.label + (it.stormRelative ? " (track)" : ""));
          o.value = it.id; o.dataset.sr = it.stormRelative ? "1" : "";
          og.appendChild(o);
        });
        qSel.appendChild(og);
      });
      qSel.addEventListener("change", function () { cmd("trails", { quantity: qSel.value }); });
      var wSel = el("select", "st-select");
      (arc.trailWindows || [5, 10, 15, 30, 60]).forEach(function (m) {
        var o = el("option", "", m + " min"); o.value = String(m); wSel.appendChild(o);
      });
      wSel.value = "15";
      wSel.addEventListener("change", function () { cmd("trails", { window_min: parseInt(wSel.value, 10) }); });
      var ttsB = btn("TIME-TO-SPACE", "st-toggle", function () {
        cmd("trails", { time_to_space: !ttsB.classList.contains("active") });
      });
      var barbB = btn("BARBS", "st-toggle", function () {
        cmd("trails", { barbs: !barbB.classList.contains("active") });
      });
      var needTrack = el("button", "la-inline-link", "Storm-relative needs a track ▸");
      needTrack.type = "button";
      needTrack.style.cssText = "background:none;border:0;color:#FF9F1C;font-size:11px;cursor:pointer;padding:0;";
      needTrack.addEventListener("click", function () { Shell.drawers.open("track"); });
      tRow.append(tOn, qSel, wSel, ttsB, barbB, needTrack);

      var tStatus = el("div", "st-muted", "");
      var tBar = el("div", "st-trail-bar"); tBar.hidden = true;
      var tLbl = el("div", "st-trail-labels"); tLbl.hidden = true;
      panel.append(head, list, tSep, tRow, tStatus, tBar, tLbl);
      ui.vehicles = { list: list, tOn: tOn, qSel: qSel, wSel: wSel, ttsB: ttsB, barbB: barbB,
                      needTrack: needTrack, tStatus: tStatus, tBar: tBar, tLbl: tLbl };
      renderVehicles();
      updateTrailsUI(state.trails);
    }
  });

  function renderVehicles() {
    if (!ui.vehicles || !ui.vehicles.list) return;
    var list = ui.vehicles.list; list.textContent = "";
    if (!state.vehicles.length) { list.appendChild(el("p", "st-muted", "No vehicles yet")); return; }
    state.vehicles.forEach(function (v) {
      var row = el("div", "st-row");
      var sel = el("input"); sel.type = "checkbox"; sel.checked = !!v.selected;
      sel.addEventListener("change", function () { cmd("vehicles", { action: "select", id: v.id, value: sel.checked }); });
      row.append(
        sel,
        el("strong", "", v.id),
        el("span", "st-muted", v.age || ""),
        btn("FOCUS", "", function () { cmd("vehicles", { action: "focus", id: v.id }); }),
        btn(v.following ? "FOLLOWING" : "FOLLOW", "st-toggle" + (v.following ? " active" : ""), function () {
          cmd("vehicles", { action: "follow", id: v.id, value: !v.following });
        }),
        btn("SERIES", "", function () { openTimeseriesModal(v.id); })
      );
      list.appendChild(row);
    });
  }

  function updateTrailsUI(t) {
    state.trails = t;
    if (!ui.vehicles) return;
    ui.vehicles.tOn.classList.toggle("active", !!t.enabled);
    ui.vehicles.qSel.value = t.quantity || "temperature";
    ui.vehicles.wSel.value = String(t.windowMin || 15);
    ui.vehicles.ttsB.classList.toggle("active", !!t.timeToSpace);
    ui.vehicles.ttsB.disabled = !t.trackAvailable;
    ui.vehicles.barbB.classList.toggle("active", !!t.barbs);
    Array.prototype.forEach.call(ui.vehicles.qSel.querySelectorAll("option"), function (o) {
      if (o.dataset.sr) o.disabled = !t.trackAvailable;
    });
    ui.vehicles.needTrack.hidden = !!t.trackAvailable;
  }

  function updateTrailsScale(s) {
    if (!ui.vehicles) return;
    var stops = s.stops || [];
    if (stops.length < 4) { ui.vehicles.tBar.hidden = ui.vehicles.tLbl.hidden = true; return; }
    ui.vehicles.tBar.hidden = ui.vehicles.tLbl.hidden = false;
    var vals = [], cols = [];
    for (var i = 0; i < stops.length; i += 2) { vals.push(stops[i]); cols.push(stops[i + 1]); }
    ui.vehicles.tBar.style.background = "linear-gradient(to right, " + cols.join(", ") + ")";
    ui.vehicles.tLbl.textContent = "";
    ui.vehicles.tLbl.append(el("span", "", vals[0].toFixed(1) + " " + (s.units || "")), el("span", "", vals[vals.length - 1].toFixed(1) + " " + (s.units || "")));
  }

  function openTimeseriesModal(vid) {
    fetch(web.base + "/vehicle/history?id=" + encodeURIComponent(vid)).then(function (r) { return r.json(); }).then(function (rows) {
      var dlg = el("dialog", "st-dialog wide");
      dlg.appendChild(el("h2", "", vid + " Timeseries (" + rows.length + " pts)"));
      var cv = el("canvas"); cv.width = 740; cv.height = 240; cv.style.width = "100%"; cv.style.background = "#0b0f17";
      var ctx = cv.getContext("2d");
      var vals = rows.map(function (r) { return r.temp_c; }).filter(function (v) { return v != null; });
      if (vals.length > 1) {
        var mn = Math.min.apply(null, vals), mx = Math.max.apply(null, vals) + 0.01;
        ctx.strokeStyle = "#FF6B6B"; ctx.lineWidth = 2; ctx.beginPath();
        rows.forEach(function (r, idx) {
          if (r.temp_c == null) return;
          var x = 20 + (idx / Math.max(1, rows.length - 1)) * 700;
          var y = 210 - ((r.temp_c - mn) / (mx - mn)) * 180;
          if (idx === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
        });
        ctx.stroke();
        ctx.fillStyle = "#e8eaf0"; ctx.font = "11px monospace"; ctx.fillText("T (°C): " + mn.toFixed(1) + " .. " + mx.toFixed(1), 20, 18);
      }
      var foot = el("div", "st-actions"); foot.appendChild(btn("Close", "primary", function () { dlg.close(); }));
      dlg.append(cv, foot); dlg.addEventListener("close", function () { dlg.remove(); });
      document.body.appendChild(dlg); dlg.showModal();
    });
  }

  // --- MAP drawer ------------------------------------------------------------------------------
  Shell.drawers.register("map", {
    build: function (panel) {
      var r = el("div", "st-row");
      var meas = btn("MEASURE", "st-toggle", function () {
        var next = !meas.classList.contains("active"); meas.classList.toggle("active", next);
        cmd("map_tool", { action: "measure", value: next });
      });
      r.appendChild(meas);
      if (arc.nlcd) {
        var lc = btn("LANDCOVER", "st-toggle", function () {
          var next = !lc.classList.contains("active"); lc.classList.toggle("active", next);
          cmd("map_tool", { action: "landcover", value: next });
        });
        r.appendChild(lc);
      }
      if (arc.satBasemap) {
        var sb = btn("SAT BASEMAP", "st-toggle", function () {
          var next = !sb.classList.contains("active"); sb.classList.toggle("active", next);
          cmd("map_tool", { action: "sat_basemap", value: next });
        });
        r.appendChild(sb);
      }
      (arc.overlays || []).forEach(function (ov) {
        var ob = btn(ov.label, "st-toggle active", function () {
          var next = !ob.classList.contains("active"); ob.classList.toggle("active", next);
          cmd("map_tool", { action: "overlay", id: ov.id, value: next });
        });
        r.appendChild(ob);
      });
      panel.appendChild(r);
    }
  });

  // --- Case packages (Open, Packages folder, Export with progress) ------------------------------
  function openCasePackage() {
    if (!window.StormFilePicker) return;
    window.StormFilePicker.open({
      title: "Open Case Package",
      mode: "open",
      ext: ".zip",
      command: cmd,
      onPick: function (r) { if (r && r.path) cmd("case_pkg", { action: "open", path: r.path }); }
    });
  }
  function openPackagesFolder() {
    if (!window.StormFilePicker) return;
    window.StormFilePicker.open({
      title: "Case Packages Folder",
      mode: "open",
      ext: ".zip",
      command: cmd,
      onPick: function (r) { if (r && r.path) cmd("case_pkg", { action: "open", path: r.path }); }
    });
  }
  function exportCasePackage() {
    cmd("case_pkg", { action: "export_info" }).then(function (info) {
      var dlg = el("dialog", "st-dialog"); dlg.style.maxWidth = "520px";
      dlg.appendChild(el("h2", "", "Export Case Package"));
      var fRow = el("div", "st-row");
      var sIn = el("input", "st-input"); sIn.value = info.defaultFrame[0].slice(0, 19);
      var eIn = el("input", "st-input"); eIn.value = info.defaultFrame[1].slice(0, 19);
      var wholeB = btn("Whole session", "", function () { sIn.value = info.session[0].slice(0, 19); eIn.value = info.session[1].slice(0, 19); });
      fRow.append(sIn, el("span", "st-muted", "to"), eIn, wholeB);
      var incListed = el("input"); incListed.type = "checkbox"; incListed.checked = true;
      var listedWrap = el("label", "st-chip"); listedWrap.hidden = !(info.listed && info.listed.length);
      listedWrap.append(incListed, document.createTextNode("Include " + (info.listed ? info.listed.length : 0) + " listed catalog files in time frame"));

      var tracksCb = el("input"); tracksCb.type = "checkbox"; tracksCb.checked = info.tracks > 0; tracksCb.disabled = info.tracks === 0;
      var grid = el("div");
      var tl = el("label", "st-chip"); tl.style.margin = "3px"; tl.append(tracksCb, document.createTextNode("Storm tracks (" + info.tracks + ")"));
      grid.appendChild(tl);
      var kindBoxes = {};
      (info.kinds || []).forEach(function (k) {
        var cb = el("input"); cb.type = "checkbox"; cb.checked = true;
        var l = el("label", "st-chip"); l.style.margin = "3px"; l.append(cb, document.createTextNode(k.label));
        grid.appendChild(l);
        kindBoxes[k.kind] = cb;
      });
      var foot = el("div", "st-actions");
      var nextB = btn("Choose File…", "primary", function () {
        var pickedKinds = Object.keys(kindBoxes).filter(function (k) { return kindBoxes[k].checked; });
        dlg.close();
        window.StormFilePicker.open({
          title: "Save Case Package",
          mode: "save",
          ext: ".zip",
          startPath: info.defaultDir,
          saveName: info.defaultFilename,
          command: cmd,
          onPick: function (dest) {
            if (!dest) return;
            cmd("case_pkg", {
              action: "export_start",
              dir: dest.dir, filename: dest.filename,
              include_tracks: tracksCb.checked,
              include_listed: incListed.checked,
              kinds: pickedKinds,
              time_frame: [sIn.value.trim(), eIn.value.trim()]
            });
          }
        });
      });
      foot.append(btn("Cancel", "", function () { dlg.close(); }), nextB);
      dlg.append(el("p", "st-muted", "Time frame (UTC):"), fRow, listedWrap, grid, foot);
      dlg.addEventListener("close", function () { dlg.remove(); });
      document.body.appendChild(dlg);
      dlg.showModal();
    });
  }

  // --- Shortcuts & right-click menu actions ----------------------------------------------------
  Shell.actions.register("play", function () { cmd("archive", { action: "play" }); });
  Shell.actions.register("step_back", function () { cmd("archive", { action: "step_back" }); });
  Shell.actions.register("step_forward", function () { cmd("archive", { action: "step_forward" }); });
  Shell.actions.register("skip_start", function () { cmd("archive", { action: "skip_start" }); });
  Shell.actions.register("skip_end", function () { cmd("archive", { action: "skip_end" }); });
  Shell.actions.register("track_point_at_marker", function () { cmd("track", { action: "add_at_marker" }); });
  Shell.actions.register("track_delete", function () { cmd("track", { action: "delete" }); });
  Shell.actions.register("track_undo", function () { cmd("track", { action: "undo" }); });
  Shell.actions.register("track_redo", function () { cmd("track", { action: "redo" }); });
  Shell.actions.register("case_open", openCasePackage);
  Shell.actions.register("case_export", exportCasePackage);
  Shell.actions.register("case_folder", openPackagesFolder);
  function withStudio(fn) {
    if (window.StormStudio) { fn(window.StormStudio); return; }
    function loadScript(src, next) {
      var s = document.createElement("script"); s.src = src; s.onload = next; document.head.appendChild(s);
    }
    var loadStudio = function () { loadScript("/app/studio.js", function () { fn(window.StormStudio); }); };
    if (window.StormMp4Muxer) loadStudio();
    else loadScript("/app/mp4_muxer.js", loadStudio);
  }
  Shell.actions.register("studio", function () { withStudio(function (s) { s.open(); }); });
  Shell.actions.register("lidar", function () { Shell.drawers.open("lidar"); });
  Shell.actions.register("track", function () { Shell.drawers.open("track"); });
  Shell.actions.register("radar", function () { Shell.drawers.open("radar"); });
  Shell.actions.register("satellite", function () { Shell.drawers.open("satellite"); });
  Shell.actions.register("hazards", function () { Shell.drawers.open("hazards"); });
  Shell.actions.register("surface", function () { Shell.drawers.open("surface"); });
  Shell.actions.register("sounding", function () { Shell.drawers.open("sounding"); });
  Shell.actions.register("vehicles", function () { Shell.drawers.open("vehicles"); });
  Shell.actions.register("measure", function () {
    var on = !(ui.measureOn); ui.measureOn = on; cmd("map_tool", { action: "measure", value: on });
  });
  Shell.actions.register("screenshot", function () {
    var m = window._stormMap;
    if (!m || !m.getCanvas) return;
    var a = document.createElement("a");
    a.href = m.getCanvas().toDataURL("image/png");
    a.download = "storm-" + new Date().toISOString().replace(/[:.]/g, "-") + ".png";
    a.click();
  });

  Shell.contextActions.radar_site = function (site) { cmd("radar", { action: "site", value: site }); };
  Shell.contextActions.sounding_raob = function (id) { cmd("sounding", { action: "obs", value: { id: id } }); };
  Shell.contextActions.sounding_provider = function () { cmd("sounding", { action: "provider" }); };
  Shell.contextActions.hazard_text = function (features) { cmd("hazards", { action: "click", value: features }); };
  Shell.contextActions.measure_from = function (lat, lon) { cmd("map_tool", { action: "measure_from", value: [lat, lon] }); };
  Shell.contextActions.vehicle_follow = function (id) { cmd("vehicles", { action: "follow", id: id, value: true }); };
  Shell.contextActions.vehicle_center = function (id) { cmd("vehicles", { action: "focus", id: id }); };
  Shell.contextActions.vehicle_timeseries = function (id) { openTimeseriesModal(id); };
  Shell.contextActions.private_pin = function (lat, lon) {
    if (window.stormAddPrivatePin) window.stormAddPrivatePin(lat, lon);
  };
  Shell.contextActions.track_point_select = function (id) { cmd("track", { action: "select", point_id: id }); };
  Shell.contextActions.track_point_delete = function (id) { cmd("track", { action: "delete", point_id: id }); };
  Shell.contextActions.track_marker_add = function (lat, lon) { cmd("track", { action: "marker_add", lat: lat, lon: lon }); };
  Shell.contextActions.track_marker_rename = function () {
    var txt = window.prompt("Marker name:", (state.track && state.track.marker && state.track.marker.label) || "");
    if (txt != null) cmd("track", { action: "marker_rename", label: txt });
  };
  Shell.contextActions.track_marker_remove = function () { cmd("track", { action: "marker_remove" }); };

  // --- Boot & SSE listener ---------------------------------------------------------------------
  Shell.on("ready", function () {
    buildArchiveBar();
    syncActiveLayers();
    if (Shell.layerOrder) Shell.layerOrder.place();
    if (window.stormCommand) window.stormCommand("bridge", { slot: "on_map_loaded", args: [] }).catch(function () {});
  });

  Shell.on("event", function (msg) {
    if (msg.fn && ALLOWED_FN[msg.fn] && typeof window[msg.fn] === "function") {
      try { window[msg.fn].apply(null, msg.args || []); } catch (e) { console.warn(msg.fn, e); }
      if (Shell.layerOrder) Shell.layerOrder.changed();
    }
    if (msg.reload_page) { location.reload(); return; }
    if (msg.archive_clock) renderClock(msg.archive_clock);
    if (msg.archive_loading) renderLoading(msg.archive_loading);
    if (msg.archive_status) renderArchiveStatus(msg.archive_status);
    if (msg.radar_state) updateRadarUI(msg.radar_state);
    if (msg.sat_state) updateSatUI(msg.sat_state);
    if (msg.hazards_state) updateHazardsUI(msg.hazards_state);
    if (msg.sounding_data) showSoundingModal(msg.sounding_data);
    if (msg.vehicles_list) { state.vehicles = msg.vehicles_list; renderVehicles(); }
    if (msg.track_state) updateTrackUI(msg.track_state);
    if (msg.trails_state) updateTrailsUI(msg.trails_state);
    if (msg.trails_status && ui.vehicles) ui.vehicles.tStatus.textContent = msg.trails_status;
    if (msg.trails_scale) updateTrailsScale(msg.trails_scale);
    if (msg.lidar_button && Shell.drawers.button("lidar")) Shell.drawers.button("lidar").disabled = !msg.lidar_button.enabled;
    if (msg.lidar_state) updateLidarUI(msg.lidar_state);
    if (msg.lidar_stares_button && ui.lidar) {
      ui.lidar.staresBtn.disabled = !msg.lidar_stares_button.enabled;
      ui.lidar.staresBtn.title = msg.lidar_stares_button.tooltip || "";
    }
    if (msg.lidar_open_scans && msg.lidar_open_scans.open) openLidarScansModal(msg.lidar_open_scans);
    if (msg.stare_ready && ui.onStareReady) ui.onStareReady(msg.stare_ready);
    if (msg.vad_data) { if (!ui.vadDlg) openVadModal(); if (ui.updateVad) ui.updateVad(msg.vad_data); }
    if (msg.studio_state && window.StormStudio) window.StormStudio.onState(msg.studio_state);
    if (msg.provider_drawer_state) updateProviderDrawerUI(msg.provider_drawer_state);
    if (msg.hazard_text && msg.hazard_text.title) Shell.dialog.message(msg.hazard_text.title, msg.hazard_text.text || "");
    if (msg.archive_asos) {
      state.surfaceAsos = !!msg.archive_asos.on;
      if (ui.surface) {
        ui.surface.asosB.classList.toggle("active", state.surfaceAsos);
        ui.surface.boxLink.hidden = !state.surfaceAsos;
        if (msg.archive_asos.status) ui.surface.st.textContent = msg.archive_asos.status;
      }
      syncActiveLayers();
    }
    if (msg.damage_paths_state) {
      state.hazards.damagePaths = !!msg.damage_paths_state.on;
      if (ui.hazards) ui.hazards.dmgB.classList.toggle("active", !!msg.damage_paths_state.on);
    }
    if (msg.case_warning) Shell.dialog.error(msg.case_warning.title, msg.case_warning.text);
    if (msg.case_export_progress) {
      var p = msg.case_export_progress;
      if (p.finished) {
        Shell.dialog.progressDone("case_export");
        if (p.outcome === "failed") Shell.dialog.error("Export Case Package", p.text);
      } else {
        Shell.dialog.progress("case_export", {
          title: "Export Case Package",
          text: p.label,
          fraction: p.total ? (p.done / p.total) : null,
          cancel: "case_export_cancel"
        });
      }
    }
  });
})();
