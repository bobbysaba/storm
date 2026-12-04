// ARCHIVE's radar: the day's Level 2 volumes (web/replay/level2.py), with the
// desktop's product, tilt and DEALIAS controls. The volume at the visitor's
// clock is the latest one begun by then (archive/fetchers/radar_archive_fetcher.py);
// what is picked from it goes to the viewer as its one radar frame.
(function () {
  var cfg = window.STORM_WEB;
  var DEALIASED = "velocity:dealiased";
  var KEPT = 8;                 // volumes' descriptions held

  var hand = null;              // the viewer's handle
  var times = [];
  var volumes = {};             // by number: the description, or the promise of it
  var order = [];
  var at = -1;                  // the volume at the clock
  var ahead = false;            // playing: fetch the next one early
  var product = "reflectivity";
  var tilt = "0.5";
  var dealias = false;
  var wanted = true;            // this visitor's "show data"
  var els = {};

  function load(i) {
    if (!volumes[i]) {
      var asked = volumes[i] = fetch(cfg.base + "/archive/volume?i=" + i).then(function (r) {
        if (!r.ok) throw new Error(r.status);
        return r.json();
      }).then(function (volume) {
        volume.loaded = true;
        volumes[i] = volume;
        order.push(i);
        while (order.length > KEPT) delete volumes[order.shift()];
        return volume;
      });
      asked.catch(function () { delete volumes[i]; });
    }
    return Promise.resolve(volumes[i]);
  }

  function tiltsOf(volume) {
    var scans = volume.scans[dealias && product === "velocity" ? DEALIASED : product] || {};
    return { scans: scans, angles: volume.tilts.filter(function (a) { return scans[a]; }) };
  }

  // the picked angle, or the volume's nearest to it
  function pickScan(volume) {
    var have = tiltsOf(volume);
    var angle = have.angles.slice().sort(function (a, b) { return Math.abs(a - tilt) - Math.abs(b - tilt); })[0];
    return angle === undefined ? null : have.scans[angle];
  }

  function fill(select, options, value) {
    var now = [].map.call(select.options, function (o) { return o.value + "|" + o.text; }).join();
    if (now !== options.map(function (o) { return o[0] + "|" + o[1]; }).join()) {
      select.textContent = "";
      options.forEach(function (o) { select.add(new Option(o[1], o[0])); });
    }
    select.value = value;
  }

  function controls(volume) {
    if (!els.product) return;
    fill(els.product, volume.products, product);
    var angles = volume.tilts;
    var shown = angles.slice().sort(function (a, b) { return Math.abs(a - tilt) - Math.abs(b - tilt); })[0];
    fill(els.tilt, angles.map(function (a) { return [a, a + "°"]; }), shown);
    els.dealias.hidden = product !== "velocity";
  }

  function send(frames) { hand({ radar: { product: "level2", frames: frames } }); }

  function show() {
    if (!hand) return;
    if (at < 0) { send([]); return; }
    var volume = volumes[at];
    if (!volume || !volume.loaded) {
      var asked = at;
      load(asked).then(function () { if (asked === at) show(); },
                       function () { setTimeout(function () { if (asked === at) show(); }, 2000); });
      return;
    }
    controls(volume);
    var scan = pickScan(volume), time = new Date(times[at] * 1000).toISOString();
    var name = product + " " + (scan ? scan.tilt.toFixed(1) : tilt) + "deg " + time.slice(11, 16) + "Z";
    send(scan ? [{ token: scan.token, meta: scan.meta, time: time, label: name + scan.note }] : []);
    if (ahead) prefetch();
  }

  function prefetch() {
    var next = at + 1;
    if (next >= times.length) return;
    load(next).then(function (volume) {
      var scan = wanted && pickScan(volume);
      if (!scan) return;
      ["data", "az", "lut"].forEach(function (part) {
        var img = new Image();
        img.crossOrigin = "anonymous";      // as the page's, so it reuses this download
        img.src = cfg.base + "/radar/gl/" + part + ".png?t=" + scan.token;
      });
    }, function () {});
  }

  function setTime(clock, playing) {
    var i = -1;
    while (i + 1 < times.length && times[i + 1] <= clock) i++;
    var changed = i !== at, started = playing && !ahead;
    at = i;
    ahead = playing;
    if (changed) show();
    else if (started && at >= 0) prefetch();
  }

  // the drawer's controls; they fill in from the first volume
  function build() {
    var pick = els.product = document.createElement("select");
    pick.className = "sv-day sv-product";
    pick.title = "Radar product";
    pick.setAttribute("aria-label", "Radar product");
    pick.addEventListener("change", function () { product = pick.value; show(); });
    var angle = els.tilt = document.createElement("select");
    angle.className = "sv-day sv-tilt";
    angle.title = "Radar tilt angle";
    angle.setAttribute("aria-label", angle.title);
    angle.addEventListener("change", function () { tilt = angle.value; show(); });
    var button = els.dealias = document.createElement("button");
    button.type = "button";
    button.className = "sv-set sv-dealias";
    button.textContent = "DEALIAS";
    button.title = "Region-based velocity dealiasing; a volume that can't be dealiased is shown raw";
    button.hidden = true;
    button.addEventListener("click", function () {
      dealias = !dealias;
      button.classList.toggle("on", dealias);
      button.setAttribute("aria-pressed", dealias);
      show();
    });
    button.setAttribute("aria-pressed", "false");
    return [pick, angle, button];
  }

  window.StormLevel2 = {
    build: build,
    start: function (volumeTimes, handle) { times = volumeTimes; hand = handle; },
    setTime: setTime,
    setWanted: function (on) { wanted = on; },
  };
})();
