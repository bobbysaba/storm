// Video Studio panel, CaseStrip & MovieTimeline canvases, keyframe inspector,
// Save Frame, and D9 WebCodecs MP4 / server Pillow GIF+PNG capture & export.
(function () {
  "use strict";

  var Shell = window.StormShell;
  if (!Shell) return;

  var ORANGE = "#FF9F1C", CYAN = "#00B4D8", RED = "#FF5C5C", VIOLET = "#A88BFF";
  var TEXT = "#E8EDF5", MUTED = "#8A94A6", DIM = "#5C6475", BORDER = "#2E3548", BG_DEEP = "#0D0E14";

  var ui = { built: false, open: false, state: null, playing: false, playTimer: 0, lastTick: 0, flashTimer: 0 };
  var caseZoomS = null, tlLeft = 0, tlScale = 40; // px per movie second
  var exportAbort = null;

  function tokenHeaders(extra) {
    var m = document.querySelector('meta[name="storm-token"]');
    var h = extra ? Object.assign({}, extra) : {};
    if (m && m.content) h["X-Storm-Token"] = m.content;
    return h;
  }

  function cmd(action, extra) {
    return window.stormCommand("studio", Object.assign({ action: action }, extra || {}));
  }

  function el(tag, cls, text) {
    var d = document.createElement(tag);
    if (cls) d.className = cls;
    if (text != null) d.textContent = text;
    return d;
  }

  function btn(text, cls, fn, tip) {
    var b = el("button", cls || "", text);
    b.type = "button";
    if (tip) b.title = tip;
    if (fn) b.addEventListener("click", fn);
    return b;
  }

  function movieClock(s) {
    s = Math.max(0, Number(s) || 0);
    var m = Math.floor(s / 60);
    return m + ":" + (s - 60 * m).toFixed(1).padStart(4, "0");
  }

  function spanText(sec) {
    sec = Math.abs(sec);
    if (sec < 90) return Math.round(sec) + " s";
    if (sec < 5400) return Math.round(sec / 60) + " min";
    return (sec / 3600).toFixed(1) + " h";
  }

  function fmtUtc(iso) {
    if (!iso) return "";
    var d = new Date(iso);
    if (isNaN(d.getTime())) return iso;
    return d.toISOString().replace(".000", "");
  }

  function readMapView() {
    var m = window._stormMap;
    if (!m) return { lon: -97.5, lat: 35.3, zoom: 7, bearing: 0, pitch: 0 };
    var c = m.getCenter();
    return { lon: c.lng, lat: c.lat, zoom: m.getZoom(), bearing: m.getBearing(), pitch: m.getPitch() };
  }

  function applyMapView(v, zoomOffset) {
    var m = window._stormMap;
    if (!m || !v) return;
    m.jumpTo({
      center: [v.lon, v.lat],
      zoom: v.zoom + (zoomOffset || 0),
      bearing: v.bearing || 0,
      pitch: v.pitch || 0
    });
  }

  function grabThumbB64() {
    try {
      var m = window._stormMap;
      if (!m || !m.getCanvas) return null;
      var src = m.getCanvas();
      var c = document.createElement("canvas");
      c.width = 224; c.height = 126;
      c.getContext("2d").drawImage(src, 0, 0, c.width, c.height);
      return c.toDataURL("image/png");
    } catch (_e) { return null; }
  }

  function flash(txt) {
    if (!ui.hint) return;
    clearTimeout(ui.flashTimer);
    ui.hint.textContent = txt || "";
    ui.hint.style.color = ORANGE;
    ui.flashTimer = setTimeout(function () { if (ui.hint) ui.hint.textContent = ""; }, 5000);
  }

  // ---- Build Studio panel DOM ---------------------------------------------
  function buildPanel() {
    if (ui.built) return;
    ui.built = true;

    var panel = ui.panel = el("section", "st-pill");
    panel.id = "studio-panel";
    panel.hidden = true;

    // Header row
    var head = el("div", "st-stu-row st-stu-head");
    var badge = el("span", "st-stu-brand", "● VIDEO STUDIO");
    var nameIn = ui.nameIn = el("input", "st-stu-input");
    nameIn.style.width = "160px";
    nameIn.title = "The movie's name: used for its file names";
    nameIn.addEventListener("change", function () { cmd("settings", { name: nameIn.value }); });
    var undoB = ui.undoB = btn("Undo", "st-chip", function () { cmd("undo"); }, "Undo (Ctrl+Z)");
    var redoB = ui.redoB = btn("Redo", "st-chip", function () { cmd("redo"); }, "Redo (Ctrl+Shift+Z)");
    var sum = ui.summary = el("span", "st-stu-summary", "");
    var closeB = btn("✕ Close Studio", "st-chip st-stu-close", closeStudio, "Back to archive bar (Esc)");
    head.append(
      badge, nameIn,
      btn("Open…", "st-chip", openProjectDialog, "Open a saved studio project"),
      btn("Save", "st-chip", function () { saveProject(false); }, "Save project"),
      btn("Save As…", "st-chip", function () { saveProject(true); }),
      btn("New", "st-chip", newProject, "Start an empty project"),
      undoB, redoB, sum, closeB
    );

    // Case clock row
    var caseRow = el("div", "st-stu-row");
    var cTag = el("span", "st-stu-ctag", "CASE CLOCK");
    var cCan = ui.caseCanvas = el("canvas", "st-stu-canvas");
    cCan.height = 40;
    var cZoom = ui.caseZoom = el("select", "st-select");
    [["Session", ""], ["6 h", "21600"], ["2 h", "7200"], ["30 min", "1800"]].forEach(function (pair) {
      var o = el("option", "", pair[0]); o.value = pair[1]; cZoom.appendChild(o);
    });
    cZoom.addEventListener("change", function () { caseZoomS = cZoom.value ? Number(cZoom.value) : null; drawCaseStrip(); });
    var clockIn = ui.clockIn = el("input", "st-stu-input");
    clockIn.style.width = "175px";
    clockIn.title = "Case time (UTC ISO, press Enter)";
    clockIn.addEventListener("keydown", function (e) {
      if (e.key === "Enter") {
        cmd("prepare_frame", { time_iso: clockIn.value.trim() }).then(function () { return cmd("state"); }).then(applyState)
          .catch(function (err) { flash(err.message); });
      }
    });
    caseRow.append(
      cTag, cCan, cZoom,
      btn("◀ scan", "st-chip", function () { window.stormCommand("archive", { action: "scan_prev" }); }, "Previous radar scan ( , )"),
      btn("−1m", "st-chip", function () { nudgeCaseClock(-60); }),
      clockIn,
      btn("+1m", "st-chip", function () { nudgeCaseClock(60); }),
      btn("scan ▶", "st-chip", function () { window.stormCommand("archive", { action: "scan_next" }); }, "Next radar scan ( . )")
    );

    // Transport row
    var trRow = el("div", "st-stu-row");
    var addB = btn("◆ Add Keyframe", "st-chip st-stu-primary", addKeyframe, "Record clock and view at playhead (K)");
    var playB = ui.playB = btn("▶ Play", "st-chip st-stu-primary", togglePlay, "Preview movie (Space)");
    var mTime = ui.movieTime = el("span", "st-stu-mtime", "0:00.0 / 0:00.0");
    var loopL = el("label", "st-stu-chk");
    var loopIn = ui.loopIn = el("input"); loopIn.type = "checkbox";
    loopL.append(loopIn, document.createTextNode(" loop"));
    var hint = ui.hint = el("span", "st-stu-hint", "");
    var lenIn = ui.lenIn = el("input", "st-stu-input");
    lenIn.type = "number"; lenIn.min = "0.5"; lenIn.max = "3600"; lenIn.step = "0.5"; lenIn.style.width = "64px";
    lenIn.addEventListener("change", function () {
      var v = Number(lenIn.value);
      if (v >= 0.5) cmd("retime", { duration: v }).then(applyState);
    });
    trRow.append(
      addB,
      btn("⏮", "st-chip", function () { seekMovie(0, true); }, "Start (Home)"),
      btn("◆◀", "st-chip", function () { stepKeyframe(-1); }, "Previous keyframe ( [ )"),
      playB,
      btn("▶◆", "st-chip", function () { stepKeyframe(1); }, "Next keyframe ( ] )"),
      btn("⏭", "st-chip", function () { seekMovie(ui.state ? ui.state.duration : 0, true); }, "End (End)"),
      mTime, loopL, hint,
      el("span", "st-muted", "Movie"),
      btn("½×", "st-chip", function () { cmd("retime", { factor: 2.0 }).then(applyState); }),
      btn("2×", "st-chip", function () { cmd("retime", { factor: 0.5 }).then(applyState); }),
      lenIn, el("span", "st-muted", "s"),
      btn("−", "st-chip", function () { zoomTimeline(1 / 1.5); }),
      btn("Fit", "st-chip", fitTimeline),
      btn("+", "st-chip", function () { zoomTimeline(1.5); })
    );

    // MovieTimeline canvas
    var tlCan = ui.tlCanvas = el("canvas", "st-stu-canvas st-stu-tl");
    tlCan.height = 68;

    // Bottom split: Keyframe Inspector | Export Settings
    var bot = el("div", "st-stu-bottom");
    var insp = ui.insp = el("div", "st-stu-box st-stu-insp");
    var inspEmpty = ui.inspEmpty = el("div", "st-muted", "No keyframes — move clock and view, then press K");
    var inspEdit = ui.inspEdit = el("div", "st-stu-insp-grid");
    inspEdit.hidden = true;
    var thumb = ui.thumb = el("img", "st-stu-thumb");
    thumb.alt = "";
    var kfTitle = ui.kfTitle = el("strong", "", "KEYFRAME");
    kfTitle.style.color = ORANGE;
    var kfTimeIn = ui.kfTimeIn = el("input", "st-stu-input");
    kfTimeIn.style.width = "175px";
    kfTimeIn.addEventListener("keydown", function (e) {
      if (e.key === "Enter" && ui.state && ui.state.selectedIndex >= 0) {
        cmd("edit_keyframe", { index: ui.state.selectedIndex, time_iso: kfTimeIn.value.trim() }).then(applyState)
          .catch(function (err) { flash(err.message); });
      }
    });
    var kfRadar = ui.kfRadar = el("span", "st-muted", "");
    var useRadarB = ui.useRadarB = btn("Use current", "st-chip", function () {
      if (ui.state && ui.state.selectedIndex >= 0) cmd("use_radar", { index: ui.state.selectedIndex }).then(applyState);
    });
    var r0 = el("div", "st-stu-row");
    r0.append(
      kfTitle, kfTimeIn, kfRadar, useRadarB,
      btn("Retake", "st-chip", retakeSelected),
      btn("Delete", "st-chip", function () { deleteSelected(false); })
    );
    var nextLbl = ui.nextLbl = el("span", "st-muted", "");
    var spdIn = ui.spdIn = el("input", "st-stu-input"); spdIn.type = "number"; spdIn.min = "0.1"; spdIn.step = "10"; spdIn.style.width = "64px";
    spdIn.addEventListener("change", function () {
      var x = Number(spdIn.value);
      if (x > 0 && ui.state && ui.state.selectedIndex >= 0) cmd("edit_keyframe", { index: ui.state.selectedIndex, speed: x }).then(applyState);
    });
    var spdAllB = ui.spdAllB = btn("Use for all", "st-chip", function () {
      var x = Number(spdIn.value);
      if (x > 0 && ui.state && ui.state.selectedIndex >= 0) cmd("edit_keyframe", { index: ui.state.selectedIndex, speed_all: x }).then(applyState);
    });
    var segLenIn = ui.segLenIn = el("input", "st-stu-input"); segLenIn.type = "number"; segLenIn.min = "0.1"; segLenIn.step = "0.5"; segLenIn.style.width = "64px";
    segLenIn.addEventListener("change", function () {
      var v = Number(segLenIn.value);
      if (v >= 0.1 && ui.state && ui.state.selectedIndex >= 0) cmd("edit_keyframe", { index: ui.state.selectedIndex, length: v }).then(applyState);
    });
    var easeSel = ui.easeSel = el("select", "st-select");
    [["smooth", "smooth"], ["linear", "steady"], ["ease-in", "speeds up"], ["ease-out", "slows down"]].forEach(function (pair) {
      var o = el("option", "", pair[1]); o.value = pair[0]; easeSel.appendChild(o);
    });
    easeSel.addEventListener("change", function () {
      if (ui.state && ui.state.selectedIndex >= 0) cmd("edit_keyframe", { index: ui.state.selectedIndex, easing: easeSel.value }).then(applyState);
    });
    var holdIn = ui.holdIn = el("input", "st-stu-input"); holdIn.type = "number"; holdIn.min = "0"; holdIn.max = "120"; holdIn.step = "0.5"; holdIn.style.width = "54px";
    holdIn.addEventListener("change", function () {
      if (ui.state && ui.state.selectedIndex >= 0) cmd("edit_keyframe", { index: ui.state.selectedIndex, hold: Number(holdIn.value) || 0 }).then(applyState);
    });
    var moveInfo = ui.moveInfo = el("span", "st-muted", "");
    var r1 = el("div", "st-stu-row");
    r1.append(nextLbl, spdIn, spdAllB, segLenIn, el("span", "st-muted", "camera"), easeSel, el("span", "st-muted", "pause"), holdIn, el("span", "st-muted", "s"), moveInfo);
    var rCol = el("div", "st-stu-insp-rows");
    rCol.append(r0, r1);
    inspEdit.append(thumb, rCol);
    insp.append(inspEmpty, inspEdit);

    var out = el("div", "st-stu-box st-stu-out");
    var fmtSel = ui.fmtSel = el("select", "st-select");
    [["MP4", "mp4"], ["GIF", "gif"], ["PNG", "png"]].forEach(function (p) {
      var o = el("option", "", p[0]); o.value = p[1]; fmtSel.appendChild(o);
    });
    var resSel = ui.resSel = el("select", "st-select");
    var fpsSel = ui.fpsSel = el("select", "st-select");
    [24, 30, 60].forEach(function (f) { var o = el("option", "", f + " fps"); o.value = String(f); fpsSel.appendChild(o); });
    var stepSel = ui.stepSel = el("select", "st-select");
    [["smooth", "clock: smooth"], ["1 min", "clock: 1 min"], ["5 min", "clock: 5 min"], ["radar scans", "clock: scans"]].forEach(function (p) {
      var o = el("option", "", p[1]); o.value = p[0]; stepSel.appendChild(o);
    });
    var ovTime = ui.ovTime = el("input"); ovTime.type = "checkbox";
    var ovData = ui.ovData = el("input"); ovData.type = "checkbox";
    var ovLegend = ui.ovLegend = el("input"); ovLegend.type = "checkbox";
    function syncOut() {
      cmd("settings", {
        format: fmtSel.value,
        resolution: resSel.value,
        fps: Number(fpsSel.value),
        time_step: stepSel.value,
        overlays: { time_stamp: ovTime.checked, status_line: ovData.checked, legend: ovLegend.checked }
      }).then(applyState);
    }
    [fmtSel, resSel, fpsSel, stepSel, ovTime, ovData, ovLegend].forEach(function (w) { w.addEventListener("change", syncOut); });
    var o0 = el("div", "st-stu-row"); o0.append(fmtSel, resSel, fpsSel);
    var o1 = el("div", "st-stu-row");
    var lt = el("label", "st-stu-chk"); lt.append(ovTime, document.createTextNode(" time"));
    var ld = el("label", "st-stu-chk"); ld.append(ovData, document.createTextNode(" data"));
    var ll = el("label", "st-stu-chk"); ll.append(ovLegend, document.createTextNode(" legend"));
    o1.append(stepSel, lt, ld, ll);
    var oCols = el("div", "st-stu-out-cols"); oCols.append(o0, o1);
    var oBtns = el("div", "st-stu-out-btns");
    ui.exportB = btn("Export Movie…", "st-chip st-stu-primary", exportMovie);
    oBtns.append(btn("Save Frame…", "st-chip", saveSingleFrame), ui.exportB);
    out.append(oCols, oBtns);

    bot.append(insp, out);
    panel.append(head, caseRow, trRow, tlCan, bot);
    document.body.appendChild(panel);

    wireCaseCanvas(cCan);
    wireTimelineCanvas(tlCan);
  }

  function nudgeCaseClock(sec) {
    if (!ui.state) return;
    var iso = new Date((ui.state.clockEpoch + sec) * 1000).toISOString();
    cmd("prepare_frame", { time_iso: iso }).then(function () { return cmd("state"); }).then(applyState);
  }

  function studioShortcutHandlers() {
    return {
      play: togglePlay,
      step_back: function () { nudgePlayhead(-1 / (ui.state ? ui.state.fps : 30)); },
      step_forward: function () { nudgePlayhead(1 / (ui.state ? ui.state.fps : 30)); },
      skip_start: function () { seekMovie(0, true); },
      skip_end: function () { seekMovie(ui.state ? ui.state.duration : 0, true); },
      track_delete: function () { deleteSelected(false); },
      sounding: addKeyframe,
      track_undo: function () { cmd("undo").then(applyState); },
      track_redo: function () { cmd("redo").then(applyState); }
    };
  }

  function onExtraKey(e) {
    if (!ui.open || e.defaultPrevented) return;
    if (e.target && e.target.matches && e.target.matches("input, select, textarea")) return;
    if (document.querySelector("dialog[open]")) return;
    if (e.key === "[") { e.preventDefault(); stepKeyframe(-1); }
    else if (e.key === "]") { e.preventDefault(); stepKeyframe(1); }
    else if (e.key === ",") { e.preventDefault(); window.stormCommand("archive", { action: "scan_prev" }); }
    else if (e.key === ".") { e.preventDefault(); window.stormCommand("archive", { action: "scan_next" }); }
    else if (e.key === "Backspace" || e.key === "Delete") { e.preventDefault(); deleteSelected(false); }
    else if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "z") {
      e.preventDefault();
      cmd(e.shiftKey ? "redo" : "undo").then(applyState);
    }
  }
  document.addEventListener("keydown", onExtraKey, true);

  function openStudio() {
    buildPanel();
    cmd("open").then(function (st) {
      ui.open = true;
      ui.panel.hidden = false;
      var ar = document.getElementById("ar-controls");
      if (ar) ar.hidden = true;
      Shell.setStudioActive(true, studioShortcutHandlers());
      applyState(st);
      fitTimeline();
    });
  }

  function closeStudio() {
    stopPlay();
    ui.open = false;
    if (ui.panel) ui.panel.hidden = true;
    var ar = document.getElementById("ar-controls");
    if (ar) ar.hidden = false;
    Shell.setStudioActive(false, {});
    cmd("close").catch(function () {});
  }

  Shell.escapers.unshift(function () {
    if (ui.open) { closeStudio(); return true; }
    return false;
  });

  function applyState(st) {
    if (!st) return;
    ui.state = st;
    if (!ui.built) return;
    if (document.activeElement !== ui.nameIn) ui.nameIn.value = st.name || "movie";
    ui.undoB.disabled = !st.canUndo;
    ui.redoB.disabled = !st.canRedo;
    var n = st.keyframes.length;
    ui.summary.textContent = n
      ? (st.name + (st.dirty ? " •" : "") + " · " + n + " kf · " + movieClock(st.duration) + (n >= 2 ? " · " + st.distinctFrames + "/" + st.totalFrames + " frames" : ""))
      : "";
    ui.clockIn.value = fmtUtc(new Date(st.clockEpoch * 1000).toISOString());
    ui.movieTime.textContent = movieClock(st.playhead) + " / " + movieClock(st.duration);
    if (document.activeElement !== ui.lenIn) ui.lenIn.value = String(Math.max(0.5, st.duration).toFixed(1));
    ui.lenIn.disabled = n < 2;
    ui.exportB.disabled = n < 2;
    ui.playB.disabled = n < 2;

    if (!ui.resSel.options.length && st.resolutions) {
      st.resolutions.forEach(function (r) {
        var o = el("option", "", r.label); o.value = r.key; o.title = r.key; ui.resSel.appendChild(o);
      });
    }
    ui.fmtSel.value = st.format || "mp4";
    ui.resSel.value = st.resolution || "1080p (1920×1080)";
    ui.fpsSel.value = String(st.fps || 30);
    ui.stepSel.value = st.timeStep || "1 min";
    if (st.overlays) {
      ui.ovTime.checked = !!st.overlays.time_stamp;
      ui.ovData.checked = !!st.overlays.status_line;
      ui.ovLegend.checked = !!st.overlays.legend;
    }

    var sel = st.selectedIndex >= 0 ? st.keyframes[st.selectedIndex] : null;
    ui.inspEmpty.hidden = !!sel;
    ui.inspEdit.hidden = !sel;
    if (sel) {
      ui.kfTitle.textContent = "KEYFRAME " + (sel.index + 1) + " OF " + n;
      if (document.activeElement !== ui.kfTimeIn) ui.kfTimeIn.value = fmtUtc(sel.timeIso);
      ui.thumb.src = sel.thumbUrl || "";
      ui.thumb.hidden = !sel.thumbUrl;
      ui.kfRadar.textContent = sel.radarText ? ("radar " + sel.radarText) : "radar: as on screen";
      ui.useRadarB.hidden = !st.currentRadar || (JSON.stringify(sel.radar) === JSON.stringify(st.currentRadar));
      ui.holdIn.value = String(sel.hold);
      ui.easeSel.value = sel.easing;
      ui.easeSel.hidden = !sel.hasMove;
      var timed = sel.hasMove && sel.segCaseSeconds !== 0;
      ui.nextLbl.textContent = sel.hasMove ? ("TO " + (sel.index + 2) + (timed ? "" : " · camera")) : "";
      ui.spdIn.hidden = !timed;
      ui.spdAllB.hidden = !(timed && n > 2);
      ui.segLenIn.hidden = !(sel.hasMove && !timed);
      if (timed) ui.spdIn.value = String(Math.abs(sel.segSpeed).toFixed(1));
      if (sel.hasMove && !timed) ui.segLenIn.value = String(sel.segLength.toFixed(1));
      ui.moveInfo.textContent = sel.hasMove ? (sel.segLength.toFixed(1) + " s" + (sel.pace ? " · " + sel.pace : "")) : "";
    }
    drawCaseStrip();
    drawTimeline();
  }

  function addKeyframe() {
    stopPlay();
    cmd("add_keyframe", { view: readMapView(), thumb_png_b64: grabThumbB64() }).then(function (res) {
      if (res.flash) flash(res.flash);
      applyState(res.state || res);
    });
  }

  function retakeSelected() {
    if (!ui.state || ui.state.selectedIndex < 0) return;
    cmd("retake_keyframe", { index: ui.state.selectedIndex, view: readMapView(), thumb_png_b64: grabThumbB64() }).then(applyState);
  }

  function deleteSelected(ripple) {
    if (!ui.state || ui.state.selectedIndex < 0) return;
    cmd("delete", { index: ui.state.selectedIndex, ripple: !!ripple }).then(applyState);
  }

  function seekMovie(m, apply) {
    if (!ui.state) return;
    var dur = ui.state.duration || 0;
    ui.state.playhead = Math.min(Math.max(0, m), dur);
    ui.movieTime.textContent = movieClock(ui.state.playhead) + " / " + movieClock(dur);
    drawTimeline();
    cmd("seek", { playhead: ui.state.playhead, apply: !!apply }).then(function (res) {
      if (res && res.view) applyMapView(res.view, 0);
      if (res && res.timeIso) {
        ui.state.clockEpoch = new Date(res.timeIso).getTime() / 1000;
        ui.clockIn.value = fmtUtc(res.timeIso);
        drawCaseStrip();
      }
    });
  }

  function nudgePlayhead(delta) {
    stopPlay();
    if (!ui.state) return;
    seekMovie(ui.state.playhead + delta, true);
  }

  function stepKeyframe(dir) {
    if (!ui.state || !ui.state.keyframes.length) return;
    stopPlay();
    var p = ui.state.playhead, ks = ui.state.keyframes, tgt = null;
    if (dir > 0) tgt = ks.find(function (k) { return k.at > p + 1e-4; });
    else { for (var i = ks.length - 1; i >= 0; i--) if (ks[i].at < p - 1e-4) { tgt = ks[i]; break; } }
    if (!tgt) return;
    cmd("select", { index: tgt.index, seek: true }).then(applyState).then(function () { seekMovie(tgt.at, true); });
  }

  function togglePlay() {
    if (ui.playing) { stopPlay(); return; }
    if (!ui.state || ui.state.keyframes.length < 2) return;
    if (ui.state.playhead >= ui.state.duration - 1e-3) ui.state.playhead = 0;
    ui.playing = true;
    ui.playB.textContent = "❚❚ Pause";
    ui.lastTick = performance.now();
    ui.playTimer = setInterval(function () {
      var now = performance.now(), dt = (now - ui.lastTick) / 1000;
      ui.lastTick = now;
      var m = ui.state.playhead + dt;
      if (m >= ui.state.duration) {
        if (ui.loopIn.checked) m = 0;
        else { seekMovie(ui.state.duration, true); stopPlay(); return; }
      }
      seekMovie(m, true);
    }, 50);
  }

  function stopPlay() {
    if (ui.playing) {
      clearInterval(ui.playTimer);
      ui.playing = false;
      if (ui.playB) ui.playB.textContent = "▶ Play";
    }
  }

  // ---- Canvas drawing: CaseStrip & MovieTimeline --------------------------
  function zoomTimeline(f) { tlScale = Math.min(400, Math.max(4, tlScale * f)); drawTimeline(); }
  function fitTimeline() {
    if (!ui.state || !ui.tlCanvas) return;
    var w = Math.max(200, ui.tlCanvas.clientWidth - 24);
    tlScale = Math.max(8, Math.min(200, w / Math.max(10, ui.state.duration + 2)));
    tlLeft = 0;
    drawTimeline();
  }

  function drawCaseStrip() {
    var c = ui.caseCanvas;
    if (!c || !ui.state || !c.clientWidth) return;
    var dpr = window.devicePixelRatio || 1, W = c.clientWidth, H = c.clientHeight;
    if (c.width !== W * dpr || c.height !== H * dpr) { c.width = W * dpr; c.height = H * dpr; }
    var ctx = c.getContext("2d"); ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.fillStyle = BG_DEEP; ctx.fillRect(0, 0, W, H);
    var sp = ui.state.sessionSpan, lo = sp[0], hi = sp[1];
    if (caseZoomS && hi - lo > caseZoomS) {
      var clk = ui.state.clockEpoch;
      lo = Math.max(lo, Math.min(clk - caseZoomS / 2, hi - caseZoomS));
      hi = lo + caseZoomS;
    }
    var tot = Math.max(1, hi - lo), inset = 10;
    function xOf(t) { return inset + (W - 2 * inset) * (t - lo) / tot; }
    ctx.strokeStyle = BORDER; ctx.beginPath(); ctx.moveTo(inset, 24); ctx.lineTo(W - inset, 24); ctx.stroke();
    ctx.fillStyle = "rgba(0,180,216,0.35)";
    (ui.state.scanEpochs || []).forEach(function (t) {
      if (t >= lo && t <= hi) ctx.fillRect(xOf(t) - 0.5, 19, 1.5, 10);
    });
    (ui.state.keyframes || []).forEach(function (k) {
      if (k.timeEpoch < lo || k.timeEpoch > hi) return;
      var x = xOf(k.timeEpoch);
      ctx.fillStyle = ORANGE;
      ctx.beginPath(); ctx.moveTo(x, 18); ctx.lineTo(x + 4, 24); ctx.lineTo(x, 30); ctx.lineTo(x - 4, 24); ctx.closePath(); ctx.fill();
    });
    var cx = xOf(ui.state.clockEpoch);
    ctx.strokeStyle = CYAN; ctx.lineWidth = 2; ctx.beginPath(); ctx.moveTo(cx, 6); ctx.lineTo(cx, H - 4); ctx.stroke();
    ctx.fillStyle = TEXT; ctx.font = "10px monospace";
    ctx.fillText(new Date(lo * 1000).toISOString().slice(11, 16) + "Z", inset, 12);
    var hiTxt = new Date(hi * 1000).toISOString().slice(11, 16) + "Z";
    ctx.fillText(hiTxt, W - inset - ctx.measureText(hiTxt).width, 12);
  }

  function wireCaseCanvas(c) {
    var dragging = false;
    function tOfX(clientX) {
      var r = c.getBoundingClientRect(), sp = ui.state.sessionSpan, lo = sp[0], hi = sp[1];
      if (caseZoomS && hi - lo > caseZoomS) {
        lo = Math.max(lo, Math.min(ui.state.clockEpoch - caseZoomS / 2, hi - caseZoomS));
        hi = lo + caseZoomS;
      }
      var f = Math.min(1, Math.max(0, (clientX - r.left - 10) / Math.max(1, r.width - 20)));
      return lo + f * (hi - lo);
    }
    c.addEventListener("pointerdown", function (e) { if (!ui.state) return; dragging = true; c.setPointerCapture(e.pointerId); });
    c.addEventListener("pointerup", function (e) {
      if (!dragging || !ui.state) return;
      dragging = false;
      var t = tOfX(e.clientX);
      cmd("prepare_frame", { time_iso: new Date(t * 1000).toISOString() }).then(function () { return cmd("state"); }).then(applyState);
    });
  }

  function drawTimeline() {
    var c = ui.tlCanvas;
    if (!c || !ui.state || !c.clientWidth) return;
    var dpr = window.devicePixelRatio || 1, W = c.clientWidth, H = c.clientHeight;
    if (c.width !== W * dpr || c.height !== H * dpr) { c.width = W * dpr; c.height = H * dpr; }
    var ctx = c.getContext("2d"); ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.fillStyle = BG_DEEP; ctx.fillRect(0, 0, W, H);
    var inset = 14, yTrack = 42;
    function xOf(m) { return inset + (m - tlLeft) * tlScale; }
    ctx.strokeStyle = BORDER; ctx.lineWidth = 2; ctx.beginPath(); ctx.moveTo(inset, yTrack); ctx.lineTo(W - inset, yTrack); ctx.stroke();
    var step = tlScale >= 80 ? 1 : (tlScale >= 20 ? 5 : 15), visS = (W - 2 * inset) / tlScale;
    ctx.fillStyle = MUTED; ctx.font = "10px monospace";
    for (var s = Math.ceil(tlLeft / step) * step; s <= tlLeft + visS; s += step) {
      var tx = xOf(s);
      ctx.strokeStyle = BORDER; ctx.lineWidth = 1; ctx.beginPath(); ctx.moveTo(tx, 16); ctx.lineTo(tx, 22); ctx.stroke();
      ctx.fillText(movieClock(s), tx + 2, 13);
    }
    var ks = ui.state.keyframes || [];
    for (var i = 0; i < ks.length; i++) {
      var k = ks[i];
      if (k.hold > 0) {
        ctx.fillStyle = "rgba(255,159,28,0.28)";
        ctx.fillRect(xOf(k.at), yTrack - 4, k.hold * tlScale, 8);
      }
      if (i + 1 < ks.length) {
        var x1 = xOf(k.leaves), x2 = xOf(ks[i + 1].at);
        ctx.strokeStyle = k.segCaseSeconds < 0 ? VIOLET : ORANGE;
        ctx.lineWidth = 3;
        ctx.beginPath(); ctx.moveTo(x1, yTrack); ctx.lineTo(x2, yTrack); ctx.stroke();
        if (x2 - x1 > 34) {
          var lbl = k.segCaseSeconds !== 0 ? (Math.abs(k.segSpeed).toFixed(0) + "×") : (k.segLength.toFixed(1) + "s");
          ctx.fillStyle = TEXT; ctx.font = "10px sans-serif";
          ctx.fillText(lbl, (x1 + x2 - ctx.measureText(lbl).width) / 2, yTrack - 8);
        }
      }
    }
    ks.forEach(function (k) {
      var kx = xOf(k.at), sel = k.index === ui.state.selectedIndex;
      ctx.fillStyle = sel ? "#FFFFFF" : ORANGE;
      ctx.strokeStyle = ORANGE; ctx.lineWidth = sel ? 2 : 1;
      ctx.beginPath(); ctx.moveTo(kx, yTrack - 7); ctx.lineTo(kx + 7, yTrack); ctx.lineTo(kx, yTrack + 7); ctx.lineTo(kx - 7, yTrack); ctx.closePath();
      ctx.fill(); ctx.stroke();
    });
    var px = xOf(ui.state.playhead);
    ctx.strokeStyle = RED; ctx.lineWidth = 2; ctx.beginPath(); ctx.moveTo(px, 16); ctx.lineTo(px, H - 4); ctx.stroke();
  }

  function wireTimelineCanvas(c) {
    var mode = "", dragIdx = -1;
    function mOfX(clientX) {
      var r = c.getBoundingClientRect();
      return Math.max(0, tlLeft + (clientX - r.left - 14) / tlScale);
    }
    c.addEventListener("pointerdown", function (e) {
      if (!ui.state || e.button !== 0) return;
      var m = mOfX(e.clientX), tol = 9 / tlScale;
      var hit = (ui.state.keyframes || []).find(function (k) { return Math.abs(k.at - m) <= tol; });
      c.setPointerCapture(e.pointerId);
      if (hit) {
        dragIdx = hit.index;
        mode = dragIdx > 0 ? "kf" : "sel";
        cmd("select", { index: dragIdx, seek: true }).then(applyState);
        seekMovie(hit.at, true);
      } else {
        mode = "playhead";
        seekMovie(m, true);
      }
    });
    c.addEventListener("pointermove", function (e) {
      if (!mode || !ui.state) return;
      var m = mOfX(e.clientX);
      if (mode === "playhead") seekMovie(m, false);
      else if (mode === "kf" && dragIdx > 0) {
        ui.state.keyframes[dragIdx].at = m;
        drawTimeline();
      }
    });
    c.addEventListener("pointerup", function (e) {
      if (!mode) return;
      var m = mOfX(e.clientX), prev = mode;
      mode = "";
      if (prev === "playhead") seekMovie(m, true);
      else if (prev === "kf" && dragIdx > 0) cmd("move", { index: dragIdx, at: m, ripple: !e.shiftKey }).then(applyState);
    });
    c.addEventListener("wheel", function (e) {
      if (e.ctrlKey || e.metaKey) { e.preventDefault(); zoomTimeline(e.deltaY < 0 ? 1.2 : 1 / 1.2); }
    }, { passive: false });
  }

  // ---- Project files via StormFilePicker ----------------------------------
  function withPicker(fn) {
    if (window.StormFilePicker) { fn(window.StormFilePicker); return; }
    var s = document.createElement("script"); s.src = "/app/file_picker.js";
    s.onload = function () { fn(window.StormFilePicker); };
    document.head.appendChild(s);
  }

  function newProject() {
    if (ui.state && ui.state.dirty && ui.state.keyframes.length) {
      Shell.dialog.confirm("Video Studio", 'Discard unsaved changes to "' + ui.state.name + '"?', "New project").then(function (ok) {
        if (ok) cmd("new").then(applyState);
      });
    } else {
      cmd("new").then(applyState);
    }
  }

  function openProjectDialog() {
    withPicker(function (picker) {
      cmd("folder").then(function (r) {
        picker.open({
          title: "Open Studio Project", mode: "open", ext: ".json", startPath: r.folder,
          onPick: function (picked) {
            if (picked && picked.path) {
              cmd("load", { path: picked.path }).then(function (res) {
                applyState(res.state);
                if (res.applied && res.applied.view) applyMapView(res.applied.view, 0);
              }).catch(function (err) { Shell.dialog.error("Open Studio Project", err.message); });
            }
          }
        });
      });
    });
  }

  function saveProject(ask) {
    if (!ask && ui.state && ui.state.path) {
      cmd("save", {}).then(function (r) { flash("Saved " + r.filename); cmd("state").then(applyState); })
        .catch(function (err) { Shell.dialog.error("Save Studio Project", err.message); });
      return;
    }
    withPicker(function (picker) {
      cmd("folder").then(function (r) {
        picker.open({
          title: "Save Studio Project",
          mode: "save",
          startPath: r.folder,
          saveName: (ui.state ? ui.state.name : "movie") + ".json",
          ext: ".json",
          onPick: function (picked) {
            if (picked && picked.dir && picked.filename) {
              cmd("save", { dir: picked.dir, filename: picked.filename }).then(function (s) {
                flash("Saved " + s.filename);
                cmd("state").then(applyState);
              }).catch(function (err) { Shell.dialog.error("Save Studio Project", err.message); });
            }
          }
        });
      });
    });
  }

  // ---- Frame capture, legend/caption burn-in, D9 WebCodecs & upload -------
  function sleep(ms) { return new Promise(function (res) { setTimeout(res, ms); }); }

  function waitMapReady(timeoutMs) {
    var m = window._stormMap;
    if (!m) return Promise.resolve();
    return new Promise(function (resolve) {
      var t0 = performance.now(), armed = false;
      function tick() {
        if (performance.now() - t0 > timeoutMs) { resolve(); return; }
        if (m.loaded() && m.areTilesLoaded() && !m.isMoving() && !(window.stormRadarGLLoading && window.stormRadarGLLoading())) {
          requestAnimationFrame(function () { requestAnimationFrame(resolve); });
        } else {
          if (!armed) { armed = true; m.triggerRepaint(); }
          requestAnimationFrame(tick);
        }
      }
      m.triggerRepaint();
      requestAnimationFrame(tick);
    });
  }

  async function waitFrameComplete(overlays, cancelToken) {
    var t0 = performance.now(), slow = false, st = { dataLine: "", timeLabel: "" };
    while (true) {
      if (cancelToken && cancelToken.canceled) throw new Error("Export canceled");
      st = await cmd("frame_status");
      if (!st.pending) break;
      if (performance.now() - t0 > 25000) { slow = true; break; }
      await sleep(40);
    }
    await waitMapReady(Math.max(1000, 25000 - (performance.now() - t0)));
    return { slow: slow, dataLine: st.dataLine || "", timeLabel: st.timeLabel || "" };
  }

  function compositeFrame(W, H, timeLabel, dataLine, overlays) {
    var out = document.createElement("canvas");
    out.width = W; out.height = H;
    var ctx = out.getContext("2d");
    ctx.fillStyle = "#0D0D14";
    ctx.fillRect(0, 0, W, H);
    var m = window._stormMap;
    if (m && m.getCanvas) ctx.drawImage(m.getCanvas(), 0, 0, W, H);
    ["surface-canvas", "front-canvas"].forEach(function (cid) {
      var sc = document.getElementById(cid);
      if (sc && sc.width && sc.height) ctx.drawImage(sc, 0, 0, W, H);
    });
    if (overlays && overlays.legend) drawLegendCard(ctx, W, H);
    var lines = [];
    if (overlays && overlays.time_stamp && timeLabel) lines.push(timeLabel);
    if (overlays && overlays.status_line && dataLine) lines.push(dataLine);
    if (lines.length) {
      var px = Math.max(12, Math.round(H / 48));
      ctx.font = "600 " + px + "px 'Segoe UI', 'Helvetica Neue', sans-serif";
      var pad = Math.round(px * 0.6), lineH = Math.round(px * 1.3), margin = Math.round(px * 0.8);
      var maxW = Math.max.apply(null, lines.map(function (l) { return ctx.measureText(l).width; }));
      var bw = maxW + 2 * pad, bh = lineH * lines.length + 2 * pad;
      ctx.fillStyle = "rgba(15, 15, 26, 0.86)";
      ctx.strokeStyle = "rgba(73, 83, 111, 0.9)";
      ctx.lineWidth = 1;
      ctx.beginPath();
      if (ctx.roundRect) ctx.roundRect(margin, margin, bw, bh, pad * 0.8);
      else ctx.rect(margin, margin, bw, bh);
      ctx.fill(); ctx.stroke();
      ctx.textBaseline = "top";
      lines.forEach(function (l, i) {
        ctx.fillStyle = i === 0 ? TEXT : "#C1C9D8";
        ctx.fillText(l, margin + pad, margin + pad + i * lineH);
      });
    }
    return out;
  }

  function drawLegendCard(ctx, W, H) {
    var items = Array.prototype.slice.call(document.querySelectorAll("#legend-body .legend-item")).slice(0, 10);
    if (!items.length) return;
    var px = Math.max(10, Math.round(H / 72)), pad = Math.round(px * 0.8), rowH = Math.round(px * 1.4);
    var bw = Math.round(px * 13), bh = items.length * rowH + pad * 2;
    var x = W - bw - pad * 2, y = H - bh - pad * 2;
    ctx.fillStyle = "rgba(15, 15, 26, 0.86)";
    ctx.strokeStyle = "rgba(73, 83, 111, 0.85)";
    ctx.fillRect(x, y, bw, bh); ctx.strokeRect(x, y, bw, bh);
    ctx.font = px + "px 'Segoe UI', sans-serif";
    ctx.fillStyle = TEXT; ctx.textBaseline = "middle";
    items.forEach(function (it, idx) {
      var lbl = it.textContent.trim();
      var ln = it.querySelector("line"), col = ln ? ln.getAttribute("stroke") : "#8A94A6";
      var ry = y + pad + idx * rowH + rowH / 2;
      ctx.strokeStyle = col || "#8A94A6"; ctx.lineWidth = 2;
      ctx.beginPath(); ctx.moveTo(x + pad, ry); ctx.lineTo(x + pad + 20, ry); ctx.stroke();
      ctx.fillText(lbl, x + pad + 26, ry);
    });
  }

  async function saveSingleFrame() {
    if (!ui.state) return;
    withPicker(async function (picker) {
      var planInfo = await cmd("folder");
      var st = ui.state;
      var defName = "storm_" + new Date(st.clockEpoch * 1000).toISOString().slice(0, 19).replace(/[-:]/g, "").replace("T", "_") + "Z.png";
      picker.open({
        title: "Save Frame", mode: "save", startPath: planInfo.folder, saveName: defName, ext: ".png",
        onPick: async function (picked) {
          if (!picked || !picked.dir || !picked.filename) return;
          flash("Saving frame: waiting for map…");
          var info = await waitFrameComplete(st.overlays, null);
          var m = window._stormMap, c = m && m.getCanvas ? m.getCanvas() : { width: 1280, height: 720 };
          var canvas = compositeFrame(c.width || 1280, c.height || 720, info.timeLabel, info.dataLine, st.overlays);
          canvas.toBlob(async function (blob) {
            var q = new URLSearchParams({ kind: "png_save", dir: picked.dir || planInfo.folder, filename: picked.filename || defName });
            var resp = await fetch("/studio/upload?" + q.toString(), {
              method: "POST",
              headers: tokenHeaders({ "Content-Type": "application/octet-stream" }),
              body: blob
            });
            var body = await resp.json();
            if (!body.ok) { Shell.dialog.error("Save Frame", body.error || "failed"); return; }
            flash("Frame saved: " + body.result.filename);
          }, "image/png");
        }
      });
    });
  }

  async function exportMovie() {
    stopPlay();
    var plan;
    try { plan = await cmd("plan"); }
    catch (err) { Shell.dialog.error("Export Video", err.message); return; }

    withPicker(function (picker) {
      var opts = plan.format === "png"
        ? { title: "Folder for PNG Frames", mode: "dir", startPath: plan.defaultDir }
        : { title: "Export Movie", mode: "save", startPath: plan.defaultDir, saveName: plan.fileStem + "." + plan.format, ext: "." + plan.format };
      picker.open(Object.assign({}, opts, {
        onPick: function (picked) { if (picked && (picked.path || (picked.dir && picked.filename))) runExport(plan, picked); }
      }));
    });
  }

  async function runExport(plan, picked) {
    var m = window._stormMap, origW = m.getCanvas().clientWidth || 1280, origH = m.getCanvas().clientHeight || 720;
    var W = plan.size ? plan.size[0] : origW, H = plan.size ? plan.size[1] : origH;
    W -= W % 2; H -= H % 2;
    var zoomOffset = plan.size ? Math.log2(W / Math.max(1, origW)) : 0;
    var mapEl = document.getElementById("map"), prevStyle = mapEl ? mapEl.getAttribute("style") : "";
    var savedView = readMapView(), cancelToken = { canceled: false };
    var targetDir = plan.format === "png" ? (picked.path || plan.defaultDir) : (picked.dir || plan.defaultDir);
    var targetName = picked.filename || plan.fileStem + (plan.format === "png" ? "" : "." + plan.format);
    var job = await cmd("export_begin", { dir: targetDir, filename: targetName, format: plan.format, width: W, height: H, fps: plan.fps, total: plan.total });
    exportAbort = cancelToken;

    Shell.dialog.progress("studio_export", {
      title: "Export Video", text: "Rendering " + job.filename + "…", fraction: 0,
      onCancel: function () { cancelToken.canceled = true; }
    });

    try {
      if (plan.size && mapEl) {
        mapEl.style.cssText = "position:fixed;top:0;left:0;width:" + W + "px;height:" + H + "px;z-index:-1;";
        m.resize();
        await sleep(200);
      }
      var muxer = null, encoder = null, encErr = null;
      if (plan.format === "mp4") {
        var encCfg = await window.StormMp4Muxer.pickH264Config(W, H, plan.fps);
        muxer = new window.StormMp4Muxer.Mp4Muxer(W, H, plan.fps);
        encoder = new VideoEncoder({
          output: function (ch, meta) {
            var u8 = new Uint8Array(ch.byteLength); ch.copyTo(u8);
            muxer.addSample(u8, ch.type === "key", 1 / plan.fps, meta && meta.decoderConfig && meta.decoderConfig.description);
          },
          error: function (e) { encErr = e; }
        });
        encoder.configure(encCfg);
      }

      var lastCanvas = null, slowCount = 0;
      for (var i = 0; i < plan.frames.length; i++) {
        if (cancelToken.canceled) throw new Error("Export canceled");
        var f = plan.frames[i];
        Shell.dialog.progress("studio_export", {
          title: "Export Video",
          text: "Frame " + (i + 1) + " of " + plan.total + " (" + f.timeLabel + ")",
          fraction: (i + 1) / plan.total,
          onCancel: function () { cancelToken.canceled = true; }
        });
        if (!f.sameAsPrev || !lastCanvas) {
          await cmd("prepare_frame", { time_iso: f.timeIso, radar: f.radar });
          applyMapView(f.view, zoomOffset);
          var ready = await waitFrameComplete(plan.overlays, cancelToken);
          if (ready.slow) slowCount += 1;
          lastCanvas = compositeFrame(W, H, f.timeLabel, ready.dataLine, plan.overlays);
          if (plan.format !== "mp4") {
            var blob = await new Promise(function (res) { lastCanvas.toBlob(res, "image/png"); });
            var q = new URLSearchParams({ kind: "frame", id: job.exportId, index: String(i), repeat: "1" });
            await fetch("/studio/upload?" + q.toString(), {
              method: "POST", headers: tokenHeaders({ "Content-Type": "application/octet-stream" }), body: blob
            });
          }
        } else if (plan.format !== "mp4") {
          var qRep = new URLSearchParams({ kind: "frame", id: job.exportId, index: String(i), repeat: "1" });
          await fetch("/studio/upload?" + qRep.toString(), {
            method: "POST", headers: tokenHeaders({ "Content-Type": "application/octet-stream" }), body: new Uint8Array(0)
          });
        }

        if (plan.format === "mp4") {
          if (encErr) throw encErr;
          var vf = new VideoFrame(lastCanvas, {
            timestamp: Math.round(i * 1e6 / plan.fps),
            duration: Math.round(1e6 / plan.fps)
          });
          encoder.encode(vf, { keyFrame: i % plan.fps === 0 });
          vf.close();
          if (encoder.encodeQueueSize > 4) await encoder.flush();
        }
      }

      if (plan.format === "mp4") {
        await encoder.flush(); encoder.close();
        if (encErr) throw encErr;
        var mp4Bytes = muxer.finalize();
        var qMp4 = new URLSearchParams({ kind: "mp4", id: job.exportId });
        var up = await fetch("/studio/upload?" + qMp4.toString(), {
          method: "POST", headers: tokenHeaders({ "Content-Type": "application/octet-stream" }), body: mp4Bytes
        });
        var upJson = await up.json();
        if (!upJson.ok) throw new Error(upJson.error || "MP4 upload failed");
      }

      var doneRes = await cmd("export_finish", { export_id: job.exportId, frames: plan.total, slow_frames: slowCount });
      Shell.dialog.progressDone("studio_export");
      flash("Saved " + doneRes.message);
    } catch (err) {
      Shell.dialog.progressDone("studio_export");
      await cmd("export_cancel", { export_id: job.exportId }).catch(function () {});
      if (err && err.message === "Export canceled") flash("Export canceled");
      else Shell.dialog.error("Export Video", (err && err.message) || String(err));
    } finally {
      exportAbort = null;
      if (plan.size && mapEl) {
        if (prevStyle) mapEl.setAttribute("style", prevStyle);
        else mapEl.removeAttribute("style");
        m.resize();
      }
      applyMapView(savedView, 0);
    }
  }

  window.StormStudio = {
    open: openStudio,
    close: closeStudio,
    onState: applyState
  };
})();
