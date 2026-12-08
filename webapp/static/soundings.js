// Live and archive share the same plot window and MetPy rendering endpoint.
(function () {
  "use strict";
  var Shell = window.StormShell;
  var dialog, view, primary, index, compares, waiting, error, cursorRequest;
  var MAX_TICKS = 8;  // above this, about five evenly spaced tick labels
  var DIGITS = { lr75: 1, lr03: 1, conv_t: 1, stp: 2, scp: 2, ehi: 2 };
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

  // The plot, its pressure line and readout live as long as the window, so
  // changing the time or a comparison swaps the image in place: the old one
  // stays up (dimmed) until the new one has loaded.
  function makeView() {
    var v = {
      frame: make("div", "st-sounding-frame"), plot: make("img", "st-sounding-plot"),
      line: make("span", "st-pressure-line"), readout: make("p", "st-sounding-readout"),
      pending: make("p", "st-profile-status", "Rendering sounding…"), cursor: null
    };
    v.pending.setAttribute("role", "status");
    v.line.hidden = true;
    v.frame.append(v.plot, v.line);
    v.plot.addEventListener("load", function () {
      v.pending.hidden = true;
      v.plot.hidden = false;
      v.frame.classList.remove("st-loading");
    });
    v.plot.addEventListener("error", function () {
      v.plot.hidden = true;
      v.frame.classList.remove("st-loading");
      v.pending.textContent = "Could not render this sounding.";
      v.pending.hidden = false;
    });
    function clear() { v.line.hidden = true; v.readout.textContent = ""; }
    function track(event) {
      var cursor = v.cursor;
      if (!cursor || !cursor.levels.length) return;
      var r = v.plot.getBoundingClientRect(), area = cursor.area;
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
      v.readout.textContent = [fmt(level[0], 0, " hPa"), "T " + fmt(level[1], 1, "°C"),
        "Td " + fmt(level[2], 1, "°C"), wind, fmt(level[5], 0, " m MSL")].join(" · ");
      var fraction = (Math.log(level[0]) - top) / span;
      v.line.hidden = fraction < 0 || fraction > 1;
      v.line.style.top = (100 * (area[1] + fraction * (area[3] - area[1]))) + "%";
      v.line.style.left = (100 * area[0]) + "%";
      v.line.style.width = (100 * (area[2] - area[0])) + "%";
    }
    v.plot.addEventListener("pointermove", track);
    v.plot.addEventListener("pointerdown", track);
    v.plot.addEventListener("pointerleave", clear);
    v.clear = clear;
    return v;
  }

  function showPlot(query) {
    var key = query.toString();
    if (view.plot.dataset.query === key) return;
    view.plot.dataset.query = key;
    if (view.plot.naturalWidth && !view.plot.hidden) view.frame.classList.add("st-loading");
    else {
      view.pending.textContent = "Rendering sounding…";
      view.pending.hidden = false;
    }
    view.plot.alt = "Skew-T/log-p and hodograph for " + primary.title;
    view.plot.src = window.STORM_WEB.base + "/sounding/plot.png?" + key;
    view.clear();
    view.cursor = null;
    if (cursorRequest) cursorRequest.abort();
    cursorRequest = new AbortController();
    fetch(window.STORM_WEB.base + "/sounding/plot.json?" + key, { signal: cursorRequest.signal })
      .then(function (reply) { return reply.ok ? reply.json() : null; })
      .then(function (result) { view.cursor = result; }).catch(function () {});
  }

  function formatValue(params, key) {
    var value = params[key];
    return value == null ? "—" : value.toFixed(DIGITS[key] || 0);
  }
  function valueCell(tag, slot, key) {
    var cell = make(tag, "", formatValue(slot.params || {}, key));
    var color = (slot.colors || {})[key];
    if (color) cell.style.color = color;
    return cell;
  }

  function parameterTable(slot) {
    var params = slot.params || {};
    var area = make("div", "st-sounding-params");
    function table(caption, columns, rows) {
      var node = make("table");
      var title = make("caption", "", caption);
      var head = make("thead"), headings = make("tr"), body = make("tbody");
      columns.forEach(function (column) {
        var th = make("th", "", column[0]);
        th.scope = "col";
        if (column[1]) th.title = column[1];
        headings.appendChild(th);
      });
      head.appendChild(headings);
      rows.forEach(function (row) {
        var tr = make("tr"), th = make("th", "", row[0]);
        th.scope = "row";
        tr.appendChild(th);
        row[1].forEach(function (key) { tr.appendChild(valueCell("td", slot, key)); });
        body.appendChild(tr);
      });
      node.append(title, head, body);
      return node;
    }
    // SRH obs: only with an archive storm track
    var observed = ["srh_500_obs", "srh01_obs", "srh03_obs"].some(function (key) { return params[key] != null; });
    var kinematics = ["shear", "srh"].concat(observed ? ["srh_obs"] : [], ["srw"]);
    area.append(
      table("Parcels", [["Parcel"], ["CAPE (J/kg)"], ["CIN (J/kg)"], ["LCL (m)"], ["LFC (m)"], ["EL (m)"]],
        ["sb", "ml", "mu"].map(function (key) {
          return [key.toUpperCase(), ["cape", "cin", "lcl", "lfc", "el"].map(function (suffix) { return key + suffix; })];
        })),
      table("Kinematics", [["Layer"], ["Shear (kt)"], ["SRH (m²/s²)", "SRH using the Bunkers right-mover motion"]]
        .concat(observed ? [["SRH obs", "SRH using the observed storm motion from the archive storm track"]] : [],
          [["SRW (kt)"]]),
        [["0–500 m", "_500"], ["0–1 km", "01"], ["0–3 km", "03"], ["0–6 km", "06"]].map(function (row) {
          return [row[0], kinematics.map(function (key) {
            return key === "srh_obs" ? "srh" + row[1] + "_obs" : key + row[1];
          })];
        }))
    );
    var scalars = make("div", "st-sounding-composites");
    (primary.scalars || []).forEach(function (item) {
      var pair = make("span");
      pair.append(make("span", "st-muted", item[2] ? item[1] + " (" + item[2] + ")" : item[1]),
        valueCell("b", slot, item[0]));
      scalars.appendChild(pair);
    });
    area.appendChild(scalars);
    return area;
  }

  function utcTime(value) {
    var time = new Date(value);
    return Number.isNaN(time.getTime()) ? value : time.toISOString().slice(0, 16).replace("T", " ") + "Z";
  }
  function forecastHour(offset) {
    return offset === 0 ? "F0" : offset < 0 ? "T" + offset + "h" : "F+" + offset + "h";
  }
  function timeOf(profile) { return Date.parse(profile.time) || 0; }

  // the comparison's profile nearest the shown time, as the plot picks it
  function nearest(soundings, slot) {
    return soundings.reduce(function (a, b) {
      return Math.abs(timeOf(b) - timeOf(slot)) < Math.abs(timeOf(a) - timeOf(slot)) ? b : a;
    });
  }
  function comparisonLine(source, slot) {
    var params = slot.params || {};
    function v(key) { return formatValue(params, key); }
    return label(source) + "  SB " + v("sbcape") + "  ML " + v("mlcape") + "  MU " + v("mucape") + " J/kg  │  "
      + "SRH01 " + v("srh01") + "  SRH03 " + v("srh03") + " m²/s²  │  SHR06 " + v("shear06") + " kt  │  "
      + "STP " + v("stp") + "  SCP " + v("scp");
  }

  function timeSlider() {
    var slots = make("div", "st-sounding-slots"), count = primary.soundings.length;
    if (count < 2) return slots;
    var hrrr = primary.source === "hrrr";
    var days = new Set(primary.soundings.map(function (profile) { return String(profile.time).slice(0, 10); }));
    function tickLabel(i) {
      var profile = primary.soundings[i], time = new Date(profile.time);
      if (hrrr) return forecastHour(profile.offset);
      if (Number.isNaN(time.getTime())) return profile.label || "Profile " + (i + 1);
      var text = time.toISOString().slice(11, 16).replace(":", "") + "Z";
      return days.size > 1 ? text + " " + time.getUTCDate() : text;
    }
    var slider = make("input", "st-slider");
    slider.type = "range";
    slider.min = "0";
    slider.max = String(count - 1);
    slider.value = String(index);
    slider.dataset.focusKey = "slots";
    slider.setAttribute("aria-label", "Sounding profile time");
    var shown = [];
    if (count <= MAX_TICKS) {
      for (var i = 0; i < count; i++) shown.push(i);
    } else {
      var step = Math.ceil((count - 1) / 4);
      for (var j = 0; j < count - 1; j += step) shown.push(j);
      shown.push(count - 1);
    }
    var ticks = make("div", "st-sounding-ticks");
    var labels = shown.map(function (i) {
      var tick = make("span", "", tickLabel(i)), fraction = i / (count - 1);
      tick.style.left = 100 * fraction + "%";
      tick.style.transform = "translateX(" + -100 * fraction + "%)";
      ticks.appendChild(tick);
      return tick;
    });
    function highlight(value) {
      shown.forEach(function (i, n) { labels[n].classList.toggle("on", i === value); });
      slider.setAttribute("aria-valuetext", tickLabel(value) + ", " + utcTime(primary.soundings[value].time));
    }
    highlight(index);
    slider.addEventListener("input", function () { highlight(Number(slider.value)); });
    slider.addEventListener("change", function () {
      index = Number(slider.value);
      render();
    });
    slots.append(slider, ticks);
    return slots;
  }

  function render() {
    var focusKey = dialog.contains(document.activeElement) ? document.activeElement.dataset.focusKey : null;
    var title = make("h2", "", primary.title);
    title.id = "st-sounding-title";
    var slot = primary.soundings[index];
    var place = slot.lat != null && slot.lon != null ? slot.lat.toFixed(2) + ", " + slot.lon.toFixed(2) : "";
    var when = utcTime(slot.time);
    if (primary.source === "hrrr") {
      var analysis = primary.soundings.find(function (profile) { return profile.offset === 0; });
      when = (analysis ? "Init " + utcTime(analysis.time) + " · " : "") + "Valid " + when
        + " (" + (slot.offset === 0 ? "Analysis" : forecastHour(slot.offset)) + ")";
    }
    var meta = make("p", "st-muted st-sounding-meta", [when, place].filter(Boolean).join(" · "));
    var controls = make("div", "st-row st-profile-controls");
    controls.setAttribute("aria-label", "Comparison soundings");
    var sourceChip = make("span", "st-sounding-primary", label(primary.source));
    controls.appendChild(sourceChip);
    Object.keys(primary.available || {}).forEach(function (source) {
      var comparison = compares.get(source), info = primary.available[source] || {};
      var text = label(source) + (info.distance_km != null ? " · " + Math.round(info.distance_km) + " km" : "");
      var tab = button(waiting.has(source) ? "Loading " + text + "…" : text, function () {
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
    var overlays = Array.from(compares.entries()).filter(function (item) { return item[1].visible; });
    var query = new URLSearchParams({ id: primary.id, slot: index });
    if (overlays.length) query.set("compare", overlays.map(function (item) { return item[1].id; }).join(","));
    showPlot(query);
    var strips = make("div", "st-sounding-compare");
    overlays.forEach(function (item) {
      strips.appendChild(make("p", "", comparisonLine(item[0], nearest(item[1].soundings, slot))));
    });

    var actions = make("div", "st-actions");
    var save = make("a", "st-btn st-toggle", "Save PNG");
    save.href = view.plot.src;
    save.download = "storm-sounding-" + (slot.time || "profile").replace(/[^0-9A-Za-z-]/g, "-") + ".png";
    var copy = button("Copy PNG", function () {
      navigator.clipboard.write([new ClipboardItem({ "image/png": fetch(view.plot.src).then(function (reply) {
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
    dialog.replaceChildren(header, timeSlider(), controls, feedback, view.pending, view.frame, view.readout,
      strips, parameterTable(slot));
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
      compares.set(data.source, { id: data.id, visible: true, soundings: data.soundings });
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
      view = makeView();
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
