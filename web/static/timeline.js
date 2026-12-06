// Pointer scrubbing shared by the app and the public viewer.
(function () {
  "use strict";

  var pad = 4;

  function bindScrub(strip, canScrub, preview, commit, finish) {
    var active = null;
    function fraction(event) {
      var bounds = strip.getBoundingClientRect();
      return Math.max(0, Math.min(1,
        (event.clientX - bounds.left - pad) / Math.max(1, bounds.width - 2 * pad)));
    }
    strip.addEventListener("pointerdown", function (event) {
      if (event.button !== 0 || active !== null || !canScrub()) return;
      strip.setPointerCapture(event.pointerId);
      active = event.pointerId;
      preview(fraction(event));
    });
    strip.addEventListener("pointermove", function (event) {
      if (event.pointerId === active) preview(fraction(event));
    });
    strip.addEventListener("pointerup", function (event) {
      if (event.pointerId === active) commit(fraction(event));
    });
    strip.addEventListener("lostpointercapture", function (event) {
      if (event.pointerId !== active) return;
      active = null;
      finish();
    });
  }

  window.StormTimeline = { bindScrub: bindScrub, pad: pad };
})();
