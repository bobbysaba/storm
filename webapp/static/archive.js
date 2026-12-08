// ARCHIVE browser UI: connects ArchiveRuntime over Hub SSE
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
    var navigation = [
      ["skip_start", "−1m", "−10", "Back", "Home"],
      ["step_back", "−10", "−1", "Back", "Left / [ / A"],
      ["step_forward", "+10", "+1", "Forward", "Right / ] / D"],
      ["skip_end", "+1m", "+10", "Forward", "End"]
    ];
    ui.navigation = navigation.map(function (spec) {
      return btn(spec[1], "", function () { cmd("archive", { action: spec[0] }); });
    });
    var playB = ui.playBtn = btn("▶", "", function () { cmd("archive", { action: "play" }); });
    playB.title = "Play / Pause (Space)";
    playB.setAttribute("aria-label", playB.title);
    ui.updateStepLabels = function (precise) {
      navigation.forEach(function (spec, i) {
        var label = spec[precise ? 2 : 1], control = ui.navigation[i];
        control.textContent = label;
        var amount = label.endsWith("m") ? "1 minute" : label.slice(1) + (label === "−1" || label === "+1" ? " second" : " seconds");
        control.title = spec[3] + " " + amount + " (" + spec[4] + ")";
        control.setAttribute("aria-label", control.title);
      });
    };
    ui.updateStepLabels(false);
    var scanP = btn("|◀", "", function () { cmd("archive", { action: "scan_prev" }); }); scanP.title = "Previous radar scan";
    var scanN = btn("▶|", "", function () { cmd("archive", { action: "scan_next" }); }); scanN.title = "Next radar scan";

    scanP.setAttribute("aria-label", scanP.title);
    scanN.setAttribute("aria-label", scanN.title);
    ui.scanButtons = [scanP, scanN];
    var strip = ui.strip = el("canvas");
    strip.id = "ar-timeline";
    strip.height = 34;

    var speedB = ui.speedSelect = Shell.speedPicker("Archive playback speed", function (index) {
      cmd("archive", { action: "speed", value: index }).catch(function () {});
    });

    var precB = ui.precBtn = btn("1s", "st-toggle", function () {
      var cur = !!(state.clock && state.clock.precise);
      cmd("archive", { action: "precision", value: !cur });
    });
    precB.title = "1-second precision step mode";

    var clockEl = ui.clockEl = el("div");
    clockEl.id = "ar-clock";
    clockEl.textContent = "--:--:--Z";

    var jump = btn("JUMP", "", openJumpDialog);
    jump.title = "Jump to a specific UTC time";
    top.append(ui.navigation[0], ui.navigation[1], playB, ui.navigation[2], ui.navigation[3],
      scanP, scanN, speedB, precB, jump, clockEl);

    var actions = el("div", "ar-actions");
    var openBtn = el("button", "st-btn", "CASE…"); openBtn.style.height = "20px"; openBtn.style.fontSize = "10px";
    openBtn.addEventListener("click", openCasePackage);
    var expBtn = el("button", "st-btn", "EXPORT…"); expBtn.style.height = "20px"; expBtn.style.fontSize = "10px";
    expBtn.addEventListener("click", exportCasePackage);
    var dayBtn = el("button", "st-btn", "CHANGE DAY"); dayBtn.style.height = "20px"; dayBtn.style.fontSize = "10px";
    dayBtn.addEventListener("click", function () { Shell.run("change_day"); });
    actions.append(openBtn, expBtn, dayBtn);

    bar.append(strip, top, actions);
    document.body.appendChild(bar);

    function secAt(e) {
      var c = state.clock, r = strip.getBoundingClientRect();
      if (!c || !c.span) return null;
      var f = Math.max(0, Math.min(1, (e.clientX - r.left - 6) / Math.max(1, r.width - 12)));
      return Math.round((f * (c.span[1] - c.span[0])) / 1000);
    }
    function preview(e) {
      var sec = secAt(e);
      ui.previewTime = sec == null ? null : state.clock.span[0] + sec * 1000;
      drawClock();
      drawTimeline();
    }
    strip.addEventListener("pointerdown", function (e) {
      if (e.button !== 0 || !state.clock || !state.clock.span) return;
      strip.setPointerCapture(e.pointerId);
      preview(e);
    });
    strip.addEventListener("pointermove", function (e) {
      if (strip.hasPointerCapture(e.pointerId)) preview(e);
    });
    strip.addEventListener("pointerup", function (e) {
      if (!strip.hasPointerCapture(e.pointerId)) return;
      var sec = secAt(e);
      if (sec != null) cmd("archive", { action: "scrub", seconds: sec }).catch(function () {});
    });
    strip.addEventListener("lostpointercapture", function () {
      ui.previewTime = null;
      drawClock();
      drawTimeline();
    });
    if (window.ResizeObserver) new ResizeObserver(drawTimeline).observe(strip);
    else window.addEventListener("resize", drawTimeline);
  }

  function openJumpDialog() {
    var clock = state.clock;
    if (!clock || !clock.span) return;
    function utcInput(ms) { return new Date(ms).toISOString().slice(0, 19); }
    var dialog = el("dialog", "st-dialog");
    var heading = el("h2", "", "Jump to Time");
    heading.id = "ar-jump-title";
    dialog.setAttribute("aria-labelledby", heading.id);
    var form = el("form"), label = el("label", "st-row", "Date and time (UTC)");
    var input = el("input", "st-input");
    input.type = "datetime-local";
    input.required = true;
    input.step = "1";
    input.min = utcInput(clock.span[0]);
    input.max = utcInput(Math.max(clock.span[0], clock.span[1] - 1000));
    input.value = utcInput(clock.time);
    label.appendChild(input);
    var actions = el("div", "st-actions");
    var submit = el("button", "primary", "Jump");
    submit.type = "submit";
    actions.append(btn("Cancel", "", function () { dialog.close(); }), submit);
    form.append(label, actions);
    form.addEventListener("submit", function (event) {
      event.preventDefault();
      dialog.close();
      cmd("archive", { action: "jump", iso: input.value + "Z" }).catch(function (error) {
        Shell.dialog.error("Jump to Time", error.message);
      });
    });
    dialog.append(heading, form);
    dialog.addEventListener("close", function () { dialog.remove(); });
    document.body.appendChild(dialog);
    dialog.showModal();
  }

  function drawClock() {
    var c = state.clock;
    var dt = new Date(ui.previewTime == null ? c.time : ui.previewTime);
    var iso = dt.toISOString();
    var zones = (c.zones || arc.zones || []).filter(function (zone) { return zone.id !== "UTC"; });
    var local = zones.map(function (zone) {
      var options = { hour: "2-digit", minute: "2-digit", hourCycle: "h23", timeZoneName: "short" };
      if (zone.id !== "LOCAL") options.timeZone = zone.id;
      return dt.toLocaleTimeString([], options);
    });
    ui.clockEl.replaceChildren(document.createTextNode(iso.slice(11, 19) + "Z"),
      el("small", "", [iso.slice(0, 10)].concat(local).join(" · ")));
  }

  function renderClock(c) {
    state.clock = c;
    window.StormTimeseries.setClock(c.time);
    if (ui.drawStare) ui.drawStare();
    if (ui.followLidarScan) ui.followLidarScan();
    if (!ui.bar) return;
    ui.playBtn.textContent = c.playing ? "❚❚" : "▶";
    ui.playBtn.classList.toggle("on", !!c.playing);
    Shell.setSpeedOptions(ui.speedSelect, c.speeds, c.speedIndex);
    ui.speedSelect.hidden = !!c.precise;
    ui.precBtn.classList.toggle("active", !!c.precise);
    ui.precBtn.setAttribute("aria-pressed", String(!!c.precise));
    ui.scanButtons.forEach(function (control) { control.disabled = !(c.scans && c.scans.length); });
    ui.updateStepLabels(c.precise);
    drawClock();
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
    var curX = xOf(ui.previewTime == null ? c.time : ui.previewTime);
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

  // --- RADAR drawer -------------------------------------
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

      var vadBtn = btn("VAD", "st-btn", Shell.openVad);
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
      var staresBtn = btn("STARES", "", openLidarStares); staresBtn.disabled = true;
      var windsBtn = btn("WINDS", "", Shell.openVad);
      r.append(locBtn, warn, scansBtn, staresBtn, windsBtn);
      panel.appendChild(r);
      ui.lidar = { locBtn: locBtn, warn: warn, scansBtn: scansBtn, staresBtn: staresBtn, windsBtn: windsBtn };
      if (arc.lidar) updateLidarUI(arc.lidar);
      updateLidarStaresButton();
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

  function plotTools(dialog, header, canvas, filename, readView, restoreView) {
    var row = el("div", "st-row");
    var past = [], future = [], lastWheel = 0;
    var back = btn("Back", "", function () { step(past, future); });
    var forward = btn("Forward", "", function () { step(future, past); });
    back.setAttribute("aria-label", "Previous plot view");
    forward.setAttribute("aria-label", "Next plot view");
    var save = btn("Save PNG", "", function () {
      canvas.toBlob(function (blob) {
        if (!blob) return;
        var url = URL.createObjectURL(blob), link = el("a");
        link.href = url;
        link.download = filename;
        link.click();
        setTimeout(function () { URL.revokeObjectURL(url); }, 1000);
      }, "image/png");
    });
    row.append(back, forward, save);
    function refresh() {
      back.disabled = !past.length;
      forward.disabled = !future.length;
    }
    function step(from, to) {
      to.push(readView());
      restoreView(from.pop());
      lastWheel = 0;
      refresh();
    }
    function remember(previous, wheel) {
      if (JSON.stringify(previous) === JSON.stringify(readView())) return;
      var now = performance.now();
      if (!wheel || !lastWheel || now - lastWheel > 200) {
        past.push(previous);
        if (past.length > 50) past.shift();
      }
      lastWheel = wheel ? now : 0;
      future.length = 0;
      refresh();
    }
    refresh();
    var grab;
    header.addEventListener("pointerdown", function (event) {
      if (event.button !== 0 || event.target.closest("button")) return;
      var bounds = dialog.getBoundingClientRect();
      grab = { x: event.clientX - bounds.left, y: event.clientY - bounds.top };
      header.setPointerCapture(event.pointerId);
    });
    header.addEventListener("pointermove", function (event) {
      if (!grab || !header.hasPointerCapture(event.pointerId)) return;
      var bounds = dialog.getBoundingClientRect();
      var left = Math.max(0, Math.min(window.innerWidth - bounds.width, event.clientX - grab.x));
      var top = Math.max(0, Math.min(window.innerHeight - header.offsetHeight, event.clientY - grab.y));
      dialog.style.inset = top + "px auto auto " + left + "px";
      dialog.style.margin = "0";
    });
    header.addEventListener("lostpointercapture", function () { grab = null; });
    return { row: row, remember: remember, clear: function () {
      past.length = future.length = lastWheel = 0;
      refresh();
    } };
  }

  var scanWindow, scanOpenId = 0;
  async function openLidarScansModal(initial) {
    var openId = ++scanOpenId;
    var info = initial && initial.open ? initial : await cmd("lidar", { action: "scans" }).catch(function () {});
    if (openId !== scanOpenId) return;
    if (!info || !info.open || !info.scans.length) {
      Shell.status.message("Pick a lidar with PPI scans on the map first");
      return;
    }
    if (scanWindow) scanWindow.close();
    var dlg = scanWindow = el("dialog", "st-dialog wide st-lidar-plot st-ppi");
    var title = el("h2", "", info.place), header = el("header", "st-profile-header");
    title.id = "st-scans-title";
    dlg.setAttribute("aria-labelledby", title.id);
    header.append(title, btn("Close", "", function () { dlg.close(); }));
    var sub = el("p", "st-muted", info.heading || "");
    var bar = el("div", "st-row st-ppi-controls");
    var prevB = btn("◀", "", function () { pickScan(index - 1); });
    prevB.setAttribute("aria-label", "Previous lidar sweep");
    var sel = el("select", "st-select");
    sel.setAttribute("aria-label", "Lidar sweep");
    info.scans.forEach(function (scan, i) { sel.add(new Option(scan.label, i)); });
    var nextB = btn("▶", "", function () { pickScan(index + 1); });
    nextB.setAttribute("aria-label", "Next lidar sweep");
    var fldSel = el("select", "st-select");
    fldSel.setAttribute("aria-label", "Lidar field");
    var follow = el("input"), draw = el("input");
    follow.type = draw.type = "checkbox";
    follow.checked = true;
    draw.checked = !!info.drawOnMap;
    var followLabel = el("label", "st-check"), drawLabel = el("label", "st-check");
    followLabel.append(follow, "Follow archive clock");
    drawLabel.append(draw, "Draw on map");
    var scanPicker = el("div", "st-ppi-picker");
    scanPicker.append(prevB, sel, nextB);
    bar.append(scanPicker, followLabel, drawLabel);

    var controls = el("div", "st-row st-ppi-controls");
    var intSl = el("input", "st-slider");
    intSl.type = "range"; intSl.min = 0; intSl.max = 60;
    intSl.value = info.minIntensity != null ? Math.round((info.minIntensity - 1) * 1000) : 0;
    var intLabel = el("label", "st-ppi-field", "Min intensity");
    var intValue = el("span", "st-muted");
    intLabel.append(intSl, intValue);
    function minIntensity() { return +intSl.value ? 1 + intSl.value / 1000 : null; }
    function labelIntensity() {
      var value = minIntensity();
      intValue.textContent = value == null ? "All" : value.toFixed(3);
    }
    labelIntensity();

    var low = el("input", "st-input"), high = el("input", "st-input");
    low.type = high.type = "number"; low.step = high.step = "any";
    low.setAttribute("aria-label", "Color min");
    high.setAttribute("aria-label", "Color max");
    var colorMin = el("label", "st-ppi-field", "Color min"), colorMax = el("label", "st-ppi-field", "Color max");
    colorMin.append(low); colorMax.append(high);
    controls.append(fldSel, intLabel, colorMin, colorMax, btn("Auto colors", "", function () {
      limits = null;
      paint();
    }));

    var wrap = el("div", "st-canvas-wrap"), cv = el("canvas");
    // logical size W×H; the backing store is scaled for sharp lines on HiDPI screens
    var W = 760, H = 480, dpr = window.devicePixelRatio || 1;
    cv.width = W * dpr; cv.height = H * dpr;
    cv.setAttribute("aria-label", "Lidar sweep");
    var selection = el("div", "st-stare-selection");
    selection.hidden = true;
    wrap.append(cv, selection);
    var readout = el("output", "st-stare-readout");
    var hint = "Move cursor over sweep for gate readout";
    readout.textContent = hint;
    function readView() { return [cx, cy, pixels]; }
    var tools = plotTools(dlg, header, cv, "lidar-ppi.png", readView, function (view) {
      [cx, cy, pixels] = view;
      paint();
    });
    var panButton = btn("Pan", "", function () { setMode(false); });
    var boxButton = btn("Box zoom", "", function () { setMode(true); });
    var gestureHint = el("span", "st-muted st-ppi-gesture");
    gestureHint.id = "st-ppi-gesture";
    cv.setAttribute("aria-describedby", gestureHint.id);
    var boxZoom = false;
    function setMode(box) {
      boxZoom = box;
      wrap.classList.toggle("st-ppi-pan", !box);
      panButton.setAttribute("aria-pressed", String(!box));
      boxButton.setAttribute("aria-pressed", String(box));
      gestureHint.textContent = (box ? "Drag a box to zoom" : "Drag to pan")
        + " · Scroll to zoom · Double-click to reset";
    }
    setMode(false);
    tools.row.classList.add("st-ppi-controls");
    tools.row.prepend(panButton, boxButton, btn("Reset view", "", resetView));
    tools.row.append(gestureHint);
    dlg.append(header);
    if (info.heading) dlg.append(sub);
    dlg.append(bar, controls, tools.row, wrap, readout);

    var index = -1, requestId = 0, intensityTimer;
    var field = info.field || "velocity", sweep, limits, drag, paintFrame;
    var plotTop = 36;
    var plotCenter = { x: W / 2, y: (H + plotTop) / 2 };
    var cx = plotCenter.x, cy = plotCenter.y, pixels;
    function homeScale() { return (H - plotTop - 36) / (2 * sweep.radius); }
    function queuePaint() {
      if (paintFrame) return;
      paintFrame = requestAnimationFrame(function () {
        paintFrame = null;
        paint();
      });
    }
    function resetView() {
      if (!sweep) return;
      var previous = readView();
      cx = plotCenter.x; cy = plotCenter.y; pixels = homeScale();
      tools.remember(previous);
      paint();
    }
    function loadSweep(next) {
      index = next;
      sel.value = String(next);
      prevB.disabled = next === 0;
      nextB.disabled = next === info.scans.length - 1;
      var sequence = ++requestId;
      cmd("lidar", { action: "sweep", index: info.scans[next].index, field: field,
        min_intensity: minIntensity() }).then(function (payload) {
        if (sequence !== requestId || scanWindow !== dlg || !dlg.open) return;
        if (!payload) {
          sweep = null;
          paint();
          readout.textContent = "No sweep data";
          return;
        }
        if (field !== payload.field) limits = null;
        field = payload.field;
        fldSel.replaceChildren(...payload.fields.map(function (name) { return new Option(name, name); }));
        fldSel.value = field;
        sweep = decodeSweep(payload);
        if (pixels == null) pixels = homeScale();
        readout.textContent = hint;
        paint();
      }).catch(function () {});
    }
    function pickScan(next) {
      if (next < 0 || next >= info.scans.length || next === index) return;
      follow.checked = false;
      loadSweep(next);
    }
    var starts = info.scans.map(function (scan) { return Date.parse(scan.start); });
    function followClock() {
      if (!follow.checked || !state.clock) return;
      var next = 0;
      while (next + 1 < starts.length && starts[next + 1] <= state.clock.time) next++;
      if (next !== index) loadSweep(next);
    }

    function decodeSweep(payload) {
      var ranges = decodeF32(payload.rangeB64), az = decodeF32(payload.azB64), el = decodeF32(payload.elB64);
      var dx = decodeF32(payload.dxB64), dy = decodeF32(payload.dyB64), values = decodeF32(payload.valB64);
      var x = new Float32Array(values.length), y = new Float32Array(values.length), radius = 0.5;
      for (var ray = 0; ray < payload.nRays; ray++) {
        var angle = az[ray] * Math.PI / 180, tilt = el[ray] * Math.PI / 180;
        var east = Math.sin(angle) * Math.cos(tilt), north = Math.cos(angle) * Math.cos(tilt);
        for (var gate = 0; gate < payload.nGates; gate++) {
          var flat = ray * payload.nGates + gate;
          var km = ranges[payload.rangePerRay ? flat : gate] / 1000;
          x[flat] = dx[ray] + km * east;
          y[flat] = dy[ray] + km * north;
          var distance = Math.hypot(x[flat], y[flat]);
          if (Number.isFinite(distance)) radius = Math.max(radius, distance);
        }
      }
      var unwrapped = Array.from(az), edges = new Float64Array(payload.nRays + 1);
      for (var u = 1; u < unwrapped.length; u++) {
        unwrapped[u] = unwrapped[u - 1] + ((unwrapped[u] - unwrapped[u - 1] + 540) % 360 - 180);
      }
      var first = unwrapped.length > 1 ? unwrapped[1] - unwrapped[0] : 1;
      var last = unwrapped.length > 1 ? unwrapped[unwrapped.length - 1] - unwrapped[unwrapped.length - 2] : 1;
      edges[0] = unwrapped[0] - first / 2;
      for (var e = 1; e < payload.nRays; e++) edges[e] = (unwrapped[e - 1] + unwrapped[e]) / 2;
      edges[payload.nRays] = unwrapped[payload.nRays - 1] + last / 2;
      return { payload: payload, ranges: ranges, az: az, el: el, edges: edges, dx: dx, dy: dy,
        lat: decodeF32(payload.latB64), lon: decodeF32(payload.lonB64),
        intensity: decodeF32(payload.intensityB64), values: values, x: x, y: y, radius: radius };
    }
    function paint() {
      var ctx = cv.getContext("2d"), width = W, height = H;
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.fillStyle = "#0f0f1a";
      ctx.fillRect(0, 0, width, height);
      if (!sweep) return;
      var payload = sweep.payload;
      var colors = limits || [payload.vmin, payload.vmax], span = colors[1] - colors[0] || 1;
      low.value = colors[0]; high.value = colors[1];
      var palette = payload.colors;
      // each gate a wedge as wide as the azimuth step and as deep as the gate, batched by color
      var paths = palette.map(function () { return new Path2D(); });
      var gates = payload.nGates, edge = new Float64Array(gates + 1);
      for (var ray = 0; ray < payload.nRays; ray++) {
        var r = payload.rangePerRay ? sweep.ranges.subarray(ray * gates, (ray + 1) * gates) : sweep.ranges;
        var step = gates > 1 ? r[1] - r[0] : 30;
        edge[0] = Math.max(0, r[0] - step / 2);
        for (var g = 1; g < gates; g++) edge[g] = (r[g - 1] + r[g]) / 2;
        edge[gates] = r[gates - 1] + (gates > 1 ? r[gates - 1] - r[gates - 2] : step) / 2;
        var a0 = sweep.edges[ray] * Math.PI / 180, a1 = sweep.edges[ray + 1] * Math.PI / 180;
        var flat = Math.cos(sweep.el[ray] * Math.PI / 180) * pixels / 1000;
        var s0 = Math.sin(a0) * flat, c0 = Math.cos(a0) * flat, s1 = Math.sin(a1) * flat, c1 = Math.cos(a1) * flat;
        var ox = cx + sweep.dx[ray] * pixels, oy = cy - sweep.dy[ray] * pixels;
        for (var gate = 0; gate < gates; gate++) {
          var value = sweep.values[ray * gates + gate];
          if (!Number.isFinite(value)) continue;
          var near = edge[gate], far = edge[gate + 1];
          var path = paths[Math.round(255 * Math.max(0, Math.min(1, (value - colors[0]) / span)))];
          path.moveTo(ox + s0 * near, oy - c0 * near);
          path.lineTo(ox + s0 * far, oy - c0 * far);
          path.lineTo(ox + s1 * far, oy - c1 * far);
          path.lineTo(ox + s1 * near, oy - c1 * near);
          path.closePath();
        }
      }
      ctx.lineWidth = 0.6;  // closes the anti-aliasing seams between neighbouring wedges
      paths.forEach(function (path, i) {
        ctx.fillStyle = ctx.strokeStyle = palette[i];
        ctx.fill(path);
        ctx.stroke(path);
      });
      ctx.lineWidth = 1;
      ctx.strokeStyle = "#9898b2";
      ctx.fillStyle = "#bdbdd2";
      ctx.font = "10px monospace";
      var step = [0.5, 1, 2, 5, 10].find(function (km) { return sweep.radius / km <= 6; }) || 20;
      for (var km = step; km <= sweep.radius + 1e-6; km += step) {
        ctx.beginPath(); ctx.arc(cx, cy, km * pixels, 0, 2 * Math.PI); ctx.stroke();
        ctx.fillText(km + " km", cx + 4, cy - km * pixels + 10);
      }
      ctx.fillStyle = "#0f0f1a"; ctx.fillRect(0, 0, width, plotTop);
      ctx.fillStyle = "#e8eaf0"; ctx.font = "12px sans-serif";
      ctx.fillText(payload.describe + " · " + field + (payload.units ? " (" + payload.units + ")" : ""),
        10, 21, width - 174);
      var gradient = ctx.createLinearGradient(width - 150, 0, width - 12, 0);
      for (var stop = 0; stop <= 8; stop++) gradient.addColorStop(stop / 8, palette[Math.round(stop * 255 / 8)]);
      ctx.fillStyle = gradient; ctx.fillRect(width - 150, 9, 138, 6);
      ctx.fillStyle = "#e8eaf0";
      ctx.fillText(Number(colors[0].toPrecision(4)), width - 150, 29);
      ctx.textAlign = "right";
      ctx.fillText(Number(colors[1].toPrecision(4)), width - 12, 29);
      ctx.textAlign = "left";
    }
    function cursor(event) {
      var bounds = cv.getBoundingClientRect();
      return { x: (event.clientX - bounds.left) * W / bounds.width,
        y: (event.clientY - bounds.top) * H / bounds.height };
    }
    function showGate(point) {
      var x = (point.x - cx) / pixels, y = (cy - point.y) / pixels;
      var best = -1, distance = Infinity;
      for (var i = 0; i < sweep.x.length; i++) {
        var dx = x - sweep.x[i], dy = y - sweep.y[i], squared = dx * dx + dy * dy;
        if (squared < distance) { best = i; distance = squared; }
      }
      if (best < 0 || distance > Math.max(0.0025, (Math.hypot(x, y) * 0.03) ** 2)) {
        readout.textContent = hint;
        return;
      }
      var payload = sweep.payload, ray = Math.floor(best / payload.nGates);
      var range = sweep.ranges[payload.rangePerRay ? best : best % payload.nGates];
      var height = range * Math.sin(sweep.el[ray] * Math.PI / 180);
      var value = sweep.values[best], intensity = sweep.intensity[best];
      var azimuth = (sweep.az[ray] % 360 + 360) % 360;
      var text = "Range " + (range / 1000).toFixed(2) + " km · Az " + azimuth.toFixed(1)
        + "° · Height " + height.toFixed(0) + " m";
      if (Number.isFinite(sweep.lat[ray]) && Number.isFinite(sweep.lon[ray])) {
        text += " · " + sweep.lat[ray].toFixed(4) + ", " + sweep.lon[ray].toFixed(4);
      }
      text += " · " + (Number.isFinite(value) ? field + " " + value.toFixed(2) + " " + payload.units : "Masked");
      if (Number.isFinite(intensity)) text += " · Intensity " + intensity.toFixed(4);
      readout.textContent = text;
    }

    sel.addEventListener("change", function () { pickScan(+sel.value); });
    follow.addEventListener("change", followClock);
    fldSel.addEventListener("change", function () {
      field = fldSel.value;
      limits = null;
      cmd("lidar", { action: "field", value: field }).catch(function () {});
      loadSweep(index);
    });
    intSl.addEventListener("input", function () {
      labelIntensity();
      clearTimeout(intensityTimer);
      intensityTimer = setTimeout(function () {
        cmd("lidar", { action: "min_intensity", value: minIntensity() }).catch(function () {});
        loadSweep(index);
      }, 150);
    });
    draw.addEventListener("change", function () {
      cmd("lidar", { action: "draw_map", value: draw.checked }).catch(function () {});
    });
    [low, high].forEach(function (input) {
      input.addEventListener("change", function () {
        if (Number.isFinite(low.valueAsNumber) && high.valueAsNumber > low.valueAsNumber) {
          limits = [low.valueAsNumber, high.valueAsNumber];
        }
        paint();
      });
    });
    function inPlot(point) {
      return point.x >= 0 && point.x <= W && point.y >= plotTop && point.y <= H;
    }
    function zoomFrom(from, to, factor) {
      var home = homeScale();
      var next = Math.max(Math.min(pixels, home / 4), Math.min(Math.max(pixels, home * 64), pixels * factor));
      cx = to.x + (cx - from.x) * next / pixels;
      cy = to.y + (cy - from.y) * next / pixels;
      pixels = next;
    }
    function dragBox(point) {
      var x = Math.max(0, Math.min(W, point.x));
      var y = Math.max(plotTop, Math.min(H, point.y));
      return { x: Math.min(drag.point.x, x), y: Math.min(drag.point.y, y),
        width: Math.abs(drag.point.x - x), height: Math.abs(drag.point.y - y) };
    }
    cv.addEventListener("wheel", function (event) {
      if (!sweep) return;
      var at = cursor(event);
      if (drag || !inPlot(at) || !event.deltaY) return;
      event.preventDefault();
      var previous = readView();
      var delta = event.deltaY * (event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? H : 1);
      zoomFrom(at, at, Math.exp(-Math.max(-100, Math.min(100, delta)) * Math.log(1.25) / 100));
      tools.remember(previous, true);
      queuePaint();
      showGate(at);
    }, { passive: false });
    cv.addEventListener("pointerdown", function (event) {
      if (!sweep || drag || event.button !== 0) return;
      var point = cursor(event);
      if (!inPlot(point)) return;
      drag = { point: point, view: readView(), box: boxZoom };
      wrap.classList.add("st-ppi-dragging");
      cv.setPointerCapture(event.pointerId);
    });
    cv.addEventListener("pointermove", function (event) {
      if (!sweep) return;
      var at = cursor(event);
      if (drag && cv.hasPointerCapture(event.pointerId)) {
        if (drag.box) {
          var box = dragBox(at);
          selection.style.left = 100 * box.x / W + "%";
          selection.style.top = 100 * box.y / H + "%";
          selection.style.width = 100 * box.width / W + "%";
          selection.style.height = 100 * box.height / H + "%";
          selection.hidden = false;
        } else {
          cx = drag.view[0] + at.x - drag.point.x;
          cy = drag.view[1] + at.y - drag.point.y;
          queuePaint();
        }
        return;
      }
      if (inPlot(at)) showGate(at);
      else readout.textContent = hint;
    });
    cv.addEventListener("pointerup", function (event) {
      if (!drag || !cv.hasPointerCapture(event.pointerId)) return;
      var at = cursor(event);
      if (drag.box && sweep) {
        var box = dragBox(at), bounds = cv.getBoundingClientRect();
        if (box.width * bounds.width / W >= 5 && box.height * bounds.height / H >= 5) {
          zoomFrom({ x: box.x + box.width / 2, y: box.y + box.height / 2 }, plotCenter,
            Math.min(W / box.width, (H - plotTop) / box.height));
          queuePaint();
        }
      }
      tools.remember(drag.view);
      drag = null;
      if (sweep && inPlot(at)) showGate(at);
      else readout.textContent = hint;
    });
    cv.addEventListener("lostpointercapture", function () {
      if (drag) {
        [cx, cy, pixels] = drag.view;
        queuePaint();
      }
      drag = null;
      selection.hidden = true;
      wrap.classList.remove("st-ppi-dragging");
    });
    cv.addEventListener("pointerleave", function () { readout.textContent = hint; });
    cv.addEventListener("dblclick", function (event) {
      if (inPlot(cursor(event))) resetView();
    });
    dlg.addEventListener("close", function () {
      clearTimeout(intensityTimer);
      cancelAnimationFrame(paintFrame);
      if (scanWindow === dlg) {
        scanWindow = null;
        ui.followLidarScan = null;
      }
      dlg.remove();
    });
    document.body.appendChild(dlg);
    dlg.show();
    ui.followLidarScan = followClock;
    followClock();
    if (index < 0) loadSweep(info.index || 0);
  }

  var stareWindow;
  async function openLidarStares() {
    if (stareWindow) {
      stareWindow.querySelector("button").focus();
      return;
    }
    var info = await cmd("lidar", { action: "stares_info" }).catch(function () { return null; });
    if (!info || !info.available || !info.lidars.length) {
      Shell.status.message("No lidar stares for this date");
      return;
    }
    if (stareWindow) return;

    var dlg = stareWindow = el("dialog", "st-dialog wide st-lidar-plot");
    var title = el("h2", "", "Doppler Lidar Vertical Stares");
    title.id = "st-stares-title";
    dlg.setAttribute("aria-labelledby", title.id);
    var header = el("header", "st-profile-header");
    header.append(title, btn("Close", "", function () { dlg.close(); }));
    var bar = el("div", "st-row");
    var instSel = el("select", "st-select");
    instSel.setAttribute("aria-label", "Lidar instrument");
    info.lidars.forEach(function (lidar) {
      var option = el("option", "", lidar.label);
      option.value = lidar.id;
      instSel.appendChild(option);
    });
    if (info.lidars.some(function (lidar) { return lidar.id === info.picked; })) instSel.value = info.picked;
    var fldSel = el("select", "st-select");
    fldSel.setAttribute("aria-label", "Stare field");
    fldSel.hidden = true;   // the fields come with the first data
    var intensity = el("label", "st-ppi-field", "Min intensity");
    var intSl = el("input", "st-slider");
    intSl.type = "range";
    intSl.min = 0;
    intSl.max = 60;
    intSl.value = 10;
    var intLbl = el("span", "st-muted", "1.010");
    intensity.append(intSl, intLbl);
    var pan = btn("Pan", "", function () {
      panning = !panning;
      pan.setAttribute("aria-pressed", String(panning));
      cv.style.cursor = panning ? "grab" : "crosshair";
    });
    pan.setAttribute("aria-pressed", "false");
    var resetView = btn("Reset view", "", function () {
      changeView(null, null);
    });
    bar.append(instSel, fldSel, intensity, pan, resetView);

    var colors = el("div", "st-row");
    function colorInput(label) {
      var wrapper = el("label", "st-ppi-field", label), input = el("input", "st-input");
      input.type = "number";
      input.step = "any";
      wrapper.appendChild(input);
      colors.appendChild(wrapper);
      return input;
    }
    var minColor = colorInput("Color min"), maxColor = colorInput("Color max");
    var resetColors = btn("Auto colors", "", function () {
      colorRange = null;
      draw();
    });
    var legend = el("span", "st-muted");
    colors.append(resetColors, legend);

    var wrap = el("div", "st-canvas-wrap");
    wrap.hidden = true;   // no empty plot while loading or when there are no rays
    var cv = el("canvas");
    cv.width = 760;
    cv.height = 380;
    cv.setAttribute("aria-label", "Lidar vertical stare. Wheel or drag to zoom.");
    var marker = el("span", "st-stare-marker");
    marker.hidden = true;
    var selection = el("span", "st-stare-selection");
    selection.hidden = true;
    wrap.append(cv, marker, selection);
    var status = el("div", "st-muted", "Loading…");
    status.setAttribute("role", "status");
    var readout = el("output", "st-stare-readout");
    function readView() { return [view || null, heightView || null]; }
    function restoreView(next) {
      heightView = next[1];
      draw();
      requestView(next[0]);
    }
    function changeView(time, height, wheel) {
      var previous = readView();
      heightView = height;
      requestView(time, wheel);
      tools.remember(previous, wheel);
      draw();
    }
    var tools = plotTools(dlg, header, cv, "lidar-stare.png", readView, restoreView);
    dlg.append(header, bar, colors, tools.row, status, wrap, readout);

    var data, heights, means, view, heightView, colorRange, drag, wheelTimer;
    var requestId = 0, panning = false;
    var left = 48, right = 748, top = 22, bottom = 346;
    var low, high, heightExtent;

    function utc(sec) { return new Date(sec * 1000).toISOString().slice(11, 19) + "Z"; }
    function xAt(sec) { return left + (sec - data.view[0]) / (data.view[1] - data.view[0]) * (right - left); }
    function yAt(height) { return bottom - (height - low) / (high - low) * (bottom - top); }
    function drawMarker() {
      var x = data && state.clock ? xAt(state.clock.time / 1000) : NaN;
      marker.hidden = !Number.isFinite(x) || x < left || x > right;
      if (!marker.hidden) marker.style.left = (100 * x / cv.width) + "%";
    }
    function draw() {
      if (!data) return;
      var ctx = cv.getContext("2d");
      var limits = colorRange || [data.vmin, data.vmax];
      minColor.value = limits[0];
      maxColor.value = limits[1];
      legend.textContent = data.field + (data.units ? " (" + data.units + ")" : "");
      var diverging = data.field === "velocity";
      legend.style.borderBottom = "4px solid transparent";
      legend.style.borderImage = "linear-gradient(90deg, " + [0, 0.5, 1].map(function (t) {
        return "rgb(" + colorRamp(t, diverging).join(",") + ")";
      }).join(", ") + ") 1";

      var halfGate = heights.length > 1 ? (heights[1] - heights[0]) / 2 : 15;
      heightExtent = [Math.max(0, heights[0] - halfGate), heights[heights.length - 1] + halfGate];
      low = (heightView || heightExtent)[0];
      high = (heightView || heightExtent)[1];
      ctx.fillStyle = "#0f0f1a";
      ctx.fillRect(0, 0, cv.width, cv.height);
      ctx.save();
      ctx.beginPath();
      ctx.rect(left, top, right - left, bottom - top);
      ctx.clip();
      var range = limits[1] - limits[0] || 1;
      for (var c = 0; c < data.nCols; c++) {
        var x = xAt(data.t0 + c * data.width);
        var width = xAt(data.t0 + (c + 1) * data.width) - x;
        for (var g = 0; g < heights.length; g++) {
          var value = means[c * heights.length + g];
          if (!Number.isFinite(value)) continue;
          var upper = g + 1 < heights.length ? (heights[g] + heights[g + 1]) / 2 : heightExtent[1];
          var lower = g ? (heights[g] + heights[g - 1]) / 2 : heightExtent[0];
          ctx.fillStyle = "rgb(" + colorRamp((value - limits[0]) / range, diverging).join(",") + ")";
          ctx.fillRect(x, yAt(upper), width + 0.5, yAt(lower) - yAt(upper) + 0.5);
        }
      }
      ctx.fillStyle = "#39D98A";
      data.cloudBase.forEach(function (point) { ctx.fillRect(xAt(point.t), yAt(point.h), 2, 2); });
      ctx.restore();

      ctx.fillStyle = "#C6CEDD";
      ctx.strokeStyle = "#596176";
      ctx.font = "11px monospace";
      ctx.strokeRect(left, top, right - left, bottom - top);
      ctx.fillText("Height (km AGL)", 8, 14);
      for (var i = 0; i <= 4; i++) {
        var fraction = i / 4, height = low + fraction * (high - low);
        ctx.fillText((height / 1000).toFixed(1), 12, yAt(height) + 4);
        var sec = data.view[0] + fraction * (data.view[1] - data.view[0]);
        ctx.textAlign = i === 0 ? "left" : i === 4 ? "right" : "center";
        ctx.fillText(utc(sec), xAt(sec), bottom + 18);
      }
      ctx.textAlign = "left";
      drawMarker();
    }

    async function fetchAndDraw() {
      var id = ++requestId;
      var args = { action: "stare_data", instrument: instSel.value, field: fldSel.value,
        min_intensity: +intSl.value ? 1 + intSl.value / 1000 : null };
      if (view) { args.t0 = view[0]; args.t1 = view[1]; }
      try {
        var result = await cmd("lidar", args);
        if (id !== requestId || !dlg.open) return;
        if (!result) { status.textContent = "Loading stare…"; return; }
        data = result;
        heights = decodeF32(data.heightsB64);
        means = decodeF32(data.meansB64);
        fldSel.replaceChildren();
        data.fields.forEach(function (field) {
          var option = el("option", "", field);
          option.value = field;
          fldSel.appendChild(option);
        });
        fldSel.value = data.field;
        fldSel.hidden = wrap.hidden = false;
        status.textContent = "";
        draw();
      } catch (error) {
        if (id === requestId && dlg.open) status.textContent = error.message;
      }
    }
    function requestView(next, debounce) {
      view = next;
      clearTimeout(wheelTimer);
      requestId++;
      readout.textContent = "";
      if (debounce) wheelTimer = setTimeout(fetchAndDraw, 120);
      else fetchAndDraw();
    }
    function position(event) {
      var rect = cv.getBoundingClientRect();
      return [(event.clientX - rect.left) * cv.width / rect.width,
        (event.clientY - rect.top) * cv.height / rect.height];
    }
    function fractionAt(x) { return Math.max(0, Math.min(1, (x - left) / (right - left))); }
    function heightFractionAt(y) { return Math.max(0, Math.min(1, (bottom - y) / (bottom - top))); }
    function boundedView(start, span, extent) {
      span = Math.min(extent[1] - extent[0], span);
      start = Math.max(extent[0], Math.min(start, extent[1] - span));
      return [start, start + span];
    }
    function zoomAt(fraction, factor, previous, extent, minSpan) {
      var duration = previous[1] - previous[0];
      var span = Math.max(minSpan, duration * factor);
      return boundedView(previous[0] + (duration - span) * fraction, span, extent);
    }

    cv.addEventListener("wheel", function (event) {
      if (!data) return;
      var point = position(event);
      if (point[0] < left || point[0] > right || point[1] < top || point[1] > bottom) return;
      event.preventDefault();
      var factor = event.deltaY < 0 ? 0.8 : 1.25;
      var height = zoomAt(heightFractionAt(point[1]), factor, heightView || [low, high], heightExtent, 30);
      changeView(zoomAt(fractionAt(point[0]), factor, view || data.view, data.span, 2), height, true);
    }, { passive: false });
    cv.addEventListener("pointerdown", function (event) {
      if (!data || event.button !== 0) return;
      var point = position(event);
      if (point[0] < left || point[0] > right || point[1] < top || point[1] > bottom) return;
      drag = { point: point, time: data.view, height: [low, high] };
      cv.setPointerCapture(event.pointerId);
    });
    cv.addEventListener("pointerup", function (event) {
      if (!drag) return;
      var point = position(event);
      var a = fractionAt(drag.point[0]), b = fractionAt(point[0]);
      var c = heightFractionAt(drag.point[1]), d = heightFractionAt(point[1]);
      var start = drag.time[0], span = drag.time[1] - start;
      var base = drag.height[0], depth = drag.height[1] - base;
      var next = view, height = heightView;
      if (panning) {
        next = boundedView(start + (a - b) * span, span, data.span);
        height = boundedView(base + (c - d) * depth, depth, heightExtent);
      } else {
        if (Math.abs(a - b) * (right - left) >= 4) {
          next = boundedView(start + Math.min(a, b) * span, Math.max(2, Math.abs(b - a) * span), data.span);
        }
        if (Math.abs(c - d) * (bottom - top) >= 4) {
          height = boundedView(base + Math.min(c, d) * depth, Math.max(30, Math.abs(d - c) * depth), heightExtent);
        }
      }
      if (next !== view || height !== heightView) changeView(next, height);
    });
    cv.addEventListener("lostpointercapture", function () {
      drag = null;
      selection.hidden = true;
    });
    cv.addEventListener("dblclick", function () { resetView.click(); });
    cv.addEventListener("pointermove", function (event) {
      var point = position(event);
      if (drag && !panning) {
        var x = left + fractionAt(point[0]) * (right - left);
        var y = bottom - heightFractionAt(point[1]) * (bottom - top);
        selection.style.left = 100 * Math.min(drag.point[0], x) / cv.width + "%";
        selection.style.top = 100 * Math.min(drag.point[1], y) / cv.height + "%";
        selection.style.width = 100 * Math.abs(drag.point[0] - x) / cv.width + "%";
        selection.style.height = 100 * Math.abs(drag.point[1] - y) / cv.height + "%";
        selection.hidden = false;
      }
      if (!data || point[0] < left || point[0] >= right || point[1] < top || point[1] > bottom) {
        readout.textContent = "";
        return;
      }
      var sec = data.view[0] + fractionAt(point[0]) * (data.view[1] - data.view[0]);
      var height = low + (bottom - point[1]) / (bottom - top) * (high - low);
      var gate = heights.reduce(function (nearest, value, i) {
        return Math.abs(value - height) < Math.abs(heights[nearest] - height) ? i : nearest;
      }, 0);
      var column = Math.floor((sec - data.t0) / data.width);
      var value = means[column * heights.length + gate];
      readout.textContent = utc(sec) + " · " + Math.round(heights[gate]) + " m AGL · " +
        (Number.isFinite(value) ? value.toFixed(2) + " " + data.units : "No data");
    });
    cv.addEventListener("pointerleave", function () { readout.textContent = ""; });

    [minColor, maxColor].forEach(function (input) {
      input.addEventListener("change", function () {
        var min = minColor.valueAsNumber, max = maxColor.valueAsNumber;
        if (Number.isFinite(min) && Number.isFinite(max) && min < max) colorRange = [min, max];
        draw();
      });
    });
    ui.onStareReady = function (msg) {
      if (msg.instrument !== instSel.value) return;
      if (msg.status === "ready") requestView(view);
      else status.textContent = msg.text || msg.status;
    };
    ui.drawStare = drawMarker;
    instSel.addEventListener("change", function () {
      data = colorRange = heightView = null;
      fldSel.hidden = wrap.hidden = true;
      tools.clear();
      cv.getContext("2d").clearRect(0, 0, cv.width, cv.height);
      drawMarker();
      status.textContent = "Loading stare…";
      requestView(null);
      cmd("lidar", { action: "stare_load", instrument: instSel.value }).catch(function () {});
    });
    fldSel.addEventListener("change", function () { colorRange = null; requestView(view); });
    intSl.addEventListener("input", function () {
      intLbl.textContent = +intSl.value ? (1 + intSl.value / 1000).toFixed(3) : "All";
      requestView(view, true);
    });
    dlg.addEventListener("keydown", function (event) {
      if (event.key === "Escape") { event.stopPropagation(); dlg.close(); }
    });
    dlg.addEventListener("close", function () {
      clearTimeout(wheelTimer);
      ui.onStareReady = ui.drawStare = stareWindow = null;
      dlg.remove();
    });
    document.body.appendChild(dlg);
    dlg.show();
    fetchAndDraw();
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

  var lidarAvailability = null;
  var lidarStaresAvailability = null;

  function updateLidarStaresButton() {
    if (!ui.lidar || !lidarStaresAvailability) return;
    ui.lidar.staresBtn.disabled = !lidarStaresAvailability.enabled;
    ui.lidar.staresBtn.title = lidarStaresAvailability.tooltip || "";
  }

  function updateLidarButton(button) {
    if (!button || !lidarAvailability) return;
    button.disabled = !lidarAvailability.enabled;
    button.title = lidarAvailability.tooltip;
  }

  function updateProviderDrawerUI(p) {
    var box = ui.providers[p.key];
    if (!box) return;
    box.vehB.classList.toggle("active", !!p.vehiclesOn);
    var av = p.availability || {};
    [["lidar", box.lidar], ["sounding", box.sounding], ["uas", box.uas], ["retrievals", box.retrievals]].forEach(function (pair) {
      if (pair[0] in av) {
        pair[1].disabled = av[pair[0]] === false;
        if (pair[0] === "lidar") updateLidarButton(pair[1]);
      }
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

  var DAY_PRODUCTS = Shell.config.spcDayProducts;
  var SPC_BUTTONS = [["outlook", "OUTLOOK"], ["tor", "TOR"], ["wind", "WIND"], ["hail", "HAIL"], ["prob", "PROB"]];

  Shell.drawers.register("hazards", {
    build: function (panel) {
      var r1 = el("div", "st-row");
      var daySel = el("select", "st-select");
      Object.keys(DAY_PRODUCTS).forEach(function (d) {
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
      var list = el("div", "st-vehicle-list");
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
    if (!ui.vehicles) return;
    Shell.renderVehicleRows(ui.vehicles.list, state.vehicles, function (v, actions) {
      actions.append(
        btn(v.following ? "UNFOLLOW" : "FOLLOW", "st-toggle" + (v.following ? " active" : ""), function () {
          cmd("vehicles", { action: "follow", id: v.id, value: !v.following });
        }),
        btn("SERIES", "", function () { openTimeseriesModal(v.id); })
      );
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
    window.StormTimeseries.open(vid, state.vehicles.map(function (vehicle) { return vehicle.id; }));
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
  Shell.captureTime = function () { return state.clock && state.clock.time; };

  Shell.contextActions.radar_site = function (site) { cmd("radar", { action: "site", value: site }); };
  Shell.contextActions.sounding_raob = function (id) { cmd("sounding", { action: "obs", value: { id: id } }); };
  Shell.contextActions.sounding_provider = function () { cmd("sounding", { action: "provider" }); };
  Shell.on("hazards", function (features) { Shell.hazardText(features, state.clock && state.clock.time); });
  Shell.contextActions.hazard_text = function (features) { Shell.hazardText(features, state.clock && state.clock.time); };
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
    Shell.placeBottomControls();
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
    if (msg.archive_status) Shell.status.archive(msg.archive_status);
    if (msg.radar_state) updateRadarUI(msg.radar_state);
    if (msg.sat_state) updateSatUI(msg.sat_state);
    if (msg.hazards_state) updateHazardsUI(msg.hazards_state);
    if (msg.sounding_data) Shell.showSounding(msg.sounding_data);
    if (msg.vehicles_list) { state.vehicles = msg.vehicles_list; renderVehicles(); }
    if (msg.track_state) updateTrackUI(msg.track_state);
    if (msg.trails_state) updateTrailsUI(msg.trails_state);
    if (msg.trails_status && ui.vehicles) ui.vehicles.tStatus.textContent = msg.trails_status;
    if (msg.trails_scale) updateTrailsScale(msg.trails_scale);
    if (msg.lidar_button) {
      lidarAvailability = msg.lidar_button;
      updateLidarButton(Shell.drawers.button("lidar"));
      (arc.providers || []).forEach(function (provider) {
        if (ui.providers[provider.key] && "lidar" in provider.availability) {
          updateLidarButton(ui.providers[provider.key].lidar);
        }
      });
    }
    if (msg.lidar_state) {
      arc.lidar = msg.lidar_state;
      updateLidarUI(arc.lidar);
    }
    if (msg.lidar_stares_button) {
      lidarStaresAvailability = msg.lidar_stares_button;
      updateLidarStaresButton();
    }
    if (msg.lidar_open_scans && msg.lidar_open_scans.open) openLidarScansModal(msg.lidar_open_scans);
    if (msg.stare_ready && ui.onStareReady) ui.onStareReady(msg.stare_ready);
    if (msg.studio_state && window.StormStudio) window.StormStudio.onState(msg.studio_state);
    if (msg.provider_drawer_state) updateProviderDrawerUI(msg.provider_drawer_state);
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
