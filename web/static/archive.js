// ARCHIVE: the day on this visitor's own clock, with the desktop's playback bar
// (ui/controls/archive_controls.py). The server has the day cut into pieces of a
// few minutes, each the picture at its start and the changes after it
// (web/replay/archive.py); this fetches the pieces around the clock and hands
// the viewer what changed.
(function () {
  var cfg = window.STORM_WEB;
  var SPEEDS = [1, 5, 10, 30, 60, 120, 300];
  var KEPT = 6;                 // pieces held
  var RETRY_MS = 2000;
  var GROOVE = 6;               // half the slider's handle

  var core = null;              // the viewer's
  var index = null;
  var clock = 0;                // seconds; 0 until the day is known
  var drawn = 0;                // the time on the map
  var shown = {};               // what is on the map: key -> message
  var pieces = {};              // by number: the piece, or the promise of it
  var order = [];
  var timer = null;
  var speed = SPEEDS.indexOf(10);
  var retry = null;
  var dragging = false;
  var coverage = { spans: [], color: "", title: "" };
  var els = {};
  // drawn, not typed: not every system's fonts have the playback signs
  var ICONS = { play: "M8 5l11 7-11 7z", pause: "M7 5h4v14H7zM13 5h4v14h-4z",
                prev: "M6 5h2v14H6zM20 5v14L9 12z", next: "M16 5h2v14h-2zM4 5l11 7-11 7z" };

  function icon(b, name) {
    b.innerHTML = '<svg viewBox="0 0 24 24" width="13" height="13" fill="currentColor" aria-hidden="true">' +
      '<path d="' + ICONS[name] + '"/></svg>';
    return b;
  }

  function el(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function button(text, tip, onClick, cls) {
    var b = el("button", cls, text);
    b.type = "button";
    b.title = tip;
    b.addEventListener("click", onClick);
    return b;
  }

  function get(path) {
    return fetch(cfg.base + path).then(function (r) {
      if (!r.ok) {
        var error = new Error(r.status);
        error.status = r.status;
        throw error;
      }
      return r.json();
    });
  }

  // -- the pieces -------------------------------------------------------------

  function numberAt(t) {
    return Math.max(0, Math.min(index.chunks - 1, Math.floor((t - index.start) / index.chunk)));
  }

  function load(i) {
    if (!pieces[i]) {
      var asked = pieces[i] = get("/archive/chunk?i=" + i).then(function (piece) {
        piece.loaded = true;
        pieces[i] = piece;
        order.push(i);
        while (order.length > KEPT) delete pieces[order.shift()];
        return piece;
      });
      asked.catch(function () { delete pieces[i]; });
    }
    return Promise.resolve(pieces[i]);
  }

  // the picture at t, from its piece
  function pictureAt(piece, t) {
    var picture = Object.assign({}, piece.state);
    for (var i = 0; i < piece.changes.length && piece.changes[i][0] <= t; i++) {
      var change = piece.changes[i];
      if (change[2] === null) delete picture[change[1]];
      else picture[change[1]] = change[2];
    }
    return picture;
  }

  function apply(picture) {
    Object.keys(shown).forEach(function (key) {
      if (!(key in picture)) core.unset(key);
    });
    Object.keys(picture).forEach(function (key) {
      var next = picture[key], was = shown[key];
      // the same message from another piece is a different object
      if (was === next || (was && JSON.stringify(was) === JSON.stringify(next))) return;
      core.handle(next);
    });
    shown = picture;
  }

  // draw the clock's time, once its piece is in
  function render() {
    clearTimeout(retry);
    var i = numberAt(clock), piece = pieces[i];
    if (!piece || !piece.loaded) {
      core.activity("Loading the day…");
      load(i).then(render, function () {
        core.activity("Couldn't load this part of the day. Retrying.", true);
        clearTimeout(retry);
        retry = setTimeout(render, RETRY_MS);
      });
      return;
    }
    var back = clock < drawn;
    apply(pictureAt(piece, clock));
    drawn = clock;
    core.activity("");
    core.refresh(back);
    window.StormTrails.draw();
    if (cfg.level2) window.StormLevel2.setTime(clock, !!timer);
    if (cfg.lidar) window.StormLidar.setTime(clock);
    // the next piece before playback gets there
    if (timer && i + 1 < index.chunks) load(i + 1).catch(function () {});
  }

  // -- the clock, as archive/time_controller.py -------------------------------

  function clamp(t) { return Math.max(index.start, Math.min(index.end - 1, Math.floor(t))); }

  function setTime(t) {
    if (!index) return;
    clock = clamp(t);
    showClock(clock);
    render();
  }

  // twice a second, except where that would be a fraction of a second a step
  function interval() { return SPEEDS[speed] < 10 ? 1000 : 500; }

  function pause() {
    clearInterval(timer);
    timer = null;
    showPlaying();
  }

  function play() {
    if (!index || timer) return;
    timer = setInterval(function () {
      // wait for the map rather than run ahead of it
      if (drawn !== clock) return;
      var next = clamp(clock + SPEEDS[speed] * interval() / 1000);
      if (next !== clock) setTime(next);
      if (next >= index.end - 1) pause();
    }, interval());
    showPlaying();
  }

  function togglePlay() { if (timer) pause(); else play(); }

  function step(seconds) {
    if (!index) return;
    pause();
    setTime(clock + seconds);
  }

  function jumpToScan(direction) {
    if (!index) return;
    var found = null;
    index.scans.forEach(function (t) {
      if (direction < 0 ? t < clock : found === null && t > clock) found = t;
    });
    if (found === null) return;
    pause();
    setTime(found);
  }

  // -- the bar ------------------------------------------------------------------

  function utc(t) { return new Date(t * 1000).toISOString(); }

  var zones = null;
  function localText(t) {
    if (!zones) {
      zones = (cfg.timeZones.length ? cfg.timeZones : [undefined]).map(function (zone) {
        return new Intl.DateTimeFormat("en-US", { timeZone: zone, hour: "2-digit", minute: "2-digit",
                                                  hourCycle: "h23", timeZoneName: "short" });
      });
    }
    return zones.map(function (z) { return z.format(new Date(t * 1000)); }).join(" / ");
  }

  function showClock(t) {
    els.date.textContent = utc(t).slice(0, 10);
    els.utc.textContent = utc(t).slice(11, 19) + " UTC";
    els.local.textContent = localText(t);
    if (!dragging) els.slider.value = t - index.start;
    var span = Math.max(1, index.end - index.start - 1);
    els.slider.style.setProperty("--fill", 100 * els.slider.value / span + "%");
  }

  function showPlaying() {
    var playing = !!timer;
    icon(els.play, playing ? "pause" : "play");
    els.play.classList.toggle("on", playing);
    els.play.setAttribute("aria-label", playing ? "Pause" : "Play");
  }

  // hour ticks and labels under the slider, and the radar's scans along the top
  function paintAxis() {
    var canvas = els.axis, width = canvas.clientWidth, height = canvas.clientHeight;
    if (!index || !width) return;
    var ratio = window.devicePixelRatio || 1;
    canvas.width = width * ratio;
    canvas.height = height * ratio;
    var paint = canvas.getContext("2d"), style = getComputedStyle(canvas);
    var color = function (name) { return style.getPropertyValue(name).trim(); };
    paint.scale(ratio, ratio);
    paint.clearRect(0, 0, width, height);
    var total = index.end - index.start, span = Math.max(1, width - 2 * GROOVE);
    var x = function (t) { return GROOVE + span * Math.min(1, Math.max(0, (t - index.start) / total)); };
    paintCoverage(x, span);

    paint.fillStyle = color("--scan");
    index.scans.forEach(function (t) { paint.fillRect(Math.floor(x(t)), 0, 1, 2); });

    paint.font = "10px sans-serif";
    var perHour = span * 3600 / total, room = paint.measureText("00Z").width + 12;
    var labels = [1, 2, 3, 6].filter(function (n) { return perHour * n >= room; })[0] || 6;
    var minor = [10, 15, 30].filter(function (m) { return perHour * m / 60 >= 6; })[0];
    var first = Math.floor(index.start / 3600) * 3600, t;
    if (minor) {
      paint.fillStyle = color("--minor");
      for (t = first; t <= index.end; t += minor * 60) {
        if (t >= index.start && t % 3600) paint.fillRect(Math.floor(x(t)), 3, 1, 2);
      }
    }
    for (t = first >= index.start ? first : first + 3600; t <= index.end; t += 3600) {
      var hour = new Date(t * 1000).getUTCHours(), labeled = hour % labels === 0;
      paint.fillStyle = color(labeled ? "--labeled" : "--hour");
      paint.fillRect(Math.floor(x(t)), 3, 1, labeled ? 4 : 3);
      if (!labeled) continue;
      var text = (hour < 10 ? "0" : "") + hour + "Z", w = paint.measureText(text).width;
      paint.fillStyle = color(hour === 0 ? "--day" : "--text");
      paint.fillText(text, Math.min(Math.max(0, x(t) - w / 2), width - w), 18);
    }
  }

  // when the picked lidar was scanning, in a strip under the slider
  function paintCoverage(x, span) {
    var strip = els.coverage;
    strip.hidden = !coverage.spans.length;
    if (strip.hidden) return;
    strip.textContent = "";
    strip.title = coverage.title;
    coverage.spans.forEach(function (s) {
      var from = x(s[0]) - GROOVE, mark = el("span");
      mark.style.left = (100 * from / span) + "%";
      mark.style.width = Math.max(2, x(s[1]) - GROOVE - from) / span * 100 + "%";
      mark.style.background = coverage.color;
      strip.appendChild(mark);
    });
  }

  function buildJump() {
    var box = els.jump = el("dialog");
    box.id = "sv-jump";
    box.setAttribute("aria-label", "Jump to Time");
    var form = el("form");
    var label = el("label", "", "Enter UTC time:");
    var input = el("input");
    input.type = "text";
    input.autocomplete = "off";
    label.appendChild(input);
    var wrong = el("div", "sv-jump-wrong");
    wrong.setAttribute("role", "status");
    var row = el("div", "sv-jump-row");
    var go = el("button", "", "JUMP");
    go.type = "submit";
    row.append(button("Cancel", "Close without jumping", function () { box.close(); }, "sv-jump-cancel"), go);
    form.append(label, wrong, row);
    form.addEventListener("submit", function (e) {
      e.preventDefault();
      var found = input.value.trim().match(/^(\d{4})-(\d\d)-(\d\d)[ T]+(\d\d):(\d\d)(?::(\d\d))?$/);
      if (!found) {
        wrong.textContent = "Write it as 2026-05-17  22:15:00";
        return;
      }
      var t = Date.UTC(+found[1], found[2] - 1, +found[3], +found[4], +found[5], +(found[6] || 0)) / 1000;
      box.close();
      setTime(t);                       // a time outside the day goes to its nearest end
    });
    els.openJump = function () {
      if (!index) return;
      input.value = utc(clock).slice(0, 10) + "  " + utc(clock).slice(11, 19);
      wrong.textContent = "";
      box.showModal();
      input.select();
    };
    box.appendChild(form);
    document.body.appendChild(box);
    core.els.jump = box;
  }

  function buildBar() {
    var bar = els.bar = el("div", "sv-pill");
    bar.id = "sv-archive";
    var top = el("div", "sv-archive-row sv-archive-clock");
    els.date = el("span", "sv-archive-date", "---- -- --");
    els.utc = el("span", "sv-archive-utc", "--:--:-- UTC");
    els.local = el("span", "sv-archive-local", "--:--");
    top.append(el("span", "sv-archive-badge", "ARCHIVE"), el("span", "sv-vline"), els.date, els.utc,
               el("span", "sv-vline"), els.local);

    var slider = els.slider = el("input", "sv-archive-slider");
    slider.type = "range";
    slider.min = 0;
    slider.max = 0;
    slider.setAttribute("aria-label", "Time");
    slider.title = "Drag to move through the session; it loads on release";
    // dragging only shows the time; the map follows on release
    slider.addEventListener("input", function () {
      dragging = true;
      showClock(index.start + Number(slider.value));
    });
    slider.addEventListener("change", function () {
      dragging = false;
      step(index.start + Number(slider.value) - clock);
    });
    els.axis = el("canvas", "sv-axis");
    els.coverage = el("div", "sv-coverage");
    els.coverage.hidden = true;

    var row = el("div", "sv-archive-row");
    els.steps = [button("-1m", "Step back 1 minute", skipStart), button("-10", "Step back 10 seconds (Left or A)", stepBack),
                 null, button("+10", "Step forward 10 seconds (Right or D)", stepForward),
                 button("+1m", "Step forward 1 minute", skipEnd)];
    els.play = els.steps[2] = button("", "Play / pause (Space)", togglePlay);
    els.scanButtons = [icon(button("", "Previous radar scan", function () { jumpToScan(-1); }), "prev"),
                       icon(button("", "Next radar scan", function () { jumpToScan(1); }), "next")];
    els.scanButtons.forEach(function (b) { b.setAttribute("aria-label", b.title); });
    els.speed = el("span", "sv-archive-speed", "SPEED");
    var pick = els.pick = el("select");
    pick.setAttribute("aria-label", "Playback speed");
    SPEEDS.forEach(function (s, i) { pick.add(new Option(s + "×", i)); });
    pick.value = speed;
    pick.addEventListener("change", function () {
      speed = Number(pick.value);
      if (timer) { pause(); play(); }        // the new speed's own interval
    });
    els.speed.appendChild(pick);
    row.append.apply(row, els.steps);
    row.append(el("span", "sv-vline"), els.scanButtons[0], els.scanButtons[1], el("span", "sv-vline"),
               els.speed, button("JUMP", "Jump to a specific time", function () { els.openJump(); }, "sv-jump-open"));
    bar.append(top, slider, els.coverage, els.axis, row);
    document.body.appendChild(bar);
    showPlaying();
  }

  // one-second steps once the day has vehicle observations, starting at 1×. The
  // desktop then plays at 1× only; the speed list stays here, so that a visitor
  // can watch the storms move
  function setPrecision() {
    var text = ["-10", "-1", null, "+1", "+10"];
    var tips = ["Step back 10 seconds", "Step back 1 second (Left or A)", null,
                "Step forward 1 second (Right or D)", "Step forward 10 seconds"];
    els.steps.forEach(function (b, i) {
      if (text[i] === null) return;
      b.textContent = text[i];
      b.title = tips[i];
    });
    speed = SPEEDS.indexOf(1);
    els.pick.value = speed;
  }

  function skipStart() { step(index && index.precision ? -10 : -60); }
  function stepBack() { step(index && index.precision ? -1 : -10); }
  function stepForward() { step(index && index.precision ? 1 : 10); }
  function skipEnd() { step(index && index.precision ? 10 : 60); }

  // bottom centre, pushed right of the status chip; the chip goes above the bar
  // when there isn't room beside it
  function place() {
    var chip = document.getElementById("sv-status"), width = Math.min(680, window.innerWidth - 16);
    var left = (window.innerWidth - width) / 2, clear = chip.offsetLeft + chip.offsetWidth + 8;
    var narrowest = 440;
    var above = false;
    if (left < clear) {
      if (window.innerWidth - clear - 8 >= narrowest) {
        left = clear;
        width = Math.min(width, window.innerWidth - clear - 8);
      } else above = true;
    }
    els.bar.style.left = left + "px";
    els.bar.style.width = width + "px";
    chip.style.bottom = above ? (els.bar.offsetHeight + 14) + "px" : "8px";
    // the map's scale, legend and zoom go above the bar where it reaches them
    var lift = (els.bar.offsetHeight + 4) + "px", right = left + width;
    document.body.style.setProperty("--sv-lift", right > window.innerWidth - 140 ? lift : "0px");
    document.body.style.setProperty("--sv-lift-scale", right > window.innerWidth - 320 ? lift : "0px");
    paintAxis();
    core.placeLayers();
  }

  function open() {
    get("/archive/index").then(function (found) {
      index = found;
      if (cfg.level2) window.StormLevel2.start(index.volumes, core.handle);
      els.slider.max = index.end - index.start - 1;
      if (index.precision) setPrecision();
      core.els.obs.textContent = index.vehicles ? "OBS: 1-second (" + index.vehicles + ")" : "OBS: none";
      core.els.obs.classList.toggle("ok", !!index.vehicles);
      window.StormTrails.setUp(index.trails, { time: time, selected: core.selected });
      place();
      setTime(index.start);
    }).catch(function (error) {
      // the server prepares the day as it starts
      var preparing = error.status === 503;
      core.activity(preparing ? "The server is preparing the day…" : "Couldn't load the day. Retrying.",
                    !preparing);
      setTimeout(open, RETRY_MS);
    });
  }

  function time() { return clock * 1000; }

  function start(viewer) {
    core = viewer;
    buildBar();
    buildJump();
    window.addEventListener("resize", place);
    new ResizeObserver(function () { requestAnimationFrame(place); })
      .observe(document.getElementById("sv-status"));
    place();
    open();
  }

  window.StormArchive = {
    start: start, time: time,
    // for the lidar: its first sweep, and when it was scanning
    jump: function (t) { if (index) { pause(); setTime(t); } },
    cover: function (spans, color, title) {
      coverage = { spans: spans, color: color, title: title };
      paintAxis();
      place();
    },
    // the desktop's ARCHIVE keys
    play: togglePlay, step_back: stepBack, step_forward: stepForward, skip_start: skipStart, skip_end: skipEnd
  };
})();
