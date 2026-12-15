// Cards fade and rise on scroll, numbers count up, progress bar fills. Respects prefers-reduced-motion.
(function () {
  var reduce = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  function countUp(el) {
    var end = parseFloat(el.getAttribute("data-count"));
    if (isNaN(end) || reduce) return;
    var dec = parseInt(el.getAttribute("data-dec") || "0", 10);
    var sign = el.getAttribute("data-sign") === "1";
    var pre = el.getAttribute("data-pre") || "";
    var suf = el.getAttribute("data-suf") || "";
    var t0 = null, dur = 1100;
    function fmt(v) {
      var s = Math.abs(v).toLocaleString("en-US", { minimumFractionDigits: dec, maximumFractionDigits: dec });
      var sg = v < 0 ? "-" : (sign ? "+" : "");
      return sg + pre + s + suf;
    }
    function step(ts) {
      if (t0 === null) t0 = ts;
      var p = Math.min((ts - t0) / dur, 1), e = 1 - Math.pow(1 - p, 3);
      el.textContent = fmt(end * e);
      if (p < 1) requestAnimationFrame(step); else el.textContent = fmt(end);
    }
    requestAnimationFrame(step);
  }

  function fill(el) {
    el.style.width = el.getAttribute("data-progress") + "%";
  }

  var seen = function (el) {
    el.classList.add("in");
    el.querySelectorAll("[data-count]").forEach(countUp);
    el.querySelectorAll("[data-progress]").forEach(fill);
  };

  var items = document.querySelectorAll(".reveal");
  if (!("IntersectionObserver" in window) || reduce) {
    items.forEach(function (el) { el.classList.add("in"); el.querySelectorAll("[data-progress]").forEach(fill); });
    return;
  }
  var io = new IntersectionObserver(function (entries) {
    entries.forEach(function (e) {
      if (e.isIntersecting) { seen(e.target); io.unobserve(e.target); }
    });
  }, { threshold: 0.12 });
  items.forEach(function (el) { io.observe(el); });
})();
