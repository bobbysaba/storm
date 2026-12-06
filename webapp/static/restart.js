// The update replaces the server process while keeping this tab's address.
(function () {
  var waiting = false;

  window.stormWaitForRestart = function (instanceId, onTimeout) {
    if (waiting) return;
    waiting = true;
    var deadline = Date.now() + 120000;

    async function check() {
      try {
        var response = await fetch("/healthz", {
          cache: "no-store", signal: AbortSignal.timeout(3000)
        });
        if (response.ok) {
          var health = await response.json();
          if (health.app === "storm" && health.instanceId && health.instanceId !== instanceId) {
            location.reload();
            return;
          }
        }
      } catch (error) {
        // The listener is briefly unavailable while the process is replaced.
      }
      if (Date.now() < deadline) {
        setTimeout(check, 1000);
      } else {
        onTimeout("Could not reconnect. Open STORM from its launcher.");
      }
    }

    setTimeout(check, 1000);
  };
})();
