// Live / VIEWER browser UI (plan step 5): connects the server's Hub events
// and commands to the map page and StormShell's drawers, timeline, layer-order
// pill, modals (sounding, timeseries, hazard text) and shortcuts.
(function () {
  "use strict";
  var web = window.STORM_WEB || {};
  var live = web.live;
  var Shell = window.StormShell;
  if (!live || !Shell) return;

  // MapLibre call allowlist (same surface as web/static/viewer.js + MONITOR/track/routing)
  var ALLOWED_FN = {
    stormAddVehicle: 1, stormRemoveVehicle: 1, stormFlyTo: 1,
    stormFollowMove: 1, stormSetFollow: 1,
    stormAddAnnotation: 1, stormRemoveAnnotation: 1, stormSetAnnotationsVisible: 1,
    stormSetAnnotationDraggable: 1, stormMoveAnnotation: 1,
    stormAddDrawing: 1, stormRemoveDrawing: 1, stormDrawingModeSet: 1,
    stormSetDrawingDraggable: 1, stormDrawingUpdatePreview: 1,
    stormAddStormCone: 1, stormRemoveStormCone: 1,
    stormSetStormConeDraggable: 1, stormSetStormConePlacementMode: 1,
    stormSetScanSectors: 1,
    stormSetTrackGeoJSON: 1, stormSetTrackEditMode: 1, stormSetTrackLayersVisible: 1, stormSetTrackMarker: 1,
    stormSetRoute: 1, stormClearRoute: 1, stormSetRoutePickMode: 1, stormSetDestinationMarker: 1,
    stormAddPrivatePin: 1, stormSetPrivatePinOwnLocation: 1,
    stormAddStationPlot: 1, stormMoveStationPlot: 1, stormRemoveStationPlot: 1, stormSetStationPlotsVisible: 1,
    stormAddSurfaceStationPlotBatch: 1, stormRemoveSurfaceStationPlotBatch: 1, stormSetSurfaceStationPlotsVisible: 1,
    stormSetAsosBoxMode: 1,
    stormLoadDeployLocs: 1, stormSetDeployLocsVisible: 1, stormSetDeployLocsFilter: 1,
    stormSetDeployLocsSize: 1, stormSetDeployLocsMetric: 1,
    stormMeasureActivate: 1, stormMeasureClick: 1, stormMeasureClear: 1,
    stormSetSpcGeoJSON: 1, stormSetSpcCategoryVisible: 1, stormSetSpcProductVisible: 1,
    stormSetNwsWarningsGeoJSON: 1, stormSetNwsWarningsVisible: 1,
    stormSetSpcWatchesGeoJSON: 1, stormSetSpcWatchesVisible: 1,
    stormSetSpcMdsGeoJSON: 1, stormSetSpcMdsVisible: 1, stormSetCwaVisible: 1,
    stormSetRadarGL: 1, stormHideRadarGL: 1, stormSetRadarOpacity: 1,
    stormSetRadarStations: 1, stormSetRadarStationsVisible: 1,
    stormSetSatelliteFrame: 1, stormClearSatelliteFrame: 1, stormSetSatelliteTime: 1,
    stormSetSatelliteVisible: 1, stormSetSatelliteMode: 1, stormSetSatelliteOpacity: 1,
    stormSetMesoSectors: 1,
    stormSetNlcdVisible: 1, stormSetNlcdOpacity: 1, stormSetSatelliteBasemapVisible: 1,
    stormSetContourOverlay: 1, stormSetContourVisible: 1, stormClearContourOverlay: 1,
    stormSetSourceOverlay: 1, stormSetSourceOverlayVisible: 1,
    stormSetTrails: 1,
    stormSetSoundingStations: 1, stormClearSoundingStations: 1,
    stormSetRadarPNG: 1, stormHideRadarPNG: 1
  };

  // PNG fallback for radar-overlay when WebGL fails or lite mode is active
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
    return Shell.command(name, args || {}).catch(function (e) { console.warn(name, e); });
  }

  // --- state pushed from server ------------------------------------------------------------------
  var state = {
    radar: live.radar || {},
    radarFrames: { frame: 0, looping: false, times: [], labels: [] },
    sat: { mode: live.launchSatellite || "", band: "vis", opacity: 0.75, frame: 0, looping: false,
           mesoAvailable: { "1": false, "2": false }, times: [] },
    vehicles: [],
    hazards: {
      day: 1,
      mode: (live.launchHazards && live.launchHazards.spc) || "",
      watches: false, mds: false,
      nws: !!(live.launchHazards && live.launchHazards.nws),
      cwa: false, filter: null, active: [], phenoms: []
    },
    surfaceAsos: false,
    soundingMode: "hrrr",
    measure: false,
    annotations: true
  };
  var ui = {};

  function vdiv() { return el("span", "st-vdiv"); }

  function syncActiveLayers() {
    if (!Shell.layerOrder || !Shell.layerOrder.setActive) return;
    var h = state.hazards;
    Shell.layerOrder.setActive({
      satellite: !!state.sat.mode,
      radar: !!state.radar.enabled,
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

  // --- RADAR drawer (matches ui/controls/radar_controls.py) -------------------------------------
  Shell.drawers.register("radar", {
    build: function (panel) {
      var row = el("div", "st-row");
      var site = state.radar.site || live.radar.site || "KTLX";
      var stationsBtn = btn("Stations: " + site, "st-btn st-radar-btn" + (state.radar.stations ? " active" : ""), function () {
        var next = !state.radar.stations;
        stationsBtn.classList.toggle("active", next);
        cmd("radar", { action: "stations", value: next });
      });
      stationsBtn.title = "Show radar station picker on the map";

      var prodSel = el("select", "st-select st-radar-select");
      prodSel.title = "Radar product";
      [["N0B", "REFLECTIVITY (SR)"], ["N0U", "VELOCITY"], ["N0C", "CORR COEFF"], ["N0K", "SPEC DIFF PHASE"]].forEach(function (p) {
        var o = el("option", "", p[1]);
        o.value = p[0];
        prodSel.appendChild(o);
      });
      prodSel.value = state.radar.product || live.radar.product || "N0B";
      prodSel.addEventListener("change", function () { cmd("radar", { action: "product", value: prodSel.value }); });

      var showLbl = el("label", "st-check");
      showLbl.title = "Enable or disable radar data fetch and display";
      var showChk = el("input");
      showChk.type = "checkbox";
      showChk.checked = state.radar.enabled !== undefined ? !!state.radar.enabled : !!live.radar.enabled;
      showChk.addEventListener("change", function () {
        cmd("radar", { action: "toggle", value: showChk.checked });
        if (showChk.checked) cmd("radar", { action: "fetch" });
      });
      showLbl.append(showChk, document.createTextNode("show data"));

      var vadBtn = btn("VAD", "st-btn", function () { openVadModal(); });
      vadBtn.style.width = "48px";
      vadBtn.style.height = "22px";
      vadBtn.title = "View VAD wind profile hodograph";

      var opWrap = el("label", "st-slider-wrap", "OPACITY");
      var op = el("input", "st-slider");
      op.type = "range"; op.min = "10"; op.max = "100"; op.step = "5";
      op.value = String(Math.round((state.radar.opacity != null ? state.radar.opacity : 0.75) * 100));
      op.title = "Radar opacity";
      op.addEventListener("input", function () { cmd("radar", { action: "opacity", value: Number(op.value) / 100 }); });
      opWrap.appendChild(op);

      row.append(stationsBtn, prodSel, showLbl, vadBtn, opWrap);
      panel.appendChild(row);
      ui.radar = { stationsBtn: stationsBtn, prodSel: prodSel, showChk: showChk, vadBtn: vadBtn, op: op };
      updateRadarUI(state.radar);
    }
  });

  function updateRadarUI(s) {
    if (!s || !ui.radar) return;
    ui.radar.showChk.checked = !!s.enabled;
    if (s.site) ui.radar.stationsBtn.textContent = "Stations: " + s.site;
    ui.radar.stationsBtn.classList.toggle("active", !!s.stations);
    if (s.product) ui.radar.prodSel.value = s.product;
    if (s.opacity != null) ui.radar.op.value = String(Math.round(Number(s.opacity) * 100));
    if (Array.isArray(s.products)) {
      var avail = {};
      s.products.forEach(function (p) { avail[p.code] = p.available !== false; });
      Array.prototype.forEach.call(ui.radar.prodSel.options, function (opt) {
        var ok = avail[opt.value] !== false;
        opt.disabled = !ok;
        opt.title = ok ? "" : ("No " + opt.value + " data available for " + (s.site || "site"));
      });
    }
  }

  // --- SATELLITE drawer (matches ui/controls/satellite_controls.py) ------------------------------
  Shell.drawers.register("satellite", {
    build: function (panel) {
      var row = el("div", "st-row");
      var modes = {};
      [["conus", "CONUS", "GOES-East CONUS"], ["meso1", "MESO-1", "Mesoscale sector 1"], ["meso2", "MESO-2", "Mesoscale sector 2"]].forEach(function (m) {
        var b = btn(m[1], "st-toggle" + (m[0] === state.sat.mode ? " active" : ""), function () {
          var next = state.sat.mode === m[0] ? "" : m[0];
          state.sat.mode = next;
          Object.keys(modes).forEach(function (k) { modes[k].classList.toggle("active", k === next); });
          cmd("satellite", { action: "mode", value: next });
        });
        b.title = m[2];
        if (m[0] !== "conus") {
          var idx = m[0] === "meso1" ? "1" : "2";
          b.disabled = !(state.sat.mesoAvailable && state.sat.mesoAvailable[idx]);
          b.addEventListener("pointerenter", function () {
            if (!b.disabled && window.stormPreviewMesoSector) window.stormPreviewMesoSector(m[1]);
          });
          b.addEventListener("pointerleave", function () {
            if (window.stormClearMesoPreview) window.stormClearMesoPreview();
          });
        }
        modes[m[0]] = b;
        row.appendChild(b);
      });

      var opWrap = el("label", "st-slider-wrap", "OPACITY");
      var op = el("input", "st-slider");
      op.type = "range"; op.min = "0"; op.max = "100"; op.step = "5";
      op.value = String(Math.round((state.sat.opacity != null ? state.sat.opacity : 0.75) * 100));
      op.title = "Satellite image opacity";
      op.addEventListener("input", function () { cmd("satellite", { action: "opacity", value: Number(op.value) / 100 }); });
      opWrap.appendChild(op);

      var satTime = el("span", "st-muted", "");
      row.append(vdiv(), opWrap, satTime);
      panel.appendChild(row);
      ui.sat = { modes: modes, op: op, satTime: satTime };
      updateSatUI(state.sat);
    },
    close: function () {
      if (window.stormClearMesoPreview) window.stormClearMesoPreview();
    }
  });

  function updateSatUI(s) {
    if (!s || !ui.sat) return;
    var mode = s.mode || "";
    Object.keys(ui.sat.modes).forEach(function (k) {
      ui.sat.modes[k].classList.toggle("active", k === mode);
    });
    if (s.mesoAvailable) {
      ui.sat.modes.meso1.disabled = !s.mesoAvailable["1"];
      ui.sat.modes.meso2.disabled = !s.mesoAvailable["2"];
    }
    if (s.opacity != null) ui.sat.op.value = String(Math.round(Number(s.opacity) * 100));
    if (s.latestTime) {
      var d = new Date(s.latestTime);
      ui.sat.satTime.textContent = !isNaN(d.getTime()) ? d.toISOString().slice(11, 16) + "Z" : "";
    } else {
      ui.sat.satTime.textContent = "";
    }
  }

  // --- HAZARDS drawer & inline legend (matches ui/controls/hazard_controls.py) -------------------
  var DAY_PRODUCTS = {
    1: ["outlook", "tor", "wind", "hail"],
    2: ["outlook", "tor", "wind", "hail"],
    3: ["outlook", "prob"],
    4: ["prob"], 5: ["prob"], 6: ["prob"], 7: ["prob"], 8: ["prob"]
  };
  var SPC_BUTTONS = [["outlook", "OUTLOOK"], ["tor", "TOR"], ["wind", "WIND"], ["hail", "HAIL"], ["prob", "PROB"]];

  Shell.drawers.register("hazards", {
    build: function (panel) {
      var row = el("div", "st-row");
      var daySel = el("select", "st-select");
      for (var d = 1; d <= 8; d++) {
        var o = el("option", "", "Day " + d); o.value = String(d); daySel.appendChild(o);
      }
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

      row.append(daySel, vdiv());

      SPC_BUTTONS.forEach(function (spec) {
        var b = spcBtns[spec[0]] = btn(spec[1], "st-toggle" + (state.hazards.mode === spec[0] ? " active" : ""), function () {
          var next = state.hazards.mode === spec[0] ? "" : spec[0];
          state.hazards.mode = next;
          Object.keys(spcBtns).forEach(function (k) { spcBtns[k].classList.toggle("active", k === next); });
          cmd("hazards", { action: "spc_mode", value: next });
          renderHazardLegend();
          syncActiveLayers();
        });
        row.appendChild(b);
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
        row.appendChild(b);
        return b;
      }

      row.appendChild(vdiv());
      var watchesBtn = toggle("WATCHES", "watches", "watches");
      var mdsBtn = toggle("MDs", "mds", "mds");
      row.appendChild(vdiv());
      var nwsBtn = toggle("NWS WARNINGS", "nws", "nws");
      var cwaBtn = toggle("NWS CWA", "cwa", "cwa");

      var legendRow = el("div", "st-legend");
      legendRow.hidden = true;
      panel.append(row, legendRow);
      ui.hazards = {
        daySel: daySel, spcBtns: spcBtns, watchesBtn: watchesBtn, mdsBtn: mdsBtn,
        nwsBtn: nwsBtn, cwaBtn: cwaBtn, legendRow: legendRow, syncDayProducts: syncDayProducts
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
      var activeFilter = h.filter ? new Set(h.filter) : null;
      kinds.forEach(function (k) {
        var on = !activeFilter || activeFilter.has(k[0]);
        var b = el("button", "st-legend-btn" + (on ? " active" : ""));
        b.type = "button";
        b.style.color = k[1];
        b.title = "Toggle " + k[2] + " (click to show/hide)";
        var sw = el("span", "st-legend-swatch");
        sw.style.color = k[1];
        b.append(sw, document.createTextNode(k[2]));
        b.addEventListener("click", function () {
          var cur = h.filter ? new Set(h.filter) : new Set(h.phenoms || []);
          if (on) cur.delete(k[0]); else cur.add(k[0]);
          var all = (h.phenoms || []).every(function (p) { return cur.has(p); });
          h.filter = all ? null : Array.from(cur);
          cmd("hazards", { action: "nws_filter", value: h.filter });
          renderHazardLegend();
        });
        row.appendChild(b);
      });
    }
    row.hidden = !row.children.length;
  }

  function updateHazardsUI(h) {
    if (!h) return;
    state.hazards = h;
    if (ui.hazards) {
      ui.hazards.daySel.value = String(h.day || 1);
      ui.hazards.syncDayProducts();
      Object.keys(ui.hazards.spcBtns).forEach(function (k) {
        ui.hazards.spcBtns[k].classList.toggle("active", k === (h.mode || ""));
      });
      ui.hazards.watchesBtn.classList.toggle("active", !!h.watches);
      ui.hazards.mdsBtn.classList.toggle("active", !!h.mds);
      ui.hazards.nwsBtn.classList.toggle("active", !!h.nws);
      ui.hazards.cwaBtn.classList.toggle("active", !!h.cwa);
      renderHazardLegend();
    }
    syncActiveLayers();
  }

  // --- SURFACE drawer (matches ui/controls/surface_controls.py) ----------------------------------
  Shell.drawers.register("surface", {
    build: function (panel) {
      var row = el("div", "st-row");
      var initObs = new Set(live.launchObs || []);
      (live.surfaceSources || []).forEach(function (src) {
        var b = btn(src.label, "st-toggle" + (initObs.has(src.id) ? " active" : ""), function () {
          var next = !b.classList.contains("active");
          b.classList.toggle("active", next);
          cmd("surface", { action: "source", source: src.id, value: next });
        });
        row.appendChild(b);
      });
      var asosBtn = btn("ASOS", "st-toggle" + (state.surfaceAsos ? " active" : ""), function () {
        var next = !asosBtn.classList.contains("active");
        state.surfaceAsos = next;
        asosBtn.classList.toggle("active", next);
        boxLink.hidden = !next;
        cmd("surface", { action: "asos", value: next });
        syncActiveLayers();
      });
      asosBtn.title = "ASOS stations inside a box you draw on the map";
      row.append(asosBtn, vdiv());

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
      row.appendChild(col);

      var statusLbl = el("div", "st-surface-status", "Surface obs idle");
      panel.append(row, statusLbl);
      ui.surface = { asosBtn: asosBtn, boxLink: boxLink, statusLbl: statusLbl };
    }
  });

  // --- CONTOURS drawer ---------------------------------------------------------------------------
  if (live.contours) {
    Shell.drawers.register("contours", {
      build: function (panel) {
        var row = el("div", "st-row");
        var visBtn = btn("VISIBLE", "st-toggle", function () {
          var next = !visBtn.classList.contains("active");
          visBtn.classList.toggle("active", next);
          cmd("contour", { action: "visible", value: next });
        });
        var refBtn = btn("REFRESH", "", function () { cmd("contour", { action: "refresh" }); });
        row.append(visBtn, refBtn);
        panel.appendChild(row);
      }
    });
  }

  // --- SOUNDING drawer & Skew-T modal (matches ui/sounding/controls.py) --------------------------
  Shell.drawers.register("sounding", {
    build: function (panel) {
      var row = el("div", "st-row");
      var modes = {};
      function makeBtn(key, label, tip) {
        var b = btn(label, "st-toggle" + (state.soundingMode === key ? " active" : ""), function () {
          state.soundingMode = key;
          Object.keys(modes).forEach(function (k) { modes[k].classList.toggle("active", k === key); });
          cmd("sounding", { action: "activate", value: key });
        });
        b.title = tip;
        modes[key] = b;
        return b;
      }
      row.append(
        makeBtn("hrrr", "HRRR", "Click anywhere on map for HRRR point sounding"),
        vdiv(),
        makeBtn("obs", "OBS", "Click a radiosonde station on the map")
      );
      panel.appendChild(row);
      ui.sounding = { modes: modes };
    },
    open: function () {
      cmd("sounding", { action: "activate", value: state.soundingMode || "hrrr" });
    },
    close: function () {
      cmd("sounding", { action: "deactivate" });
    }
  });

  function showSoundingModal(data) {
    var dlg = el("dialog", "st-dialog");
    dlg.style.maxWidth = "720px";
    var slots = (data.soundings && data.soundings.length) ? data.soundings : [data];
    var h = el("h2", "", data.title || "Sounding");
    var sub = el("p", "st-muted", "");
    var tabs = el("div", "st-row");
    var cv = el("canvas"); cv.width = 660; cv.height = 360;
    cv.style.width = "100%"; cv.style.background = "#0b0f17"; cv.style.borderRadius = "6px";
    var ctx = cv.getContext("2d");
    var params = el("p", "st-muted", "");
    function yOf(pres) {
      var lp = Math.log(Math.max(100, Math.min(1050, pres)));
      return 20 + ((Math.log(1050) - lp) / (Math.log(1050) - Math.log(100))) * 320;
    }
    function xOf(temp, pres) {
      var skew = (Math.log(1000) - Math.log(Math.max(100, pres))) * 55;
      return 330 + temp * 5.5 + skew;
    }
    function drawSlot(idx) {
      var s = slots[idx] || {};
      var lat = s.lat != null ? s.lat : data.lat, lon = s.lon != null ? s.lon : data.lon;
      sub.textContent = (s.time || data.time || "") + (lat != null && lon != null ? " · " + Number(lat).toFixed(2) + ", " + Number(lon).toFixed(2) : "");
      ctx.fillStyle = "#0b0f17"; ctx.fillRect(0, 0, cv.width, cv.height);
      var p = s.p_hpa || [], t = s.temp_c || [], td = s.dwpt_c || [];
      ctx.strokeStyle = "#233044"; ctx.lineWidth = 1;
      [1000, 850, 700, 500, 300, 200, 100].forEach(function (lvl) {
        var y = yOf(lvl);
        ctx.beginPath(); ctx.moveTo(30, y); ctx.lineTo(630, y); ctx.stroke();
        ctx.fillStyle = "#7a8aa0"; ctx.font = "11px sans-serif"; ctx.fillText(lvl + " hPa", 4, y + 4);
      });
      function trace(arr, color) {
        ctx.strokeStyle = color; ctx.lineWidth = 2; ctx.beginPath();
        var started = false;
        for (var i = 0; i < p.length; i++) {
          if (arr[i] == null || p[i] == null) continue;
          var x = xOf(arr[i], p[i]), y = yOf(p[i]);
          if (!started) { ctx.moveTo(x, y); started = true; } else ctx.lineTo(x, y);
        }
        ctx.stroke();
      }
      trace(t, "#ff5c5c");
      trace(td, "#4ade80");
      var pr = s.params || {};
      var fmt = function (v) { return v == null ? "—" : Math.round(v); };
      params.textContent = [
        "SB " + fmt(pr.sbcape), "ML " + fmt(pr.mlcape), "MU " + fmt(pr.mucape) + " J/kg",
        "SRH01 " + fmt(pr.srh01), "SRH03 " + fmt(pr.srh03),
        "0-6kt " + fmt(pr.shear06),
        "STP " + (pr.stp != null ? pr.stp.toFixed(1) : "—"),
        "SCP " + (pr.scp != null ? pr.scp.toFixed(1) : "—")
      ].join(" · ");
    }
    if (slots.length > 1) {
      slots.forEach(function (s, i) {
        tabs.appendChild(btn(s.label || ("Slot " + (i + 1)), "st-toggle" + (i === 0 ? " active" : ""), function () {
          Array.prototype.forEach.call(tabs.children, function (c, ci) { c.classList.toggle("active", ci === i); });
          drawSlot(i);
        }));
      });
    } else {
      tabs.hidden = true;
    }
    var close = btn("Close", "primary", function () { dlg.close(); });
    var act = el("div", "st-actions"); act.appendChild(close);
    dlg.append(h, sub, tabs, cv, params, act);
    dlg.addEventListener("close", function () { dlg.remove(); });
    document.body.appendChild(dlg);
    drawSlot(0);
    dlg.showModal();
  }

  // --- VEHICLES drawer & timeseries modal --------------------------------------------------------
  Shell.drawers.register("vehicles", {
    build: function (panel) {
      var row = el("div", "st-row");
      var plotsBtn = btn("PLOTS", "st-toggle active", function () {
        var next = !plotsBtn.classList.contains("active");
        plotsBtn.classList.toggle("active", next);
        cmd("vehicles", { action: "plots", value: next });
      });
      var trailsBtn = btn("TRAILS", "st-toggle", function () {
        var next = !trailsBtn.classList.contains("active");
        trailsBtn.classList.toggle("active", next);
        cmd("trails", { enabled: next });
      });
      var list = el("div", "st-row");
      row.append(plotsBtn, trailsBtn);
      var myScanBtn = null;
      if (Shell.config.mode === "vehicle" && Shell.config.vehicleId) {
        myScanBtn = btn(state.localScan ? "SCAN ON" : "SCAN",
          "st-toggle" + (state.localScan ? " active" : ""),
          function () { openScanSectorDialog(Shell.config.vehicleId); });
        myScanBtn.title = "Start or stop current data collection footprint";
        row.appendChild(myScanBtn);
      }
      panel.append(row, list);
      ui.vehicles = { list: list, myScanBtn: myScanBtn };
      renderVehicles();
    }
  });

  function renderVehicles() {
    if (!ui.vehicles) return;
    var list = ui.vehicles.list;
    list.innerHTML = "";
    if (!state.vehicles.length) {
      list.appendChild(el("span", "st-muted", "No vehicles reporting yet."));
      return;
    }
    state.vehicles.forEach(function (v) {
      var chip = el("span", "st-chip-row");
      chip.appendChild(el("strong", "", v.id + " "));
      if (v.speed) chip.appendChild(el("span", "st-muted", v.speed + " "));
      chip.appendChild(btn(v.following ? "UNFOLLOW" : "FOLLOW", "st-toggle" + (v.following ? " active" : ""), function () {
        cmd("vehicles", { action: "follow", id: v.id, value: !v.following });
      }));
      chip.appendChild(btn("FOCUS", "", function () { cmd("vehicles", { action: "focus", id: v.id }); }));
      chip.appendChild(btn(v.hidden ? "SHOW" : "HIDE", "", function () {
        cmd("vehicles", { action: "hide", id: v.id, value: !v.hidden });
      }));
      chip.appendChild(btn("SERIES", "", function () { openTimeseries(v.id); }));
      if (Shell.config.admin || (Shell.config.vehicleId && v.id === Shell.config.vehicleId)) {
        chip.appendChild(btn(v.scanActive ? "SCAN ON" : "SCAN",
          "st-toggle" + (v.scanActive ? " active" : ""),
          function () { openScanSectorDialog(v.id, v.lat, v.lon); }));
      }
      list.appendChild(chip);
    });
  }

  function openTimeseries(vid) {
    fetch("/vehicle/history?id=" + encodeURIComponent(vid)).then(function (r) { return r.json(); }).then(function (pts) {
      var dlg = el("dialog", "st-dialog");
      dlg.style.maxWidth = "680px";
      var h = el("h2", "", vid + " · Timeseries (" + pts.length + " pts)");
      var cv = el("canvas"); cv.width = 620; cv.height = 240;
      cv.style.width = "100%"; cv.style.background = "#0b0f17"; cv.style.borderRadius = "6px";
      var ctx = cv.getContext("2d");
      if (pts.length > 1) {
        var temps = pts.map(function (p) { return p.temp_c; }).filter(function (v) { return v != null; });
        var minT = Math.min.apply(null, temps.length ? temps : [0]) - 2;
        var maxT = Math.max.apply(null, temps.length ? temps : [30]) + 2;
        ctx.strokeStyle = "#ff5c5c"; ctx.lineWidth = 2; ctx.beginPath();
        pts.forEach(function (p, i) {
          if (p.temp_c == null) return;
          var x = 20 + (i / (pts.length - 1)) * 580;
          var y = 220 - ((p.temp_c - minT) / Math.max(1, maxT - minT)) * 200;
          if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
        });
        ctx.stroke();
      }
      var act = el("div", "st-actions");
      act.appendChild(btn("Close", "primary", function () { dlg.close(); }));
      dlg.append(h, cv, act);
      dlg.addEventListener("close", function () { dlg.remove(); });
      document.body.appendChild(dlg);
      dlg.showModal();
    });
  }

  // --- PREV LOCS drawer --------------------------------------------------------------------------
  if (live.deployLocs) {
    Shell.drawers.register("prev_locs", {
      build: function (panel) {
        var row = el("div", "st-row");
        var visBtn = btn("SHOW", "st-toggle", function () {
          var next = !visBtn.classList.contains("active");
          visBtn.classList.toggle("active", next);
          cmd("deploy_locs", { action: "visible", value: next });
        });
        var metricSel = el("select", "st-select");
        [["rank_abi", "ABI Rank"], ["rank_aoi", "AOI Rank"], ["rqi", "RQI"]].forEach(function (m) {
          var o = el("option", "", m[1]); o.value = m[0]; metricSel.appendChild(o);
        });
        metricSel.addEventListener("change", function () { cmd("deploy_locs", { action: "metric", metric: metricSel.value }); });
        row.append(visBtn, metricSel);
        panel.appendChild(row);
      }
    });
  }

  // --- Dialog helpers for annotations, drawings, storm cones, scan sectors, track table ----------
  var ANN_TYPES = [
    { key: "road_closure", label: "Closure", full: "Road Closure", symbol: "✕", color: "#E53935" },
    { key: "construction", label: "Constr.", full: "Construction", symbol: "▲", color: "#FFD166" },
    { key: "flooded", label: "Flooded", full: "Flooded Road", symbol: "~", color: "#4A9EFF" },
    { key: "downed_lines", label: "Lines", full: "Downed Power Lines", symbol: "⚡", color: "#FFD166" },
    { key: "debris", label: "Debris", full: "Road Debris", symbol: "!", color: "#FF6B35" }
  ];
  var ANN_META = {
    road_closure: { label: "Road Closure", symbol: "✕", color: "#E53935" },
    construction: { label: "Construction", symbol: "▲", color: "#FFD166" },
    flooded: { label: "Flooded Road", symbol: "~", color: "#4A9EFF" },
    downed_lines: { label: "Downed Power Lines", symbol: "⚡", color: "#FFD166" },
    debris: { label: "Road Debris", symbol: "!", color: "#FF6B35" },
    high_pressure: { label: "High Pressure", symbol: "H", color: "#4A9EFF" },
    low_pressure: { label: "Low Pressure", symbol: "L", color: "#E53935" },
    fork: { label: "Fork", symbol: "🍴", color: "#C0C0C0" },
    pressure_system: { label: "Pressure System", symbol: "L", color: "#E53935" }
  };
  var FRONT_TYPES = [
    { key: "cold_front", label: "Cold", full: "Cold Front", symbol: "▼", color: "#4A9EFF" },
    { key: "warm_front", label: "Warm", full: "Warm Front", symbol: "●", color: "#E53935" },
    { key: "stationary_front", label: "Stationary", full: "Stationary Front", symbol: "◆", color: "#4A9EFF" },
    { key: "occluded_front", label: "Occluded", full: "Occluded Front", symbol: "◆", color: "#9C27B0" },
    { key: "dryline", label: "Dry Line", full: "Dryline", symbol: "~", color: "#D4872E" }
  ];
  var CUSTOM_DRAW = [
    { key: "polyline", label: "Polyline", symbol: "—", color: "#E8EAF0" },
    { key: "polygon", label: "Polygon", symbol: "□", color: "#E8EAF0" }
  ];
  var COLOR_PRESETS = [
    ["White", "#E8EAF0"], ["Red", "#E53935"], ["Blue", "#4A9EFF"], ["Pink", "#FF69B4"], ["Green", "#39D98A"]
  ];

  function openModal(buildFn) {
    var dlg = el("dialog", "st-dialog");
    dlg.addEventListener("close", function () { dlg.remove(); });
    buildFn(dlg, function () { dlg.close(); });
    document.body.appendChild(dlg);
    dlg.showModal();
    return dlg;
  }

  function showAnnotationPlaceDialog(d) {
    openModal(function (dlg, close) {
      var isPres = d.type_key === "pressure_system";
      var curType = isPres ? "low_pressure" : d.type_key;
      var meta = ANN_META[d.type_key] || { symbol: "?", label: d.type_key, color: "#00CFFF" };
      var hdr = el("h2", "", meta.symbol + "  " + meta.label);
      hdr.style.color = meta.color;
      dlg.appendChild(hdr);
      if (Shell.config.viewer) {
        var warn = el("p", "", "Viewer mode — this annotation will only appear on your screen.");
        warn.style.color = "#E8A020";
        dlg.appendChild(warn);
      }
      dlg.appendChild(el("p", "", "LAT " + Number(d.lat).toFixed(4) + "   LON " + Number(d.lon).toFixed(4)));
      var noteIn = el("input", "st-input");
      noteIn.style.width = "100%"; noteIn.style.marginBottom = "12px";
      var defLabel = (ANN_META[curType] && ANN_META[curType].label) || meta.label;
      noteIn.value = defLabel;
      if (isPres) {
        var prow = el("div", "st-row");
        prow.style.marginBottom = "8px";
        var lowBtn = btn("Low (L)", "st-toggle active", function () {
          curType = "low_pressure";
          lowBtn.classList.add("active"); highBtn.classList.remove("active");
          if (noteIn.value === "High Pressure" || !noteIn.value.trim()) noteIn.value = "Low Pressure";
        });
        var highBtn = btn("High (H)", "st-toggle", function () {
          curType = "high_pressure";
          highBtn.classList.add("active"); lowBtn.classList.remove("active");
          if (noteIn.value === "Low Pressure" || !noteIn.value.trim()) noteIn.value = "High Pressure";
        });
        prow.append(lowBtn, highBtn);
        dlg.appendChild(prow);
      }
      dlg.appendChild(el("div", "st-muted", "Note (optional)"));
      dlg.appendChild(noteIn);
      var act = el("div", "st-actions");
      act.appendChild(btn("Cancel", "", close));
      act.appendChild(btn("Confirm", "primary", function () {
        cmd("annotate", { action: "place", type_key: curType, lat: d.lat, lon: d.lon, label: noteIn.value.trim() });
        close();
      }));
      dlg.appendChild(act);
    });
  }

  function showAnnotationEditDialog(a) {
    openModal(function (dlg, close) {
      var meta = ANN_META[a.type_key] || { symbol: "?", label: a.type_key, color: "#00CFFF" };
      var hdr = el("h2", "", meta.symbol + "  " + meta.label);
      hdr.style.color = meta.color;
      dlg.appendChild(hdr);
      if (Shell.config.viewer) {
        var warn = el("p", "", "Viewer mode — changes and deletions will only affect your screen.");
        warn.style.color = "#E8A020";
        dlg.appendChild(warn);
      }
      dlg.appendChild(el("p", "", "LAT " + Number(a.lat).toFixed(4) + "   LON " + Number(a.lon).toFixed(4)));
      var noteIn = el("input", "st-input");
      noteIn.style.width = "100%"; noteIn.style.marginBottom = "12px";
      noteIn.value = a.label || "";
      dlg.append(el("div", "st-muted", "Note"), noteIn);
      var act = el("div", "st-actions");
      act.appendChild(btn("Delete", "danger", function () {
        cmd("annotate", { action: "edit", id: a.id, op: "delete" }); close();
      }));
      if (a.type_key !== "fork") {
        act.appendChild(btn("Move", "", function () {
          cmd("annotate", { action: "edit", id: a.id, op: "move" }); close();
        }));
      }
      act.appendChild(btn("Cancel", "", close));
      act.appendChild(btn("Save", "primary", function () {
        cmd("annotate", { action: "edit", id: a.id, op: "save", label: noteIn.value.trim() }); close();
      }));
      dlg.appendChild(act);
    });
  }

  function showDrawingFinishDialog(d) {
    var custom = d.drawing_type === "polyline" || d.drawing_type === "polygon";
    openModal(function (dlg, close) {
      dlg.appendChild(el("h2", "", custom ? "Name This Shape" : "Confirm Drawing"));
      var n = (d.coordinates || []).length;
      dlg.appendChild(el("p", "", n + " point" + (n === 1 ? "" : "s")));
      var titleIn = null, colSel = null, stySel = null;
      if (custom) {
        titleIn = el("input", "st-input");
        titleIn.placeholder = "Enter a label…";
        titleIn.style.width = "100%"; titleIn.style.marginBottom = "8px";
        colSel = el("select", "st-select");
        COLOR_PRESETS.forEach(function (c) { var o = el("option", "", c[0]); o.value = c[1]; colSel.appendChild(o); });
        stySel = el("select", "st-select");
        [["solid", "Solid"], ["dashed", "Dashed"], ["dotted", "Dotted"]].forEach(function (s) {
          var o = el("option", "", s[1]); o.value = s[0]; stySel.appendChild(o);
        });
        var srow = el("div", "st-row");
        srow.style.marginBottom = "12px";
        srow.append(el("span", "st-muted", "Color"), colSel, el("span", "st-muted", "Style"), stySel);
        dlg.append(el("div", "st-muted", "Title (shown on map at centroid)"), titleIn, srow);
      }
      var act = el("div", "st-actions");
      act.appendChild(btn("Cancel", "", close));
      act.appendChild(btn(custom ? "Add to Map" : "Confirm", "primary", function () {
        if (custom && !titleIn.value.trim()) {
          titleIn.placeholder = "Title is required";
          titleIn.style.borderColor = "#E53935";
          return;
        }
        cmd("annotate", {
          action: "place_drawing", drawing_type: d.drawing_type, coordinates: d.coordinates,
          title: titleIn ? titleIn.value.trim() : "",
          color: colSel ? colSel.value : null,
          line_style: stySel ? stySel.value : "solid"
        });
        close();
      }));
      dlg.appendChild(act);
    });
  }

  function showDrawingEditDialog(d) {
    var custom = d.drawing_type === "polyline" || d.drawing_type === "polygon";
    openModal(function (dlg, close) {
      dlg.appendChild(el("h2", "", "Edit Drawing · " + d.drawing_type));
      var titleIn = null, colSel = null, stySel = null;
      if (!custom) {
        dlg.appendChild(el("p", "", "Symbols appear on the right side of the drawing direction.\nClick Flip Sides to move them to the opposite side."));
      } else {
        titleIn = el("input", "st-input");
        titleIn.value = d.title || "";
        titleIn.style.width = "100%"; titleIn.style.marginBottom = "8px";
        colSel = el("select", "st-select");
        COLOR_PRESETS.forEach(function (c) { var o = el("option", "", c[0]); o.value = c[1]; colSel.appendChild(o); });
        colSel.value = d.color || "#E8EAF0";
        stySel = el("select", "st-select");
        [["solid", "Solid"], ["dashed", "Dashed"], ["dotted", "Dotted"]].forEach(function (s) {
          var o = el("option", "", s[1]); o.value = s[0]; stySel.appendChild(o);
        });
        stySel.value = d.line_style || "solid";
        var srow = el("div", "st-row");
        srow.style.marginBottom = "12px";
        srow.append(el("span", "st-muted", "Color"), colSel, el("span", "st-muted", "Style"), stySel);
        dlg.append(el("div", "st-muted", "Title"), titleIn, srow);
      }
      var act = el("div", "st-actions");
      act.appendChild(btn("Delete", "danger", function () {
        cmd("annotate", { action: "edit_drawing", id: d.id, op: "delete" }); close();
      }));
      act.appendChild(btn("Move", "", function () {
        cmd("annotate", { action: "edit_drawing", id: d.id, op: "move" }); close();
      }));
      act.appendChild(btn("Cancel", "", close));
      if (!custom) {
        act.appendChild(btn("Flip Sides", "primary", function () {
          cmd("annotate", { action: "edit_drawing", id: d.id, op: "flip" }); close();
        }));
      } else {
        act.appendChild(btn("Save", "primary", function () {
          cmd("annotate", {
            action: "edit_drawing", id: d.id, op: "save",
            title: titleIn.value.trim(), color: colSel.value, line_style: stySel.value
          });
          close();
        }));
      }
      dlg.appendChild(act);
    });
  }

  function showConeEditDialog(c) {
    openModal(function (dlg, close) {
      dlg.appendChild(el("h2", "", "⟶  Storm Motion Cone"));
      dlg.appendChild(el("p", "", "Heading is the direction the storm is coming from (e.g. 206° = SSW → moves NNE)."));
      var spdIn = el("input", "st-input");
      spdIn.type = "number"; spdIn.min = "0"; spdIn.max = "120"; spdIn.step = "5";
      spdIn.value = String(Math.round(c.speed_kts != null ? c.speed_kts : 35));
      var hdgIn = el("input", "st-input");
      hdgIn.type = "number"; hdgIn.min = "0"; hdgIn.max = "359"; hdgIn.step = "5";
      hdgIn.value = String(Math.round(c.heading != null ? c.heading : 240));
      var frow = el("div", "st-row");
      frow.style.marginBottom = "12px";
      frow.append(el("span", "st-muted", "Speed (kts)"), spdIn, el("span", "st-muted", "Heading (°)"), hdgIn);
      dlg.appendChild(frow);
      var act = el("div", "st-actions");
      act.appendChild(btn("Delete", "danger", function () {
        cmd("annotate", { action: "edit_cone", id: c.id, op: "delete" }); close();
      }));
      act.appendChild(btn("Move", "", function () {
        cmd("annotate", { action: "edit_cone", id: c.id, op: "move" }); close();
      }));
      act.appendChild(btn("Cancel", "", close));
      act.appendChild(btn("Save", "primary", function () {
        cmd("annotate", {
          action: "edit_cone", id: c.id, op: "save",
          speed_kts: parseFloat(spdIn.value) || 0, heading: parseFloat(hdgIn.value) || 0
        });
        close();
      }));
      dlg.appendChild(act);
    });
  }

  function openScanSectorDialog(vehicleId, lat, lon) {
    Shell.command("scan_sector", { action: "get", vehicle_id: vehicleId, lat: lat, lon: lon }).then(function (info) {
      if (!info) return;
      var active = info.active_scan;
      var saved = info.saved || {};
      var init = active || saved;
      openModal(function (dlg, close) {
        dlg.appendChild(el("h2", "", "CURRENT SAMPLING · " + info.vehicle_id));
        var modeSel = el("select", "st-select");
        [["point", "Point"], ["circle", "Circle"], ["sector", "Sector"]].forEach(function (m) {
          var o = el("option", "", m[1]); o.value = m[0]; modeSel.appendChild(o);
        });
        modeSel.value = init.mode || "sector";
        var rangeIn = el("input", "st-input"); rangeIn.type = "number"; rangeIn.min = "0"; rangeIn.max = "300000"; rangeIn.step = "250";
        rangeIn.value = String(init.range_m != null ? init.range_m : 8000);
        var innerIn = el("input", "st-input"); innerIn.type = "number"; innerIn.min = "0"; innerIn.max = "300000"; innerIn.step = "250";
        innerIn.value = String(init.inner_range_m != null ? init.inner_range_m : 0);
        var azIn = el("input", "st-input"); azIn.type = "number"; azIn.min = "0"; azIn.max = "359.9"; azIn.step = "5";
        azIn.value = String(init.azimuth_deg != null ? init.azimuth_deg : 270);
        var widthIn = el("input", "st-input"); widthIn.type = "number"; widthIn.min = "0.1"; widthIn.max = "360"; widthIn.step = "5";
        widthIn.value = String(init.beam_width_deg != null ? init.beam_width_deg : 60);
        var followChk = el("input"); followChk.type = "checkbox"; followChk.checked = !!init.follow_vehicle;
        function syncEnabled() {
          var m = modeSel.value;
          rangeIn.disabled = innerIn.disabled = (m === "point");
          azIn.disabled = widthIn.disabled = (m !== "sector");
          if (m === "point" && !active) followChk.checked = true;
        }
        modeSel.addEventListener("change", syncEnabled);
        syncEnabled();
        var grid = el("div", "st-row");
        grid.style.flexDirection = "column"; grid.style.alignItems = "stretch";
        [
          ["Mode", modeSel], ["Range (m)", rangeIn], ["Inner Range (m)", innerIn],
          ["Azimuth (°)", azIn], ["Beam Width (°)", widthIn]
        ].forEach(function (pair) {
          var r = el("div", "st-row"); r.style.justifyContent = "space-between";
          r.append(el("span", "st-muted", pair[0]), pair[1]);
          grid.appendChild(r);
        });
        var fwrap = el("label", "st-row", "");
        fwrap.append(followChk, el("span", "", "Follow vehicle position"));
        dlg.append(grid, fwrap, el("p", "", "Anchor: " + Number(info.lat).toFixed(4) + ", " + Number(info.lon).toFixed(4)));
        var act = el("div", "st-actions");
        if (active) {
          act.appendChild(btn("Stop Scan", "danger", function () {
            cmd("scan_sector", { action: "stop", vehicle_id: info.vehicle_id }); close();
          }));
        }
        act.appendChild(btn("Cancel", "", close));
        act.appendChild(btn(active ? "Update Scan" : "Start Scan", "primary", function () {
          cmd("scan_sector", {
            action: "apply", vehicle_id: info.vehicle_id, mode: modeSel.value,
            lat: info.lat, lon: info.lon,
            range_m: parseFloat(rangeIn.value) || 8000,
            inner_range_m: parseFloat(innerIn.value) || 0,
            azimuth_deg: parseFloat(azIn.value) || 270,
            beam_width_deg: parseFloat(widthIn.value) || 60,
            follow_vehicle: followChk.checked
          });
          close();
        }));
        dlg.appendChild(act);
      });
    });
  }

  // --- ANNOTATE drawer ---------------------------------------------------------------------------
  Shell.drawers.register("annotate", {
    build: function (panel) {
      var buttons = {};
      function setActive(key) {
        Object.keys(buttons).forEach(function (k) { buttons[k].classList.toggle("active", k === key); });
        state.annotateTool = key || "";
      }
      function makeToolBtn(spec) {
        var b = el("button", "st-ann-btn");
        b.type = "button";
        b.style.color = spec.color;
        b.style.borderColor = "";
        b.title = spec.full || spec.label;
        b.append(el("span", "", spec.symbol), el("span", "", spec.label));
        b.addEventListener("click", function () {
          var next = state.annotateTool === spec.key ? "" : spec.key;
          setActive(next);
          cmd("annotate", { action: "tool", type_key: next, force: !next });
        });
        buttons[spec.key] = b;
        return b;
      }
      var row1 = el("div", "st-ann-grid");
      ANN_TYPES.forEach(function (t) { row1.appendChild(makeToolBtn(t)); });
      row1.appendChild(makeToolBtn({ key: "storm_motion", label: "Storm Motion", symbol: "⟶", color: "#00CFFF" }));
      row1.appendChild(makeToolBtn({ key: "fork", label: "Fork", symbol: "🍴", color: "#C0C0C0" }));

      var row2 = el("div", "st-ann-grid");
      FRONT_TYPES.forEach(function (f) { row2.appendChild(makeToolBtn(f)); });
      CUSTOM_DRAW.forEach(function (c) { row2.appendChild(makeToolBtn(c)); });
      row2.appendChild(makeToolBtn({ key: "pressure_system", label: "Pressure", full: "High / Low Pressure", symbol: "H/L", color: "#E8EAF0" }));
      if (live.sharedItemsUrl) {
        row2.appendChild(btn("↻ Refresh", "", function () { cmd("annotate", { action: "refresh" }); }));
      }
      panel.append(row1, row2);
      ui.annotate = { setActive: setActive };
    },
    close: function () {
      cmd("annotate", { action: "tool", type_key: "" });
    }
  });

  // --- TRACK drawer & Table dialog ---------------------------------------------------------------
  function openTrackTable() {
    Shell.command("track", { action: "state" }).then(function (st) {
      if (!st) return;
      openModal(function (dlg, close) {
        dlg.style.maxWidth = "720px";
        dlg.appendChild(el("h2", "", "Storm Track Points (" + st.sessionDay + ")"));
        var wrap = el("div", "st-table-wrap");
        var tbl = el("table", "st-track-table");
        var thead = el("thead");
        var hrow = el("tr");
        ["ID", "Time (UTC)", "Latitude", "Longitude", "Source", "Radar"].forEach(function (h) {
          hrow.appendChild(el("th", "", h));
        });
        thead.appendChild(hrow);
        var tbody = el("tbody");
        tbl.append(thead, tbody);
        wrap.appendChild(tbl);
        var status = el("p", "st-muted", "");
        var selectedIdx = -1;
        function addRow(p) {
          var tr = el("tr");
          tr.dataset.pid = p.point_id == null ? "" : String(p.point_id);
          var idTd = el("td", "", p.point_id == null ? "" : String(p.point_id));
          var tIn = el("input"); tIn.value = p.time || st.defaultTime || "";
          var latIn = el("input"); latIn.value = p.lat != null ? String(p.lat) : "";
          var lonIn = el("input"); lonIn.value = p.lon != null ? String(p.lon) : "";
          var tTd = el("td"); tTd.appendChild(tIn);
          var latTd = el("td"); latTd.appendChild(latIn);
          var lonTd = el("td"); lonTd.appendChild(lonIn);
          tr.append(idTd, tTd, latTd, lonTd, el("td", "", p.source || "table"), el("td", "", p.radar || ""));
          tr.addEventListener("click", function () {
            Array.prototype.forEach.call(tbody.rows, function (r) { r.classList.remove("selected"); });
            tr.classList.add("selected");
            selectedIdx = tr.rowIndex - 1;
            if (p.point_id != null) cmd("track", { action: "select", point_id: p.point_id });
          });
          tbody.appendChild(tr);
        }
        (st.points || []).forEach(addRow);
        var act = el("div", "st-actions");
        act.appendChild(btn("ADD ROW", "", function () { addRow({ point_id: null, time: st.defaultTime, lat: "", lon: "", source: "table" }); }));
        act.appendChild(btn("DELETE ROW", "danger", function () {
          if (selectedIdx >= 0 && tbody.rows[selectedIdx]) { tbody.deleteRow(selectedIdx); selectedIdx = -1; }
        }));
        act.appendChild(btn("CLOSE", "", close));
        act.appendChild(btn("APPLY", "primary", function () {
          var rows = [];
          Array.prototype.forEach.call(tbody.rows, function (tr) {
            var inputs = tr.querySelectorAll("input");
            var pid = tr.dataset.pid ? parseInt(tr.dataset.pid, 10) : null;
            tr.querySelectorAll("td").forEach(function (td) { td.classList.remove("err"); });
            rows.push({ point_id: pid, time: inputs[0].value, lat: inputs[1].value, lon: inputs[2].value });
          });
          Shell.command("track", { action: "apply_rows", rows: rows }).then(function (res) {
            if (res && res.ok) { close(); return; }
            var errs = (res && res.errors) || [];
            errs.forEach(function (e) {
              var tr = tbody.rows[e[0]];
              if (tr && tr.cells[e[1]]) { tr.cells[e[1]].classList.add("err"); tr.cells[e[1]].title = e[2]; }
            });
            status.textContent = errs.length + " cell(s) need fixing (hover for why); nothing applied.";
          });
        }));
        dlg.append(wrap, status, act);
      });
    });
  }

  Shell.drawers.register("track", {
    build: function (panel) {
      var r1 = el("div", "st-row");
      var undoBtn = btn("UNDO", "", function () { cmd("track", { action: "undo" }); });
      var redoBtn = btn("REDO", "", function () { cmd("track", { action: "redo" }); });
      var clrBtn = btn("CLEAR", "", function () { cmd("track", { action: "clear" }); });
      var tblBtn = btn("TABLE", "", openTrackTable);
      var impIn = el("input"); impIn.type = "file"; impIn.accept = ".csv,text/csv"; impIn.hidden = true;
      impIn.addEventListener("change", function () {
        var f = impIn.files && impIn.files[0];
        if (!f) return;
        f.text().then(function (txt) { cmd("track", { action: "import_csv", csv_text: txt, name: f.name }); });
        impIn.value = "";
      });
      var impBtn = btn("IMPORT", "", function () { impIn.click(); });
      var expBtn = btn("EXPORT", "", function () {
        Shell.command("track", { action: "export_csv" }).then(function (res) {
          if (!res || !res.csv) return;
          var a = document.createElement("a");
          a.href = URL.createObjectURL(new Blob([res.csv], { type: "text/csv" }));
          a.download = res.filename || "storm_track.csv";
          a.click();
        });
      });
      var lineBtn = btn("Line", "st-toggle active", function () {
        var n = !lineBtn.classList.contains("active");
        lineBtn.classList.toggle("active", n);
        cmd("track", { action: "layers", line: n });
      });
      var ptsBtn = btn("Points", "st-toggle active", function () {
        var n = !ptsBtn.classList.contains("active");
        ptsBtn.classList.toggle("active", n);
        cmd("track", { action: "layers", points: n });
      });
      var keepBtn = btn("Keep on map", "st-toggle", function () {
        var n = !keepBtn.classList.contains("active");
        keepBtn.classList.toggle("active", n);
        cmd("track", { action: "layers", keep: n });
      });
      r1.append(undoBtn, redoBtn, clrBtn, tblBtn, impBtn, impIn, expBtn, lineBtn, ptsBtn, keepBtn);
      var r2 = el("div", "st-row");
      var cntLbl = el("span", "", "0 points");
      var motMean = el("span", "st-muted", "Mean — (2 points needed)");
      var motNow = el("span", "st-muted", "Now — (outside the track)");
      r2.append(cntLbl, el("strong", "st-muted", "STORM MOTION"), motMean, motNow);
      var fileLbl = el("div", "st-muted", "New track — saves with the first point");
      panel.append(r1, r2, fileLbl);
      ui.track = {
        update: function (st) {
          undoBtn.disabled = !st.canUndo;
          redoBtn.disabled = !st.canRedo;
          clrBtn.disabled = !st.count;
          expBtn.disabled = !st.count;
          cntLbl.textContent = st.count + " point" + (st.count === 1 ? "" : "s");
          motMean.textContent = "Mean " + (st.meanMotion || "— (2 points needed)");
          motNow.textContent = "Now " + (st.nowMotion || "— (outside the track)");
          fileLbl.textContent = st.file || "";
        }
      };
    },
    open: function () { cmd("track", { action: "editing", value: true }); },
    close: function () { cmd("track", { action: "editing", value: false }); }
  });

  // --- MAP drawer (+ ROUTE panel) ----------------------------------------------------------------
  Shell.drawers.register("map", {
    build: function (panel) {
      var row = el("div", "st-row");
      var routePanel = el("div", "st-route-panel");
      routePanel.style.display = "none";
      var routeBtn = null;
      if (live.routeAvailable !== false) {
        routeBtn = btn("ROUTE", "st-toggle", function () {
          var open = routePanel.style.display === "none";
          routePanel.style.display = open ? "flex" : "none";
          routeBtn.classList.toggle("active", open);
        });
        row.appendChild(routeBtn);
      }
      var measBtn = btn("MEASURE", "st-toggle", function () {
        state.measure = !measBtn.classList.contains("active");
        measBtn.classList.toggle("active", state.measure);
        cmd("map_tool", { action: "measure", value: state.measure });
      });
      var annBtn = btn("ANNOTATIONS", "st-toggle active", function () {
        state.annotations = !annBtn.classList.contains("active");
        annBtn.classList.toggle("active", state.annotations);
        cmd("map_tool", { action: "annotations", value: state.annotations });
      });
      row.append(measBtn, annBtn);
      if (live.nlcd) {
        var nlcdBtn = btn("LANDCOVER", "st-toggle", function () {
          var next = !nlcdBtn.classList.contains("active");
          nlcdBtn.classList.toggle("active", next);
          cmd("map_tool", { action: "landcover", value: next });
        });
        row.appendChild(nlcdBtn);
      }
      if (live.satBasemap) {
        var satBtn = btn("SAT", "st-toggle", function () {
          var next = !satBtn.classList.contains("active");
          satBtn.classList.toggle("active", next);
          cmd("map_tool", { action: "sat_basemap", value: next });
        });
        row.appendChild(satBtn);
      }
      (live.overlays || []).forEach(function (ov) {
        var b = btn(ov.label, "st-toggle", function () {
          var next = !b.classList.contains("active");
          b.classList.toggle("active", next);
          cmd("map_tool", { action: "overlay", id: ov.id, value: next });
        });
        row.appendChild(b);
      });
      panel.appendChild(row);

      if (routeBtn) {
        var oriIn = el("input", "st-input"); oriIn.placeholder = "FROM: address, lat,lon, or pick…"; oriIn.style.flex = "1";
        var destIn = el("input", "st-input"); destIn.placeholder = "TO: address, lat,lon, or pick…"; destIn.style.flex = "1";
        var oriPick = btn("⊕", "st-toggle", function () { cmd("routing", { action: "pick", which: "origin" }); });
        var oriGps = btn("◎", "", function () { cmd("routing", { action: "set_gps", which: "origin" }); });
        var oriVehSel = el("select", "st-select");
        oriVehSel.title = "Use vehicle location as origin";
        oriVehSel.addEventListener("change", function () {
          if (oriVehSel.value) { cmd("routing", { action: "set_vehicle", which: "origin", id: oriVehSel.value }); oriVehSel.value = ""; }
        });
        var destPick = btn("⊕", "st-toggle", function () { cmd("routing", { action: "pick", which: "dest" }); });
        var destGps = btn("◎", "", function () { cmd("routing", { action: "set_gps", which: "dest" }); });
        var destVehSel = el("select", "st-select");
        destVehSel.title = "Use vehicle location as destination";
        destVehSel.addEventListener("change", function () {
          if (destVehSel.value) { cmd("routing", { action: "set_vehicle", which: "dest", id: destVehSel.value }); destVehSel.value = ""; }
        });
        var r1 = el("div", "st-row"); r1.append(el("span", "st-muted", "FROM"), oriIn, oriPick, oriGps, oriVehSel);
        var r2 = el("div", "st-row"); r2.append(el("span", "st-muted", "TO  "), destIn, destPick, destGps, destVehSel);
        var goBtn = btn("GET DIRECTIONS", "primary", function () {
          cmd("routing", { action: "go", origin_text: oriIn.value, dest_text: destIn.value });
        });
        var clrBtn = btn("CLEAR", "", function () { cmd("routing", { action: "clear" }); });
        var etaBtn = btn("COPY ETA", "", function () {
          var txt = (destIn.value ? "Route to " + destIn.value + ": " : "") + sumLbl.textContent;
          if (navigator.clipboard) navigator.clipboard.writeText(txt);
          rStatus.textContent = "Copied!";
        });
        etaBtn.hidden = true;
        var rStatus = el("span", "st-muted", "");
        var r3 = el("div", "st-row"); r3.append(goBtn, clrBtn, etaBtn, rStatus);
        var sumLbl = el("div", "st-muted", ""); sumLbl.style.color = "#4A9EFF";
        var stepsUl = el("ul", "st-route-steps"); stepsUl.hidden = true;
        routePanel.append(r1, r2, r3, sumLbl, stepsUl);
        panel.appendChild(routePanel);
        ui.route = {
          show: function () {
            routePanel.style.display = "flex";
            routeBtn.classList.add("active");
          },
          update: function (r) {
            if (document.activeElement !== oriIn) oriIn.value = r.originText || "";
            if (document.activeElement !== destIn) destIn.value = r.destText || "";
            oriPick.classList.toggle("active", r.pickMode === "origin");
            destPick.classList.toggle("active", r.pickMode === "dest");
            oriGps.disabled = destGps.disabled = !r.hasGps;
            [oriVehSel, destVehSel].forEach(function (sel) {
              sel.textContent = "";
              var def = el("option", "", "Veh…"); def.value = ""; sel.appendChild(def);
              (r.vehicles || []).forEach(function (v) { var o = el("option", "", v.id); o.value = v.id; sel.appendChild(o); });
              sel.disabled = !(r.vehicles || []).length;
            });
            rStatus.textContent = r.status || "";
            sumLbl.textContent = r.summary || "";
            etaBtn.hidden = !r.summary;
            clrBtn.disabled = !r.hasRoute && !r.destText;
            stepsUl.textContent = "";
            (r.steps || []).forEach(function (s) {
              stepsUl.appendChild(el("li", "", s.icon + "  " + s.instruction + (s.distance_text ? "  —  " + s.distance_text : "")));
            });
            stepsUl.hidden = !(r.steps || []).length;
          }
        };
        Shell.command("routing", { action: "state" }).then(function (r) { if (r && ui.route) ui.route.update(r); });
      }
      ui.map = { measBtn: measBtn };
    }
  });

  // --- MONITOR recording badge in status bar (when mode === "monitor") ---------------------------
  if (Shell.config.mode === "monitor") {
    var recBtn = btn(live.recording ? "● REC" : "REC", "st-badge" + (live.recording ? " warn" : " off"), function () {
      cmd("recording", {});
    });
    recBtn.title = "Record broker traffic for ARCHIVE replay";
    ui.recBtn = recBtn;
  }
  function attachMonitorBadge() {
    if (!ui.recBtn || ui.recBtn.parentNode) return;
    var stPill = document.getElementById("st-status");
    if (stPill) stPill.insertBefore(ui.recBtn, document.getElementById("st-layers"));
  }

  // --- Loop timeline & shortcuts -----------------------------------------------------------------
  Shell.setLoopAvailable(true);
  Shell.timeline.on("play", function () { cmd("timeline", { action: "play" }); });
  Shell.timeline.on("step", function (delta) { cmd("timeline", { action: "step", value: delta }); });
  Shell.timeline.on("scrub", function (epochMs) { cmd("timeline", { action: "scrub", value: epochMs }); });
  Shell.timeline.on("live", function () { cmd("timeline", { action: "live" }); });
  Shell.timeline.on("speed", function (idx) { cmd("timeline", { action: "speed", value: idx }); });

  Shell.nav.on("expand", function () {
    Shell.drawers.open("map");
    if (ui.route) ui.route.show();
  });
  Shell.nav.on("clear", function () { cmd("routing", { action: "clear" }); });

  Shell.actions.register("loop", function () { cmd("radar", { action: "loop", value: !state.radarFrames.looping }); });
  Shell.actions.register("frame_prev", function () {
    var n = state.radarFrames.times.length;
    if (n) cmd("radar", { action: "frame", value: (state.radarFrames.frame - 1 + n) % n });
  });
  Shell.actions.register("frame_next", function () {
    var n = state.radarFrames.times.length;
    if (n) cmd("radar", { action: "frame", value: (state.radarFrames.frame + 1) % n });
  });
  Shell.actions.register("sounding", function () { Shell.drawers.open("sounding"); });
  Shell.actions.register("measure", function () {
    state.measure = !state.measure;
    if (ui.map && ui.map.measBtn) ui.map.measBtn.classList.toggle("active", state.measure);
    cmd("map_tool", { action: "measure", value: state.measure });
  });
  Shell.actions.register("annotate", function () { Shell.drawers.toggle("annotate"); });
  Shell.actions.register("track", function () { Shell.drawers.toggle("track"); });
  Shell.actions.register("track_point_at_marker", function () { cmd("track", { action: "add_at_marker" }); });
  Shell.actions.register("track_delete", function () { cmd("track", { action: "delete" }); });
  Shell.actions.register("track_undo", function () { cmd("track", { action: "undo" }); });
  Shell.actions.register("track_redo", function () { cmd("track", { action: "redo" }); });
  Shell.actions.register("screenshot", function () {
    var m = window._stormMap;
    if (!m || !m.getCanvas) return;
    var a = document.createElement("a");
    a.href = m.getCanvas().toDataURL("image/png");
    a.download = "storm-" + new Date().toISOString().replace(/[:.]/g, "-") + ".png";
    a.click();
  });

  // --- Context menu actions (matches session/context_menu.py) ------------------------------------
  Shell.contextActions.sounding_hrrr = function (lat, lon) { cmd("sounding", { action: "hrrr", value: { lat: lat, lon: lon } }); };
  Shell.contextActions.sounding_raob = function (id) { cmd("sounding", { action: "obs", value: { id: id } }); };
  Shell.contextActions.sounding_provider = function () { cmd("sounding", { action: "provider" }); };
  Shell.contextActions.hazard_text = function (features) { cmd("hazards", { action: "click", value: features }); };
  Shell.contextActions.radar_site = function (site) { cmd("radar", { action: "site", value: site }); };
  Shell.contextActions.vehicle_follow = function (id) { cmd("vehicles", { action: "follow", id: id, value: true }); };
  Shell.contextActions.vehicle_center = function (id) { cmd("vehicles", { action: "focus", id: id }); };
  Shell.contextActions.vehicle_timeseries = function (id) { openTimeseries(id); };
  Shell.contextActions.measure_from = function (lat, lon) {
    state.measure = true;
    if (ui.map && ui.map.measBtn) ui.map.measBtn.classList.add("active");
    cmd("map_tool", { action: "measure_from", value: [lat, lon] });
  };
  Shell.contextActions.route_to = function (lat, lon) {
    Shell.drawers.open("map");
    if (ui.route) ui.route.show();
    cmd("routing", { action: "set_point", which: "dest", lat: lat, lon: lon });
  };
  Shell.contextActions.route_from = function (lat, lon) {
    Shell.drawers.open("map");
    if (ui.route) ui.route.show();
    cmd("routing", { action: "set_point", which: "origin", lat: lat, lon: lon });
  };
  Shell.contextActions.private_pin = function (lat, lon) {
    if (window.stormAddPrivatePin) window.stormAddPrivatePin(lat, lon);
  };
  Shell.contextActions.annotation_place = function (typeKey, lat, lon) {
    if (typeKey === "fork") cmd("annotate", { action: "place", type_key: "fork", lat: lat, lon: lon });
    else showAnnotationPlaceDialog({ type_key: typeKey, lat: lat, lon: lon });
  };
  Shell.contextActions.draw_from = function (typeKey, lat, lon) {
    Shell.drawers.open("annotate");
    cmd("annotate", { action: "draw_from", type_key: typeKey, lat: lat, lon: lon });
  };
  Shell.contextActions.annotation_edit = function (id) { cmd("annotate", { action: "open_edit", id: id }); };
  Shell.contextActions.annotation_move = function (id) { cmd("annotate", { action: "begin_move", id: id }); };
  Shell.contextActions.annotation_delete = function (id) {
    var msg = "Delete this annotation?" + (Shell.config.viewer ? "" : " It is removed for the whole team.");
    Shell.dialog.confirm("Delete", msg, "Delete").then(function (ok) { if (ok) cmd("annotate", { action: "edit", id: id, op: "delete" }); });
  };
  Shell.contextActions.drawing_edit = function (id) { cmd("annotate", { action: "open_edit_drawing", id: id }); };
  Shell.contextActions.drawing_move = function (id) { cmd("annotate", { action: "begin_drawing_move", id: id }); };
  Shell.contextActions.drawing_delete = function (id) {
    var msg = "Delete this drawing?" + (Shell.config.viewer ? "" : " It is removed for the whole team.");
    Shell.dialog.confirm("Delete", msg, "Delete").then(function (ok) { if (ok) cmd("annotate", { action: "edit_drawing", id: id, op: "delete" }); });
  };
  Shell.contextActions.cone_edit = function (id) { cmd("annotate", { action: "open_edit_cone", id: id }); };
  Shell.contextActions.cone_move = function (id) { cmd("annotate", { action: "begin_cone_move", id: id }); };
  Shell.contextActions.cone_delete = function (id) {
    var msg = "Delete this storm cone?" + (Shell.config.viewer ? "" : " It is removed for the whole team.");
    Shell.dialog.confirm("Delete", msg, "Delete").then(function (ok) { if (ok) cmd("annotate", { action: "edit_cone", id: id, op: "delete" }); });
  };
  Shell.contextActions.track_point_select = function (id) { cmd("track", { action: "select", point_id: id }); };
  Shell.contextActions.track_point_delete = function (id) { cmd("track", { action: "delete", point_id: id }); };
  Shell.contextActions.track_marker_add = function (lat, lon) { cmd("track", { action: "marker_add", lat: lat, lon: lon }); };
  Shell.contextActions.track_marker_rename = function () {
    openModal(function (dlg, close) {
      dlg.appendChild(el("h2", "", "Rename Marker"));
      var inp = el("input", "st-input"); inp.placeholder = "New label for marker"; inp.style.width = "100%"; inp.style.marginBottom = "12px";
      var act = el("div", "st-actions");
      act.append(btn("Cancel", "", close), btn("Save", "primary", function () {
        cmd("track", { action: "marker_rename", label: inp.value }); close();
      }));
      dlg.append(inp, act);
    });
  };
  Shell.contextActions.track_marker_remove = function () { cmd("track", { action: "marker_remove" }); };

  // --- Live VAD Wind Profile modal ---------------------------------------------------------------
  function openVadModal() {
    cmd("vad", { action: "fetch" });
    if (ui.vadDlg) return;
    var dlg = ui.vadDlg = el("dialog", "st-dialog wide");
    dlg.appendChild(el("h2", "", "NEXRAD VAD Wind Profile"));
    var bar = el("div", "st-row");
    var viewMode = "hodograph";
    var viewH = btn("HODOGRAPH", "st-toggle active", function () { viewMode = "hodograph"; syncView(); draw(); });
    var viewT = btn("TIME-HEIGHT", "st-toggle", function () { viewMode = "time_height"; syncView(); draw(); });
    function syncView() { viewH.classList.toggle("active", viewMode === "hodograph"); viewT.classList.toggle("active", viewMode === "time_height"); }
    var idxSl = el("input", "st-slider"); idxSl.type = "range"; idxSl.min = 0; idxSl.max = 0; idxSl.value = 0;
    var timeLbl = el("span", "st-chip-row", "--:--Z");
    bar.append(viewH, viewT, idxSl, timeLbl);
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
        ctx.fillText(d && d.empty ? "No VAD profiles available" : "Fetching VAD wind profiles…", 20, 40);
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
            var t = Math.max(0, Math.min(1, spd / 70));
            ctx.fillStyle = "rgb(" + Math.round(40 + 210 * t) + "," + Math.round(60 + 150 * (1 - Math.abs(t - 0.5) * 2)) + "," + Math.round(220 * (1 - t)) + ")";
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
      if (data.title) dlg.querySelector("h2").textContent = data.title;
      if (data.profiles) {
        idxSl.max = Math.max(0, data.profiles.length - 1);
        idxSl.value = String(data.activeIndex || 0);
      }
      draw();
    };
    idxSl.addEventListener("input", draw);
    dlg.addEventListener("close", function () { ui.vadDlg = null; ui.updateVad = null; dlg.remove(); });
    document.body.appendChild(dlg);
    dlg.showModal();
  }

  // --- Server event stream -----------------------------------------------------------------------
  Shell.on("ready", function () {
    attachMonitorBadge();
    syncActiveLayers();
  });
  Shell.on("event", function (msg) {
    if (msg.fn && ALLOWED_FN[msg.fn] && typeof window[msg.fn] === "function") {
      try { window[msg.fn].apply(null, msg.args || []); } catch (e) { console.warn(msg.fn, e); }
      if (Shell.layerOrder) Shell.layerOrder.changed();
    }
    if (msg.radar_state) {
      state.radar = msg.radar_state;
      updateRadarUI(msg.radar_state);
      syncActiveLayers();
    }
    if (msg.radar_frames) state.radarFrames = msg.radar_frames;
    if ("timeline" in msg) {
      Shell.timeline.set(msg.timeline);
      if (Shell.layerOrder) Shell.layerOrder.place();
    }
    if (msg.satellite_state) {
      state.sat = msg.satellite_state;
      updateSatUI(msg.satellite_state);
      syncActiveLayers();
    }
    if (msg.hazards_state) updateHazardsUI(msg.hazards_state);
    if (msg.hazards_legend) {
      state.hazards.active = msg.hazards_legend.active || [];
      state.hazards.phenoms = msg.hazards_legend.phenoms || [];
      renderHazardLegend();
    }
    if ("surface_asos" in msg) {
      state.surfaceAsos = !!msg.surface_asos;
      if (ui.surface) {
        ui.surface.asosBtn.classList.toggle("active", state.surfaceAsos);
        ui.surface.boxLink.hidden = !state.surfaceAsos;
      }
      syncActiveLayers();
    }
    if (msg.surface_status && ui.surface) ui.surface.statusLbl.textContent = msg.surface_status;
    if (msg.vad_data) { if (!ui.vadDlg) openVadModal(); if (ui.updateVad) ui.updateVad(msg.vad_data); }
    if (msg.hazard_text && msg.hazard_text.title) {
      Shell.dialog.message(msg.hazard_text.title, msg.hazard_text.text || "");
    }
    if (msg.sounding_data) showSoundingModal(msg.sounding_data);
    if (msg.vehicles_list) { state.vehicles = msg.vehicles_list; renderVehicles(); }
    if ("local_scan" in msg) {
      state.localScan = msg.local_scan;
      if (ui.vehicles && ui.vehicles.myScanBtn) {
        ui.vehicles.myScanBtn.classList.toggle("active", !!msg.local_scan);
        ui.vehicles.myScanBtn.textContent = msg.local_scan ? "SCAN ON" : "SCAN";
      }
    }
    if (typeof msg.annotate_tool === "string" && ui.annotate) ui.annotate.setActive(msg.annotate_tool);
    if (msg.annotate_place_dialog) showAnnotationPlaceDialog(msg.annotate_place_dialog);
    if (msg.annotation_edit_dialog) showAnnotationEditDialog(msg.annotation_edit_dialog);
    if (msg.annotation_move_confirm) {
      var am = msg.annotation_move_confirm;
      Shell.dialog.confirm("Confirm Move",
        "Move from " + Number(am.old_lat).toFixed(4) + ", " + Number(am.old_lon).toFixed(4) +
        "\n       to " + Number(am.lat).toFixed(4) + ", " + Number(am.lon).toFixed(4),
        "Move").then(function (ok) { cmd("annotate", { action: "move_resolve", id: am.id, lat: am.lat, lon: am.lon, accepted: ok }); });
    }
    if (msg.drawing_finish_dialog) showDrawingFinishDialog(msg.drawing_finish_dialog);
    if (msg.drawing_edit_dialog) showDrawingEditDialog(msg.drawing_edit_dialog);
    if (msg.drawing_move_confirm) {
      var dm = msg.drawing_move_confirm;
      Shell.dialog.confirm("Confirm Move", "Move drawing " + (dm.title || dm.drawing_type) + " to new location?",
        "Move").then(function (ok) { cmd("annotate", { action: "move_drawing_resolve", id: dm.id, coordinates: dm.coordinates, accepted: ok }); });
    }
    if (msg.cone_edit_dialog) showConeEditDialog(msg.cone_edit_dialog);
    if (msg.cone_motion_confirm) {
      var cm = msg.cone_motion_confirm;
      var warnTxt = cm.speed_kts > 120 ? "\nCalculated speed is unusually high — confirm only if same feature." : "";
      Shell.dialog.confirm("Confirm Storm Motion",
        "Fixes " + cm.first_time + " → " + cm.second_time + "\nDistance " + Number(cm.distance_nm).toFixed(1) + " nm" +
        "\nSpeed " + Math.round(cm.speed_kts) + " kts   Heading " + Math.round(cm.heading) + "°" + warnTxt,
        "Create Cone").then(function (ok) { if (ok) cmd("annotate", { action: "cone_from_fix", lat: cm.lat, lon: cm.lon }); });
    }
    if (msg.cone_move_confirm) {
      var km = msg.cone_move_confirm;
      Shell.dialog.confirm("Confirm Move",
        "Move storm cone from " + Number(km.old_lat).toFixed(4) + ", " + Number(km.old_lon).toFixed(4) +
        "\n                  to " + Number(km.lat).toFixed(4) + ", " + Number(km.lon).toFixed(4),
        "Move").then(function (ok) { cmd("annotate", { action: "move_cone_resolve", id: km.id, lat: km.lat, lon: km.lon, accepted: ok }); });
    }
    if (msg.cone_place_confirm) {
      var cp = msg.cone_place_confirm;
      Shell.dialog.confirm("Confirm Storm Cone",
        "LAT " + Number(cp.lat).toFixed(4) + "   LON " + Number(cp.lon).toFixed(4) +
        "\nSpeed " + Math.round(cp.speed_kts) + " kts   Heading " + Math.round(cp.heading) + "°",
        "Place Cone").then(function (ok) { if (ok) cmd("annotate", { action: "cone_from_params", lat: cp.lat, lon: cp.lon, heading: cp.heading, speed_kts: cp.speed_kts }); });
    }
    if (msg.routing_state && ui.route) ui.route.update(msg.routing_state);
    if (msg.open_drawer === "route" && ui.route) { Shell.drawers.open("map"); ui.route.show(); }
    if ("status_nav" in msg && Shell.nav) {
      if (msg.status_nav && msg.status_nav.step) Shell.nav.update(msg.status_nav.step, msg.status_nav.summary || "");
      else Shell.nav.clear();
    }
    if (msg.track_state && ui.track) ui.track.update(msg.track_state);
    if (msg.recording_state && ui.recBtn) {
      var on = !!msg.recording_state.enabled;
      ui.recBtn.textContent = on ? "● REC" : "REC";
      ui.recBtn.className = "st-badge " + (on ? "warn" : "off");
    }
  });
})();
