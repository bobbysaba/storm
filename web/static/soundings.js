// ARCHIVE's observed soundings: with SOUNDING open the radiosonde sites are on
// the map, and a click opens the desktop's sounding window
// (ui/sounding/dialog.py) with the launches up to the visitor's clock. The
// build drew each one with that window (web/replay/profiles.py); only the
// header, the launch slider and the cursor line are the browser's.
(function () {
  var cfg = window.STORM_WEB;
  var PROMPT = "observed sounding — click a station  ·  Esc to exit";   // as the desktop's

  var hand = null;              // the viewer's: prompt(text)
  var data = null;              // {map: GeoJSON text, stations: {id: [launch]}}
  var asked = null;
  var active = false;           // SOUNDING is open
  var els = null;
  var station = "", launches = [], at = 0;
  var cursor = null;            // the open picture's levels and axes
  var shown = "";               // the open picture's token

  function el(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function call(fn, args) {
    if (typeof window[fn] === "function") window[fn].apply(null, args);
  }

  function load() {
    if (!asked) {
      asked = fetch(cfg.base + "/archive/soundings").then(function (r) {
        if (!r.ok) throw new Error(r.status);
        return r.json();
      }).then(function (found) { data = found; return found; });
      asked.catch(function () { asked = null; });
    }
    return asked;
  }

  function setActive(on) {
    active = on;
    window._soundingObsModeActive = on;
    if (!on) {
      call("stormClearSoundingStations", []);
      hand.prompt("");
      return;
    }
    hand.prompt(PROMPT);
    load().then(function (found) {
      if (active) call("stormSetSoundingStations", [found.map]);
    }, function () {
      if (active) hand.prompt("couldn't load the sounding sites — close SOUNDING and try again");
    });
  }

  function build() {
    var box = el("div", "sv-window");
    box.id = "sv-sounding";
    box.setAttribute("role", "dialog");
    box.setAttribute("aria-label", "Observed sounding");
    var head = el("div", "sv-window-head");
    var titles = el("div", "sv-window-titles");
    var title = el("div", "sv-window-title"), valid = el("div", "sv-window-sub");
    titles.append(title, valid);
    var scrub = el("div", "sv-scrub");
    var slider = el("input");
    slider.type = "range";
    slider.setAttribute("aria-label", "Launch time");
    var ticks = el("div", "sv-scrub-ticks");
    scrub.append(slider, ticks);
    var save = el("a", "sv-window-button", "SAVE");
    save.title = "Save this sounding as a picture";
    var shut = el("button", "sv-window-close", "×");
    shut.type = "button";
    shut.setAttribute("aria-label", "Close sounding");
    shut.addEventListener("click", close);
    head.append(titles, scrub, save, shut);
    var area = el("div", "sv-sounding-area");
    var frame = el("div", "sv-sounding-frame");
    var img = el("img");
    img.alt = "";
    var line = el("div", "sv-sounding-line");
    line.hidden = true;
    frame.append(img, line);
    area.appendChild(frame);
    var read = el("div", "sv-window-read");
    var note = el("div", "sv-window-note");
    box.append(head, area, note, read);
    document.body.appendChild(box);
    els = { box: box, title: title, valid: valid, scrub: scrub, slider: slider, ticks: ticks, save: save,
            frame: frame, img: img, line: line, read: read, note: note };
    slider.addEventListener("input", function () { at = +slider.value; draw(); });
    frame.addEventListener("pointermove", point);
    frame.addEventListener("pointerdown", point);
    frame.addEventListener("pointerleave", function () { line.hidden = true; read.textContent = ""; });
    img.addEventListener("load", function () {
      note.textContent = "";
      frame.style.setProperty("--shape", img.naturalWidth / img.naturalHeight);
    });
    img.addEventListener("error", function () { note.textContent = "Couldn't load this sounding."; });
  }

  // clock: seconds; only what had been launched by then
  function open(id, clock) {
    if (!els) build();
    station = id;
    launches = [];
    shown = "";
    els.box.hidden = false;
    els.title.textContent = "OBS  ·  " + id + " (" + id + ")";
    els.valid.textContent = "";
    els.note.textContent = "Fetching OBS sounding " + id + "…";
    els.scrub.hidden = els.save.hidden = els.frame.hidden = true;
    els.read.textContent = "";
    load().then(function (found) {
      if (station !== id) return;
      launches = (found.stations[id] || []).filter(function (l) { return l.t <= clock; });
      if (!launches.length) {
        els.note.textContent = "No observed sounding data returned for " + id;
        return;
      }
      at = launches.length - 1;             // the latest, as on the desktop
      els.slider.max = launches.length - 1;
      els.scrub.hidden = launches.length < 2;
      els.ticks.textContent = "";
      var days = launches.some(function (l) { return day(l.t) !== day(launches[0].t); });
      launches.forEach(function (l) {
        els.ticks.appendChild(el("span", "", days ? l.tick + "\n" + day(l.t) : l.tick));
      });
      els.save.hidden = els.frame.hidden = false;
      draw();
    }, function () {
      if (station === id) els.note.textContent = "Couldn't load the soundings. Close this and try again.";
    });
  }

  function day(t) { return new Date(t * 1000).getUTCDate(); }

  function draw() {
    var launch = launches[at], token = station + "-" + launch.t;
    shown = token;
    els.slider.value = at;
    [].forEach.call(els.ticks.children, function (tick, i) { tick.classList.toggle("on", i === at); });
    els.valid.textContent = launch.valid;
    els.note.textContent = "Loading…";
    cursor = null;
    els.line.hidden = true;
    els.read.textContent = "";
    var src = cfg.base + "/sounding.webp?t=" + token;
    els.img.src = els.save.href = src;
    els.save.download = "storm_sounding_" + token + ".webp";
    els.img.alt = "Skew-T, hodograph and parameters for " + station + ", " + launch.valid;
    fetch(cfg.base + "/sounding.json?t=" + token).then(function (r) { return r.ok ? r.json() : null; })
      .then(function (found) { if (shown === token) cursor = found; }, function () {});
  }

  // the level nearest the pointer's pressure, on a log axis
  function point(e) {
    if (!cursor) return;
    var rect = els.frame.getBoundingClientRect();
    var x = (e.clientX - rect.left) / rect.width, y = (e.clientY - rect.top) / rect.height;
    var area = cursor.area;
    if (x < area[0] || x > area[2] || y < area[1] || y > area[3]) {
      els.line.hidden = true;
      els.read.textContent = "";
      return;
    }
    var bottom = Math.log(cursor.pressure[0]), top = Math.log(cursor.pressure[1]);
    var p = Math.exp(top + (y - area[1]) / (area[3] - area[1]) * (bottom - top));
    var best = cursor.levels.reduce(function (a, b) { return Math.abs(b[0] - p) < Math.abs(a[0] - p) ? b : a; });
    var signed = function (v) { return (v < 0 ? "" : "+") + v.toFixed(1); };
    var wind = best[3] === null ? "Wind —" : "Wind " + best[4] + "° @ " + best[3] + " kt";
    els.read.textContent = best[0].toFixed(0) + " hPa  ·  T " + signed(best[1]) + "°C  Td " + signed(best[2]) +
      "°C  ·  " + wind + "  ·  " + best[5] + " m MSL";
    var share = (Math.log(best[0]) - top) / (bottom - top);
    els.line.style.top = 100 * (area[1] + share * (area[3] - area[1])) + "%";
    els.line.style.left = 100 * area[0] + "%";
    els.line.style.width = 100 * (area[2] - area[0]) + "%";
    els.line.hidden = false;
  }

  function close() {
    if (!els || els.box.hidden) return false;
    els.box.hidden = true;
    station = "";
    return true;
  }

  window.StormSoundings = {
    start: function (handle) { hand = handle; },
    setActive: setActive,
    open: open,
    close: close,
    isOpen: function () { return !!els && !els.box.hidden; },
  };
})();
