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

  function formatValue(params, key, digits) {
    var value = params[key];
    return value == null ? "—" : value.toFixed(digits);
  }

  function parameterTable(slot) {
    var params = slot.params || {};
    var area = make("div", "st-sounding-params");
    function table(caption, columns, rows) {
      var node = make("table");
      var title = make("caption", "", caption);
      var head = make("thead"), headings = make("tr"), body = make("tbody");
      columns.forEach(function (text) {
        var th = make("th", "", text);
        th.scope = "col";
        headings.appendChild(th);
      });
      head.appendChild(headings);
      rows.forEach(function (row) {
        var tr = make("tr"), th = make("th", "", row[0]);
        th.scope = "row";
        tr.appendChild(th);
        row[1].forEach(function (key) { tr.appendChild(make("td", "", formatValue(params, key, 0))); });
        body.appendChild(tr);
      });
      node.append(title, head, body);
      return node;
    }
    area.append(
      table("Parcels", ["Parcel", "CAPE (J/kg)", "CIN (J/kg)", "LCL (m)", "LFC (m)", "EL (m)"],
        ["sb", "ml", "mu"].map(function (key) {
          return [key.toUpperCase(), ["cape", "cin", "lcl", "lfc", "el"].map(function (suffix) { return key + suffix; })];
        })),
      table("Kinematics", ["Layer", "Shear (kt)", "SRH (m²/s²)", "SRW (kt)"],
        [["0–500 m", "_500"], ["0–1 km", "01"], ["0–3 km", "03"], ["0–6 km", "06"]].map(function (row) {
          return [row[0], ["shear", "srh", "srw"].map(function (key) { return key + row[1]; })];
        }))
    );
    var composites = make("div", "st-sounding-composites");
    ["stp", "scp"].forEach(function (key) {
      composites.append(make("span", "st-muted", key.toUpperCase()), make("b", "", formatValue(params, key, 1)));
    });
    area.appendChild(composites);
    return area;
  }

  function utcTime(value) {
    var time = new Date(value);
    return Number.isNaN(time.getTime()) ? value : time.toISOString().slice(0, 16).replace("T", " ") + "Z";
  }

  function render() {
    var focusKey = dialog.contains(document.activeElement) ? document.activeElement.dataset.focusKey : null;
    var title = make("h2", "", primary.title);
    title.id = "st-sounding-title";
    var slot = primary.soundings[index];
    var meta = make("p", "st-muted st-sounding-meta", [utcTime(slot.time),
      slot.lat != null && slot.lon != null ? slot.lat.toFixed(2) + ", " + slot.lon.toFixed(2) : ""]
      .filter(Boolean).join(" · "));
    var slots = make("div", "st-sounding-slots");
    if (primary.soundings.length > 1) {
      var slider = make("input", "st-slider");
      slider.type = "range";
      slider.min = "0";
      slider.max = String(primary.soundings.length - 1);
      slider.value = String(index);
      slider.dataset.focusKey = "slots";
      slider.setAttribute("aria-label", "Sounding profile time");
      var labels = make("div", "st-sounding-ticks");
      function slotLabel(i) {
        var profile = primary.soundings[i];
        return profile.label || utcTime(profile.time) || "Profile " + (i + 1);
      }
      var active = make("b", "", slotLabel(index));
      slider.setAttribute("aria-valuetext", active.textContent);
      labels.append(make("span", "", slotLabel(0)), active,
        make("span", "", slotLabel(primary.soundings.length - 1)));
      slider.addEventListener("input", function () {
        active.textContent = slotLabel(Number(slider.value));
        slider.setAttribute("aria-valuetext", active.textContent);
      });
      slider.addEventListener("change", function () {
        index = Number(slider.value);
        render();
      });
      slots.append(slider, labels);
    }
    var controls = make("div", "st-row st-profile-controls");
    controls.setAttribute("aria-label", "Comparison soundings");
    var sourceChip = make("span", "st-sounding-primary", label(primary.source));
    controls.appendChild(sourceChip);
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
    var pending = make("p", "st-profile-status", "Rendering sounding…");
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
    var actions = make("div", "st-actions");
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
    actions.append(save, copy, close);
    var heading = make("div");
    heading.append(title, meta);
    var header = make("header", "st-profile-header");
    header.append(heading, actions);
    dialog.replaceChildren(header, slots, controls, feedback, pending, frame, readout, parameterTable(slot));
    if (focusKey) {
      var match = Array.from(dialog.querySelectorAll("[data-focus-key]")).find(function (item) {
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
      var box = dialog = make("dialog", "st-dialog st-profile st-sounding");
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
