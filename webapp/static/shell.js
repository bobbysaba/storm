// The app's classic chrome around the map page: the toolbar and
// its drawers, the status and settings pills, the command palette, the
// shortcut list, the right-click menu, dialogs and the loop timeline.
//
// Behavior lives on the server (session/, webapp/shell.py); this draws it and
// sends what the person does as commands. The drawers' contents come with the
// steps that build them: each registers with StormShell.drawers.register(key,
// {build(panel), open(), close()}) and until then a drawer says so.
(function () {
  "use strict";
  var web = window.STORM_WEB || {};
  var cfg = web.shell;
  if (!cfg) return;
  var MAC = /Mac|iPhone|iPad/.test(navigator.platform || "");

  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  }
  function svg(key) {
    return '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" ' +
           'stroke-linejoin="round" aria-hidden="true">' + (cfg.icons[key] || "") + "</svg>";
  }
  function button(label, cls, onClick) {
    var b = el("button", cls, label);
    b.type = "button";
    if (onClick) b.addEventListener("click", onClick);
    return b;
  }
  // a command on the server: resolves with its result, rejects with its message
  function command(name, args) {
    if (!window.stormCommand) return Promise.reject(new Error("not connected to STORM"));
    return window.stormCommand(name, args || {}).then(function (body) {
      if (!body.ok) throw new Error(body.error || name + " failed");
      return body.result;
    });
  }

  var Shell = window.StormShell = {
    config: cfg, command: command,
    actions: {}, escapers: [], handlers: {},
    drawers: {}, timeline: {}, dialog: {}, nav: {}, layerStatus: {}, status: {}
  };
  var els = {};

  // --- hooks the map page and the later steps attach to ---------------------------
  // the map page's bridge (web/static/shim.js) calls window.StormViewer; each call
  // goes to whatever registered for it
  Shell.on = function (name, fn) { (Shell.handlers[name] = Shell.handlers[name] || []).push(fn); };
  function fire(name, args) {
    (Shell.handlers[name] || []).forEach(function (fn) {
      try { fn.apply(null, args); } catch (e) { console.error("STORM: " + name + " handler failed", e); }
    });
  }
  window.StormViewer = {};
  ["mapClick", "item", "hazards", "station", "lidar", "asosBox", "asosCancelled", "satelliteIdle", "radarFailed",
   "start", "pointer", "contextMenu"].forEach(function (name) {
    window.StormViewer[name] = function () { fire(name, Array.prototype.slice.call(arguments)); };
  });
  Shell.actions.register = function (name, fn) { Shell.actions[name] = fn; };

  // --- dialogs: message, confirm, progress, error --------------------------------
  var progressBoxes = {};
  function dialogBox(title, text, kind) {
    var box = el("dialog", "st-dialog" + (kind ? " " + kind : "")), h = el("h2", "", title);
    h.id = "st-dlg-" + Math.random().toString(36).slice(2);
    box.setAttribute("aria-labelledby", h.id);
    box.append(h, el("p", "", text));
    box.addEventListener("close", function () { box.remove(); });
    return box;
  }
  Shell.dialog.message = function (title, text, kind) {
    return new Promise(function (resolve) {
      var box = dialogBox(title, text, kind), ok = button("OK", "primary", function () { box.close(); });
      var row = el("div", "st-actions");
      row.appendChild(ok);
      box.appendChild(row);
      box.addEventListener("close", resolve);
      document.body.appendChild(box);
      box.showModal();
    });
  };
  Shell.dialog.error = function (title, text) { return Shell.dialog.message(title, text, "error"); };
  Shell.dialog.confirm = function (title, text, okLabel) {
    return new Promise(function (resolve) {
      var box = dialogBox(title, text), answer = false, row = el("div", "st-actions");
      var ok = button(okLabel || "OK", "primary", function () { answer = true; box.close(); });
      row.append(button("Cancel", "", function () { box.close(); }), ok);
      box.appendChild(row);
      box.addEventListener("close", function () { resolve(answer); });
      document.body.appendChild(box);
      box.showModal();
    });
  };
  // a long job: {title, text, fraction (0..1, or null for "working"), cancel (a command name), onCancel (fn)}
  Shell.dialog.progress = function (id, o) {
    var p = progressBoxes[id];
    if (!p) {
      var box = dialogBox(o.title || "Working", o.text || ""), bar = el("progress"), row = el("div", "st-actions");
      box.insertBefore(bar, box.lastChild.nextSibling);
      box.addEventListener("cancel", function (e) { e.preventDefault(); });   // Esc doesn't hide a job
      if (o.cancel || o.onCancel) {
        row.appendChild(button("Cancel", "", function () {
          if (o.onCancel) o.onCancel();
          if (o.cancel) command(o.cancel).catch(function () {});
        }));
      }
      box.appendChild(row);
      p = progressBoxes[id] = { box: box, bar: bar, text: box.querySelector("p") };
      document.body.appendChild(box);
      box.showModal();
    }
    if (o.text != null) p.text.textContent = o.text;
    if (o.fraction == null) p.bar.removeAttribute("value"); else p.bar.value = o.fraction;
  };
  Shell.dialog.progressDone = function (id) {
    var p = progressBoxes[id];
    if (!p) return;
    delete progressBoxes[id];
    p.box.close();
  };
  Shell.busy = function (text) {
    if (!els.busy) {
      els.busy = el("div", "st-pill");
      els.busy.id = "st-busy";
      els.busy.setAttribute("role", "status");
      document.body.appendChild(els.busy);
    }
    els.busy.hidden = !text;
    els.busy.textContent = text || "";
  };
  function modalOpen() { return !!document.querySelector("dialog.st-dialog:modal"); }

  // --- drawers: one at a time, except pinned ones (ui/app/drawer_manager.py) ----------
  var pins = new Set(cfg.pins), entries = {}, openOrder = [];
  function savePins() { command("pins_set", { keys: Array.from(pins) }).catch(function () {}); }
  // the open drawers are kept with the last session (reopened at the next launch)
  function saveOpenDrawers() { command("drawers_open", { keys: openOrder.slice() }).catch(function () {}); }

  function setOpen(key, open) {
    var e = entries[key];
    if (!e || !e.panel || e.open === open || (open && (!e.available || e.button.disabled))) return;
    e.open = open;
    e.button.classList.toggle("on", open);
    e.button.setAttribute("aria-expanded", open ? "true" : "false");
    e.panel.classList.toggle("open", open);
    openOrder = openOrder.filter(function (k) { return k !== key; });
    if (open) {
      openOrder.push(key);
      if (!pins.has(key)) openOrder.slice().forEach(function (k) { if (k !== key && !pins.has(k)) setOpen(k, false); });
      var d = Shell.drawers[key];
      if (d && d.open) d.open();
    } else {
      var c = Shell.drawers[key];
      if (c && c.close) c.close();
    }
    fire("drawer", [key, open]);
    saveOpenDrawers();
    fitDrawers();
  }
  function fitDrawers() {
    if (!els.drawerStack) return;
    var bottom = window.innerHeight - 8;
    ["st-status", "st-timeline", "ar-controls"].forEach(function (id) {
      var control = document.getElementById(id);
      if (control && control.getClientRects().length) bottom = Math.min(bottom, control.getBoundingClientRect().top - 4);
    });
    var top = els.bar.getBoundingClientRect().bottom + 4;
    var available = Math.max(0, Math.floor(bottom - top));
    els.drawerStack.style.maxHeight = available + "px";
    document.documentElement.style.setProperty("--st-overlay-top", Math.ceil(top) + "px");
    document.documentElement.style.setProperty("--st-overlay-height", available + "px");
  }
  Shell.fitDrawers = fitDrawers;
  Shell.drawers.isOpen = function (key) { return !!(entries[key] && entries[key].open); };
  Shell.drawers.open = function (key) { var e = entries[key]; if (e && e.panel && !e.open) { fill(e); setOpen(key, true); } };
  Shell.drawers.close = function (key) { if (entries[key]) setOpen(key, false); };
  Shell.drawers.toggle = function (key) {
    var e = entries[key];
    if (!e || !e.panel) return;
    if (!e.open) fill(e);
    setOpen(key, !e.open);
  };
  Shell.drawers.closeAll = function () { Object.keys(entries).forEach(function (k) { setOpen(k, false); }); };
  Shell.drawers.closeNewest = function () {
    if (!openOrder.length) return false;
    setOpen(openOrder[openOrder.length - 1], false);
    return true;
  };
  // the toolbar button for a drawer, for the steps that show a drawer's state on it (dots)
  Shell.drawers.button = function (key) { return entries[key] && entries[key].button; };
  Shell.drawers.panel = function (key) { return entries[key] && entries[key].panel; };
  Shell.drawers.available = function (key, on) {
    if (entries[key]) { entries[key].available = on; fit(); }
  };
  // a drawer's contents: build(panel) runs when the drawer is first opened
  Shell.drawers.register = function (key, drawer) {
    Shell.drawers[key] = drawer;
    var e = entries[key];
    if (e && e.filled) { e.panel.textContent = ""; e.filled = false; }
    if (e && e.open) fill(e);
  };
  function fill(e) {
    if (e.filled) return;
    e.filled = true;
    var d = Shell.drawers[e.key];
    if (d && d.build) d.build(e.panel);
    else e.panel.appendChild(el("p", "st-note", e.label + " controls aren't in the browser version yet."));
  }

  Shell.renderVehicleRows = function (list, vehicles, addActions) {
    var focused = document.activeElement;
    var focusedId = list.contains(focused) && focused.dataset.vehicleId;
    var groups = new Map();
    vehicles.forEach(function (vehicle) {
      var icon = vehicle.icon || "unknown";
      if (!groups.has(icon)) groups.set(icon, []);
      groups.get(icon).push(vehicle);
    });
    list.replaceChildren();
    if (!groups.size) {
      list.appendChild(el("span", "st-muted", "No vehicles reporting yet."));
      return;
    }
    Array.from(groups.keys()).sort().forEach(function (icon) {
      var group = el("section", "st-vehicle-group");
      group.appendChild(el("h3", "", icon.toUpperCase()));
      groups.get(icon).sort(function (a, b) { return a.ageTier - b.ageTier; }).forEach(function (v) {
        var row = el("div", "st-vehicle-row" + (v.selected ? " selected" : ""));
        var dot = el("span", "st-vehicle-dot", "●");
        dot.setAttribute("aria-hidden", "true");
        dot.style.color = v.ageColor || "";
        var name = button(v.id, "st-vehicle-name", function () {
          command("vehicles", { action: "select_focus", id: v.id, value: !v.selected }).catch(function () {});
        });
        name.title = v.id;
        name.dataset.vehicleId = v.id;
        name.setAttribute("aria-pressed", String(!!v.selected));
        var age = el("span", "st-muted", v.age ? "· " + v.age + " old" : "No observations");
        if (v.speed) age.title = v.speed;
        row.append(dot, name, age);
        if (v.selected) {
          var actions = el("div", "st-row st-vehicle-actions");
          addActions(v, actions);
          row.appendChild(actions);
        }
        group.appendChild(row);
      });
      list.appendChild(group);
    });
    if (focusedId) {
      var next = Array.from(list.querySelectorAll(".st-vehicle-name")).find(function (name) {
        return name.dataset.vehicleId === focusedId;
      });
      if (next) next.focus({ preventScroll: true });
    }
  };

  // --- the toolbar, with its tiers: labels, icons only, then the ⋯ menu -----------
  function buildToolbar() {
    var top = els.top = el("div");
    top.id = "st-top";
    var row = els.toolbarRow = el("div");
    row.id = "st-toolbar-row";
    var slot = els.toolbarSlot = el("div");
    slot.id = "st-toolbar-slot";
    var bar = els.bar = el("div", "st-pill");
    bar.id = "st-toolbar";
    bar.setAttribute("role", "toolbar");
    bar.setAttribute("aria-label", "Layers and tools");
    els.buttons = [];
    els.groups = cfg.toolbar.map(function (group, index) {
      var divider = index ? el("span", "st-group") : null;
      if (divider) {
        divider.setAttribute("aria-hidden", "true");
        bar.appendChild(divider);
      }
      return { divider: divider, entries: group.map(function (spec) {
        var b = el("button", "st-tool");
        b.type = "button";
        b.innerHTML = svg(spec.icon);
        b.appendChild(el("span", "", spec.label));
        b.title = spec.tip + keyTip(spec.key);
        b.setAttribute("aria-label", spec.label);
        b.dataset.key = spec.key;
        var entry = entries[spec.key] = { key: spec.key, spec: spec, label: spec.label, button: b,
          open: false, filled: false, overflow: spec.overflow, available: true, moved: false };
        if (spec.toggle) {
          var active = Shell.sourceDefaults && Shell.sourceDefaults.has(spec.key);
          b.setAttribute("aria-pressed", String(!!active));
          b.classList.toggle("on", !!active);
          b.disabled = spec.toggle.disabled;
          b.addEventListener("click", function () {
            var next = b.getAttribute("aria-pressed") !== "true";
            var args = Object.assign({}, spec.toggle.args, { value: next });
            b.disabled = true;
            command(spec.toggle.command, args).catch(function (e) {
              Shell.dialog.error(spec.label, e.message);
            }).finally(function () { b.disabled = false; });
          });
        } else {
          var panel = entry.panel = el("div", "st-pill st-drawer");
          panel.id = "st-drawer-" + spec.key;
          panel.setAttribute("aria-label", spec.label);
          b.setAttribute("aria-controls", panel.id);
          b.setAttribute("aria-expanded", "false");
          b.addEventListener("click", function () {
            fill(entry);
            setOpen(spec.key, !entry.open);
          });
          b.addEventListener("contextmenu", function (e) {
            e.preventDefault();
            setPin(entry, !pins.has(spec.key));
          });
          b.classList.toggle("pinned", pins.has(spec.key));
        }
        els.buttons.push(entry);
        bar.appendChild(b);
        return entry;
      }) };
    });
    els.more = el("span");
    els.more.id = "st-more";
    els.moreButton = el("button", "st-tool");
    els.moreButton.type = "button";
    els.moreButton.innerHTML = svg("more");
    els.moreButton.title = "More layers";
    els.moreButton.setAttribute("aria-label", "More layers");
    els.moreButton.setAttribute("aria-expanded", "false");
    els.moreButton.setAttribute("aria-controls", "st-more-menu");
    els.moreMenu = el("div", "st-pill");
    els.moreMenu.id = "st-more-menu";
    els.moreMenu.setAttribute("role", "group");
    els.moreMenu.setAttribute("aria-label", "More layers");
    els.moreMenu.hidden = true;
    els.moreButton.addEventListener("click", function () {
      if (!els.moreMenu.hidden) { closeMore(); return; }
      fillMore();
      els.moreMenu.hidden = false;
      els.moreButton.setAttribute("aria-expanded", "true");
    });
    document.addEventListener("click", function (event) {
      if (!els.more.contains(event.target)) closeMore();
    });
    els.more.append(els.moreButton, els.moreMenu);
    els.more.hidden = true;
    bar.appendChild(els.more);
    slot.appendChild(bar);
    row.appendChild(slot);
    top.appendChild(row);
    els.drawerStack = el("div");
    els.drawerStack.id = "st-drawer-stack";
    els.buttons.forEach(function (e) { if (e.panel) els.drawerStack.appendChild(e.panel); });
    top.appendChild(els.drawerStack);
    document.body.appendChild(top);
  }

  function setPin(entry, on) {
    if (on) pins.add(entry.key); else pins.delete(entry.key);
    entry.button.classList.toggle("pinned", on);
    savePins();
  }

  function closeMore(restoreFocus) {
    if (!els.moreMenu || els.moreMenu.hidden) return false;
    els.moreMenu.hidden = true;
    els.moreButton.setAttribute("aria-expanded", "false");
    if (restoreFocus) els.moreButton.focus();
    return true;
  }

  function fillMore() {
    els.moreMenu.replaceChildren();
    var moved = els.buttons.filter(function (entry) { return entry.moved; });
    moved.forEach(function (entry) {
      var item = button("", "", function () { entry.button.click(); closeMore(true); });
      item.innerHTML = svg(entry.spec.icon);
      item.appendChild(document.createTextNode(entry.label));
      item.disabled = entry.button.disabled;
      item.title = entry.button.title;
      var attr = entry.panel ? "aria-expanded" : "aria-pressed";
      var active = entry.button.getAttribute(attr) === "true";
      item.setAttribute(attr, String(active));
      item.classList.toggle("on", active);
      if (entry.panel) item.setAttribute("aria-controls", entry.panel.id);
      var error = entry.button.classList.contains("dot-error");
      var stale = entry.button.classList.contains("dot-stale");
      if (error || stale) {
        var health = el("span", "st-overflow-health " + (error ? "error" : ""), "●");
        health.setAttribute("aria-label", error ? "Error" : "Stale");
        item.appendChild(health);
      }
      els.moreMenu.appendChild(item);
    });
    var pinnable = moved.filter(function (entry) { return entry.panel && !entry.button.disabled; });
    if (pinnable.length) {
      var group = el("div", "st-overflow-pins");
      group.setAttribute("role", "group");
      group.setAttribute("aria-label", "Keep drawers open");
      pinnable.forEach(function (entry) {
        var pin = button("Pin " + entry.label, "", function () {
          var next = !pins.has(entry.key);
          setPin(entry, next);
          pin.setAttribute("aria-pressed", String(next));
        });
        pin.setAttribute("aria-pressed", String(pins.has(entry.key)));
        group.appendChild(pin);
      });
      els.moreMenu.appendChild(group);
    }
  }

  function showToolbarGroups() {
    var shown = false;
    els.groups.forEach(function (group) {
      var visible = group.entries.some(function (entry) { return !entry.button.hidden; });
      if (group.divider) group.divider.hidden = !(shown && visible);
      shown = shown || visible;
    });
  }

  function fit() {
    if (!els.bar) return;
    var bar = els.bar;
    var slot = els.toolbarSlot.getBoundingClientRect();
    var windowCenter = document.documentElement.clientWidth / 2;
    var centeredRoom = 2 * Math.min(windowCenter - slot.left, slot.right - windowCenter);
    var room = slot.width;
    els.buttons.forEach(function (e) { e.moved = false; e.button.hidden = !e.available; });
    els.more.hidden = true;
    showToolbarGroups();
    bar.className = "st-pill";
    if (bar.getBoundingClientRect().width > centeredRoom) {
      bar.classList.add("icons");
      if (bar.getBoundingClientRect().width > centeredRoom) {
        bar.classList.remove("icons");
        if (bar.getBoundingClientRect().width > room) bar.classList.add("icons");
      }
    }
    if (bar.getBoundingClientRect().width > room) {
      var candidates = els.buttons.filter(function (entry) { return entry.available; });
      var overflow = candidates.filter(function (entry) { return entry.overflow; });
      var remaining = candidates.filter(function (entry) { return !entry.overflow; }).reverse();
      function move(entry) { entry.moved = entry.button.hidden = true; }
      overflow.forEach(move);
      els.more.hidden = !overflow.length;
      showToolbarGroups();
      while (remaining.length && bar.getBoundingClientRect().width > room) {
        els.more.hidden = false;
        move(remaining.shift());
        showToolbarGroups();
      }
    }
    if (els.more.hidden) closeMore();
    var spare = Math.max(0, (slot.width - bar.getBoundingClientRect().width) / 2);
    var shift = windowCenter - (slot.left + slot.width / 2);
    bar.style.left = Math.max(-spare, Math.min(spare, shift)) + "px";
    fitDrawers();
  }

  function keyTip(key) {
    var found = cfg.keys.filter(function (k) { return k.action === key; })[0];
    return found ? " (" + displayKey(found.keys[0]) + ")" : "";
  }
  function displayKey(keys) {
    if (/^(Esc|Left|Right|Space|Delete|Home|End)$/.test(keys) || !/\+/.test(keys)) {
      return { Left: "←", Right: "→" }[keys] || keys;
    }
    if (!MAC) return keys;
    return keys.replace("Ctrl+", "⌘").replace("Shift+", "⇧").replace("Alt+", "⌥");
  }

  // --- the status pill: mode, internet, update, pointer, the line, layer health -------
  function badge(id, text, level) {
    var b = el("span", "st-badge " + (level || ""), text);
    if (id) b.id = id;
    return b;
  }
  function buildStatus() {
    var pill = els.statusPill = el("div", "st-pill");
    pill.id = "st-status";
    pill.setAttribute("role", "status");
    els.mode = badge("st-mode", cfg.mode.toUpperCase());
    if (cfg.mode === "vehicle" && cfg.vehicleId) els.mode.textContent += " · " + cfg.vehicleId;
    els.gps = badge("st-gps", "● NO GPS FIX", "error");
    els.gps.hidden = cfg.mode !== "vehicle";
    els.broker = badge("st-broker", "● MQTT OFFLINE", "error");
    els.broker.hidden = cfg.mode === "archive";
    els.net = badge("st-net", "", "off");
    els.net.hidden = true;
    els.update = el("button", "st-badge");
    els.update.id = "st-update";
    els.update.type = "button";
    els.update.hidden = true;
    els.update.addEventListener("click", function () {
      els.update.disabled = true;
      command("update_pull").catch(function (e) { Shell.dialog.error("Update", e.message); });
    });
    els.layers = el("span");
    els.layers.id = "st-layers";
    els.message = el("span");
    els.message.id = "st-message";
    els.pointer = el("span");
    els.pointer.id = "st-pointer";
    els.pointer.textContent = "LAT: —  LON: —";
    if (cfg.mode === "archive") {
      pill.classList.add("st-archive-status");
      els.archiveRadar = el("span", "", "Radar: waiting");
      els.archiveSatellite = el("span", "", "Sat: off");
      els.archiveObs = el("span", "", "OBS: probing");
      var products = el("div", "st-status-row st-archive-products");
      products.append(els.archiveRadar, els.archiveSatellite, els.archiveObs,
        els.layers, els.message, els.net, els.update);
      var archiveLocation = el("div", "st-status-row");
      archiveLocation.append(els.mode, els.pointer);
      if (cfg.admin) archiveLocation.appendChild(badge("st-admin", "ADMIN"));
      pill.append(products, archiveLocation);
    } else {
      pill.classList.add("st-live-status");
      els.mode.textContent = "● " + (cfg.mode === "vehicle" && cfg.admin ? "ADMIN" : cfg.mode.toUpperCase());
      var header = el("div", "st-status-row");
      header.append(el("span", "st-version", "STORM v" + web.version), els.update, els.layers, els.message);
      var location = el("div", "st-status-row");
      els.vehicleCount = el("span", "st-status-divided", "VEHICLES: 0");
      location.append(els.mode, els.pointer, els.vehicleCount);
      var connection = el("div", "st-status-row");
      els.loopChip = button("", "st-badge warn", function () { tlFire("live"); });
      els.loopChip.hidden = true;
      els.loopChip.title = "Return to live";
      var clock = el("time", "st-status-clock");
      connection.append(els.gps, els.broker, els.net, els.loopChip, clock);
      var dateFormat = new Intl.DateTimeFormat("en-GB", {
        timeZone: "UTC", day: "2-digit", month: "short", year: "numeric"
      });
      function tick() {
        var now = new Date();
        clock.dateTime = now.toISOString();
        clock.textContent = dateFormat.format(now).toUpperCase() + "  │  " + clock.dateTime.slice(11, 19) + " UTC";
      }
      tick();
      setInterval(tick, 1000);
      pill.append(header, location, connection);
    }
    document.body.appendChild(pill);
  }
  Shell.status.message = function (text) { els.message.textContent = text || ""; };
  Shell.status.badge = function (level, text) { els.net.className = "st-badge " + (level || ""); els.net.textContent = text; els.net.hidden = !text; };
  Shell.status.archive = function (status) {
    els.archiveRadar.textContent = status.radar || "";
    els.archiveRadar.classList.toggle("error", !!status.radarError);
    els.archiveSatellite.textContent = status.satellite || "";
    els.archiveSatellite.classList.toggle("error", !!status.satError);
    els.archiveObs.textContent = status.obs || "";
    els.archiveObs.classList.toggle("ok", !!status.obsActive);
  };

  // layer health (ui/layer_status.py): {label, state: off|loading|ok|warn|stale|error, age, tip}
  var layerNodes = {};
  Shell.layerStatus.set = function (name, o) {
    var node = layerNodes[name];
    if (!node) {
      node = layerNodes[name] = el("span", "st-layer");
      node.append(el("i"), el("b"));
      els.layers.appendChild(node);
    }
    var st = o.state || o.level || "off";
    var lbl = o.label || (o.name ? o.name.toUpperCase() : "");
    var age = o.age != null ? o.age : (o.text || "");
    node.className = "st-layer " + st;
    node.hidden = st === "off";
    node.lastChild.textContent = lbl + (age ? " " + age : "");
    node.title = o.tip || "";
    var b = Shell.drawers.button(name);
    if (b) {
      b.classList.toggle("dot-stale", st === "warn" || st === "stale");
      b.classList.toggle("dot-error", st === "error");
    }
  };

  // --- the settings pill ---------------------------------------------------------------
  function applyScale(pct) {
    document.documentElement.style.setProperty("--text-scale", String(pct / 100));
    cfg.textScale = pct;
    fit();
  }
  function buildSettings() {
    var gear = els.gear = el("button", "st-pill");
    gear.id = "st-gear";
    gear.type = "button";
    gear.innerHTML = svg("gear");
    gear.title = "Settings";
    gear.setAttribute("aria-haspopup", "true");
    gear.setAttribute("aria-expanded", "false");
    var pill = els.settings = el("div", "st-pill");
    pill.id = "st-settings";
    pill.hidden = true;

    var scale = el("div", "st-set-row"), chips = {};
    scale.appendChild(el("span", "st-set-label", "TEXT SIZE"));
    cfg.textScales.forEach(function (pct) {
      var chip = chips[pct] = button(pct + "%", "st-chip" + (pct === cfg.textScale ? " on" : ""), function () {
        Object.keys(chips).forEach(function (k) { chips[k].classList.toggle("on", +k === pct); });
        applyScale(pct);
        command("text_scale_set", { percent: pct }).catch(function () {});
      });
      chip.title = "Interface text at " + pct + "%";
      scale.appendChild(chip);
    });
    var loop = els.loopRow = el("div", "st-set-row");
    loop.hidden = !loopAvailable;
    els.loopVehicles = button("VEH", "st-chip" + (cfg.loopVehicles ? " on" : ""), function () {
      cfg.loopVehicles = !cfg.loopVehicles;
      els.loopVehicles.classList.toggle("on", cfg.loopVehicles);
      command("loop_vehicles_set", { on: cfg.loopVehicles }).catch(function () {});
      fire("loopVehicles", [cfg.loopVehicles]);
    });
    els.loopVehicles.title = "Vehicles follow the loop, shown where they were";
    loop.append(el("span", "st-set-label", "LOOP"), els.loopVehicles);

    var renderRow = el("div", "st-set-row");
    renderRow.appendChild(el("span", "st-set-label", "RENDER"));
    var noWebglBtn = button("NO WEBGL", "st-chip" + (cfg.noWebgl ? " on" : ""), function () {
      cfg.noWebgl = !cfg.noWebgl;
      window._stormNoWebgl = cfg.noWebgl;
      noWebglBtn.classList.toggle("on", cfg.noWebgl);
      command("no_webgl_set", { on: cfg.noWebgl }).catch(function (e) { Shell.dialog.error("No WebGL", e.message); });
    });
    noWebglBtn.title = "Draw radar overlays as PNGs instead of WebGL shaders";
    renderRow.appendChild(noWebglBtn);

    var actions = el("div", "st-set-row st-wrap");
    actions.append(
      button("KEYBOARD SHORTCUTS", "st-chip", function () { setSettings(false); showKeys(true); }),
      button("RESET LAYOUT", "st-chip", function () {
        command("layout_reset").then(function () {
          Shell.drawers.closeAll();
          pins.clear();
          els.buttons.forEach(function (e) { e.button.classList.remove("pinned"); });
          chips[100].click();
          fire("layoutReset", []);
        }).catch(function (e) { Shell.dialog.error("Reset layout", e.message); });
      }));
    actions.lastChild.title = "Close all drawers, default pins and 100% text";
    var session = el("div", "st-set-row st-wrap");
    session.append(
      button(cfg.archive ? "CHANGE DAY…" : "CHANGE MODE", "st-chip", changeMode),
      button("QUIT STORM", "st-chip danger", quit));
    pill.append(scale, loop, renderRow, actions, session);

    gear.addEventListener("click", function (e) { e.stopPropagation(); setSettings(pill.hidden); });
    pill.addEventListener("click", function (e) { e.stopPropagation(); });
    document.addEventListener("click", function () { setSettings(false); });
    document.body.append(gear, pill);
  }
  function buildAppMenus() {
    var nav = els.appMenus = el("nav", "st-pill");
    nav.id = "st-app-menus";
    nav.setAttribute("aria-label", "STORM menus");
    function closeMenus(except) {
      nav.querySelectorAll("details[open]").forEach(function (menu) {
        if (menu !== except) menu.open = false;
      });
    }
    function menu(title) {
      var group = el("details", "st-app-menu"), label = el("summary", "", title);
      var list = el("div", "st-pill st-app-menu-items");
      group.append(label, list);
      label.addEventListener("click", function () { closeMenus(group); setSettings(false); });
      nav.appendChild(group);
      return list;
    }
    function item(list, label, action) {
      var control = button(label, "", function () { closeMenus(); action(); });
      list.appendChild(control);
      return control;
    }
    var file = menu("File");
    if (cfg.archive) {
      item(file, "Open Case Package…", function () { run("case_open"); });
      item(file, "Export Case Package…", function () { run("case_export"); });
      item(file, "Show Case Packages Folder", function () { run("case_folder"); });
      item(file, "Video Studio", function () { run("studio"); });
      item(file, "Change Day…", changeMode);
    }
    if (cfg.mode === "monitor" && web.live) {
      function toggleRecording() {
        record.disabled = true;
        command("recording").then(updateRecording).catch(function (e) {
          Shell.dialog.error("Record Broker Traffic", e.message);
        }).finally(function () { record.disabled = false; });
      }
      var record = item(file, "", toggleRecording);
      Shell.actions.register("record_broker", toggleRecording);
      function updateRecording(state) {
        record.textContent = state.enabled ? "Stop Recording Broker Traffic" : "Record Broker Traffic";
        record.setAttribute("aria-pressed", String(!!state.enabled));
      }
      updateRecording({ enabled: web.live.recording });
      Shell.on("event", function (msg) {
        if (msg.recording_state) updateRecording(msg.recording_state);
      });
    }
    item(file, "Save Map Screenshot…", function () { run("screenshot"); });
    if (cfg.archive) {
      var edit = menu("Edit");
      item(edit, "Undo Track Edit", function () { run("track_undo"); });
      item(edit, "Redo Track Edit", function () { run("track_redo"); });
    }
    var view = menu("View");
    item(view, "Error Log", function () { run("error_log"); });
    item(view, "Debug Panel", function () { run("debug"); });
    var help = menu("Help");
    function openGuide() { window.open(web.docsUrl, "_blank", "noopener"); }
    function showAbout() {
      command("about").catch(function () { return {}; }).then(function (info) {
        var revision = info.commit ? "\nCommit " + info.commit.slice(0, 10) : "";
        if (revision && info.uncommitted_changes) revision += " (with local changes)";
        Shell.dialog.message("About STORM", "STORM " + (info.version || web.version)
          + "\nSevere Thunderstorm Observation and Reconnaissance Monitor" + revision);
      });
    }
    item(help, "STORM User Guide", openGuide);
    item(help, "About STORM", showAbout);
    Shell.actions.register("user_guide", openGuide);
    Shell.actions.register("about", showAbout);
    document.addEventListener("click", function (event) {
      if (!nav.contains(event.target)) closeMenus();
    }, true);
    els.toolbarRow.prepend(nav);
  }

  function setSettings(open) {
    els.settings.hidden = !open;
    els.gear.classList.toggle("on", open);
    els.gear.setAttribute("aria-expanded", open ? "true" : "false");
  }
  // the live loop's VEH row is there only while there is a loop (radar or satellite)
  var loopAvailable = false;
  Shell.setLoopAvailable = function (on) {
    loopAvailable = !!on;
    if (els.loopRow) els.loopRow.hidden = !loopAvailable;
  };

  function changeMode() {
    if (cfg.archive) {
      Shell.dialog.confirm("Change Day",
        "Close this archive session and return to the launch window to pick another day?",
        "Change Day").then(function (yes) {
        if (!yes) return;
        command("launch_reset").then(function () { location.reload(); })
          .catch(function (e) { Shell.dialog.error("Change Day", e.message); });
      });
      return;
    }
    var warn = cfg.mode === "vehicle" ? "This vehicle stops publishing until you launch it again." : "";
    Shell.dialog.confirm("Change mode", ("STORM goes back to the launch page. " + warn).trim(), "Change mode").then(function (yes) {
      if (!yes) return;
      command("launch_reset").then(function () { location.reload(); })
        .catch(function (e) { Shell.dialog.error("Change mode", e.message); });
    });
  }
  Shell.actions.register("change_day", changeMode);
  function quit() {
    var text = cfg.mode === "vehicle"
      ? "This vehicle is publishing its position. Quitting stops that, and STORM closes."
      : "STORM closes. Its browser tabs can be closed.";
    Shell.dialog.confirm("Quit STORM", text, "Quit").then(function (yes) {
      if (!yes) return;
      command("quit").then(function () {
        document.body.textContent = "";
        var note = el("p", "", "STORM has quit. You can close this tab.");
        note.style.cssText = "color:#ccc;font:14px sans-serif;text-align:center;margin-top:30vh";
        document.body.appendChild(note);
      }).catch(function (e) { Shell.dialog.error("Quit", e.message); });
    });
  }

  // --- loop timeline, bottom centre ------------------
  // shows what set() gives it and says what was asked: on("play"|"step"|"scrub"|"live"|"speed", fn)
  var tl = { state: null, listeners: {} };
  Shell.timeline.on = function (name, fn) { (tl.listeners[name] = tl.listeners[name] || []).push(fn); };
  function tlFire(name, arg) { (tl.listeners[name] || []).forEach(function (fn) { fn(arg); }); }
  Shell.speedPicker = function (label, onChange) {
    var select = el("select", "st-speed-select");
    select.setAttribute("aria-label", label);
    select.title = label;
    select.disabled = true;
    select.addEventListener("change", function () { onChange(Number(select.value)); });
    return select;
  };
  Shell.setSpeedOptions = function (select, labels, index) {
    labels = labels || [];
    var key = labels.join("|");
    if (select.dataset.options !== key) {
      select.replaceChildren(...labels.map(function (label, i) { return new Option(label, i); }));
      select.dataset.options = key;
    }
    select.disabled = !labels.length;
    select.value = String(index);
  };
  function buildTimeline() {
    var bar = els.timeline = el("div", "st-pill");
    bar.id = "st-timeline";
    bar.hidden = true;
    bar.setAttribute("role", "group");
    bar.setAttribute("aria-label", "Loop");
    els.back = button("◀", "", function () { tlFire("step", -1); });
    els.back.title = "Previous frame";
    els.play = button("▶", "", function () { tlFire("play"); });
    els.play.title = "Play / pause";
    els.fwd = button("▶▏", "", function () { tlFire("step", 1); });
    els.fwd.title = "Next frame";
    els.strip = el("canvas");
    els.strip.id = "st-strip";
    els.strip.height = 26;
    els.loopTime = el("span");
    els.loopTime.id = "st-loop-time";
    els.live = button("LIVE", "", function () { tlFire("live"); });
    els.live.title = "Back to the latest";
    els.speed = Shell.speedPicker("Loop speed", function (index) { tlFire("speed", index); });
    bar.append(els.back, els.play, els.fwd, els.strip, els.loopTime, els.live, els.speed);
    document.body.appendChild(bar);
    function at(fraction) {
      var s = tl.state;
      if (!s || !s.span) return null;
      return s.span[0] + fraction * (s.span[1] - s.span[0]);
    }
    window.StormTimeline.bindScrub(els.strip, function () {
      return tl.state && tl.state.span;
    }, function (fraction) {
      tl.previewTime = at(fraction);
      drawStrip();
    }, function (fraction) {
      var t = at(fraction);
      if (t != null) tlFire("scrub", t);
    }, function () {
      tl.previewTime = null;
      drawStrip();
    });
    if (window.ResizeObserver) new ResizeObserver(drawStrip).observe(els.strip);
    else window.addEventListener("resize", drawStrip);
  }
  // state: {frameTime, now, looping, live, span: [ms, ms], radar: [ms], satellite: [ms], hollow: [bool],
  //         speeds: [label], speedIndex}; null hides the bar
  Shell.timeline.set = function (state) {
    tl.state = state;
    els.timeline.hidden = !state;
    Shell.layerOrder.place();
    fitDrawers();
    if (els.loopChip) {
      els.loopChip.hidden = !state || state.live || state.frameTime == null;
      if (!els.loopChip.hidden) {
        els.loopChip.textContent = "◷ LOOP " + new Date(state.frameTime).toISOString().slice(11, 16) + "Z";
      }
    }
    if (!state) return;
    els.play.textContent = state.looping ? "❚❚" : "▶";
    els.play.classList.toggle("on", !!state.looping);
    els.live.classList.toggle("on", !!state.live);
    els.loopTime.textContent = state.frameTime ? new Date(state.frameTime).toISOString().slice(11, 19) + "Z" : "";
    Shell.setSpeedOptions(els.speed, state.speeds, state.speedIndex);
    drawStrip();
  };
  function drawStrip() {
    var s = tl.state, c = els.strip;
    if (!s || !s.span || els.timeline.hidden) return;
    var w = c.width = Math.max(40, Math.floor(c.getBoundingClientRect().width)), h = c.height, g = c.getContext("2d");
    var pad = window.StormTimeline.pad, trackWidth = w - 2 * pad;
    function x(t) { return pad + trackWidth * (t - s.span[0]) / Math.max(1, s.span[1] - s.span[0]); }
    var css = getComputedStyle(document.documentElement);
    g.clearRect(0, 0, w, h);
    g.fillStyle = "rgba(128,138,159,0.35)";
    g.fillRect(pad, h / 2 - 1, trackWidth, 2);
    g.fillStyle = cfg.accent;
    (s.radar || []).forEach(function (t) { g.fillRect(Math.round(x(t)) - 1, 2, 2, 7); });
    (s.satellite || []).forEach(function (t, i) {
      var px = Math.round(x(t)) - 1;
      if (s.hollow && s.hollow[i]) { g.strokeStyle = "#9BA3B2"; g.strokeRect(px - 0.5, h - 9.5, 3, 7); }
      else { g.fillStyle = "#9BA3B2"; g.fillRect(px, h - 9, 2, 7); }
    });
    var cursor = tl.previewTime ?? s.frameTime;
    if (cursor != null) {
      g.fillStyle = "#EFF3FF";
      g.fillRect(Math.round(x(cursor)) - 1, 0, 3, h);
    }
    if (s.now != null) { g.fillStyle = css.getPropertyValue("--mode") || cfg.accent; g.fillRect(Math.round(x(s.now)) - 1, h - 3, 3, 3); }
  }

  // --- the nav pill -------------------------------------------
  var nav = { listeners: {} };
  Shell.nav.on = function (name, fn) { nav.listeners[name] = fn; };
  Shell.nav.update = function (step, summary) {
    if (!els.nav) buildNav();
    els.navStep.textContent = step;
    els.navSummary.textContent = summary || "";
    els.navSummary.hidden = !summary;
    els.nav.hidden = false;
  };
  Shell.nav.clear = function () { if (els.nav) els.nav.hidden = true; };
  function buildNav() {
    var pill = els.nav = el("div", "st-pill");
    pill.id = "st-nav";
    pill.setAttribute("role", "status");
    var text = el("div");
    els.navStep = el("div");
    els.navStep.id = "st-nav-step";
    els.navSummary = el("div");
    els.navSummary.id = "st-nav-summary";
    text.append(els.navStep, els.navSummary);
    var expand = button("▾", "", function () { if (nav.listeners.expand) nav.listeners.expand(); });
    expand.title = "Show full directions";
    var clear = button("✕", "", function () { if (nav.listeners.clear) nav.listeners.clear(); });
    clear.title = "Clear route";
    pill.append(text, expand, clear);
    document.body.appendChild(pill);
  }

  // --- the debug pill (Ctrl+D) and error log (Ctrl+E) -----------------------------------
  var debug = { next: 0, tab: "status", timer: 0 };
  function buildDebug() {
    var wrap = els.debug = el("div");
    wrap.id = "st-debug";
    wrap.hidden = true;
    var panel = els.debugPanel = el("div", "st-pill");
    panel.id = "st-debug-panel";
    panel.hidden = true;
    var tabs = el("div", "st-tabs"), bodies = {};
    ["status", "log"].forEach(function (name) {
      var tab = button(name.toUpperCase(), name === "status" ? "on" : "", function () {
        debug.tab = name;
        Array.prototype.forEach.call(tabs.children, function (t) { t.classList.toggle("on", t === tab); });
        Object.keys(bodies).forEach(function (k) { bodies[k].hidden = k !== name; });
        pollDebug();
      });
      tabs.appendChild(tab);
      bodies[name] = el("pre", "st-pre");
      bodies[name].hidden = name !== "status";
    });
    els.debugStatus = bodies.status;
    els.debugLog = bodies.log;
    panel.append(tabs, bodies.status, bodies.log);
    els.debugToggle = button("DEBUG", "", function () { setDebugPanel(panel.hidden); });
    els.debugToggle.id = "st-debug-toggle";
    wrap.append(panel, els.debugToggle);
    document.body.appendChild(wrap);
  }
  function setDebugPanel(open) {
    els.debugPanel.hidden = !open;
    clearInterval(debug.timer);
    if (open) { pollDebug(); debug.timer = setInterval(pollDebug, 1000); }
  }
  function pollDebug() {
    if (debug.tab === "status") {
      command("debug_status").then(function (lines) { els.debugStatus.textContent = lines.join("\n"); }).catch(function () {});
    } else {
      command("debug_log", { after: debug.next }).then(function (r) {
        debug.next = r.next;
        if (!r.lines.length) return;
        var pre = els.debugLog, stick = pre.scrollTop + pre.clientHeight >= pre.scrollHeight - 8;
        pre.textContent += (pre.textContent ? "\n" : "") + r.lines.join("\n");
        if (stick) pre.scrollTop = pre.scrollHeight;
      }).catch(function () {});
    }
  }
  function toggleDebug() {
    if (!els.debug) buildDebug();
    var show = els.debug.hidden;
    els.debug.hidden = !show;
    if (show) setDebugPanel(true); else setDebugPanel(false);
  }

  var errors = { timer: 0 };
  function toggleErrors() {
    if (!els.errors) {
      var box = els.errors = el("div", "st-pill");
      box.id = "st-errors";
      box.hidden = true;
      var head = el("header"), title = el("span", "", "ERROR LOG  (Ctrl+E to close)");
      head.append(title, button("COPY", "", function () {
        if (navigator.clipboard) navigator.clipboard.writeText(els.errorsText.textContent);
      }));
      els.errorsText = el("pre", "st-pre");
      box.append(head, els.errorsText);
      document.body.appendChild(box);
    }
    var show = els.errors.hidden;
    els.errors.hidden = !show;
    clearInterval(errors.timer);
    if (show) {
      var load = function () {
        command("error_log").then(function (text) {
          var pre = els.errorsText, stick = pre.scrollTop + pre.clientHeight >= pre.scrollHeight - 8;
          if (pre.textContent !== text) { pre.textContent = text; if (stick) pre.scrollTop = pre.scrollHeight; }
        }).catch(function () {});
      };
      load();
      errors.timer = setInterval(load, 2000);
    }
  }

  // --- the shortcut list ------------------------------------------------------------------
  function buildKeys() {
    var shade = els.keys = el("div");
    shade.id = "st-keys";
    shade.hidden = true;
    var box = el("section", "st-pill");
    box.tabIndex = -1;
    box.setAttribute("role", "dialog");
    box.setAttribute("aria-label", "Keyboard shortcuts");
    var columns = el("div", "st-key-columns"), by = {};
    cfg.keys.forEach(function (k) { (by[k.group] = by[k.group] || []).push(k); });
    cfg.keyGroups.forEach(function (group) {
      if (!by[group]) return;
      var col = el("div"), list = el("dl");
      col.append(el("h3", "", group.toUpperCase()), list);
      by[group].forEach(function (k) {
        list.append(el("dt", "", k.label), el("dd", "", k.keys.map(displayKey).join("  ")));
      });
      columns.appendChild(col);
    });
    box.append(el("h2", "", "KEYBOARD SHORTCUTS"), columns,
               el("p", "", "Keys are off while typing in a text box · ? or Esc to close"));
    shade.appendChild(box);
    shade.addEventListener("click", function () { showKeys(false); });
    document.body.appendChild(shade);
    els.keysBox = box;
  }
  function showKeys(open) {
    els.keys.hidden = !open;
    if (open) els.keysBox.focus();
  }

  // --- the command palette (server ranks: session ui/command_registry.py) ----------------------
  var pal = { items: [], at: 0, seq: 0, searchingCommands: false };
  function buildPalette() {
    var shade = els.palette = el("div");
    shade.id = "st-palette";
    shade.hidden = true;
    var box = el("div", "st-pill");
    box.setAttribute("role", "dialog");
    box.setAttribute("aria-label", "Command palette");
    var searchRow = el("div", "st-palette-search");
    els.paletteInput = el("input");
    els.paletteInput.type = "text";
    els.paletteInput.placeholder = "Search commands, radar sites, places…";
    els.paletteInput.autocomplete = "off";
    els.paletteInput.setAttribute("aria-label", "Search commands, radar sites, or places");
    els.palettePlaces = el("button", "st-btn", "Search places");
    els.palettePlaces.type = "button";
    els.palettePlaces.addEventListener("click", searchPlaces);
    searchRow.append(els.paletteInput, els.palettePlaces);
    els.paletteList = el("ul");
    els.paletteList.id = "st-palette-list";
    els.paletteList.setAttribute("role", "listbox");
    box.append(searchRow, els.paletteList);
    shade.appendChild(box);
    shade.addEventListener("click", function (e) { if (e.target === shade) showPalette(false); });
    els.paletteInput.addEventListener("input", function () { search(false); });
    els.paletteInput.addEventListener("keydown", function (e) {
      if (e.key === "ArrowDown" || e.key === "ArrowUp") {
        e.preventDefault();
        if (pal.items.length) pal.at = (pal.at + (e.key === "ArrowDown" ? 1 : pal.items.length - 1)) % pal.items.length;
        drawPalette();
      } else if (e.key === "Enter") {
        e.preventDefault();
        if (pal.items[pal.at]) runPalette(pal.items[pal.at]);
        else if (!pal.searchingCommands && !els.palettePlaces.disabled) searchPlaces();
      } else if (e.key === "Escape") { e.preventDefault(); showPalette(false); }
    });
    document.body.appendChild(shade);
  }
  function showPalette(open) {
    els.palette.hidden = !open;
    if (!open) {
      pal.seq++;
      return;
    }
    els.paletteInput.value = "";
    search(true);
    els.paletteInput.focus();
  }
  function search(opened) {
    var seq = ++pal.seq;
    pal.searchingCommands = true;
    els.palettePlaces.disabled = els.paletteInput.value.trim().length < 3;
    pal.items = [];
    pal.at = 0;
    els.paletteList.textContent = "";
    command("palette_search", { query: els.paletteInput.value, opened: opened }).then(function (items) {
      if (seq !== pal.seq) return;           // a newer keystroke is already asked
      pal.items = items;
      pal.at = 0;
      drawPalette();
    }).catch(function (e) {
      if (seq === pal.seq) paletteMessage(e.message);
    }).finally(function () {
      if (seq === pal.seq) pal.searchingCommands = false;
    });
  }
  function paletteMessage(message) {
    var row = el("li", "none", message);
    row.setAttribute("role", "status");
    els.paletteList.replaceChildren(row);
  }
  function searchPlaces() {
    var seq = ++pal.seq;
    pal.searchingCommands = false;
    pal.items = [];
    pal.at = 0;
    els.palettePlaces.disabled = true;
    els.paletteInput.focus();
    paletteMessage("Searching places…");
    command("palette_places", { query: els.paletteInput.value }).then(function (items) {
      if (seq !== pal.seq) return;
      pal.items = items;
      if (items.length) drawPalette();
      else paletteMessage("No matching places");
    }).catch(function (e) {
      if (seq === pal.seq) paletteMessage(e.message);
    }).finally(function () {
      if (seq === pal.seq) els.palettePlaces.disabled = false;
    });
  }
  function drawPalette() {
    var list = els.paletteList;
    list.textContent = "";
    if (!pal.items.length) { paletteMessage("No matching command"); return; }
    pal.items.forEach(function (c, i) {
      var li = el("li", i === pal.at ? "on" : "");
      li.setAttribute("role", "option");
      li.setAttribute("aria-selected", i === pal.at ? "true" : "false");
      li.append(el("span", "cat", c.category), el("span", "title", c.title));
      if (c.hint) li.appendChild(el("span", "hint", c.hint));
      if (c.keys) li.appendChild(el("kbd", "", displayKey(c.keys)));
      li.addEventListener("mousemove", function () { if (pal.at !== i) { pal.at = i; drawPalette(); } });
      li.addEventListener("click", function () { runPalette(c); });
      list.appendChild(li);
    });
    var on = list.querySelector("li.on");
    if (on && on.scrollIntoView) on.scrollIntoView({ block: "nearest" });
  }
  function runPalette(c) {
    showPalette(false);
    if (c.location) {
      window.stormFlyTo(c.location[0], c.location[1], 11);
      return;
    }
    command("palette_run", { id: c.id }).then(function (r) { if (r.action) run(r.action); })
      .catch(function (e) { Shell.dialog.error("Command palette", e.message); });
  }

  // --- the map's right-click menu (session/context_menu.py) ---------------------------------
  var pointerAt = { x: 0, y: 0 };
  // an action runs through Shell.contextActions[action](args...); one with no handler is dimmed
  Shell.contextActions = {
    copy_latlon: function (lat, lon) {
      if (navigator.clipboard) navigator.clipboard.writeText(lat.toFixed(5) + ", " + lon.toFixed(5));
    }
  };
  function closeMenu() { if (els.menu) { els.menu.remove(); els.menu = null; } }
  function drawMenu(items, parent, left) {
    items.forEach(function (it) {
      if (!it.label) { parent.appendChild(el("hr")); return; }
      if (it.action === "title") { parent.appendChild(el("div", "title", it.label)); return; }
      var wrap = el("div", "item"), b = el("button", "", it.label);
      b.type = "button";
      b.setAttribute("role", "menuitem");
      if (it.children.length) {
        b.appendChild(el("span", "", "▸"));
        var sub = el("div", "sub" + (left ? " left" : ""));
        sub.setAttribute("role", "menu");
        drawMenu(it.children, sub, left);
        wrap.appendChild(sub);
      } else {
        var fn = Shell.contextActions[it.action];
        b.disabled = !fn;
        b.addEventListener("click", function () { closeMenu(); fn.apply(null, it.args); });
      }
      wrap.insertBefore(b, wrap.firstChild);
      parent.appendChild(wrap);
    });
  }
  function openMenu(lat, lon, feature) {
    command("context_menu", { lat: lat, lon: lon, feature: feature || "" }).then(function (items) {
      closeMenu();
      var menu = els.menu = el("div", "st-pill");
      menu.id = "st-menu";
      menu.setAttribute("role", "menu");
      var left = pointerAt.x > window.innerWidth - 480;
      drawMenu(items, menu, left);
      document.body.appendChild(menu);
      var r = menu.getBoundingClientRect();
      menu.style.left = Math.max(4, Math.min(pointerAt.x, window.innerWidth - r.width - 4)) + "px";
      menu.style.top = Math.max(4, Math.min(pointerAt.y, window.innerHeight - r.height - 4)) + "px";
      var first = menu.querySelector("button:not(:disabled)");
      if (first) first.focus();
    }).catch(function (e) { Shell.status.message(e.message); });
  }
  Shell.on("contextMenu", function (lat, lon, feature) { openMenu(lat, lon, feature); });

  // --- keys ------------------------------------------------------------------------------------
  // parse "Ctrl+Shift+Z" once; Ctrl is the platform's command key, as in Qt
  var bindings = [];
  cfg.keys.forEach(function (k) {
    k.keys.forEach(function (spec) {
      var parts = spec.split("+"), key = parts.pop();
      if (!key) key = "+";
      bindings.push({
        action: k.action, key: key.length === 1 ? key.toLowerCase() : key,
        ctrl: parts.indexOf("Ctrl") >= 0, shift: parts.indexOf("Shift") >= 0, alt: parts.indexOf("Alt") >= 0,
        typing: k.types_text && !/\+/.test(spec) && spec !== "Esc"
      });
    });
  });
  var NAMED = { " ": "Space", Escape: "Esc", ArrowLeft: "Left", ArrowRight: "Right", ArrowUp: "Up", ArrowDown: "Down" };
  function typing(target) {
    return !!(target && target.matches && target.matches(
      "textarea, select, input:not([type=checkbox]):not([type=radio]):not([type=range]):not([type=button])"));
  }
  function match(e) {
    var name = NAMED[e.key] || e.key, ctrl = e.ctrlKey || e.metaKey;
    if (e.getModifierState && e.getModifierState("AltGraph")) return null;
    var simple = name.length === 1 ? name.toLowerCase() : name;
    for (var i = 0; i < bindings.length; i++) {
      var b = bindings[i];
      if (b.key !== simple || b.ctrl !== ctrl || b.alt !== e.altKey) continue;
      // a shifted symbol ("?") comes with Shift held; letters need Shift only if the binding says so
      if (name.length === 1 && !/[a-z]/i.test(name)) { if (b.shift && !e.shiftKey) continue; }
      else if (b.shift !== e.shiftKey) continue;
      return b;
    }
    return null;
  }
  var tabbed = false;
  function bindKeys() {
    document.addEventListener("pointerdown", function () { tabbed = false; }, true);
    document.addEventListener("keydown", function (e) {
      if (e.key === "Tab") { tabbed = true; return; }
      if (e.defaultPrevented) return;
      if (modalOpen()) return;                             // a dialog has the keyboard
      var b = match(e);
      if (!b) return;
      if (b.typing && typing(e.target)) return;            // typing in a text box
      if (b.action === "escape" || b.action === "palette") { /* always */ }
      else if (e.target !== document.body && b.key === "Space" && tabbed) return;   // Space on a Tabbed-to button is the button's
      if (e.repeat && b.action !== "step_back" && b.action !== "step_forward" && b.action !== "frame_prev"
          && b.action !== "frame_next") return;
      var handled = run(b.action);
      if (handled) e.preventDefault();
    }, true);
    document.addEventListener("mousemove", function (e) { pointerAt.x = e.clientX; pointerAt.y = e.clientY; }, true);
    document.addEventListener("contextmenu", function (e) { pointerAt.x = e.clientX; pointerAt.y = e.clientY; }, true);
    document.addEventListener("pointerdown", function (e) { if (els.menu && !els.menu.contains(e.target)) closeMenu(); }, true);
  }

  var studioKeys = { active: false, handlers: {} };
  Shell.setStudioActive = function (on, handlers) {
    studioKeys.active = !!on;
    studioKeys.handlers = handlers || {};
  };

  // an action by name: a drawer key, a page's own, or one a later step registered; true if it ran
  function run(action) {
    if (action === "escape") return escape();
    if (studioKeys.active && studioKeys.handlers && typeof studioKeys.handlers[action] === "function") {
      studioKeys.handlers[action]();
      return true;
    }
    if (action === "help") { showKeys(els.keys.hidden); return true; }
    if (action === "palette") { showPalette(els.palette.hidden); return true; }
    if (action === "debug") { toggleDebug(); return true; }
    if (action === "error_log") { toggleErrors(); return true; }
    var b = entries[action];
    if (b && b.available && !b.button.disabled) { b.button.click(); return true; }
    var fn = Shell.actions[action];
    if (typeof fn === "function" && action !== "register") { fn(); return true; }
    return false;
  }
  Shell.run = run;

  function escape() {
    var appMenu = els.appMenus.querySelector("details[open]");
    if (appMenu) {
      appMenu.open = false;
      appMenu.querySelector("summary").focus();
      return true;
    }
    if (closeMore(true)) return true;
    if (els.menu) { closeMenu(); return true; }
    if (!els.palette.hidden) { showPalette(false); return true; }
    if (!els.keys.hidden) { showKeys(false); return true; }
    if (!els.settings.hidden) { setSettings(false); return true; }
    if (els.errors && !els.errors.hidden) { toggleErrors(); return true; }
    for (var i = 0; i < Shell.escapers.length; i++) if (Shell.escapers[i]()) return true;
    return Shell.drawers.closeNewest();
  }

  // --- what the server tells the page (the event stream) ------------------------------------------
  function show(dialog) {
    if (dialog.done) { Shell.dialog.progressDone(dialog.id); return; }
    if (dialog.kind === "progress") Shell.dialog.progress(dialog.id, dialog);
    else if (dialog.kind === "error") Shell.dialog.error(dialog.title, dialog.text);
    else Shell.dialog.message(dialog.title, dialog.text);
  }
  var NET = { ok: "ok", slow: "warn", none: "error" };
  var pendingMapEvents = [];
  function flushMapEvents() {
    if (!pendingMapEvents.length) return;
    var queued = pendingMapEvents.splice(0, pendingMapEvents.length);
    queued.forEach(function (msg) { fire("event", [msg]); });
  }
  function listen() {
    if (!window.EventSource) return;
    var source = new EventSource("/events");
    source.onmessage = function (e) {
      var msg;
      try { msg = JSON.parse(e.data); } catch (err) { return; }
      if ("status_gps" in msg) {
        var g = msg.status_gps;
        els.gps.hidden = cfg.mode !== "vehicle" || !g;
        if (g) {
          els.gps.textContent = g[0];
          els.gps.className = "st-badge " + (g[1] || "");
        }
      }
      if ("status_broker" in msg) {
        var b = msg.status_broker;
        els.broker.hidden = cfg.mode === "archive" || !b;
        if (b) {
          els.broker.textContent = b[0];
          els.broker.className = "st-badge " + (b[1] || "");
          if (b[2] != null) els.broker.title = b[2];
        }
      }
      if (msg.status_net) {
        // [state, text, level]: online is silent, as on the desktop
        Shell.status.badge(msg.status_net[0] === "ok" ? "" : NET[msg.status_net[0]], msg.status_net[0] === "ok" ? "" : msg.status_net[1]);
      }
      if (msg.status_update) {
        var u = msg.status_update;
        els.update.hidden = !u.visible;
        els.update.textContent = u.text;
        els.update.className = "st-badge " + (u.level || "");
        els.update.disabled = !u.enabled;
        if (/RESTARTING/.test(u.text)) {
          source.close();
          window.stormWaitForRestart(web.instanceId, function (message) {
            els.update.textContent = message;
          });
        }
      }
      if (msg.status_message != null) Shell.status.message(msg.status_message);
      if (msg.status_layer) Shell.layerStatus.set(msg.status_layer.name, msg.status_layer);
      if (msg.vehicles_list && els.vehicleCount) els.vehicleCount.textContent = "VEHICLES: " + msg.vehicles_list.length;
      if (msg.source_toggle) {
        var tool = entries["source:" + msg.source_toggle.id];
        if (tool && tool.spec.toggle) {
          tool.button.setAttribute("aria-pressed", String(msg.source_toggle.enabled));
          tool.button.classList.toggle("on", msg.source_toggle.enabled);
        }
      }
      if (msg.status_dialog) show(msg.status_dialog);
      // Wait for MapLibre's sources and stormSet* functions before running map calls,
      // otherwise Hub's initial state replay hits _stormNoop and nothing displays.
      if (msg.fn && !window._stormMapReady) {
        pendingMapEvents.push(msg);
        return;
      }
      fire("event", [msg]);
    };
  }

  // --- layer order pill (bottom-left, above the status pill) --
  Shell.layerOrder = (function () {
    var groups = {}, defaults = [], onTop = [], order = [], applied = [], reorder = false;
    var active = {}, expanded = false, shown = "", queued = false;
    var PREFIXES = { annotations: "drawing-", storm_cones: "storm-cone-" };
    var lp = {};

    function keyOf(id) {
      for (var i = 0; i < defaults.length; i++) {
        var k = defaults[i];
        if (groups[k].ids.indexOf(id) >= 0 || (PREFIXES[k] && id.indexOf(PREFIXES[k]) === 0)) return k;
      }
      return "";
    }
    function applyMapOrder() {
      queued = false;
      var m = window._stormMap;
      if (!reorder || !m || !m.getLayersOrder) return;
      var now = m.getLayersOrder();
      var ours = now.filter(keyOf).map(function (id) { return [applied.indexOf(keyOf(id)), now.indexOf(id), id]; })
        .sort(function (a, b) { return a[0] - b[0] || a[1] - b[1]; });
      var after = {}, level = 0;
      ours.forEach(function (entry) {
        level = Math.max(level, entry[1]);
        (after[level] = after[level] || []).push(entry[2]);
      });
      var want = [];
      now.forEach(function (id, i) {
        if (!keyOf(id)) want.push(id);
        if (after[i]) want.push.apply(want, after[i]);
      });
      var top = now.filter(function (id) { return id.indexOf("measure-") === 0; })
        .concat(onTop.filter(function (id) { return now.indexOf(id) >= 0; }));
      want = want.filter(function (id) { return top.indexOf(id) < 0; }).concat(top);
      for (var i = want.length - 1; i >= 0; i--) {
        if (now[i] === want[i]) continue;
        try { m.moveLayer(want[i], want[i + 1]); } catch (_e) {}
        now.splice(now.indexOf(want[i]), 1);
        now.splice(i, 0, want[i]);
      }
    }
    function later() {
      if (queued || !reorder) return;
      queued = true;
      setTimeout(applyMapOrder, 50);
    }
    function visible() { return order.filter(function (k) { return active[k]; }); }
    function move(key, up) {
      var list = visible(), at = list.indexOf(key), to = at + (up ? 1 : -1);
      if (at < 0 || to < 0 || to >= list.length) return;
      list.splice(to, 0, list.splice(at, 1)[0]);
      var i = 0;
      order = order.map(function (k) { return active[k] ? list[i++] : k; });
      render();
      var again = lp.rows && lp.rows.querySelector('[data-move="' + (up ? "up " : "down ") + key + '"]');
      if (again && !again.disabled) again.focus();
    }
    function confirmOrder() {
      applied = order.slice();
      reorder = true;
      applyMapOrder();
      command("layer_order_set", { order: applied }).catch(function () {});
    }
    function arrow(key, up, enabled) {
      var b = button(up ? "↑" : "↓", "", function () { move(key, up); });
      b.disabled = !enabled;
      b.dataset.move = (up ? "up " : "down ") + key;
      b.setAttribute("aria-label", "Move " + groups[key].label + (up ? " up" : " down"));
      return b;
    }
    function render() {
      if (!lp.toggle) return;
      var list = visible().reverse();
      lp.toggle.textContent = "LAYERS  " + list.length + "  " + (expanded ? "▲" : "▼");
      lp.toggle.setAttribute("aria-expanded", expanded ? "true" : "false");
      lp.panel.hidden = !expanded;
      var now = JSON.stringify(list);
      if (!expanded || now === shown) return;
      shown = now;
      lp.rows.textContent = "";
      list.forEach(function (key, i) {
        var row = el("div", "st-layer-row");
        row.append(el("span", "st-layer-name", groups[key].label), el("span", "st-layer-dot", "●"),
                   arrow(key, true, i > 0), arrow(key, false, i < list.length - 1));
        lp.rows.appendChild(row);
      });
    }
    function place() {
      if (!lp.pill || !els.statusPill) return;
      var st = els.statusPill.getBoundingClientRect();
      var tl = els.timeline && !els.timeline.hidden ? els.timeline.getBoundingClientRect() : null;
      var ar = document.getElementById("ar-controls");
      var arRect = ar && !ar.hidden ? ar.getBoundingClientRect() : null;
      var top = st.top;
      if (tl && tl.left < st.right + 8 && tl.bottom <= st.top + 2) top = Math.min(top, tl.top);
      if (arRect && arRect.left < st.right + 8 && arRect.bottom <= st.top + 2) top = Math.min(top, arRect.top);
      lp.pill.style.bottom = (window.innerHeight - top + 4) + "px";
    }
    function build() {
      var layers = cfg.layers;
      if (!layers || !layers.order) return;
      layers.order.forEach(function (entry) {
        groups[entry[0]] = { label: entry[1], ids: entry[2] || [] };
        defaults.push(entry[0]);
      });
      onTop = layers.onTop || [];
      var saved = Array.isArray(cfg.layerOrder) ? cfg.layerOrder : defaults;
      order = saved.filter(function (k) { return groups[k]; });
      defaults.forEach(function (k, i) {
        if (order.indexOf(k) >= 0) return;
        var under = defaults.slice(0, i).reverse().filter(function (d) { return order.indexOf(d) >= 0; })[0];
        order.splice(under ? order.indexOf(under) + 1 : order.length, 0, k);
      });
      applied = order.slice();
      reorder = applied.join() !== defaults.join();

      var pill = lp.pill = el("div");
      pill.id = "st-layers-pill";
      lp.panel = el("div", "st-pill");
      var head = el("div", "st-layer-head");
      var reset = button("RESET", "st-layer-reset", function () {
        order = defaults.slice();
        shown = "";
        render();
        confirmOrder();
      });
      reset.title = "Reset to default order";
      head.append(el("span", "st-layer-title", "LAYER ORDER"), reset);
      lp.rows = el("div", "st-layer-rows");
      lp.panel.append(head, lp.rows, button("APPLY ORDER", "st-layer-apply", confirmOrder));
      lp.toggle = button("", "st-pill st-layer-toggle", function () { expanded = !expanded; shown = ""; render(); });
      pill.append(lp.panel, lp.toggle);
      document.body.appendChild(pill);
      render();
      place();
      if (window.ResizeObserver && els.statusPill) new ResizeObserver(place).observe(els.statusPill);
      window.addEventListener("resize", place);
      // a drawer opening takes the screen: fold the order list back to its pill
      Shell.on("drawer", function (key, open) {
        if (open && expanded) { expanded = false; shown = ""; render(); }
      });
    }
    return {
      build: build,
      place: place,
      changed: later,
      setActive: function (next) {
        if (!lp.toggle) return;
        var changed = Object.keys(groups).some(function (k) { return !next[k] !== !active[k]; });
        active = next || {};
        if (changed) { shown = ""; render(); }
      },
      reset: function () {
        order = defaults.slice();
        applied = order.slice();
        reorder = false;
        shown = "";
        render();
      }
    };
  })();

  // --- start ---------------------------------------------------------------------------------------
  function placeBottomControls() {
    var archive = cfg.mode === "archive";
    var bar = archive ? document.getElementById("ar-controls") : els.timeline;
    if (!bar) return;
    var width = document.documentElement.clientWidth;
    var status = els.statusPill.getBoundingClientRect();
    var left = status.right + 8;
    var right = width - 8;
    var top = status.top;
    document.querySelectorAll("#storm-legend, .maplibregl-ctrl-scale, .maplibregl-ctrl-bottom-right .maplibregl-ctrl")
      .forEach(function (control) {
        var rect = control.getBoundingClientRect();
        if (!rect.width || !rect.height) return;
        right = Math.min(right, rect.left - 8);
        top = Math.min(top, rect.top);
      });
    var room = right - left;
    var beside = room >= (archive ? 420 : 340);
    var barWidth = Math.min(archive ? 860 : 720, beside ? room : width - 16);
    var center = (width - barWidth) / 2;
    bar.style.width = barWidth + "px";
    bar.style.left = (beside ? Math.max(left, Math.min(center, right - barWidth)) : center) + "px";
    bar.style.bottom = (beside ? 8 : window.innerHeight - top + 6) + "px";
    Shell.layerOrder.place();
    fitDrawers();
  }
  Shell.placeBottomControls = placeBottomControls;

  Shell.on("pointer", function (lat, lon) {
    if (cfg.mode === "archive") els.pointer.textContent = "LAT: " + lat.toFixed(4) + "  LON: " + lon.toFixed(4);
  });
  Shell.on("ready", function () {
    var map = window._stormMap;
    placeBottomControls();
    if (window.ResizeObserver) {
      var observer = new ResizeObserver(placeBottomControls);
      observer.observe(els.statusPill);
      var scale = document.querySelector(".maplibregl-ctrl-scale");
      if (scale) observer.observe(scale);
    }
    if (!map || cfg.mode === "archive") return;
    function updateCoordinates() {
      var center = map.getCenter().wrap();
      els.pointer.textContent = "LAT: " + center.lat.toFixed(4) + "  LON: " + center.lng.toFixed(4);
    }
    updateCoordinates();
    map.on("move", updateCoordinates);
  });
  var shellStarted = false, mapReady = false;
  function onMapReady() {
    if (!shellStarted || mapReady) return;
    mapReady = true;
    flushMapEvents();
    if (window._stormMap) window._stormMap.on("styledata", Shell.layerOrder.changed);
    Shell.layerOrder.changed();
    fire("ready", []);
    // after the modes' ready handlers, which say which drawers are available
    setTimeout(function () { (cfg.openDrawers || []).forEach(Shell.drawers.open); }, 0);
  }
  Shell.on("start", onMapReady);

  function reportPerfMeta() {
    if (!cfg.perfLog) return;
    try {
      command("perf_event", {
        kind: "screen",
        width: window.innerWidth | 0,
        height: window.innerHeight | 0,
        dpr: Number(window.devicePixelRatio || 1)
      }).catch(function () {});
      var m = window._stormMap, gl = m && m.getCanvas ? (m.getCanvas().getContext("webgl2") || m.getCanvas().getContext("webgl")) : null;
      if (gl) {
        var dbg = gl.getExtension("WEBGL_debug_renderer_info");
        var renderer = dbg ? String(gl.getParameter(dbg.UNMASKED_RENDERER_WEBGL) || "") : String(gl.getParameter(gl.RENDERER) || "");
        var vendor = dbg ? String(gl.getParameter(dbg.UNMASKED_VENDOR_WEBGL) || "") : String(gl.getParameter(gl.VENDOR) || "");
        command("perf_event", { kind: "gpu", renderer: renderer, vendor: vendor }).catch(function () {});
      }
    } catch (_err) {}
  }

  function buildScreenshot() {
    var camera = el("button", "st-pill");
    camera.id = "st-screenshot";
    camera.type = "button";
    camera.title = "Save map screenshot" + keyTip("screenshot");
    camera.setAttribute("aria-label", "Save map screenshot");
    camera.innerHTML = svg("camera");
    function saveScreenshot() {
      if (camera.disabled) return;
      var stamp = Shell.captureTime ? Shell.captureTime() : tl.state && tl.state.frameTime;
      var when = stamp ? new Date(stamp) : new Date();
      if (!Number.isFinite(when.getTime())) when = new Date();
      var iso = when.toISOString();
      var layers = Array.from(els.layers.querySelectorAll(".st-layer:not([hidden])"))
        .map(function (node) { return node.textContent.trim(); });
      camera.disabled = true;
      window.StormCapture.screenshot({
        time: iso.slice(0, 19).replace("T", " ") + " UTC",
        status: [els.mode.textContent].concat(layers).join(" · ")
      }).then(function (blob) {
        var href = URL.createObjectURL(blob), link = el("a");
        link.href = href;
        link.download = "storm-" + iso.replace(/[:.]/g, "-") + ".png";
        link.click();
        setTimeout(function () { URL.revokeObjectURL(href); }, 1000);
      }).catch(function (error) {
        Shell.dialog.error("Map screenshot", error.message);
      }).finally(function () { camera.disabled = false; });
    }
    camera.addEventListener("click", saveScreenshot);
    Shell.actions.register("screenshot", saveScreenshot);
    document.body.appendChild(camera);
  }

  function start() {
    document.documentElement.style.setProperty("--mode", cfg.modeColor);
    window._stormNoWebgl = !!cfg.noWebgl;
    applyScale(cfg.textScale);
    buildToolbar();
    buildStatus();
    buildSettings();
    buildAppMenus();
    buildScreenshot();
    buildTimeline();
    Shell.layerOrder.build();
    buildKeys();
    buildPalette();
    bindKeys();
    fit();
    if (cfg.debugOpen) { buildDebug(); els.debug.hidden = false; }
    if (window.ResizeObserver) {
      new ResizeObserver(fit).observe(els.toolbarSlot);
      var overlays = new ResizeObserver(fitDrawers);
      [els.statusPill, els.timeline, document.getElementById("ar-controls")].forEach(function (item) {
        if (item) overlays.observe(item);
      });
    }
    window.addEventListener("resize", fit);
    window.addEventListener("resize", placeBottomControls);
    listen();
    Shell.on("ready", reportPerfMeta);
    Shell.on("layoutReset", Shell.layerOrder.reset);
    document.title = "STORM · " + cfg.mode.toUpperCase();
    shellStarted = true;
    // the map page may have finished before this ran
    if (window._stormMapReady) onMapReady();
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start); else start();
})();
