/* 閲覧の傾向を数える小さな計測（自作）。
 * - 送るのは「何が起きたか」の短い名前だけ（例: v:reservation, c:hero:nav-reservation）。
 *   入力内容・お名前・IP・Cookie は使わない／送らない。サーバーでは日ごとの合計の数としてだけ残す。
 * - 端末の判定は画面の幅だけ。訪問は「このタブで最初の1ページ」を sessionStorage で見分ける（端末の外には出ない）。
 * - 自分のアクセスを数えたくないときは、一度 ?notrack=1 を付けて開く（この端末では以後数えない。?notrack=0 で戻す）。
 */
(function () {
  "use strict";
  var queue = [];
  var once = {};
  var KEY_RE = /^[a-z]{1,3}:[a-z0-9_:-]{1,60}$/;
  var off = false;
  try {
    var q = new URLSearchParams(location.search).get("notrack");
    if (q === "1") { localStorage.setItem("skpNoTrack", "1"); }
    if (q === "0") { localStorage.removeItem("skpNoTrack"); }
    off = localStorage.getItem("skpNoTrack") === "1";
  } catch (e) { /* ストレージが使えない端末でも動かす */ }
  if (navigator.webdriver) { off = true; }

  function add(key, repeat) {
    key = String(key).toLowerCase().replace(/[^a-z0-9_:-]/g, "-").slice(0, 64);
    if (off || !KEY_RE.test(key)) { return; }
    if (!repeat) {
      if (once[key]) { return; }
      once[key] = true;
    }
    queue.push(key);
    if (queue.length >= 40) { flush(); }
  }
  window.skpTrack = function (key) { add(key, false); };

  function flush() {
    if (!queue.length) { return; }
    var body = JSON.stringify({ e: queue.splice(0, 60) });
    try {
      if (navigator.sendBeacon && navigator.sendBeacon("/api/s", new Blob([body], { type: "text/plain" }))) { return; }
    } catch (e) { /* 下の fetch で送る */ }
    try { fetch("/api/s", { method: "POST", body: body, keepalive: true, headers: { "Content-Type": "text/plain" } }); } catch (e) { /* 何もしない */ }
  }
  document.addEventListener("visibilitychange", function () { if (document.visibilityState === "hidden") { flush(); } });
  window.addEventListener("pagehide", flush);
  setInterval(flush, 15000);

  // ---- ページを開いたとき ----
  var w = window.innerWidth || document.documentElement.clientWidth;
  var device = w < 768 ? "mobile" : (w < 1024 ? "tablet" : "pc");
  var path = location.pathname;
  var page = path === "/" ? "top" : /^\/menu\/?$/.test(path) ? "menu" : /^\/detail\//.test(path) ? "detail"
    : /^\/privacy/.test(path) ? "privacy" : /^\/post/.test(path) ? "post" : /^\/calendar/.test(path) ? "calendar" : "other";
  add("pv:" + device);
  add("pg:" + page);
  var first = false;
  try {
    first = !sessionStorage.getItem("skpVisit");
    sessionStorage.setItem("skpVisit", "1");
  } catch (e) { first = false; }
  if (first) {
    add("vi:" + device);
    var ref = "";
    try { ref = document.referrer ? new URL(document.referrer).hostname : ""; } catch (e) { ref = ""; }
    var src = !ref ? "direct"
      : ref === location.hostname ? "self"
      : /(^|\.)google\./.test(ref) && /maps/.test(document.referrer) ? "maps"
      : /(^|\.)google\./.test(ref) ? "google"
      : /yahoo/.test(ref) ? "yahoo"
      : /bing/.test(ref) ? "bing"
      : /instagram/.test(ref) ? "instagram"
      : /facebook|fb\./.test(ref) ? "facebook"
      : /(^|\.)(x|twitter|t)\.(com|co)$/.test(ref) ? "x"
      : /tabelog/.test(ref) ? "tabelog"
      : /line\.me|line-apps/.test(ref) ? "line"
      : /note\.com/.test(ref) ? "note"
      : "other";
    add("rf:" + src);
  }

  // ---- どこまで見たか（各セクションが画面に入ったら1回だけ） ----
  function watchSections() {
    if (!("IntersectionObserver" in window)) { return; }
    var io = new IntersectionObserver(function (entries) {
      entries.forEach(function (en) {
        if (en.isIntersecting) {
          add("v:" + page + "-" + en.target.id);
          io.unobserve(en.target);
        }
      });
    }, { threshold: 0.2 });
    Array.prototype.forEach.call(document.querySelectorAll("section[id]"), function (s) { io.observe(s); });
    var marks = [25, 50, 75, 100];
    window.addEventListener("scroll", function () {
      var doc = document.documentElement;
      var max = doc.scrollHeight - window.innerHeight;
      var pct = max > 0 ? (window.scrollY / max) * 100 : 100;
      while (marks.length && pct >= marks[0] - 2) { add("d:" + page + "-" + marks.shift()); }
    }, { passive: true });
  }

  // ---- どこが押されたか ----
  function label(el) {
    var t = el.getAttribute("data-track");
    if (t) { return t; }
    if (el.hasAttribute("data-res-tab")) { return "tab-" + el.getAttribute("data-res-tab"); }
    if (el.hasAttribute("data-menu-filter")) { return "menu-filter"; }
    if (el.hasAttribute("data-add-pickup")) { return "add-pickup"; }
    if (el.hasAttribute("data-cal-date") || el.hasAttribute("data-slot-time")) { return ""; }  // 予約の流れで数える
    if (el.id === "navToggle") { return "nav-open"; }
    if (el.classList.contains("cal-nav")) { return "cal-month"; }
    var href = el.getAttribute("href") || "";
    if (!href) { return el.type === "submit" ? "" : "button"; }
    if (href.indexOf("tel:") === 0) { return "tel"; }
    if (href.indexOf("mailto:") === 0) { return "mail"; }
    if (href.charAt(0) === "#") { return "to-" + (href.slice(1) || "top"); }
    var u;
    try { u = new URL(href, location.href); } catch (e) { return "link"; }
    if (u.hostname === location.hostname) {
      if (u.hash && u.pathname === "/") { return "to-" + u.hash.slice(1); }
      return u.pathname === "/" ? "home" : /^\/menu/.test(u.pathname) ? "menu-page" : /^\/detail\//.test(u.pathname) ? "menu-detail"
        : /^\/privacy/.test(u.pathname) ? "privacy" : /^\/post/.test(u.pathname) ? "post" : "page";
    }
    var h = u.hostname;
    return /instagram/.test(h) ? "instagram" : /(^|\.)(x|twitter)\.com$/.test(h) ? "x" : /facebook/.test(h) ? "facebook"
      : /note\.com/.test(h) ? "note" : /tabelog/.test(h) && /review|dtlrvwlst/.test(u.pathname) ? "tabelog-reviews"
      : /tabelog/.test(h) ? "tabelog" : /google|goo\.gl/.test(h) ? "map" : "external";
  }
  document.addEventListener("click", function (ev) {
    var el = ev.target.closest ? ev.target.closest("a, button") : null;
    if (!el) { return; }
    var name = label(el);
    if (!name) { return; }
    var sec = el.closest("section[id]");
    var where = sec ? sec.id : el.closest(".mobile-bar") ? "bar" : el.closest("header") ? "header" : el.closest("footer") ? "footer" : "body";
    add("c:" + page + "-" + where + ":" + name, true);
  }, true);

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", watchSections);
  } else {
    watchSections();
  }
})();
