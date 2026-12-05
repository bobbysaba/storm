// Stands in for the Qt side of the page's bridge to Python (QWebChannel), so
// the one map page runs in a browser. The page calls bridge.on_* when the
// user clicks, drags or moves the map; the viewer is read-only for now, so
// those do nothing. Every slot of ui/map/bridge.py is listed (a test keeps the
// two in step), because the page tests for some of them.
(function () {
  var NOOP_SLOTS = [
    "on_feature_click",
    "on_annotation_click",
    "on_annotation_drag_end",
    "on_drawing_drag_end",
    "on_storm_cone_drag_end",
    "on_storm_cone_place_drag_end",
    "on_storm_cone_click",
    "on_private_pin_route",
    "on_track_point_add",
    "on_track_point_select",
    "on_track_point_move",
    "on_map_dblclick",
    "on_drawing_click",
    "on_radar_station_click",
    "on_js_console",
    "on_sounding_click",
    "on_user_drag",
    "on_satellite_idle",
    "on_radar_gl_failed",
    "on_map_pick_for_route"
  ];
  var bridge = {};
  NOOP_SLOTS.forEach(function (name) { bridge[name] = function () {}; });

  // a plain map click: the measure tool takes it
  bridge.on_map_click = function (lat, lon) {
    if (window.StormViewer) window.StormViewer.mapClick(lat, lon);
  };

  // a click on a shared item shows its details
  [["on_annotation_click", "annotation"], ["on_drawing_click", "drawing"],
   ["on_storm_cone_click", "cone"]].forEach(function (slot) {
    bridge[slot[0]] = function (id) {
      if (window.StormViewer) window.StormViewer.item(slot[1], id);
    };
  });

  // a click on hazard polygons opens their text
  bridge.on_feature_click = function (json) {
    if (window.StormViewer) window.StormViewer.hazards(JSON.parse(json));
  };

  // a radiosonde site, while SOUNDING is open
  bridge.on_obs_station_click = function (id) {
    if (window.StormViewer) window.StormViewer.station(id);
  };

  // a place a lidar scanned from, while LIDAR is open
  bridge.on_lidar_location_click = function (key) {
    if (window.StormViewer) window.StormViewer.lidar(key);
  };

  // the box drawn for surface stations, or giving up on one
  bridge.on_asos_bbox = function (west, south, east, north) {
    if (window.StormViewer) window.StormViewer.asosBox(west, south, east, north);
  };
  bridge.on_asos_box_cancelled = function () {
    if (window.StormViewer) window.StormViewer.asosCancelled();
  };

  // new CONUS tiles are in: the loop can step on
  bridge.on_satellite_idle = function () {
    if (window.StormViewer) window.StormViewer.satelliteIdle();
  };

  bridge.on_radar_gl_failed = function () {
    if (window.StormViewer) window.StormViewer.radarFailed();
  };

  // the map is empty until its tiles are in, so say what is happening
  document.addEventListener("DOMContentLoaded", function () {
    // the server's page already says "Loading map" while the scripts arrive
    var note = document.getElementById("sv-loading") || document.createElement("div"), slow = 0;
    note.id = "sv-loading";
    note.setAttribute("role", "status");
    function show(text) {
      note.textContent = text;
      document.body.appendChild(note);
    }
    var canvas = document.createElement("canvas");
    if (!canvas.getContext("webgl2") && !canvas.getContext("webgl")) {
      show("The map can't be drawn: this browser has WebGL turned off or unavailable.");
      return;
    }
    // "map" is the page's own (ui/map/map_template.html)
    if (map.loaded()) { note.remove(); return; }
    function drawn() {
      clearTimeout(slow);
      note.remove();
    }
    show("Loading map");
    slow = setTimeout(function () {
      show("The map is taking a long time to load. Reloading the page may help.");
    }, 30000);
    map.once("load", drawn);
    map.once("idle", drawn);
  });

  // the page is ready: every storm* function is defined and the map is built
  bridge.on_map_loaded = function () {
    window._stormMapReady = true;
    if (window.StormViewer) window.StormViewer.start();
  };
  // a right-click on the map: the app's shell opens the menu (the hosted viewer has none)
  bridge.on_context_menu = function (lat, lon, feature) {
    if (window.StormViewer && window.StormViewer.contextMenu) window.StormViewer.contextMenu(lat, lon, feature);
  };
  // the pointer's position, for the status pill
  bridge.on_map_move = function (lat, lon) {
    if (window.StormViewer) window.StormViewer.pointer(lat, lon);
  };
  bridge.on_private_pin_copy = function (text) {
    if (navigator.clipboard && navigator.clipboard.writeText) navigator.clipboard.writeText(text);
  };

  // the app's server: each slot is a "bridge" command (webapp/commands.py)
  var token = window.STORM_WEB && window.STORM_WEB.token;
  if (token) {
    var failed = false;
    var send = function (cmd, args) {
      return fetch("/cmd", {
        method: "POST", keepalive: true,
        headers: { "Content-Type": "application/json", "X-Storm-Token": token },
        body: JSON.stringify({ cmd: cmd, args: args })
      }).then(function (reply) {
        if (!reply.ok && !failed) {
          failed = true;
          console.warn("STORM: the server refused " + cmd + " (" + reply.status + ")");
        }
        return reply.json();
      });
    };
    window.stormCommand = function (cmd, args) { return send(cmd, args || {}); };
    var moveTimer = 0, moveArgs = null;
    Object.keys(bridge).forEach(function (name) {
      var local = bridge[name];
      bridge[name] = function () {
        local.apply(null, arguments);
        if (name === "on_feature_click") return; // hazard text belongs to this tab
        var args = Array.prototype.slice.call(arguments);
        if (name === "on_map_move") {
          // the pointer moves constantly: the server hears where it settled
          moveArgs = args;
          if (!moveTimer) moveTimer = setTimeout(function () {
            moveTimer = 0;
            send("bridge", { slot: name, args: moveArgs }).catch(function () {});
          }, 500);
          return;
        }
        send("bridge", { slot: name, args: args }).catch(function () {});
      };
    });
  }

  window.qt = { webChannelTransport: {} };
  window.QWebChannel = function (transport, ready) { ready({ objects: { bridge: bridge } }); };
})();
