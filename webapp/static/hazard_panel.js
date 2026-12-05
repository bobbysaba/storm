// The map stays interactive while products from one click fill their tabs.
(function () {
  "use strict";
  var Shell = window.StormShell;
  var panel, title, tabs, body, controller, origin;
  function make(tag, text) {
    var item = document.createElement(tag);
    item.textContent = text || "";
    return item;
  }
  function close() {
    if (!panel || panel.hidden) return false;
    controller.abort();
    panel.hidden = true;
    if (panel.contains(document.activeElement) && origin && origin.isConnected) origin.focus();
    return true;
  }
  function build() {
    panel = make("aside");
    panel.id = "st-hazard-text";
    panel.className = "st-pill";
    panel.setAttribute("aria-labelledby", "st-hazard-title");
    title = make("h2");
    title.id = "st-hazard-title";
    var head = make("header"), dismiss = make("button", "×");
    dismiss.type = "button";
    dismiss.setAttribute("aria-label", "Close hazard text");
    dismiss.addEventListener("click", close);
    head.append(title, dismiss);
    tabs = make("div");
    tabs.className = "st-row";
    tabs.setAttribute("role", "group");
    tabs.setAttribute("aria-label", "Hazard products");
    body = make("pre");
    body.tabIndex = 0;
    body.setAttribute("aria-live", "polite");
    panel.append(head, tabs, body);
    document.body.appendChild(panel);
  }

  Shell.hazardText = function (features, archiveTime) {
    var products = new Map();
    features.forEach(function (feature) {
      var props = feature.properties || {};
      if (props.text_key && !products.has(props.text_key)) {
        products.set(props.text_key, { title: props.text_tab || "Hazard", text: "Loading…" });
      }
    });
    if (!products.size) return;
    if (!panel) build();
    if (!panel.contains(document.activeElement)) origin = document.activeElement;
    if (controller) controller.abort();
    controller = new AbortController();
    var signal = controller.signal, current = products.values().next().value;
    function display() {
      title.textContent = current.title;
      body.textContent = current.text;
      body.scrollTop = 0;
      products.forEach(function (product) {
        product.button.setAttribute("aria-pressed", String(product === current));
      });
    }
    tabs.replaceChildren();
    tabs.hidden = products.size < 2;
    products.forEach(function (product, key) {
      var button = product.button = make("button", product.title);
      button.className = "st-btn st-toggle";
      button.type = "button";
      button.addEventListener("click", function () { current = product; display(); });
      tabs.appendChild(button);
      var query = new URLSearchParams({ k: key });
      if (archiveTime != null) query.set("t", archiveTime);
      fetch(window.STORM_WEB.base + "/hazard/text?" + query, { signal: signal })
        .then(function (reply) {
          if (reply.status === 404) return { text: "This product is no longer active." };
          if (!reply.ok) throw new Error("Hazard text request failed");
          return reply.json();
        })
        .catch(function () { return { text: "Couldn't load this text. Try again in a moment." }; })
        .then(function (result) {
          if (signal.aborted) return;
          product.title = result.title || product.title;
          product.text = result.text || "No text available.";
          if (current === product) display();
        });
    });
    panel.hidden = false;
    display();
    Shell.fitDrawers();
  };
  Shell.escapers.push(close);
})();
