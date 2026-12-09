// The site's two small behaviours: tabs that switch like the app's, and the status bar's emulated time.
(function () {
  function tabs(bar, onSelect) {
    var buttons = Array.prototype.slice.call(bar.querySelectorAll('[role="tab"]'));
    function select(btn, focus) {
      buttons.forEach(function (b) { b.setAttribute("aria-selected", b === btn ? "true" : "false"); b.tabIndex = b === btn ? 0 : -1; });
      if (focus) btn.focus();
      onSelect(btn);
    }
    buttons.forEach(function (b, i) {
      b.tabIndex = b.getAttribute("aria-selected") === "true" ? 0 : -1;
      b.addEventListener("click", function () { select(b, false); });
      b.addEventListener("keydown", function (e) {
        var k = e.key, n = buttons.length;
        if (k === "ArrowRight") { e.preventDefault(); select(buttons[(i + 1) % n], true); }
        if (k === "ArrowLeft") { e.preventDefault(); select(buttons[(i - 1 + n) % n], true); }
        if (k === "Home") { e.preventDefault(); select(buttons[0], true); }
        if (k === "End") { e.preventDefault(); select(buttons[n - 1], true); }
      });
    });
  }

  // the centre tab widget: one picture, swapped
  var bar = document.querySelector("[data-tabs] .tabbar");
  var img = document.getElementById("shot"), cap = document.getElementById("shotcap"), page = document.getElementById("p-shot");
  if (bar && img) {
    tabs(bar, function (b) {
      img.src = b.dataset.src; img.width = +b.dataset.w; img.height = +b.dataset.h; img.alt = b.dataset.alt;
      cap.textContent = b.dataset.cap; page.setAttribute("aria-labelledby", b.id);
    });
  }

  // the Output dock's tabs: show one console
  var out = document.querySelector("[data-outtabs]");
  if (out) {
    tabs(out, function (b) {
      out.querySelectorAll('[role="tab"]').forEach(function (x) {
        document.getElementById(x.getAttribute("aria-controls")).hidden = x !== b;
      });
    });
  }

  // "running t = ... s x1.00": emulated time, as the app's status bar shows it
  var t = document.getElementById("simt");
  if (t && !(window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches)) {
    var start = performance.now();
    setInterval(function () { t.textContent = ((performance.now() - start) / 1000).toFixed(2); }, 100);
  } else if (t) {
    t.textContent = "8.08";
  }
})();
