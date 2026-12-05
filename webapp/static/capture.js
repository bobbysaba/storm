// Shared map composition for the screenshot button and Studio exports.
(function () {
  "use strict";
  var TEXT = "#E8EDF5";
  function compositeFrame(W, H, timeLabel, dataLine, overlays) {
    var out = document.createElement("canvas");
    out.width = W; out.height = H;
    var ctx = out.getContext("2d");
    ctx.fillStyle = "#0D0D14";
    ctx.fillRect(0, 0, W, H);
    var m = window._stormMap;
    if (m && m.getCanvas) ctx.drawImage(m.getCanvas(), 0, 0, W, H);
    ["surface-canvas", "front-canvas"].forEach(function (cid) {
      var sc = document.getElementById(cid);
      if (sc && sc.width && sc.height) ctx.drawImage(sc, 0, 0, W, H);
    });
    if (overlays && overlays.legend) drawLegendCard(ctx, W, H);
    var lines = [];
    if (overlays && overlays.time_stamp && timeLabel) lines.push(timeLabel);
    if (overlays && overlays.status_line && dataLine) lines.push(dataLine);
    drawCaption(ctx, W, H, lines);
    return out;
  }

  function drawCaption(ctx, W, H, lines) {
    if (lines.length) {
      var px = Math.max(12, Math.round(H / 48));
      ctx.font = "600 " + px + "px 'Segoe UI', 'Helvetica Neue', sans-serif";
      var pad = Math.round(px * 0.6), lineH = Math.round(px * 1.3), margin = Math.round(px * 0.8);
      var maxW = Math.max.apply(null, lines.map(function (l) { return ctx.measureText(l).width; }));
      var bw = Math.min(W - 2 * margin, maxW + 2 * pad), bh = lineH * lines.length + 2 * pad;
      ctx.fillStyle = "rgba(15, 15, 26, 0.86)";
      ctx.strokeStyle = "rgba(73, 83, 111, 0.9)";
      ctx.lineWidth = 1;
      ctx.beginPath();
      if (ctx.roundRect) ctx.roundRect(margin, margin, bw, bh, pad * 0.8);
      else ctx.rect(margin, margin, bw, bh);
      ctx.fill(); ctx.stroke();
      ctx.textBaseline = "top";
      lines.forEach(function (l, i) {
        ctx.fillStyle = i === 0 ? TEXT : "#C1C9D8";
        ctx.fillText(l, margin + pad, margin + pad + i * lineH, W - 2 * (margin + pad));
      });
    }
  }

  function drawLegendCard(ctx, W, H, selector) {
    var items = Array.from(document.querySelectorAll(selector || "#legend-body .legend-item"));
    if (!items.length) return;
    var px = Math.max(10, Math.round(H / 72)), pad = Math.round(px * 0.8), rowH = Math.round(px * 1.4);
    ctx.font = px + "px 'Segoe UI', sans-serif";
    items = items.slice(0, Math.min(10, Math.max(0, Math.floor((H - pad * 4) / rowH))));
    if (!items.length) return;
    var textWidth = Math.max.apply(null, items.map(function (item) {
      return ctx.measureText(item.textContent.trim()).width;
    }));
    var bw = Math.min(W - pad * 4, Math.max(Math.round(px * 13), textWidth + pad * 2 + 26));
    var bh = items.length * rowH + pad * 2;
    var x = W - bw - pad * 2, y = H - bh - pad * 2;
    ctx.fillStyle = "rgba(15, 15, 26, 0.86)";
    ctx.strokeStyle = "rgba(73, 83, 111, 0.85)";
    ctx.fillRect(x, y, bw, bh); ctx.strokeRect(x, y, bw, bh);
    ctx.font = px + "px 'Segoe UI', sans-serif";
    ctx.fillStyle = TEXT; ctx.textBaseline = "middle";
    items.forEach(function (it, idx) {
      var lbl = it.textContent.trim();
      var line = it.querySelector("line"), swatch = it.querySelector(".st-legend-swatch");
      var col = line ? line.getAttribute("stroke") : swatch && getComputedStyle(swatch).backgroundColor;
      var ry = y + pad + idx * rowH + rowH / 2;
      ctx.strokeStyle = col || "#8A94A6"; ctx.lineWidth = 2;
      ctx.beginPath(); ctx.moveTo(x + pad, ry); ctx.lineTo(x + pad + 20, ry); ctx.stroke();
      ctx.fillText(lbl, x + pad + 26, ry, bw - pad * 2 - 26);
    });
  }

  function screenshot(overlays) {
    var map = window._stormMap;
    if (!map || !map.getCanvas) return Promise.reject(new Error("The map is still loading."));
    var canvas = map.getCanvas(), rect = canvas.getBoundingClientRect();
    if (!rect.width || !rect.height) return Promise.reject(new Error("The map is still loading."));
    var w = canvas.width, h = canvas.height;
    var prepared = snapshotMarkers(map.getContainer(), rect, w / rect.width, h / rect.height);
    // Copy the rendered map now so an animation can't advance while SVG icons decode.
    var out = compositeFrame(w, h, "", "", null);
    return Promise.all(prepared).then(function (markers) {
      var ctx = out.getContext("2d");
      markers.forEach(function (draw) { if (draw) draw(ctx); });
      drawLegendCard(ctx, w, h,
        "#st-drawer-hazards.open .st-legend-entry, #st-drawer-hazards.open .st-legend-btn.active, #legend-body.visible .legend-item");
      drawCaption(ctx, w, h, [overlays.time, overlays.status].filter(Boolean));
      return new Promise(function (resolve, reject) {
        out.toBlob(function (blob) {
          if (blob) resolve(blob);
          else reject(new Error("Could not encode the screenshot."));
        }, "image/png");
      });
    });
  }

  function snapshotMarkers(container, mapRect, sx, sy) {
    var elements = Array.from(container.querySelectorAll(".maplibregl-marker img, .maplibregl-marker svg"))
      .filter(function (element) { return !element.parentElement.closest("svg"); });
    var labels = Array.from(container.querySelectorAll(".maplibregl-marker")).filter(function (marker) {
      return !marker.children.length && marker.textContent.trim();
    });
    return elements.concat(labels).filter(function (element) {
      return element.getClientRects().length && getComputedStyle(element).visibility === "visible";
    }).map(function (element) {
      var r = element.getBoundingClientRect();
      var x = (r.left - mapRect.left) * sx, y = (r.top - mapRect.top) * sy;
      var w = r.width * sx, h = r.height * sy;
      if (w <= 0 || h <= 0 || x + w < 0 || y + h < 0 ||
          x > mapRect.width * sx || y > mapRect.height * sy) return null;
      if (labels.includes(element)) {
        var style = getComputedStyle(element), color = style.color;
        var bg = style.backgroundColor, border = style.borderColor;
        var size = parseFloat(style.fontSize) * sy;
        var circular = parseFloat(style.borderRadius) > 0;
        var label = element.textContent.trim();
        return function (ctx) {
          ctx.save();
          ctx.fillStyle = bg;
          ctx.strokeStyle = border;
          if (circular) {
            ctx.beginPath();
            ctx.ellipse(x + w / 2, y + h / 2, w / 2, h / 2, 0, 0, Math.PI * 2);
            ctx.fill();
            if (parseFloat(style.borderWidth) > 0) ctx.stroke();
          } else ctx.fillRect(x, y, w, h);
          ctx.fillStyle = color;
          ctx.font = style.fontWeight + " " + size + "px " + style.fontFamily;
          ctx.textAlign = "center";
          ctx.textBaseline = "middle";
          ctx.fillText(label, x + w / 2, y + h / 2, w);
          ctx.restore();
        };
      }
      if (element instanceof HTMLImageElement) {
        if (!element.complete || !element.naturalWidth) return null;
        var url = new URL(element.currentSrc || element.src, location.href);
        if (!["data:", "blob:"].includes(url.protocol) && url.origin !== location.origin) return null;
        return function (ctx) { ctx.drawImage(element, x, y, w, h); };
      }
      var icon = element.cloneNode(true), bitmap = new Image();
      icon.setAttribute("xmlns", "http://www.w3.org/2000/svg");
      icon.setAttribute("width", r.width);
      icon.setAttribute("height", r.height);
      icon.style.color = getComputedStyle(element).color;
      return new Promise(function (resolve) {
        bitmap.onload = function () {
          resolve(function (ctx) { ctx.drawImage(bitmap, x, y, w, h); });
        };
        bitmap.onerror = function () { resolve(null); };
        bitmap.src = "data:image/svg+xml;charset=utf-8," + encodeURIComponent(new XMLSerializer().serializeToString(icon));
      });
    });
  }

  window.StormCapture = { compositeFrame: compositeFrame, screenshot: screenshot };
})();
