// In-page local disk file & folder picker backed by the server's `files_list`
// command (which enforces Home + Case Packages + storm.toml allowed roots).
(function () {
  "use strict";

  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  }

  function formatSize(bytes) {
    if (bytes == null) return "";
    if (bytes >= 1e9) return (bytes / 1e9).toFixed(1) + " GB";
    if (bytes >= 1e6) return (bytes / 1e6).toFixed(1) + " MB";
    if (bytes >= 1e3) return Math.round(bytes / 1e3) + " KB";
    return bytes + " B";
  }

  function ensureStyles() {
    if (document.getElementById("storm-fp-style")) return;
    var s = document.createElement("style");
    s.id = "storm-fp-style";
    s.textContent =
      "dialog.fp-dlg{margin:auto;width:min(560px,calc(100vw - 28px));max-width:560px;padding:16px 18px;" +
      "background:#12151f;border:1px solid #2b3245;border-radius:10px;color:#e8edf7;font:12px/1.4 'Segoe UI',sans-serif;}" +
      "dialog.fp-dlg::backdrop{background:rgba(0,0,0,.62);}" +
      ".fp-head{display:flex;align-items:center;justify-content:space-between;margin-bottom:10px;gap:8px;}" +
      ".fp-title{margin:0;font-size:13px;font-weight:700;letter-spacing:.6px;color:#f4f7ff;}" +
      ".fp-roots{display:flex;flex-wrap:wrap;gap:5px;margin-bottom:8px;}" +
      ".fp-root{height:24px;padding:0 8px;border-radius:5px;border:1px solid #2b3245;background:#191d2b;color:#b8c2d8;font-size:10px;font-weight:600;cursor:pointer;}" +
      ".fp-root:hover{border-color:#4fc3f7;color:#fff;}" +
      ".fp-bar{display:flex;gap:6px;margin-bottom:8px;align-items:center;}" +
      ".fp-path{flex:1;min-width:0;height:28px;padding:0 8px;background:#0c0e16;border:1px solid #252b3b;border-radius:5px;color:#cfd7e6;font:11px ui-monospace,monospace;}" +
      ".fp-up{height:28px;padding:0 10px;border-radius:5px;border:1px solid #2b3245;background:#191d2b;color:#cfd7e6;font-size:11px;cursor:pointer;}" +
      ".fp-up:disabled{opacity:.4;cursor:default;}" +
      ".fp-list{height:240px;overflow:auto;border:1px solid #23293a;border-radius:6px;background:#0d1018;padding:4px;margin-bottom:10px;}" +
      ".fp-row{display:flex;align-items:center;gap:8px;width:100%;box-sizing:border-box;padding:5px 8px;border:0;border-radius:4px;" +
      "background:transparent;color:#dde4f2;font-size:12px;text-align:left;cursor:pointer;}" +
      ".fp-row:hover{background:#1b2030;}" +
      ".fp-row.sel{background:rgba(79,195,247,.16);color:#4fc3f7;}" +
      ".fp-ico{width:18px;text-align:center;flex:0 0 18px;}" +
      ".fp-name{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;}" +
      ".fp-size{color:#7c869f;font-size:10px;}" +
      ".fp-save{display:flex;align-items:center;gap:8px;margin-bottom:10px;}" +
      ".fp-save input{flex:1;height:28px;padding:0 8px;background:#0c0e16;border:1px solid #2b3245;border-radius:5px;color:#fff;font-size:12px;}" +
      ".fp-err{color:#f28b82;font-size:11px;margin:0 0 8px;}" +
      ".fp-foot{display:flex;justify-content:flex-end;gap:8px;}" +
      ".fp-btn{height:28px;padding:0 14px;border-radius:6px;border:1px solid #2b3245;background:transparent;color:#c9d2e6;font-size:11px;font-weight:600;cursor:pointer;}" +
      ".fp-btn.primary{background:#4fc3f7;border-color:#4fc3f7;color:#090b10;}" +
      ".fp-btn:disabled{opacity:.45;cursor:default;}";
    document.head.appendChild(s);
  }

  function defaultCommand(cmd, args) {
    var app = window.STORM_APP || window.STORM_WEB || {};
    return fetch((app.base || "") + "/cmd", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Storm-Token": app.token || "" },
      body: JSON.stringify({ cmd: cmd, args: args || {} })
    }).then(function (r) {
      return r.json().then(function (b) {
        if (!b.ok) throw new Error(b.error || cmd + " failed");
        return b.result;
      });
    });
  }

  window.StormFilePicker = {
    // mode: "dir" (pick folder) | "open" (pick existing file) | "save" (pick folder + filename)
    open: function (opts) {
      opts = opts || {};
      ensureStyles();
      var mode = opts.mode || "open";
      var ext = opts.ext || "";
      var call = opts.command || defaultCommand;
      var dlg = el("dialog", "fp-dlg");
      dlg.setAttribute("aria-label", opts.title || "Choose path");
      var head = el("div", "fp-head");
      head.appendChild(el("h2", "fp-title", opts.title || "Choose Path"));
      dlg.appendChild(head);

      var rootsRow = el("div", "fp-roots");
      var bar = el("div", "fp-bar");
      var upBtn = el("button", "fp-up", "↑ Up");
      upBtn.type = "button";
      var pathIn = el("input", "fp-path");
      pathIn.type = "text";
      bar.append(upBtn, pathIn);
      var list = el("div", "fp-list");
      var err = el("p", "fp-err", "");
      err.hidden = true;

      var saveIn = null;
      var saveWrap = null;
      if (mode === "save") {
        saveWrap = el("div", "fp-save");
        saveWrap.appendChild(el("span", "", "File name:"));
        saveIn = el("input");
        saveIn.type = "text";
        saveIn.value = opts.saveName || "STORM_case.zip";
        saveWrap.appendChild(saveIn);
      }

      var foot = el("div", "fp-foot");
      var cancelBtn = el("button", "fp-btn", "Cancel");
      cancelBtn.type = "button";
      var okBtn = el("button", "fp-btn primary", mode === "dir" ? "Choose Folder" : (mode === "save" ? "Save Here" : "Open"));
      okBtn.type = "button";
      foot.append(cancelBtn, okBtn);

      dlg.append(rootsRow, bar, list);
      if (saveWrap) dlg.appendChild(saveWrap);
      dlg.append(err, foot);

      var current = { path: opts.startPath || "", parent: null };
      var selectedFile = "";

      function setError(msg) {
        err.textContent = msg || "";
        err.hidden = !msg;
      }

      function syncOk() {
        if (mode === "open") okBtn.disabled = !selectedFile;
        else if (mode === "save") okBtn.disabled = !current.path || !saveIn.value.trim();
        else okBtn.disabled = !current.path;
      }

      function load(path) {
        setError("");
        call("files_list", {
          path: path || null,
          kind: mode === "dir" ? "dir" : "file",
          ext: mode === "dir" ? "" : ext
        }).then(function (res) {
          current = res;
          selectedFile = "";
          pathIn.value = res.path;
          upBtn.disabled = !res.parent;
          rootsRow.textContent = "";
          (res.roots || []).forEach(function (r) {
            var b = el("button", "fp-root", r.label);
            b.type = "button";
            b.addEventListener("click", function () { load(r.path); });
            rootsRow.appendChild(b);
          });
          list.textContent = "";
          if (!res.entries.length) {
            list.appendChild(el("div", "fp-row", mode === "dir" ? "(No subfolders)" : "(No matching files)"));
          }
          res.entries.forEach(function (entry) {
            var row = el("button", "fp-row");
            row.type = "button";
            row.append(
              el("span", "fp-ico", entry.isDir ? "📁" : "📦"),
              el("span", "fp-name", entry.name),
              el("span", "fp-size", entry.isDir ? "" : formatSize(entry.size))
            );
            row.addEventListener("click", function () {
              if (entry.isDir) {
                load(entry.path);
              } else {
                selectedFile = entry.path;
                if (saveIn) saveIn.value = entry.name;
                Array.prototype.forEach.call(list.children, function (c) { c.classList.toggle("sel", c === row); });
                syncOk();
              }
            });
            row.addEventListener("dblclick", function () {
              if (entry.isDir) load(entry.path);
              else if (mode === "open") finish({ path: entry.path });
            });
            list.appendChild(row);
          });
          syncOk();
        }).catch(function (e) {
          setError(e.message || String(e));
        });
      }

      function finish(result) {
        dlg.close();
        if (opts.onPick) opts.onPick(result);
      }

      upBtn.addEventListener("click", function () { if (current.parent) load(current.parent); });
      pathIn.addEventListener("keydown", function (e) {
        if (e.key === "Enter") { e.preventDefault(); load(pathIn.value.trim()); }
      });
      if (saveIn) saveIn.addEventListener("input", syncOk);
      cancelBtn.addEventListener("click", function () { dlg.close(); });
      okBtn.addEventListener("click", function () {
        if (mode === "dir") finish({ path: current.path });
        else if (mode === "open" && selectedFile) finish({ path: selectedFile });
        else if (mode === "save" && saveIn.value.trim()) finish({ dir: current.path, filename: saveIn.value.trim() });
      });
      dlg.addEventListener("close", function () { dlg.remove(); });
      document.body.appendChild(dlg);
      dlg.showModal();
      load(opts.startPath || "");
    }
  };
})();
