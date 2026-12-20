/* xG-Elo: hover and keyboard layer for the server-rendered SVG charts.
   The point list sits next to each chart in <script type="application/json">:
   [{name, cls, pts: [[x, y, xLabel, value, extra], ...]}] in SVG viewBox units. */
(function () {
  "use strict";
  var NS = "http://www.w3.org/2000/svg";

  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text; /* labels are data: never innerHTML */
    return e;
  }

  /* index of the point whose x is closest (pts sorted by x) */
  function nearest(pts, x) {
    var lo = 0, hi = pts.length - 1;
    if (hi < 0) return -1;
    while (lo < hi) {
      var mid = (lo + hi) >> 1;
      if (pts[mid][0] < x) lo = mid + 1; else hi = mid;
    }
    if (lo > 0 && Math.abs(pts[lo - 1][0] - x) <= Math.abs(pts[lo][0] - x)) lo -= 1;
    return lo;
  }

  /* index of the last point with x <= target, or -1 */
  function atOrBefore(pts, x) {
    var lo = 0, hi = pts.length;
    while (lo < hi) {
      var mid = (lo + hi) >> 1;
      if (pts[mid][0] <= x + 1e-6) lo = mid + 1; else hi = mid;
    }
    return lo - 1;
  }

  function setup(script) {
    var svg = document.getElementById(script.getAttribute("data-for"));
    if (!svg) return;
    var series;
    try { series = JSON.parse(script.textContent); } catch (e) { return; }
    series = series.filter(function (s) { return s.pts && s.pts.length; });
    if (!series.length) return;
    var fig = svg.closest(".chart-wrap");
    var tip = fig && fig.querySelector(".tooltip");
    var area = svg.querySelector(".hover-area");
    if (!tip || !area) return;
    var left = +area.getAttribute("x"), right = left + +area.getAttribute("width");
    var top = +area.getAttribute("y"), bottom = top + +area.getAttribute("height");
    var tol = Math.max(6, (right - left) * 0.012);

    var cross = document.createElementNS(NS, "line");
    cross.setAttribute("class", "crosshair");
    cross.setAttribute("y1", top);
    cross.setAttribute("y2", bottom);
    cross.style.display = "none";
    svg.insertBefore(cross, area);
    var dots = series.map(function (s) {
      var c = document.createElementNS(NS, "circle");
      c.setAttribute("class", "hover-dot " + s.cls);
      c.setAttribute("r", "4.5");
      c.style.display = "none";
      svg.insertBefore(c, area);
      return c;
    });
    var longest = series.reduce(function (a, s) { return s.pts.length > a.pts.length ? s : a; }, series[0]);
    var focusIdx = -1;

    function svgPoint(x, y, toScreen) {
      var ctm = svg.getScreenCTM();
      if (!ctm) return null;
      var pt = svg.createSVGPoint();
      pt.x = x; pt.y = y;
      return pt.matrixTransform(toScreen ? ctm : ctm.inverse());
    }

    function hide() {
      tip.hidden = true;
      cross.style.display = "none";
      dots.forEach(function (d) { d.style.display = "none"; });
    }

    function show(x) {
      var snap = null, best = Infinity;
      series.forEach(function (s) {
        var i = nearest(s.pts, x);
        var d = Math.abs(s.pts[i][0] - x);
        if (d < best) { best = d; snap = s.pts[i][0]; }
      });
      /* every series at that x: its own point there, else its last value before
         it (ratings hold between games), shown with that point's own date */
      var rows = [];
      series.forEach(function (s, k) {
        var p = s.pts[nearest(s.pts, snap)], stale = false;
        if (Math.abs(p[0] - snap) > tol) {
          var j = atOrBefore(s.pts, snap);
          p = j >= 0 ? s.pts[j] : null;
          stale = true;
        }
        if (!p) { dots[k].style.display = "none"; return; }
        dots[k].setAttribute("cx", p[0]);
        dots[k].setAttribute("cy", p[1]);
        dots[k].style.display = stale ? "none" : "";
        rows.push({ s: s, p: p, stale: stale });
      });
      if (!rows.length) return hide();
      cross.setAttribute("x1", snap);
      cross.setAttribute("x2", snap);
      cross.style.display = "";

      tip.textContent = "";
      var fresh = rows.filter(function (r) { return !r.stale; });
      var head = (fresh[0] || rows[0]).p[2];
      tip.appendChild(el("div", "tt-head", head));
      rows.forEach(function (r) {
        var row = el("div", "tt-row");
        row.appendChild(el("i", "key " + r.s.cls));
        row.appendChild(el("b", null, r.p[3]));
        row.appendChild(el("span", null, r.p[2] !== head ? r.s.name + " · Stand " + r.p[2] : r.s.name));
        tip.appendChild(row);
        if (r.p[4] && !r.stale) tip.appendChild(el("div", "tt-extra", r.p[4]));
      });
      tip.hidden = false;

      var yTop = Math.min.apply(null, (fresh.length ? fresh : rows).map(function (r) { return r.p[1]; }));
      var c = svgPoint(snap, yTop, true);
      if (!c) return;
      var fr = fig.getBoundingClientRect();
      var lx = c.x - fr.left + fig.scrollLeft, ly = c.y - fr.top;
      var w = tip.offsetWidth, h = tip.offsetHeight;
      var tx = lx + 14;
      if (tx + w > fig.scrollLeft + fig.clientWidth - 4) tx = lx - 14 - w;
      if (tx < fig.scrollLeft + 4) tx = fig.scrollLeft + 4;
      var ty = ly - h - 10;
      if (ty < 0) ty = ly + 14;
      tip.style.left = tx + "px";
      tip.style.top = ty + "px";
    }

    svg.addEventListener("pointermove", function (e) {
      var p = svgPoint(e.clientX, e.clientY, false);
      if (!p || p.x < left - 4 || p.x > right + 4 || p.y < top - 4 || p.y > bottom + 4) return hide();
      show(p.x);
    });
    svg.addEventListener("pointerleave", hide);
    svg.addEventListener("focus", function () {
      if (focusIdx < 0) focusIdx = longest.pts.length - 1;
      show(longest.pts[focusIdx][0]);
    });
    svg.addEventListener("blur", hide);
    svg.addEventListener("keydown", function (e) {
      var n = longest.pts.length;
      if (e.key === "ArrowLeft") focusIdx = Math.max(0, focusIdx - 1);
      else if (e.key === "ArrowRight") focusIdx = Math.min(n - 1, focusIdx + 1);
      else if (e.key === "Home") focusIdx = 0;
      else if (e.key === "End") focusIdx = n - 1;
      else if (e.key === "Escape") { hide(); return; }
      else return;
      e.preventDefault();
      show(longest.pts[focusIdx][0]);
    });
  }

  Array.prototype.forEach.call(document.querySelectorAll("script.chart-data"), setup);

  /* season / club pickers apply on change; the button stays for no-JS use */
  Array.prototype.forEach.call(document.querySelectorAll("form.inline select"), function (s) {
    s.addEventListener("change", function () { s.form.submit(); });
  });

  /* match list: open on the current matchday unless the address names another one */
  var jump = document.querySelector("[data-jump]");
  if (jump && !location.hash) jump.scrollIntoView({ block: "start" });

  /* top navigation on narrow screens: show the current page, fade the edge while more follows */
  var nav = document.querySelector("header.top nav");
  if (nav) {
    var on = nav.querySelector("a.on");
    if (on && nav.scrollWidth > nav.clientWidth) nav.scrollLeft = on.offsetLeft - 8;
    var edge = function () {
      nav.classList.toggle("more", nav.scrollLeft + nav.clientWidth < nav.scrollWidth - 4);
    };
    nav.addEventListener("scroll", edge, { passive: true });
    window.addEventListener("resize", edge);
    edge();
  }
})();
