// The viewer: receives the server's map calls over /events and runs them on
// the page, and gives each visitor their own choice of layers.
(function () {
  var cfg = window.STORM_WEB || { base: "" };
  var EMPTY = '{"type":"FeatureCollection","features":[]}';

  // The only page functions a server message may call (web/relay.py sends
  // these); anything else is ignored. A test keeps this list and the server's
  // in step.
  var ALLOWED = [
    "stormSetSpcGeoJSON",
    "stormSetNwsWarningsGeoJSON",
    "stormSetSpcWatchesGeoJSON",
    "stormSetSpcMdsGeoJSON",
    "stormAddVehicle",
    "stormRemoveVehicle"
  ];

  var vehicles = {};
  var statusEl = null;

  function call(fn, args) {
    if (typeof window[fn] === "function") window[fn].apply(null, args);
  }

  // a new connection starts from nothing: what the server sends next is the
  // whole current picture
  function reset() {
    Object.keys(vehicles).forEach(function (id) { call("stormRemoveVehicle", [id]); });
    vehicles = {};
    call("stormSetSpcGeoJSON", [EMPTY, EMPTY, EMPTY, EMPTY, EMPTY, EMPTY]);
    call("stormSetNwsWarningsGeoJSON", [EMPTY]);
    call("stormSetSpcWatchesGeoJSON", [EMPTY]);
    call("stormSetSpcMdsGeoJSON", [EMPTY]);
  }

  function handle(msg) {
    if (msg.reset) { reset(); return; }
    if (ALLOWED.indexOf(msg.fn) < 0 || !Array.isArray(msg.args)) return;
    if (msg.fn === "stormAddVehicle") vehicles[msg.args[0]] = true;
    if (msg.fn === "stormRemoveVehicle") delete vehicles[msg.args[0]];
    call(msg.fn, msg.args);
    updateStatus();
  }

  function setStatus(text, cls) {
    if (!statusEl) return;
    statusEl.textContent = text;
    statusEl.className = "sv-status " + cls;
  }

  function updateStatus() {
    var n = Object.keys(vehicles).length;
    setStatus("LIVE" + (n ? " · " + n + (n === 1 ? " vehicle" : " vehicles") : ""), "ok");
  }

  // layer choices, as in the desktop's hazard drawer: one SPC product at a
  // time, and the rest on or off
  var SPC_PRODUCTS = [["outlook", "Outlook"], ["tor", "Tornado"], ["wind", "Wind"], ["hail", "Hail"]];
  var CATEGORIES = ["MRGL", "SLGHT", "ENH", "MDT", "HIGH"];
  var PRODUCT_KEYS = ["tor", "wind", "hail", "prob", "sig"];
  var TOGGLES = [
    ["warnings", "Warnings", "stormSetNwsWarningsVisible"],
    ["watches", "Watches", "stormSetSpcWatchesVisible"],
    ["mds", "MDs", "stormSetSpcMdsVisible"],
    ["cwa", "CWAs", "stormSetCwaVisible"]
  ];

  function setSpcMode(mode) {
    CATEGORIES.forEach(function (k) { call("stormSetSpcCategoryVisible", [k, mode === "outlook"]); });
    PRODUCT_KEYS.forEach(function (k) { call("stormSetSpcProductVisible", [k, mode === k]); });
  }

  function button(label, onClick) {
    var b = document.createElement("button");
    b.type = "button";
    b.textContent = label;
    b.addEventListener("click", onClick);
    return b;
  }

  function buildToolbar() {
    var bar = document.createElement("div");
    bar.id = "sv-bar";

    var spc = document.createElement("div");
    spc.className = "sv-group";
    var spcLabel = document.createElement("span");
    spcLabel.className = "sv-label";
    spcLabel.textContent = "SPC";
    spc.appendChild(spcLabel);
    var spcButtons = {};
    var mode = "outlook";
    SPC_PRODUCTS.forEach(function (p) {
      var b = button(p[1], function () {
        mode = mode === p[0] ? "" : p[0];       // click again to turn it off
        Object.keys(spcButtons).forEach(function (k) { spcButtons[k].classList.toggle("on", k === mode); });
        setSpcMode(mode);
      });
      spcButtons[p[0]] = b;
      spc.appendChild(b);
    });
    bar.appendChild(spc);

    var layers = document.createElement("div");
    layers.className = "sv-group";
    TOGGLES.forEach(function (t) {
      var on = t[0] === "warnings";
      var b = button(t[1], function () {
        on = !on;
        b.classList.toggle("on", on);
        call(t[2], [on]);
      });
      b.classList.toggle("on", on);
      call(t[2], [on]);
      layers.appendChild(b);
    });
    bar.appendChild(layers);

    statusEl = document.createElement("div");
    statusEl.className = "sv-status";
    statusEl.textContent = "connecting…";
    bar.appendChild(statusEl);

    spcButtons[mode].classList.add("on");
    setSpcMode(mode);
    document.body.appendChild(bar);
  }

  var started = false;
  function start() {
    if (started) return;
    started = true;
    buildToolbar();
    var source = new EventSource(cfg.base + "/events");
    source.onopen = updateStatus;
    source.onmessage = function (e) {
      try { handle(JSON.parse(e.data)); } catch (err) { console.error("viewer: bad message", err); }
    };
    // EventSource reconnects by itself; the server then starts with a reset
    source.onerror = function () { setStatus("RECONNECTING", "warn"); };
  }

  window.StormViewer = { start: start };
  if (window._stormMapReady) start();
})();
