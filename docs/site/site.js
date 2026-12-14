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

  // the centre tab widget: the demo video, or one picture, swapped (a picture opens full size when tapped)
  var bar = document.querySelector("[data-tabs] .tabbar");
  var img = document.getElementById("shot"), link = document.getElementById("shotlink");
  var vids = ["promovid", "demovid"].map(function (id) { return document.getElementById(id); });
  var credit = document.getElementById("musiccredit");
  var cap = document.getElementById("shotcap"), page = document.getElementById("p-shot");
  if (bar && img) {
    tabs(bar, function (b) {
      var video = b.dataset.video || "";
      vids.forEach(function (v) {
        var on = v.id === video;
        if (!on) { try { v.pause(); } catch (e) {} }
        v.hidden = !on;
      });
      link.hidden = !!video;
      credit.hidden = video !== "promovid";
      if (!video) {
        img.src = b.dataset.src; img.width = +b.dataset.w; img.height = +b.dataset.h; img.alt = b.dataset.alt;
        link.href = b.dataset.src;
      }
      cap.textContent = b.dataset.cap; page.setAttribute("aria-labelledby", b.id);
    });
    // "Watch the video", Video in the menu, promo.mp4 and demo.mp4 in the tree: those tabs
    var follow = function () {
      var t = { "#promo": "t-promo", "#demo": "t-demo" }[location.hash];
      if (t) document.getElementById(t).click();
    };
    window.addEventListener("hashchange", follow); follow();
  }

  // the promo in the page's theme: the dark video in the dark theme, the light one otherwise (a theme change mid-play
  // swaps it and goes on from the same moment)
  var promo = document.getElementById("promovid");
  if (promo && promo.dataset.light && promo.dataset.dark) {
    var mq = window.matchMedia ? window.matchMedia("(prefers-color-scheme: dark)") : null;
    var isDark = function () {
      var forced = document.documentElement.getAttribute("data-theme");
      if (forced === "dark") return true;
      if (forced === "light") return false;
      return !!(mq && mq.matches);
    };
    var pick = function () {
      var dark = isDark();
      var src = dark ? promo.dataset.dark : promo.dataset.light;
      if (promo.getAttribute("src") === src) return;
      var at = promo.currentTime || 0, playing = !promo.paused && !promo.ended;
      promo.poster = dark ? promo.dataset.posterDark : promo.dataset.posterLight;
      promo.setAttribute("src", src);
      if (at > 0 || playing) {
        promo.addEventListener("loadedmetadata", function once() {
          promo.removeEventListener("loadedmetadata", once);
          try { promo.currentTime = at; } catch (e) {}
          if (playing) { var p = promo.play(); if (p && p.catch) p.catch(function () {}); }
        });
      }
      promo.load();
    };
    pick();
    if (mq) { if (mq.addEventListener) mq.addEventListener("change", pick); else if (mq.addListener) mq.addListener(pick); }
    new MutationObserver(pick).observe(document.documentElement, {attributes: true, attributeFilter: ["data-theme"]});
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
