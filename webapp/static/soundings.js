// Live and archive share the same plot window and MetPy rendering endpoint.
(function () {
  "use strict";
  var Shell = window.StormShell;
  var dialog, primary, index, compares, waiting, error, cursorRequest;
  function make(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text) node.textContent = text;
    return node;
  }
  function button(label, action) {
    var item = make("button", "st-btn st-toggle", label);
    item.type = "button";
    item.addEventListener("click", action);
    return item;
  }
  function label(source) {
    return { obs: "OBS", hrrr: "HRRR", provider: "Provider" }[source] ||
      source.replace(/^source:/, "");
  }
  function trackPressure(frame, plot, readout, query) {
    if (cursorRequest) cursorRequest.abort();
    cursorRequest = new AbortController();
    var cursor, line = make("span", "st-pressure-line");
    line.hidden = true;
    frame.appendChild(line);
    fetch(window.STORM_WEB.base + "/sounding/plot.json?" + query, { signal: cursorRequest.signal })
      .then(function (reply) { return reply.ok ? reply.json() : null; })
      .then(function (result) { cursor = result; }).catch(function () {});

    function clear() { line.hidden = true; readout.textContent = ""; }
    function track(event) {
      if (!cursor || !cursor.levels.length) return;
      var r = plot.getBoundingClientRect(), area = cursor.area;
      var x = (event.clientX - r.left) / r.width, y = (event.clientY - r.top) / r.height;
      if (x < area[0] || x > area[2] || y < area[1] || y > area[3]) { clear(); return; }
      var top = Math.log(cursor.pressure[1]), span = Math.log(cursor.pressure[0]) - top;
      var pressure = Math.exp(top + (y - area[1]) / (area[3] - area[1]) * span);
      var level = cursor.levels.reduce(function (a, b) {
        return Math.abs(b[0] - pressure) < Math.abs(a[0] - pressure) ? b : a;
      });
      function fmt(value, digits, suffix) { return value == null ? "—" : value.toFixed(digits) + suffix; }
      var wind = level[3] == null || level[4] == null ? "Wind —"
        : "Wind " + fmt(level[4], 0, "°") + " @ " + fmt(level[3], 0, " kt");
      readout.textContent = [fmt(level[0], 0, " hPa"), "T " + fmt(level[1], 1, "°C"),
        "Td " + fmt(level[2], 1, "°C"), wind, fmt(level[5], 0, " m MSL")].join(" · ");
      var fraction = (Math.log(level[0]) - top) / span;
      line.hidden = fraction < 0 || fraction > 1;
      line.style.top = (100 * (area[1] + fraction * (area[3] - area[1]))) + "%";
      line.style.left = (100 * area[0]) + "%";
      line.style.width = (100 * (area[2] - area[0])) + "%";
    }
    plot.addEventListener("pointermove", track);
    plot.addEventListener("pointerdown", track);
    plot.addEventListener("pointerleave", clear);
  }

  var groups = [
    ["Parcel", [
      ["sbcape", "SB CAPE", "J/kg"], ["sbcin", "SB CIN", "J/kg"],
      ["mlcape", "ML CAPE", "J/kg"], ["mlcin", "ML CIN", "J/kg"],
      ["mucape", "MU CAPE", "J/kg"], ["mucin", "MU CIN", "J/kg"]]],
    ["Heights", [["sblcl", "SB LCL", "m AGL"], ["sblfc", "SB LFC", "m AGL"], ["sbel", "SB EL", "m AGL"]]],
    ["Wind", [["srh01", "0–1 km SRH", "m²/s²"], ["srh03", "0–3 km SRH", "m²/s²"], ["shear06", "0–6 km shear", "kt"]]],
    ["Composite", [["stp", "STP", ""], ["scp", "SCP", ""]]]
  ];

  function parameterTable(slot) {
    var area = make("div", "st-sounding-params");
    area.setAttribute("aria-label", "Sounding parameters");
    groups.forEach(function (group) {
      var block = make("section");
      block.appendChild(make("h3", "", group[0]));
      var list = make("dl");
      group[1].forEach(function (field) {
        var value = (slot.params || {})[field[0]];
        list.append(make("dt", "", field[1]), make("dd", "",
          value == null ? "—" : value.toFixed(field[2] ? 0 : 1) + (field[2] ? " " + field[2] : "")));
      });
      block.appendChild(list);
      area.appendChild(block);
    });
    return area;
  }

  function render() {
    var focusKey = dialog.contains(document.activeElement) ? document.activeElement.dataset.focusKey : null;
    var title = make("h2", "", primary.title);
    title.id = "st-sounding-title";
    var slot = primary.soundings[index];
    var meta = make("p", "st-muted", [slot.time,
      slot.lat != null && slot.lon != null ? slot.lat.toFixed(2) + ", " + slot.lon.toFixed(2) : ""]
      .filter(Boolean).join(" · "));
    var slots = make("div", "st-row");
    slots.setAttribute("aria-label", "Sounding time slots");
    if (primary.soundings.length > 1) {
      primary.soundings.forEach(function (item, i) {
        var tab = button(item.label || item.time || "Profile " + (i + 1), function () {
          index = i;
          render();
        });
        tab.dataset.focusKey = "slot-" + i;
        tab.setAttribute("aria-pressed", String(i === index));
        slots.appendChild(tab);
      });
    }
    var controls = make("div", "st-row");
    controls.setAttribute("aria-label", "Comparison soundings");
    Object.keys(primary.available || {}).forEach(function (source) {
      var comparison = compares.get(source);
      var tab = button(waiting.has(source) ? "Loading " + label(source) + "…" : label(source), function () {
        if (comparison) {
          comparison.visible = !comparison.visible;
          render();
          return;
        }
        if (waiting.size) return;
        error = "";
        var request = primary.id;
        waiting.add(source);
        render();
        Shell.command("sounding", { action: "compare", value: { primary: request, source: source } })
          .then(function (ok) { if (!ok) throw new Error("Comparison unavailable. Try again."); })
          .catch(function (failure) {
            if (dialog && primary.id === request && waiting.delete(source)) {
              error = failure.message;
              render();
            }
          });
      });
      tab.dataset.focusKey = "comparison-" + source;
      tab.setAttribute("aria-pressed", String(!!(comparison && comparison.visible)));
      tab.setAttribute("aria-disabled", String(!comparison && !!waiting.size));
      controls.appendChild(tab);
    });

    var feedback = make("p", "st-sounding-feedback", error);
    feedback.setAttribute("role", "status");
    var plot = make("img", "st-sounding-plot");
    plot.alt = "Skew-T/log-p and hodograph for " + primary.title;
    var pending = make("p", "", "Rendering sounding…");
    pending.setAttribute("role", "status");
    plot.addEventListener("load", function () { pending.hidden = true; });
    plot.addEventListener("error", function () {
      plot.hidden = true;
      pending.textContent = "Could not render this sounding.";
    });
    var overlays = Array.from(compares.values()).filter(function (item) { return item.visible; });
    var query = new URLSearchParams({ id: primary.id, slot: index });
    if (overlays.length) query.set("compare", overlays.map(function (item) { return item.id; }).join(","));
    plot.src = window.STORM_WEB.base + "/sounding/plot.png?" + query;

    var frame = make("div", "st-sounding-frame");
    frame.appendChild(plot);
    var readout = make("p", "st-sounding-readout");
    trackPressure(frame, plot, readout, query);
    var foot = make("div", "st-actions");
    var save = make("a", "st-btn st-toggle", "Save PNG");
    save.href = plot.src;
    save.download = "storm-sounding-" + (slot.time || "profile").replace(/[^0-9A-Za-z-]/g, "-") + ".png";
    var copy = button("Copy PNG", function () {
      navigator.clipboard.write([new ClipboardItem({ "image/png": fetch(plot.src).then(function (reply) {
        if (!reply.ok) throw new Error("Could not load plot");
        return reply.blob();
      }) })]).then(function () {
        feedback.textContent = "Copied sounding PNG.";
      }).catch(function () { feedback.textContent = "Could not copy the PNG. Use Save PNG."; });
    });
    copy.hidden = !(navigator.clipboard && navigator.clipboard.write && window.ClipboardItem);
    var close = button("Close", function () { dialog.close(); });
    close.dataset.focusKey = "close";
    foot.append(save, copy, close);
    dialog.replaceChildren(title, meta, slots, controls, feedback, pending, frame, readout, parameterTable(slot), foot);
    if (focusKey) {
      var match = Array.from(dialog.querySelectorAll("button")).find(function (item) {
        return item.dataset.focusKey === focusKey;
      });
      if (match) match.focus();
    }
  }

  Shell.showSounding = function (data) {
    if (!data.soundings || !data.soundings.length) return;
    if (data.compare) {
      if (!dialog || data.primary !== primary.id || !waiting.delete(data.source)) return;
      compares.set(data.source, { id: data.id, visible: true });
      render();
      return;
    }
    primary = data;
    index = data.initialSlot || 0;
    error = "";
    compares = new Map();
    waiting = new Set();
    if (!dialog) {
      var box = dialog = make("dialog", "st-dialog wide st-sounding");
      box.setAttribute("aria-labelledby", "st-sounding-title");
      box.addEventListener("close", function () {
        if (cursorRequest) cursorRequest.abort();
        box.remove();
        if (dialog === box) dialog = null;
      });
      document.body.appendChild(box);
    }
    render();
    if (!dialog.open) dialog.show();
  };
  Shell.escapers.push(function () {
    if (!dialog || !dialog.open || !dialog.contains(document.activeElement)) return false;
    dialog.close();
    return true;
  });
  Shell.soundingError = function (failure) {
    if (!dialog || failure.primary !== primary.id || !waiting.size) return;
    waiting.clear();
    error = failure.message;
    render();
  };
})();
