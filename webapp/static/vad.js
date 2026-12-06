// Wind profile dialog shared by live radar and archive sources.
(function () {
  "use strict";
  var Shell = window.StormShell;
  var dialog;
  var bands = [
    [0, "#ff8585", "0–3 km"], [3000, "#ffe45c", "3–6 km"],
    [6000, "#70d7ff", "6–9 km"], [9000, "#c0c0d6", "9+ km"]
  ];

  function el(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text) node.textContent = text;
    return node;
  }
  function button(label, action) {
    var node = el("button", "st-btn", label);
    node.type = "button";
    node.addEventListener("click", action);
    return node;
  }
  function utc(seconds) {
    return new Date(seconds * 1000).toISOString().slice(11, 16) + "Z";
  }
  function line(ctx, x0, y0, x1, y1) {
    ctx.beginPath();
    ctx.moveTo(x0, y0);
    ctx.lineTo(x1, y1);
    ctx.stroke();
  }
  var hodoWidth = 400, timeWidth = 760, chartHeight = 336;
  var hodoArea = { x: 180, y: 171, radius: 144 };

  function hodoScale(profile) {
    var peak = 0;
    function include(u, v) {
      if (Number.isFinite(u) && Number.isFinite(v)) {
        peak = Math.max(peak, Math.abs(u), Math.abs(v));
      }
    }
    profile.uKt.forEach(function (u, i) { include(u, profile.vKt[i]); });
    var params = profile.params || {};
    include(params.bunkers_u_kt, params.bunkers_v_kt);
    var padded = peak * 1.1;
    var step = padded <= 30 ? 5 : padded <= 60 ? 10 : padded <= 120 ? 20 : 40;
    return { bound: Math.max(10, Math.ceil(padded / step) * step), step: step };
  }
  var timeArea = { left: 65, right: 735, top: 24, bottom: 292 };
  function heightBounds(heights) {
    var step = heights.length > 1 ? (heights[1] - heights[0]) / 2 : 125;
    return [Math.max(0, heights[0] - step), heights[heights.length - 1] + step];
  }
  function hodograph(ctx, profile, scale, grid, label) {
    var bound = scale.bound;
    var x = hodoArea.x, y = hodoArea.y, radius = hodoArea.radius;
    function u(kt) { return x + kt / bound * radius; }
    function v(kt) { return y - kt / bound * radius; }

    ctx.lineWidth = 1;
    ctx.strokeStyle = grid;
    ctx.fillStyle = label;
    for (var kt = scale.step; kt <= bound; kt += scale.step) {
      ctx.beginPath();
      ctx.arc(x, y, kt / bound * radius, 0, Math.PI * 2);
      ctx.stroke();
      ctx.fillText(String(kt), u(kt) + 4, y - 6);
    }
    line(ctx, x - radius, y, x + radius, y);
    line(ctx, x, y - radius, x, y + radius);
    ctx.fillText("u (kt)", x + radius + 24, y + 4);
    ctx.fillText("v (kt)", x + 8, y - radius - 6);
    ctx.lineWidth = 3;
    ctx.lineCap = "round";
    for (var i = 1; i < profile.heightsM.length; i++) {
      var values = [profile.uKt[i - 1], profile.vKt[i - 1], profile.uKt[i], profile.vKt[i]];
      if (!values.every(Number.isFinite)) continue;
      var band = bands[Math.min(3, Math.max(0, Math.floor(profile.heightsM[i] / 3000)))];
      ctx.strokeStyle = band[1];
      line(ctx, u(values[0]), v(values[1]), u(values[2]), v(values[3]));
    }

    var params = profile.params || {};
    if (Number.isFinite(params.bunkers_u_kt) && Number.isFinite(params.bunkers_v_kt)) {
      var rmX = u(params.bunkers_u_kt), rmY = v(params.bunkers_v_kt);
      ctx.strokeStyle = label;
      ctx.lineWidth = 1.5;
      ctx.beginPath();
      ctx.arc(rmX, rmY, 5, 0, Math.PI * 2);
      ctx.stroke();
      ctx.fillText("RM", rmX + 8, rmY + 4);
    }
  }
  function speedColor(speed) {
    var t = Math.max(0, Math.min(1, speed / 70));
    return "hsl(" + (234 - 215 * t) + " 76% " + (34 + 24 * t) + "%)";
  }
  function timeHeight(ctx, data, profile, grid, label) {
    var edges = data.edges, heights = data.heightsM;
    var left = timeArea.left, right = timeArea.right, top = timeArea.top, bottom = timeArea.bottom;
    var start = edges[0], end = edges[edges.length - 1];
    var bounds = heightBounds(heights), low = bounds[0], high = bounds[1];
    function x(ts) { return left + (ts - start) / (end - start) * (right - left); }
    function y(m) { return bottom - (m - low) / (high - low) * (bottom - top); }

    data.columns.forEach(function (column, i) {
      if (column < 0) return;
      heights.forEach(function (height, j) {
        var speed = data.spdKt[j][column];
        if (!Number.isFinite(speed)) return;
        var lower = j ? (heights[j - 1] + height) / 2 : low;
        var upper = j + 1 < heights.length ? (height + heights[j + 1]) / 2 : high;
        ctx.fillStyle = speedColor(speed);
        ctx.fillRect(x(edges[i]), y(upper), x(edges[i + 1]) - x(edges[i]), y(lower) - y(upper));
      });
    });
    ctx.strokeStyle = grid;
    ctx.lineWidth = 1;
    ctx.strokeRect(left, top, right - left, bottom - top);
    ctx.fillStyle = label;
    ctx.fillText("Height (km)", 12, 15);
    for (var i = 0; i <= 4; i++) {
      var height = low + (high - low) * i / 4;
      line(ctx, left - 4, y(height), left, y(height));
      ctx.fillText((height / 1000).toFixed(1), 27, y(height) + 4);
      var ts = start + (end - start) * i / 4;
      ctx.textAlign = i === 0 ? "left" : i === 4 ? "right" : "center";
      ctx.fillText(utc(ts), x(ts), bottom + 18);
    }
    ctx.textAlign = "left";
    if (profile.ts >= start && profile.ts <= end) {
      ctx.strokeStyle = label;
      ctx.setLineDash([4, 4]);
      line(ctx, x(profile.ts), top, x(profile.ts), bottom);
      ctx.setLineDash([]);
    }
  }

  function diagnosticTable() {
    var table = el("table", "st-vad-table");
    table.appendChild(el("caption", "", "Kinematics"));
    var head = table.createTHead().insertRow();
    ["Layer", "Shear (kt)", "SRH (m²/s²)", "GRW (kt)", "SRW (kt)"].forEach(function (text) {
      var th = el("th", "", text);
      th.scope = "col";
      head.appendChild(th);
    });
    var body = table.createTBody();
    var rows = [["0–1 km", "shear_0_1", "srh_0_1", "grw_0_1", "srw_0_1"],
      ["0–3 km", "shear_0_3", "srh_0_3", "grw_0_3", "srw_0_3"],
      ["0–6 km", "bwd_0_6", null, "grw_0_6", "srw_0_6"]];
    return {
      node: table,
      update: function (params) {
        body.replaceChildren();
        rows.forEach(function (row) {
          var tr = body.insertRow(), th = el("th", "", row[0]);
          th.scope = "row";
          tr.appendChild(th);
          row.slice(1).forEach(function (key) {
            var value = params[key];
            tr.insertCell().textContent = Number.isFinite(value) ? Math.round(value) : "—";
          });
        });
      }
    };
  }

  function show(initialTitle, data) {
    if (dialog && dialog.box.open) {
      if (data) dialog.update(data);
      return;
    }
    var box = el("dialog", "st-dialog st-profile st-vad");
    var title = el("h2", "", initialTitle);
    title.id = "st-vad-title";
    box.setAttribute("aria-labelledby", title.id);
    var header = el("header", "st-profile-header");
    header.append(title, button("Close", function () { box.close(); }));
    var controls = el("div", "st-row st-profile-controls");
    var source = el("select", "st-select");
    source.setAttribute("aria-label", "Wind profile source");
    source.hidden = true;
    var view = "hodograph";
    var hodo = button("Hodograph", function () { view = "hodograph"; draw(); });
    var timeline = button("Time–height", function () { view = "time_height"; draw(); });
    var snr = el("label", "st-slider-wrap", "SNR");
    var intensity = el("input", "st-slider");
    intensity.type = "range";
    intensity.min = 0;
    intensity.max = 30;
    var snrLabel = el("span", "st-muted");
    snr.append(intensity, snrLabel);
    snr.hidden = true;
    controls.append(hodo, timeline, source, snr);

    var frame = el("div", "st-vad-chart");
    var canvas = el("canvas");
    canvas.setAttribute("role", "img");
    frame.appendChild(canvas);
    var dot = el("span", "st-vad-cursor");
    dot.hidden = true;
    frame.appendChild(dot);
    var readout = el("output", "st-vad-readout");
    var status = el("p", "st-profile-status");
    status.setAttribute("role", "status");
    var legend = el("div", "st-vad-legend");
    var time = el("output");
    var slider = el("input", "st-slider");
    slider.type = "range";
    slider.min = 0;
    slider.setAttribute("aria-label", "Wind profile time");
    var scrub = el("div", "st-vad-scrub");
    scrub.append(slider, time);
    var table = diagnosticTable();
    box.append(header, controls, status, frame, readout, legend, scrub, table.node);

    var current, scale, chartWidth = hodoWidth;
    function draw() {
      clearCursor();
      var profile = current && current.profiles && current.profiles[Number(slider.value)];
      var isHodo = view === "hodograph";
      box.classList.toggle("st-vad-time-height", !isHodo);
      hodo.setAttribute("aria-pressed", String(isHodo));
      timeline.setAttribute("aria-pressed", String(!isHodo));
      hodo.disabled = !profile;
      timeline.disabled = !profile || !current.timeHeight;
      scrub.hidden = table.node.hidden = !profile;
      var chartReady = !!profile && (isHodo || !!current.timeHeight);
      frame.hidden = readout.hidden = legend.hidden = !chartReady;
      status.hidden = chartReady;
      status.textContent = !current ? "Fetching wind profiles…" : !profile
        ? "No wind profiles available." : "Time–height data unavailable.";
      if (!profile) return;
      time.textContent = Number.isFinite(profile.ts) ? utc(profile.ts) : profile.label;
      slider.setAttribute("aria-valuetext", profile.label || time.textContent);
      slider.disabled = current.profiles.length < 2;
      table.update(profile.params || {});
      if (!chartReady) return;

      chartWidth = isHodo ? hodoWidth : timeWidth;
      if (canvas.width !== 2 * chartWidth || canvas.height !== 2 * chartHeight) {
        canvas.width = 2 * chartWidth;
        canvas.height = 2 * chartHeight;
      }
      var ctx = canvas.getContext("2d"), css = getComputedStyle(frame);
      var grid = css.getPropertyValue("--vad-grid"), label = css.color;
      ctx.setTransform(2, 0, 0, 2, 0, 0);
      ctx.clearRect(0, 0, chartWidth, chartHeight);
      ctx.font = "13px " + css.fontFamily;
      ctx.lineCap = "butt";
      canvas.setAttribute("aria-label", (isHodo ? "Wind hodograph at " : "Wind speed by time and height, selected profile ") + time.textContent);
      legend.replaceChildren();
      if (isHodo) {
        scale = hodoScale(profile);
        hodograph(ctx, profile, scale, grid, label);
        legend.append(el("span", "", "Height"));
        bands.forEach(function (band) {
          var item = el("b", "", band[2]);
          item.style.color = band[1];
          legend.append(item);
        });
      } else {
        timeHeight(ctx, current.timeHeight, profile, grid, label);
        var ramp = el("span", "st-vad-ramp");
        ramp.style.background = "linear-gradient(90deg, " + [0, 17.5, 35, 52.5, 70].map(speedColor).join(", ") + ")";
        legend.append(el("span", "", "Wind speed"), el("span", "", "0"), ramp, el("span", "", "70+ kt"));
      }
    }
    function clearCursor() {
      dot.hidden = true;
      readout.textContent = "";
    }
    function chartPoint(event) {
      var rect = canvas.getBoundingClientRect();
      return [(event.clientX - rect.left) * chartWidth / rect.width,
        (event.clientY - rect.top) * chartHeight / rect.height];
    }
    function timePosition(event) {
      var point = chartPoint(event), area = timeArea, data = current && current.timeHeight;
      if (!data || point[0] < area.left || point[0] > area.right ||
          point[1] < area.top || point[1] > area.bottom) return null;
      var start = data.edges[0], end = data.edges[data.edges.length - 1];
      var bounds = heightBounds(data.heightsM);
      return {
        ts: start + (end - start) * (point[0] - area.left) / (area.right - area.left),
        height: bounds[0] + (bounds[1] - bounds[0]) * (area.bottom - point[1]) / (area.bottom - area.top)
      };
    }
    function wind(u, v) {
      if (!Number.isFinite(u) || !Number.isFinite(v)) return "No wind";
      var direction = (Math.round(Math.atan2(-u, -v) * 180 / Math.PI) + 360) % 360;
      return "Wind " + direction + "° @ " + Math.round(Math.hypot(u, v)) + " kt";
    }
    canvas.addEventListener("pointermove", function (event) {
      clearCursor();
      if (view === "time_height") {
        var pos = timePosition(event);
        if (!pos) return;
        var data = current.timeHeight;
        var edge = data.edges.findIndex(function (ts) { return ts > pos.ts; });
        var col = data.columns[edge < 0 ? data.columns.length - 1 : edge - 1];
        var row = data.heightsM.reduce(function (nearest, height, i) {
          return Math.abs(height - pos.height) < Math.abs(data.heightsM[nearest] - pos.height) ? i : nearest;
        }, 0);
        readout.textContent = utc(pos.ts) + " · " + Math.round(data.heightsM[row]) + " m AGL · " +
          wind(data.uKt[row][col], data.vKt[row][col]);
        return;
      }
      var profile = current && current.profiles[Number(slider.value)];
      if (!profile) return;
      var point = chartPoint(event), area = hodoArea, bound = scale.bound;
      if (Math.abs(point[0] - area.x) > area.radius || Math.abs(point[1] - area.y) > area.radius) return;
      var u = (point[0] - area.x) * bound / area.radius;
      var v = (area.y - point[1]) * bound / area.radius;
      var nearest = -1, distance = Infinity;
      profile.heightsM.forEach(function (_, i) {
        if (!Number.isFinite(profile.uKt[i]) || !Number.isFinite(profile.vKt[i])) return;
        var d = (profile.uKt[i] - u) ** 2 + (profile.vKt[i] - v) ** 2;
        if (d < distance) { nearest = i; distance = d; }
      });
      if (nearest < 0) return;
      u = profile.uKt[nearest];
      v = profile.vKt[nearest];
      dot.style.left = 100 * (area.x + u / bound * area.radius) / chartWidth + "%";
      dot.style.top = 100 * (area.y - v / bound * area.radius) / chartHeight + "%";
      dot.hidden = false;
      var m = profile.heightsM[nearest];
      readout.textContent = Math.round(m) + " m (" + (m / 304.8).toFixed(1) + " kft) · " +
        wind(u, v) + " · U " + Math.round(u) + " · V " + Math.round(v);
    });
    canvas.addEventListener("pointerleave", clearCursor);
    canvas.addEventListener("click", function (event) {
      if (view !== "time_height") return;
      var pos = timePosition(event);
      if (!pos || !current.profiles.length) return;
      slider.value = current.profiles.reduce(function (nearest, profile, i) {
        return Math.abs(profile.ts - pos.ts) < Math.abs(current.profiles[nearest].ts - pos.ts) ? i : nearest;
      }, 0);
      draw();
    });
    function update(next) {
      current = next;
      title.textContent = next.title || initialTitle;
      source.hidden = !next.sources || next.sources.length < 2;
      if (next.sources) {
        source.replaceChildren();
        next.sources.forEach(function (item) {
          var option = el("option", "", item.label);
          option.value = item.id;
          source.appendChild(option);
        });
        source.value = next.selected;
      }
      snr.hidden = !next.hasIntensity;
      intensity.value = next.minIntensity == null ? 0 : Math.round((next.minIntensity - 1) * 1000);
      snrLabel.textContent = next.minIntensity == null ? "All" : next.minIntensity.toFixed(3);
      slider.max = Math.max(0, (next.profiles || []).length - 1);
      slider.value = next.activeIndex || 0;
      if (!next.timeHeight) view = "hodograph";
      draw();
    }
    function request(args) {
      Shell.command("vad", args).then(function (result) {
        if (result && result.available === false) update({ empty: true });
      }).catch(function (error) {
        if (!box.open) return;
        status.hidden = false;
        status.textContent = error.message;
      });
    }
    source.addEventListener("change", function () { request({ action: "select", id: source.value }); });
    intensity.addEventListener("input", function () {
      snrLabel.textContent = +intensity.value ? (1 + intensity.value / 1000).toFixed(3) : "All";
    });
    intensity.addEventListener("change", function () {
      request({ action: "min_intensity", value: +intensity.value ? 1 + intensity.value / 1000 : null });
    });
    slider.addEventListener("input", draw);
    box.addEventListener("close", function () {
      if (dialog && dialog.box === box) dialog = null;
      box.remove();
    });
    dialog = { box: box, update: update };
    document.body.appendChild(box);
    box.showModal();
    if (data) update(data);
    else {
      draw();
      request({ action: "fetch" });
    }
  }

  var initialTitle = Shell.config.archive ? "VAD Wind Profiles" : "NEXRAD VAD Wind Profile";
  Shell.openVad = function () { show(initialTitle); };
  Shell.on("event", function (msg) {
    if (msg.vad_data) show(initialTitle, msg.vad_data);
  });
})();
