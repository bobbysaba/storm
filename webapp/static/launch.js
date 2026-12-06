// The launch page: ui/launch/dialog.py in the browser. The form's decisions are
// the server's (session/launch.py); this draws the form from `launch_form`,
// sends it with `launch_start`, browses availability/date finder & case zips,
// and loads the map once a launch is chosen.
(function () {
  "use strict";
  var app = window.STORM_APP || {};
  var form = null, state = {}, card = null, els = {};
  var avail = { dates: new Set(), checked: 0, total: 0, running: false, bySite: {}, schema: null };
  var casePkg = null;

  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  }

  function command(cmd, args) {
    return fetch("/cmd", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Storm-Token": app.token },
      body: JSON.stringify({ cmd: cmd, args: args || {} })
    }).then(function (reply) {
      return reply.json().then(function (body) {
        if (!body.ok) throw new Error(body.error || "the server refused " + cmd);
        return body.result;
      });
    });
  }

  var pickerPromise = null;
  function withFilePicker(fn) {
    if (window.StormFilePicker) { fn(window.StormFilePicker); return; }
    if (!pickerPromise) {
      pickerPromise = new Promise(function (resolve, reject) {
        var s = document.createElement("script");
        s.src = "/app/file_picker.js";
        s.onload = function () { resolve(window.StormFilePicker); };
        s.onerror = function () { pickerPromise = null; reject(new Error("Could not load file picker")); };
        document.head.appendChild(s);
      });
    }
    pickerPromise.then(function (fp) { if (fp) fn(fp); }).catch(function () {});
  }

  function say(title, text, then) {
    var box = el("dialog"), actions = el("div", "la-actions"), ok = el("button", "primary", "OK");
    box.setAttribute("aria-labelledby", "la-say-title");
    var h = el("h2", "", title);
    h.id = "la-say-title";
    ok.addEventListener("click", function () { box.close(); });
    actions.appendChild(ok);
    box.append(h, el("p", "", text), actions);
    box.addEventListener("close", function () { box.remove(); if (then) then(); });
    document.body.appendChild(box);
    box.showModal();
  }

  function field(label, node) {
    var wrap = el("div", "la-field"), l = el("label", "la-label", label);
    wrap.append(l, node);
    return wrap;
  }

  function toggle(label, on, tip, onClick) {
    var b = el("button", "la-toggle" + (on ? " on" : ""), label);
    b.type = "button";
    b.setAttribute("aria-pressed", on ? "true" : "false");
    if (tip) b.title = tip;
    b.addEventListener("click", function () { onClick(b); });
    return b;
  }

  function mark(b, on) {
    b.classList.toggle("on", on);
    b.setAttribute("aria-pressed", on ? "true" : "false");
  }

  // --- the vehicle section --------------------------------------------------
  function vehicleSection() {
    var box = el("div"), locked = !!(form.vehicle_id || form.data_dir);
    els.vehicle = box;
    els.vid = el("input");
    els.vid.type = "text";
    els.vid.placeholder = "e.g.  car1";
    els.vid.value = form.vehicle_id;
    els.vid.autocomplete = "off";
    els.dir = el("input");
    els.dir.type = "text";
    els.dir.placeholder = "Leave blank for GPS puck";
    els.dir.value = form.data_dir;
    els.dir.autocomplete = "off";
    var browse = el("button", "la-small la-browse", "Browse…");
    browse.type = "button";
    browse.addEventListener("click", function () {
      withFilePicker(function (fp) {
        fp.open({
          title: "Choose Data Directory",
          mode: "dir",
          startPath: els.dir.value.trim() || undefined,
          command: command,
          onPick: function (r) { if (r && r.path) els.dir.value = r.path; }
        });
      });
    });
    var lock = el("button", "la-small la-fixed");
    lock.type = "button";
    function setLocked(on) {
      locked = on;
      els.vid.disabled = els.dir.disabled = browse.disabled = on;
      lock.textContent = on ? "🔒" : "🔓";
      lock.title = on ? "Unlock both fields" : "Lock both fields";
    }
    lock.addEventListener("click", function () { setLocked(!locked); });
    setLocked(locked);
    var row = el("div", "la-row");
    row.append(els.vid, lock);
    var dirRow = el("div", "la-row");
    dirRow.append(els.dir, browse);
    box.appendChild(field("VEHICLE ID", row));
    box.appendChild(field("DATA DIRECTORY", dirRow));
    if (form.obs_layouts.length > 1) {
      els.layout = el("select");
      form.obs_layouts.forEach(function (l) {
        var o = el("option", "", l[1]);
        o.value = l[0];
        els.layout.appendChild(o);
      });
      els.layout.value = form.obs_layout;
      box.appendChild(field("LOGGER FILE", els.layout));
    }
    var icons = el("div", "la-icons");
    els.icons = {};
    form.icons.forEach(function (i) {
      var b = el("button", "la-icon" + (i[0] === form.vehicle_icon ? " on" : ""));
      b.type = "button";
      b.innerHTML = form.icon_svgs[i[0]] || "";
      b.appendChild(document.createTextNode(i[1]));
      b.addEventListener("click", function () {
        form.vehicle_icon = i[0];
        Object.keys(els.icons).forEach(function (k) { els.icons[k].classList.toggle("on", k === i[0]); });
      });
      els.icons[i[0]] = b;
      icons.appendChild(b);
    });
    box.appendChild(field("VEHICLE ICON", icons));
    return box;
  }

  // --- archive availability & date finder -----------------------------------
  function applyAvailability(snap) {
    if (!snap) return;
    avail.dates = new Set(snap.dates || []);
    avail.checked = snap.checked || 0;
    avail.total = snap.total || 0;
    avail.running = !!snap.running;
    avail.bySite = snap.bySite || {};
    if (els.availBadge) {
      if (avail.running) {
        els.availBadge.textContent = avail.total ? ("Scanning " + avail.checked + "/" + avail.total + "…") : "Scanning catalogs…";
        els.availBadge.hidden = false;
      } else if (avail.total > 0) {
        els.availBadge.textContent = avail.dates.size + " days";
        els.availBadge.hidden = false;
      } else {
        els.availBadge.hidden = true;
      }
    }
    if (els.onAvailUpdate) els.onAvailUpdate();
  }

  function startAvailability(refresh) {
    command("availability_start", { refresh: !!refresh }).then(applyAvailability).catch(function () {});
  }

  function setArchiveDateIso(isoDate) {
    var timePart = els.when.value.slice(11) || "20:00:00";
    els.when.value = isoDate + " " + timePart;
    checkCaseDateSync();
  }

  function setCasePackage(info) {
    casePkg = info;
    if (!info) {
      els.caseBox.classList.add("la-hidden");
      els.caseText.textContent = "";
      return;
    }
    els.when.value = info.archive_time.replace("T", " ");
    els.caseText.textContent = info.summary;
    els.caseBox.classList.remove("la-hidden");
  }

  function checkCaseDateSync() {
    if (!casePkg || !els.when) return;
    var day = (els.when.value || "").slice(0, 10);
    if (day && day !== casePkg.session_date) setCasePackage(null);
  }

  function openCalendarPopover() {
    if (els.calDlg) { els.calDlg.close(); return; }
    var dStr = (els.when.value || new Date().toISOString()).slice(0, 10);
    var parts = dStr.split("-");
    var viewYear = parseInt(parts[0], 10) || new Date().getUTCFullYear();
    var viewMonth = (parseInt(parts[1], 10) || 1) - 1;

    var dlg = els.calDlg = el("dialog", "la-cal-dlg");
    dlg.setAttribute("aria-label", "Archive calendar");
    var head = el("div", "la-cal-head");
    var prev = el("button", "la-small", "◀"); prev.type = "button";
    var next = el("button", "la-small", "▶"); next.type = "button";
    var title = el("strong", "", "");
    var ref = el("button", "la-small", "↻"); ref.type = "button"; ref.title = "Rescan catalogs";
    head.append(prev, title, next, ref);
    var grid = el("div", "la-cal-grid");
    var foot = el("div", "la-cal-foot");
    var legend = el("span", "la-hint", "Shaded days have archive data");
    var closeBtn = el("button", "", "Close"); closeBtn.type = "button";
    foot.append(legend, closeBtn);
    dlg.append(head, grid, foot);

    var MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
    function draw() {
      title.textContent = MONTHS[viewMonth] + " " + viewYear;
      grid.textContent = "";
      ["Su", "Mo", "Tu", "We", "Th", "Fr", "Sa"].forEach(function (w) { grid.appendChild(el("div", "la-cal-wk", w)); });
      var first = new Date(Date.UTC(viewYear, viewMonth, 1));
      var daysInMonth = new Date(Date.UTC(viewYear, viewMonth + 1, 0)).getUTCDate();
      for (var pad = 0; pad < first.getUTCDay(); pad++) grid.appendChild(el("span", ""));
      var picked = (els.when.value || "").slice(0, 10);
      for (var day = 1; day <= daysInMonth; day++) {
        (function (dd) {
          var iso = viewYear + "-" + String(viewMonth + 1).padStart(2, "0") + "-" + String(dd).padStart(2, "0");
          var b = el("button", "la-cal-day", String(dd));
          b.type = "button";
          if (avail.dates.has(iso)) b.classList.add("has");
          if (iso === picked) b.classList.add("cur");
          b.addEventListener("click", function () {
            setArchiveDateIso(iso);
            dlg.close();
          });
          grid.appendChild(b);
        })(day);
      }
    }

    prev.addEventListener("click", function () { viewMonth--; if (viewMonth < 0) { viewMonth = 11; viewYear--; } draw(); });
    next.addEventListener("click", function () { viewMonth++; if (viewMonth > 11) { viewMonth = 0; viewYear++; } draw(); });
    ref.addEventListener("click", function () { startAvailability(true); });
    closeBtn.addEventListener("click", function () { dlg.close(); });
    dlg.addEventListener("close", function () { els.calDlg = null; els.onAvailUpdate = null; dlg.remove(); });
    els.onAvailUpdate = draw;
    document.body.appendChild(dlg);
    dlg.showModal();
    draw();
  }

  function openDateFinder() {
    (avail.schema ? Promise.resolve(avail.schema) : command("availability_schema").then(function (s) {
      avail.schema = s;
      return s;
    })).then(function (schema) {
      showDateFinderDialog(schema);
    }).catch(function (e) { say("Browse Cases", e.message); });
  }

  function showDateFinderDialog(schema) {
    var dlg = el("dialog", "la-df-dlg");
    dlg.setAttribute("aria-label", "Browse available cases");
    var selectedSites = new Set();
    var requireAll = true;
    var selectedMonths = new Set();
    var pickedMonth = null; // "YYYY-MM"
    var pickedDate = (els.when.value || "").slice(0, 10);
    var campFilter = "";
    var yearLo = schema.firstYear || 1999;
    var yearHi = schema.currentYear || new Date().getUTCFullYear();

    var top = el("div", "la-df-head");
    top.appendChild(el("h2", "", "Browse Available Cases"));
    var closeTop = el("button", "", "Close"); closeTop.type = "button";
    top.appendChild(closeTop);

    var controls = el("div", "la-df-bar");
    var campSel = el("select");
    campSel.appendChild((function () { var o = el("option", "", "All campaigns"); o.value = ""; return o; })());
    (schema.campaigns || []).forEach(function (c) {
      var o = el("option", "", c[0]);
      o.value = c[0];
      campSel.appendChild(o);
    });
    var yFrom = el("select"), yTo = el("select");
    for (var y = yearHi; y >= yearLo; y--) {
      var o1 = el("option", "", String(y)); o1.value = y; yFrom.appendChild(o1);
      var o2 = el("option", "", String(y)); o2.value = y; yTo.appendChild(o2);
    }
    yFrom.value = String(yearLo);
    yTo.value = String(yearHi);

    var modeRow = el("div", "la-df-seg");
    var allBtn = el("button", "la-toggle on", "All selected"); allBtn.type = "button";
    var anyBtn = el("button", "la-toggle", "Any selected"); anyBtn.type = "button";
    modeRow.append(allBtn, anyBtn);
    controls.append(campSel, yFrom, el("span", "", "to"), yTo, modeRow);

    var monthRow = el("div", "la-df-months");
    var MONTH_NAMES = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
    MONTH_NAMES.forEach(function (mn, idx) {
      var mNum = idx + 1;
      var mb = toggle(mn, false, "", function (b) {
        if (selectedMonths.has(mNum)) selectedMonths.delete(mNum); else selectedMonths.add(mNum);
        mark(b, selectedMonths.has(mNum));
        refresh();
      });
      monthRow.appendChild(mb);
    });

    var cols = el("div", "la-df-cols");
    var left = el("div", "la-df-left");
    var instList = el("div", "la-df-insts");
    var clrInst = el("button", "la-link", "Clear sites"); clrInst.type = "button";
    left.append(el("div", "la-label", "VEHICLES / INSTRUMENTS"), instList, clrInst);

    var right = el("div", "la-df-right");
    var statusEl = el("div", "la-df-status", "");
    var hmGrid = el("div", "la-df-hm");
    var daysHead = el("div", "la-df-dayshead");
    var daysTitle = el("span", "la-label", "ALL MATCHING DATES");
    var showAllM = el("button", "la-link", "Show all months"); showAllM.type = "button"; showAllM.hidden = true;
    daysHead.append(daysTitle, showAllM);
    var daysList = el("div", "la-df-days");
    right.append(statusEl, hmGrid, daysHead, daysList);
    cols.append(left, right);

    var foot = el("div", "la-actions");
    var useBtn = el("button", "primary", "Use this date"); useBtn.type = "button";
    foot.appendChild(useBtn);

    dlg.append(top, controls, monthRow, cols, foot);

    var siteButtons = {};
    (schema.groups || []).forEach(function (g) {
      instList.appendChild(el("div", "la-df-grp", g.heading));
      g.sites.forEach(function (s) {
        var row = el("label", "la-df-site");
        var cb = el("input"); cb.type = "checkbox";
        cb.addEventListener("change", function () {
          if (cb.checked) selectedSites.add(s.site); else selectedSites.delete(s.site);
          refresh();
        });
        var name = el("span", "", s.site);
        var cnt = el("span", "la-df-cnt", "");
        row.title = s.family || s.site;
        row.append(cb, name, cnt);
        instList.appendChild(row);
        siteButtons[s.site] = { cb: cb, cnt: cnt };
      });
    });

    function campaignYearSet() {
      if (!campFilter) return null;
      var found = (schema.campaigns || []).find(function (c) { return c[0] === campFilter; });
      return found ? new Set(found[1]) : null;
    }

    function filterDates(chosenArr) {
      var y0 = parseInt(yFrom.value, 10), y1 = parseInt(yTo.value, 10);
      var cy = campaignYearSet();
      var pools = chosenArr.length
        ? chosenArr.map(function (s) { return new Set(avail.bySite[s] || []); })
        : Object.keys(avail.bySite).map(function (s) { return new Set(avail.bySite[s] || []); });
      if (!pools.length) return [];
      var outSet;
      if (chosenArr.length && requireAll) {
        outSet = new Set();
        pools[0].forEach(function (d) {
          if (pools.every(function (p) { return p.has(d); })) outSet.add(d);
        });
      } else {
        outSet = new Set();
        pools.forEach(function (p) { p.forEach(function (d) { outSet.add(d); }); });
      }
      var res = [];
      outSet.forEach(function (d) {
        var yr = parseInt(d.slice(0, 4), 10);
        var mo = parseInt(d.slice(5, 7), 10);
        if (yr < y0 || yr > y1) return;
        if (selectedMonths.size && !selectedMonths.has(mo)) return;
        if (cy && !cy.has(yr)) return;
        res.push(d);
      });
      res.sort().reverse();
      return res;
    }

    function refresh() {
      var chosenArr = Array.from(selectedSites);
      var dates = filterDates(chosenArr);
      Object.keys(siteButtons).forEach(function (site) {
        siteButtons[site].cnt.textContent = String(filterDates([site]).length);
      });
      statusEl.textContent = dates.length + " matching dates" +
        (avail.running ? " · checking catalogs (" + avail.checked + "/" + avail.total + ")" : "");

      // Heatmap counts by YYYY-MM
      var byYM = {}, years = new Set(), maxC = 1;
      dates.forEach(function (d) {
        var ym = d.slice(0, 7);
        byYM[ym] = (byYM[ym] || 0) + 1;
        if (byYM[ym] > maxC) maxC = byYM[ym];
        years.add(d.slice(0, 4));
      });
      if (pickedMonth && !byYM[pickedMonth]) pickedMonth = null;
      hmGrid.textContent = "";
      Array.from(years).sort().reverse().forEach(function (yr) {
        var row = el("div", "la-df-hmrow");
        row.appendChild(el("span", "la-df-hmy", yr));
        for (var m = 1; m <= 12; m++) {
          (function (ym) {
            var c = byYM[ym] || 0;
            var cell = el("button", "la-df-cell" + (ym === pickedMonth ? " on" : ""), c ? String(c) : "");
            cell.type = "button";
            cell.title = MONTH_NAMES[m - 1] + " " + yr + ": " + c + " dates";
            if (c) cell.style.opacity = String(0.35 + 0.65 * (c / maxC));
            cell.disabled = !c && ym !== pickedMonth;
            cell.addEventListener("click", function () { pickedMonth = pickedMonth === ym ? null : ym; refresh(); });
            row.appendChild(cell);
          })(yr + "-" + String(m).padStart(2, "0"));
        }
        hmGrid.appendChild(row);
      });

      var shown = pickedMonth ? dates.filter(function (d) { return d.slice(0, 7) === pickedMonth; }) : dates;
      daysTitle.textContent = pickedMonth ? (pickedMonth + " — " + shown.length + " DATES") : ("ALL MATCHING DATES (" + shown.length + ")");
      showAllM.hidden = !pickedMonth;

      daysList.textContent = "";
      shown.slice(0, 400).forEach(function (d) {
        var onSites = Object.keys(avail.bySite).filter(function (s) { return (avail.bySite[s] || []).indexOf(d) >= 0; });
        onSites.sort(function (a, b) {
          var ac = selectedSites.has(a) ? 0 : 1, bc = selectedSites.has(b) ? 0 : 1;
          return ac !== bc ? ac - bc : a.localeCompare(b);
        });
        var item = el("button", "la-df-day" + (d === pickedDate ? " sel" : ""), d + "   " + onSites.join(" · "));
        item.type = "button";
        item.addEventListener("click", function () {
          pickedDate = d;
          Array.prototype.forEach.call(daysList.children, function (c) { c.classList.toggle("sel", c === item); });
          useBtn.disabled = false;
        });
        item.addEventListener("dblclick", function () { setArchiveDateIso(d); dlg.close(); });
        daysList.appendChild(item);
      });
      useBtn.disabled = !pickedDate || shown.indexOf(pickedDate) < 0;
    }

    campSel.addEventListener("change", function () {
      campFilter = campSel.value;
      var cy = campaignYearSet();
      if (cy) {
        var arr = Array.from(cy);
        yFrom.value = String(Math.min.apply(null, arr));
        yTo.value = String(Math.min(yearHi, Math.max.apply(null, arr)));
      } else { yFrom.value = String(yearLo); yTo.value = String(yearHi); }
      refresh();
    });
    yFrom.addEventListener("change", function () { if (parseInt(yFrom.value, 10) > parseInt(yTo.value, 10)) yTo.value = yFrom.value; refresh(); });
    yTo.addEventListener("change", function () { if (parseInt(yTo.value, 10) < parseInt(yFrom.value, 10)) yFrom.value = yTo.value; refresh(); });
    allBtn.addEventListener("click", function () { requireAll = true; mark(allBtn, true); mark(anyBtn, false); refresh(); });
    anyBtn.addEventListener("click", function () { requireAll = false; mark(allBtn, false); mark(anyBtn, true); refresh(); });
    clrInst.addEventListener("click", function () {
      selectedSites.clear();
      Object.keys(siteButtons).forEach(function (k) { siteButtons[k].cb.checked = false; });
      refresh();
    });
    showAllM.addEventListener("click", function () { pickedMonth = null; refresh(); });
    useBtn.addEventListener("click", function () { if (pickedDate) { setArchiveDateIso(pickedDate); dlg.close(); } });
    closeTop.addEventListener("click", function () { dlg.close(); });
    dlg.addEventListener("close", function () { els.onAvailUpdate = null; dlg.remove(); });
    els.onAvailUpdate = refresh;
    document.body.appendChild(dlg);
    dlg.showModal();
    refresh();
  }

  // --- modes -----------------------------------------------------------------
  function modeButtons() {
    var row = el("div", "la-modes");
    els.modes = {};
    [["vehicle", "VEHICLE"], ["monitor", "MONITOR"], ["viewer", "VIEWER"], ["archive", "ARCHIVE"]].forEach(function (m) {
      var b = el("button", "la-mode", m[1]);
      b.type = "button";
      b.style.setProperty("--mode", app.modes[m[0]]);
      b.addEventListener("click", function () { selectMode(m[0]); });
      els.modes[m[0]] = b;
      row.appendChild(b);
    });
    return row;
  }

  function selectMode(mode) {
    form.mode = mode;
    Object.keys(els.modes).forEach(function (k) {
      els.modes[k].classList.toggle("on", k === mode);
      els.modes[k].setAttribute("aria-pressed", k === mode ? "true" : "false");
    });
    els.vehicle.classList.toggle("la-hidden", mode !== "vehicle");
    els.archive.classList.toggle("la-hidden", mode !== "archive");
    if (mode === "archive") startAvailability(false);
    else command("availability_stop").catch(function () {});
  }

  function archiveSection() {
    var box = el("div", "la-field");
    els.archive = box;
    els.when = el("input");
    els.when.type = "text";
    els.when.id = "la-archive-time";
    els.when.required = true;
    els.when.pattern = "[0-9]{4}-[0-9]{2}-[0-9]{2}[ T]([01][0-9]|2[0-3]):[0-5][0-9](:[0-5][0-9])?";
    els.when.placeholder = "YYYY-MM-DD HH:MM:SS";
    els.when.setAttribute("aria-describedby", "la-archive-time-hint");
    els.when.value = form.archive_time.replace("T", " ");
    els.when.addEventListener("change", checkCaseDateSync);
    var calBtn = el("button", "la-small la-fixed", "📅");
    calBtn.type = "button";
    calBtn.title = "Pick date from availability calendar";
    calBtn.addEventListener("click", openCalendarPopover);
    var row = el("div", "la-row");
    row.append(els.when, calBtn);

    var meta = el("div", "la-avail-row");
    els.availBadge = el("span", "la-avail-badge", "");
    els.availBadge.hidden = true;
    var findLink = el("button", "la-inline-link", "Browse available cases…");
    findLink.type = "button";
    findLink.addEventListener("click", openDateFinder);
    var caseLink = el("button", "la-inline-link", "Open case…");
    caseLink.type = "button";
    caseLink.addEventListener("click", function () {
      withFilePicker(function (fp) {
        fp.open({
          title: "Open Case Package",
          mode: "open",
          ext: ".zip",
          command: command,
          onPick: function (r) {
            if (!r || !r.path) return;
            command("case_preview", { path: r.path }).then(setCasePackage).catch(function (e) {
              say("Open Case Package", e.message);
            });
          }
        });
      });
    });
    meta.append(findLink, caseLink, els.availBadge);

    els.caseBox = el("div", "la-case-box la-hidden");
    els.caseText = el("span", "la-case-text", "");
    var caseClear = el("button", "la-inline-link", "Clear");
    caseClear.type = "button";
    caseClear.addEventListener("click", function () { setCasePackage(null); });
    els.caseBox.append(els.caseText, caseClear);

    var label = el("label", "la-label", "ARCHIVE START TIME (UTC)");
    label.htmlFor = els.when.id;
    var hint = el("p", "la-hint", "Enter YYYY-MM-DD HH:MM in 24-hour UTC. Seconds are optional.");
    hint.id = "la-archive-time-hint";
    els.when.title = hint.textContent;
    box.append(label, row, hint, meta, els.caseBox);
    return box;
  }

  // --- DATA CONFIGURATION ---------------------------------------------------
  function dataSection() {
    var wrap = el("div"), open = false;
    var head = el("button", "", "");
    head.id = "la-data-toggle";
    head.type = "button";
    var body = el("div");
    body.id = "la-data";
    var layers = new Set(form.layers), obs = new Set(), satellite = form.satellite, sat = {};
    form.obs_sources.forEach(function (s) { if (s.on) obs.add(s.id); });

    var strip = el("div", "la-strip");
    [["spc", "SPC"], ["nws", "NWS"], ["radar", "RADAR"]].forEach(function (l) {
      strip.appendChild(toggle(l[1], layers.has(l[0]), "", function (b) {
        if (layers.has(l[0])) layers.delete(l[0]); else layers.add(l[0]);
        mark(b, layers.has(l[0]));
      }));
    });
    body.appendChild(strip);

    var satRow = el("div", "la-strip");
    satRow.appendChild(el("span", "la-label", "SAT"));
    form.satellites.forEach(function (s) {
      var b = toggle(s[1], s[0] === satellite, "", function () {
        satellite = s[0];
        Object.keys(sat).forEach(function (k) { mark(sat[k], k === satellite); });
      });
      sat[s[0]] = b;
      satRow.appendChild(b);
    });
    body.appendChild(satRow);

    if (form.obs_sources.length) {
      var obsRow = el("div", "la-strip");
      obsRow.appendChild(el("span", "la-label", "OBS"));
      form.obs_sources.forEach(function (s) {
        obsRow.appendChild(toggle(s.short, obs.has(s.id), "Turn on " + s.name + " at launch", function (b) {
          if (obs.has(s.id)) obs.delete(s.id); else obs.add(s.id);
          mark(b, obs.has(s.id));
        }));
      });
      body.appendChild(obsRow);
    }

    var resRow = el("div", "la-strip");
    resRow.appendChild(el("span", "la-label", "RES"));
    els.res = el("select");
    form.resolutions.forEach(function (r) {
      var o = el("option", "", r[1]);
      o.value = r[0];
      els.res.appendChild(o);
    });
    els.res.value = String(form.radar_resolution);
    resRow.appendChild(els.res);
    body.appendChild(resRow);

    function show(on) {
      open = on;
      body.hidden = !on;
      head.textContent = (on ? "▾" : "▸") + "  DATA CONFIGURATION";
      head.setAttribute("aria-expanded", on ? "true" : "false");
    }
    head.addEventListener("click", function () { show(!open); });
    show(layers.size > 0 || !!satellite || obs.size > 0);
    els.data = function () { return { layers: Array.from(layers), satellite: satellite, obs: Array.from(obs) }; };
    wrap.append(head, body);
    return wrap;
  }

  function problems() {
    if (!form.problems.length) return null;
    var box = el("div", "la-banner" + (form.settings_unread ? " error" : ""));
    box.setAttribute("role", "status");
    box.appendChild(el("b", "", form.settings_unread ? "Settings File Not Used" : "Settings File Problems"));
    box.appendChild(el("span", "", form.settings_unread
      ? "STORM couldn't read " + form.settings_file + ". It starts with the defaults (no broker) until that's fixed."
      : "STORM is using " + form.settings_file + ", but skipped what it couldn't use:"));
    var list = el("ul");
    form.problems.forEach(function (p) { list.appendChild(el("li", "", p)); });
    box.appendChild(list);
    return box;
  }

  function launch() {
    if (form.mode === "archive" && !els.when.reportValidity()) return;
    var go = els.go;
    go.disabled = true;
    var data = els.data(), request = {
      mode: form.mode,
      vehicle_id: els.vid.value, data_dir: els.dir.value,
      obs_layout: els.layout ? els.layout.value : form.obs_layout,
      vehicle_icon: form.vehicle_icon,
      layers: data.layers, satellite: data.satellite, obs: data.obs,
      radar_resolution: parseInt(els.res.value, 10),
      admin: els.admin.checked, passphrase: els.pass.value,
      archive_time: form.mode === "archive" ? els.when.value.replace(" ", "T") + "Z" : "",
      case_package: casePkg ? casePkg.path : ""
    };
    command("launch_start", { request: request }).then(function (result) {
      if (result.refused) {
        var r = result.refused;
        go.disabled = false;
        if (r.field === "passphrase") els.pass.value = "";
        say(r.title, r.text, function () {
          var target = { vehicle_id: els.vid, passphrase: els.pass, admin: els.admin, archive_time: els.when }[r.field];
          if (target) target.focus();
        });
        return;
      }
      location.reload();
    }).catch(function (error) {
      go.disabled = false;
      say("STORM", error.message);
    });
  }

  function showUpdate(u) {
    var b = els.update;
    if (!u || !u.visible) { b.hidden = true; return; }
    b.hidden = false;
    b.textContent = u.text;
    b.disabled = !u.enabled;
    b.className = u.level || "";
    if (/RESTARTING/.test(u.text)) {
      els.card.replaceChildren(el("p", "", "STORM is restarting. This tab will reload when it is ready."));
      var wait = els.card.firstChild;
      wait.id = "la-wait";
      window.stormWaitForRestart(window.STORM_APP.instanceId, function (message) {
        wait.textContent = message;
      });
    }
  }

  function crashLog() {
    command("crash_log").then(function (text) {
      var box = el("dialog"), actions = el("div", "la-actions"), pre = el("pre", "", text);
      var copy = el("button", "", "Copy to Clipboard"), close = el("button", "primary", "Close");
      var h = el("h2", "", "Crash log");
      box.setAttribute("aria-labelledby", "la-log-title");
      h.id = "la-log-title";
      copy.addEventListener("click", function () {
        if (navigator.clipboard) navigator.clipboard.writeText(text);
      });
      close.addEventListener("click", function () { box.close(); });
      actions.append(copy, close);
      box.append(h, pre, actions);
      box.addEventListener("close", function () { box.remove(); });
      document.body.appendChild(box);
      box.showModal();
      pre.scrollTop = pre.scrollHeight;
    }).catch(function (error) { say("Crash log", error.message); });
  }

  function listen() {
    if (!window.EventSource) return;
    var source = new EventSource("/events");
    source.onmessage = function (e) {
      var msg;
      try { msg = JSON.parse(e.data); } catch (err) { return; }
      if (msg.status_update) showUpdate(msg.status_update);
      if (msg.archive_availability) applyAvailability(msg.archive_availability);
    };
  }

  function build() {
    card = els.card = el("main");
    card.id = "la-card";
    var title = el("h1", "", "STORM");
    title.id = "la-title";
    card.append(title, el("p", "", "Severe Thunderstorm Observation and Reconnaissance Monitor"));
    card.lastChild.id = "la-sub";
    card.appendChild(el("hr", "la-rule"));
    var warn = problems();
    if (warn) card.appendChild(warn);

    card.appendChild(vehicleSection());
    var label = el("label", "la-label", "LAUNCH MODE");
    card.append(label, modeButtons());

    els.admin = el("input");
    els.admin.type = "checkbox";
    els.admin.id = "la-admin";
    var admin = el("label", "la-check");
    admin.append(els.admin, document.createTextNode("admin mode"));
    els.pass = el("input");
    els.pass.type = "password";
    els.pass.placeholder = "Enter admin passphrase";
    els.pass.autocomplete = "off";
    var passRow = field("ADMIN PASSPHRASE", els.pass);
    passRow.classList.add("la-hidden");
    els.admin.addEventListener("change", function () {
      passRow.classList.toggle("la-hidden", !els.admin.checked || form.admin_verified);
      if (els.admin.checked && !form.admin_verified) els.pass.focus();
    });
    card.append(admin, passRow, archiveSection());
    selectMode(form.mode);

    card.appendChild(el("hr", "la-rule"));
    card.appendChild(dataSection());

    els.go = el("button", "", "LAUNCH STORM");
    els.go.id = "la-go";
    els.go.type = "button";
    els.go.addEventListener("click", launch);
    els.update = el("button", "", "");
    els.update.id = "la-update";
    els.update.type = "button";
    els.update.hidden = true;
    els.update.addEventListener("click", function () {
      els.update.disabled = true;
      command("update_pull").catch(function (error) { say("Update", error.message); });
    });
    var log = el("button", "la-link", "VIEW CRASH LOG");
    log.type = "button";
    log.addEventListener("click", crashLog);
    card.append(els.go, els.update, log);
    card.addEventListener("keydown", function (e) {
      if (e.key === "Enter" && e.target.tagName === "INPUT" && e.target.type !== "checkbox") launch();
    });
    document.body.appendChild(card);
  }

  function start() {
    Promise.all([command("launch_form"), command("update_state"), command("state")]).then(function (r) {
      form = r[0];
      state = r[2];
      if (state.launched) { location.reload(); return; }
      build();
      showUpdate(r[1]);
      listen();
    }).catch(function (error) {
      document.body.appendChild(el("p", "", "STORM can't load its launch form: " + error.message)).id = "la-wait";
    });
  }

  start();
})();
