// The layers pill, as the desktop's (ui/widgets/layer_order_pill.py): the layers
// that are on, top first, moved up and down and then applied. The order is this
// visitor's and is kept in their browser.
(function () {
  var KEY = "storm.layerOrder";
  var groups = {};          // key -> {label, ids}
  var defaults = [], onTop = [];
  var order = [];           // what the panel shows, bottom to top
  var applied = [];         // what the map has
  var reorder = false;      // has this visitor's order to be put on the map
  var active = {};          // keys of the layers that are on
  var expanded = false;
  var shown = "";           // what the panel was last built from
  var queued = false;
  var els = {};

  // the shared items' layers are made one by one, named by their ids
  var PREFIXES = { annotations: "drawing-", storm_cones: "storm-cone-" };

  function el(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function button(label, onClick, cls) {
    var b = el("button", cls, label);
    b.type = "button";
    b.addEventListener("click", onClick);
    return b;
  }

  // storage can be refused (private windows, embedded pages)
  function saved() {
    try { return JSON.parse(localStorage.getItem(KEY)) || null; } catch (e) { return null; }
  }

  function keep(value) {
    try {
      if (value) localStorage.setItem(KEY, JSON.stringify(value));
      else localStorage.removeItem(KEY);
    } catch (e) { /* the order lasts until the page closes */ }
  }

  function restore() {
    var kept = saved();
    order = (Array.isArray(kept) ? kept : []).filter(function (k) { return groups[k]; });
    reorder = order.length > 0;
    // a layer added since goes just above the one under it by default
    defaults.forEach(function (k, i) {
      if (order.indexOf(k) >= 0) return;
      var under = defaults.slice(0, i).reverse().filter(function (d) { return order.indexOf(d) >= 0; })[0];
      order.splice(under ? order.indexOf(under) + 1 : order.length, 0, k);
    });
    applied = order.slice();
  }

  // --- putting the order on the map -------------------------------------------
  function keyOf(id) {
    for (var i = 0; i < defaults.length; i++) {
      var key = defaults[i];
      if (groups[key].ids.indexOf(id) >= 0 || (PREFIXES[key] && id.indexOf(PREFIXES[key]) === 0)) return key;
    }
    return "";
  }

  // A layer goes where the map page put it, or higher if the one below it in the
  // list is higher: none is pushed down, so no fill ends up under the roads.
  function apply() {
    queued = false;
    if (!reorder || typeof map === "undefined") return;
    var now = map.getLayersOrder();
    var ours = now.filter(keyOf).map(function (id) { return [applied.indexOf(keyOf(id)), now.indexOf(id), id]; })
      .sort(function (a, b) { return a[0] - b[0] || a[1] - b[1]; });
    var after = {}, level = 0;        // what goes where in the page's own order
    ours.forEach(function (entry) {
      level = Math.max(level, entry[1]);
      (after[level] = after[level] || []).push(entry[2]);
    });
    var want = [];
    now.forEach(function (id, i) {
      if (!keyOf(id)) want.push(id);
      if (after[i]) want.push.apply(want, after[i]);
    });
    // the measure line and the place names are never buried
    var top = now.filter(function (id) { return id.indexOf("measure-") === 0; })
      .concat(onTop.filter(function (id) { return now.indexOf(id) >= 0; }));
    want = want.filter(function (id) { return top.indexOf(id) < 0; }).concat(top);
    // from the top down: each goes just under the one already in place above it
    for (var i = want.length - 1; i >= 0; i--) {
      if (now[i] === want[i]) continue;
      map.moveLayer(want[i], want[i + 1]);
      now.splice(now.indexOf(want[i]), 1);
      now.splice(i, 0, want[i]);
    }
  }

  // layers come and go (a new satellite sector, a drawing): put them in place
  function later() {
    if (queued || !reorder) return;
    queued = true;
    setTimeout(apply, 50);
  }

  // --- the pill ----------------------------------------------------------------
  function visible() { return order.filter(function (k) { return active[k]; }); }

  function move(key, up) {
    var list = visible();
    var at = list.indexOf(key), to = at + (up ? 1 : -1);
    if (at < 0 || to < 0 || to >= list.length) return;
    list.splice(to, 0, list.splice(at, 1)[0]);
    // the ones that are off keep their places
    var i = 0;
    order = order.map(function (k) { return active[k] ? list[i++] : k; });
    build();
    var again = els.rows.querySelector('[data-move="' + (up ? "up " : "down ") + key + '"]');
    if (again && !again.disabled) again.focus();
  }

  function confirm() {
    applied = order.slice();
    reorder = true;
    // the default order isn't kept: a reload then leaves the map page's own
    keep(applied.join() === defaults.join() ? null : applied);
    apply();
  }

  function arrow(key, up, enabled) {
    var b = button(up ? "↑" : "↓", function () { move(key, up); });
    b.disabled = !enabled;
    b.dataset.move = (up ? "up " : "down ") + key;
    b.setAttribute("aria-label", "Move " + groups[key].label + (up ? " up" : " down"));
    return b;
  }

  function build() {
    var list = visible().reverse();          // topmost first
    els.toggle.textContent = "LAYERS  " + list.length + "  " + (expanded ? "▲" : "▼");
    els.toggle.setAttribute("aria-expanded", expanded ? "true" : "false");
    els.panel.hidden = !expanded;
    var now = JSON.stringify(list);
    if (!expanded || now === shown) return;
    shown = now;
    els.rows.textContent = "";
    list.forEach(function (key, i) {
      var row = el("div", "sv-layer");
      row.append(el("span", "sv-layer-name", groups[key].label), el("span", "sv-layer-dot", "●"),
                 arrow(key, true, i > 0), arrow(key, false, i < list.length - 1));
      els.rows.appendChild(row);
    });
  }

  // which layers are on, {key: true}
  function setActive(next) {
    if (!els.toggle) return;
    var changed = Object.keys(groups).some(function (k) { return !next[k] !== !active[k]; });
    active = next;
    if (changed) build();
  }

  // layers = cfg.layers: {order: [[key, label, ids], ...] bottom to top, onTop: [...]}
  function create(layers) {
    layers.order.forEach(function (entry) {
      groups[entry[0]] = { label: entry[1], ids: entry[2] };
      defaults.push(entry[0]);
    });
    onTop = layers.onTop;
    restore();

    var pill = els.pill = el("div");
    pill.id = "sv-layers";
    els.panel = el("div", "sv-pill");
    var head = el("div", "sv-layer-head");
    var reset = button("RESET", function () { order = applied.slice(); build(); }, "sv-layer-reset");
    reset.title = "Undo moves not yet applied";
    head.append(el("span", "sv-layer-title", "LAYER ORDER"), reset);
    els.rows = el("div", "sv-layer-rows");
    els.panel.append(head, els.rows, button("APPLY ORDER", confirm, "sv-layer-apply"));
    els.toggle = button("", function () { expanded = !expanded; shown = ""; build(); }, "sv-pill sv-layer-toggle");
    pill.append(els.panel, els.toggle);
    document.body.appendChild(pill);
    build();
    map.on("styledata", later);
    later();
    return pill;
  }

  window.StormLayers = { create: create, setActive: setActive, changed: later };
})();
