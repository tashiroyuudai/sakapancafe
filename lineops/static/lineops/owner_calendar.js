/* 店主用の管理画面（カレンダー・予約一覧・その日の詳細）。
 * 鍵は URL の # の後ろ（t=...）か、LINE のメニューから開いたときは LINE の本人確認でもらう。
 * サーバーにはヘッダー X-Owner-Token で送る。
 * 表示する文字はすべて textContent で入れる（HTML として解釈させない）。 */
(function () {
  "use strict";
  var WEEKDAYS = "月火水木金土日";
  var params = new URLSearchParams(location.hash.slice(1));
  var token = params.get("t") || "";
  var firstView = new URLSearchParams(location.search).get("view") || params.get("view") || "calendar";
  var liffId = document.getElementById("ocConfig").getAttribute("data-liff-id") || "";
  // 鍵をアドレス欄・履歴に残さない
  if (token && history.replaceState) { history.replaceState(null, "", location.pathname); }

  var state = { year: 0, month: 0, data: null, day: null, view: "calendar" };
  var $ = function (id) { return document.getElementById(id); };

  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) { e.className = cls; }
    if (text !== undefined && text !== null) { e.textContent = text; }
    return e;
  }

  function todayIso() { return new Date(Date.now() + 9 * 3600 * 1000).toISOString().slice(0, 10); }

  function showMessage(text, isError) {
    var m = $("ocMessage");
    m.textContent = text || "";
    m.className = "oc-message" + (isError ? " error" : "");
    m.hidden = !text;
    if (text) { window.scrollTo({ top: 0, behavior: "smooth" }); }
  }

  function busy(on, text) {
    $("ocBusyText").textContent = text || "読み込み中…";
    $("ocBusy").hidden = !on;
  }

  function api(method, url, body) {
    var opts = { method: method, headers: { "X-Owner-Token": token }, cache: "no-store" };
    if (body) {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(body);
    }
    return fetch(url, opts).then(function (res) {
      return res.json().catch(function () { return { ok: false, error: "通信エラーが起きました。" }; });
    }, function () {
      return { ok: false, error: "通信できませんでした。電波の良いところで、もう一度お試しください。" };
    });
  }

  // ---- 画面の切り替え ----
  function show(view) {
    state.view = view;
    $("viewCalendar").hidden = view !== "calendar";
    $("viewList").hidden = view !== "list";
    $("viewDay").hidden = view !== "day";
    Array.prototype.forEach.call(document.querySelectorAll(".oc-tab"), function (t) {
      t.setAttribute("aria-pressed", String(t.getAttribute("data-view") === view || (view === "day" && t.getAttribute("data-view") === state.back)));
    });
    window.scrollTo(0, 0);
  }

  // ---- カレンダー ----
  function loadMonth(year, month) {
    var ym = year ? (year + "-" + month) : "";
    $("ocTitle").textContent = "読み込み中…";
    return api("GET", "/line/calendar/api/month" + (ym ? "?ym=" + ym : "")).then(function (data) {
      if (!data.ok) { $("ocTitle").textContent = ""; showMessage(data.error, true); return; }
      state.year = data.year; state.month = data.month; state.data = data;
      renderMonth();
    });
  }

  function renderMonth() {
    var data = state.data;
    $("ocTitle").textContent = data.year + "年" + data.month + "月";
    $("ocPrev").disabled = !data.prev;
    $("ocNext").disabled = !data.next;
    var grid = $("ocDays");
    grid.textContent = "";
    var today = todayIso();
    for (var i = 0; i < data.days[0].weekday; i++) { grid.appendChild(el("span", "oc-empty")); }
    data.days.forEach(function (d) {
      var b = el("button", "oc-day " + d.status + (d.date < today ? " past" : "") + (d.date === today ? " today" : ""));
      b.type = "button";
      b.appendChild(el("span", "num", d.day));
      if (d.label) { b.appendChild(el("span", "lbl", d.label)); }
      if (d.reservations) { b.appendChild(el("span", "cnt", "予約" + d.reservations)); }
      b.addEventListener("click", function () { openDay(d.date, "calendar"); });
      grid.appendChild(b);
    });
  }

  function findDay(iso) {
    if (!state.data) { return null; }
    for (var i = 0; i < state.data.days.length; i++) { if (state.data.days[i].date === iso) { return state.data.days[i]; } }
    return null;
  }

  // ---- 予約一覧 ----
  function loadList() {
    busy(true);
    return api("GET", "/line/calendar/api/upcoming").then(function (data) {
      busy(false);
      if (!data.ok) { showMessage(data.error, true); return; }
      $("ocListTitle").textContent = "今日から" + data.span + "日間の予約";
      var box = $("ocList");
      box.textContent = "";
      if (!data.days.length) {
        box.appendChild(el("p", "oc-empty-msg", "この期間の予約はありません。"));
        return;
      }
      data.days.forEach(function (d) {
        var b = el("button", "oc-list-day");
        b.type = "button";
        b.appendChild(el("span", "go", "くわしく ▶"));
        var title = el("div", "d", d.label);
        if (d.today) { title.appendChild(el("span", "today-tag", "きょう")); }
        b.appendChild(title);
        var summary = "予約 " + d.count + " 件";
        if (d.items) { summary += "・注文 " + d.items + " 点"; }
        if (d.pending) { summary += "・確認待ち " + d.pending + " 件"; }
        b.appendChild(el("div", "s", summary));
        b.appendChild(el("div", "s", d.times.join("、")));
        b.addEventListener("click", function () { openDay(d.date, "list"); });
        box.appendChild(b);
      });
    });
  }

  // ---- その日の詳細 ----
  function stateText(d) {
    if (!d) { return ""; }
    var regular = state.data.regular;
    return {
      open: "いつもどおり営業（" + regular[0] + "〜" + regular[1] + "）",
      closed: "お休み",
      hours: "営業時間の変更（" + d.label.replace("-", "〜") + "）",
      regular: "定休日"
    }[d.status];
  }

  function ensureMonthFor(iso) {
    var y = parseInt(iso.slice(0, 4), 10), m = parseInt(iso.slice(5, 7), 10);
    if (state.data && state.year === y && state.month === m) { return Promise.resolve(); }
    return loadMonth(y, m);
  }

  function openDay(iso, back) {
    state.back = back;
    busy(true);
    showMessage("");
    return Promise.all([api("GET", "/line/calendar/api/detail?date=" + iso), ensureMonthFor(iso)]).then(function (results) {
      busy(false);
      var detail = results[0];
      if (!detail.ok) { showMessage(detail.error, true); return; }
      renderDay(detail, findDay(iso));
      show("day");
    });
  }

  function renderDay(detail, d) {
    state.day = d;
    $("ocDayTitle").textContent = detail.label;
    var st = stateText(d);
    var n = detail.reservations.length;
    var summary = n ? "予約 " + n + " 件" + (detail.seat_guests ? "（お席は合計 " + detail.seat_guests + " 名）" : "") : "予約はありません";
    $("ocDayState").textContent = (st ? st + "\n" : "") + summary;

    // 作るもの（合計）
    var totals = $("ocTotals");
    totals.textContent = "";
    detail.totals.forEach(function (t) {
      var li = el("li");
      li.appendChild(el("span", "n", t.name));
      var q = el("span", "q", String(t.qty));
      q.appendChild(el("small", null, "こ"));
      li.appendChild(q);
      totals.appendChild(li);
    });
    $("ocTotalsBox").hidden = !detail.totals.length;

    // 予約のカード
    $("ocResvTitle").hidden = !n;
    var box = $("ocResv");
    box.textContent = "";
    detail.reservations.forEach(function (r) {
      var card = el("div", "oc-card " + r.type);
      var head = el("div", "head");
      head.appendChild(el("span", "time", r.time));
      head.appendChild(el("span", "kind", r.type_label));
      if (r.pending) { head.appendChild(el("span", "pending", "確認待ち")); }
      card.appendChild(head);
      card.appendChild(el("div", "who", r.name ? r.name + " 様" : "予約番号 " + r.code));
      var meta = [];
      if (r.guests) { meta.push(r.guests + " 名"); }
      if (r.seating) { meta.push(r.seating); }
      if (r.type === "seat" && !r.items.length) { meta.push("お席のみ"); }
      if (meta.length) { card.appendChild(el("div", "meta", meta.join("・"))); }
      if (r.items.length) {
        var ul = el("ul", "items");
        r.items.forEach(function (i) {
          var li = el("li");
          li.appendChild(el("span", null, i.name));
          li.appendChild(el("span", "q", "× " + i.qty));
          ul.appendChild(li);
        });
        card.appendChild(ul);
      }
      if (r.note) {
        var note = el("div", "note");
        note.appendChild(el("b", null, "備考"));
        note.appendChild(document.createTextNode(r.note));
        card.appendChild(note);
      }
      if (r.phone) {
        var tel = el("a", "tel", "電話する：" + r.phone);
        tel.href = "tel:" + r.phone.replace(/[^0-9+]/g, "");
        card.appendChild(tel);
      }
      box.appendChild(card);
    });

    // お休み・営業時間の変更
    var editable = d && d.editable;
    $("ocEdit").hidden = !editable;
    if (editable) {
      var lockedText = d.locked || (d.regular_closed ? "定休日です。定休日に営業する場合は、開発担当にお知らせください。" : "");
      $("ocLocked").textContent = lockedText;
      $("ocLocked").hidden = !lockedText;
      $("ocActions").hidden = !!lockedText;
      $("ocHours").hidden = true;
      var range = d.status === "hours" ? d.label.split("-") : state.data.regular;
      fillTimes($("ocOpen"), range[0]);
      fillTimes($("ocClose"), range[1]);
    }
  }

  function fillTimes(select, value) {
    select.textContent = "";
    for (var m = 7 * 60; m <= 22 * 60; m += 30) {
      var v = Math.floor(m / 60) + ":" + (m % 60 === 0 ? "00" : "30");
      var opt = el("option", null, v);
      opt.value = v;
      if (v === value.replace(/^0/, "")) { opt.selected = true; }
      select.appendChild(opt);
    }
  }

  function save(action, confirmed) {
    var d = state.day;
    var body = { date: d.date, action: action, confirm: !!confirmed };
    if (action === "hours") { body.open = $("ocOpen").value; body.close = $("ocClose").value; }
    busy(true, "保存しています…");
    return api("POST", "/line/calendar/api/day", body).then(function (res) {
      busy(false);
      if (res.confirm) {
        if (window.confirm(res.confirm)) { return save(action, true); }
        return;
      }
      if (!res.ok) { showMessage(res.error, true); return; }
      return loadMonth(state.year, state.month).then(function () {
        return openDay(d.date, state.back);
      }).then(function () { showMessage(res.message, false); });
    });
  }

  // ---- ボタン ----
  $("ocPrev").addEventListener("click", function () {
    var m = state.month - 1, y = state.year;
    if (m < 1) { m = 12; y -= 1; }
    showMessage("");
    loadMonth(y, m);
  });
  $("ocNext").addEventListener("click", function () {
    var m = state.month + 1, y = state.year;
    if (m > 12) { m = 1; y += 1; }
    showMessage("");
    loadMonth(y, m);
  });
  $("ocTodayBtn").addEventListener("click", function () { openDay(todayIso(), "calendar"); });
  $("ocBack").addEventListener("click", function () {
    showMessage("");
    if (state.back === "list") { show("list"); loadList(); } else { show("calendar"); }
  });
  Array.prototype.forEach.call(document.querySelectorAll(".oc-tab"), function (t) {
    t.addEventListener("click", function () {
      showMessage("");
      var v = t.getAttribute("data-view");
      show(v);
      if (v === "list") { loadList(); }
    });
  });
  $("ocShowHours").addEventListener("click", function () { $("ocHours").hidden = false; });
  Array.prototype.forEach.call(document.querySelectorAll("[data-action]"), function (btn) {
    btn.addEventListener("click", function () {
      var action = btn.getAttribute("data-action");
      var label = { closed: "休みにします", hours: "営業時間を " + $("ocOpen").value + "〜" + $("ocClose").value + " にします", regular: "いつもどおりに戻します" }[action];
      if (window.confirm($("ocDayTitle").textContent + "を" + label + "。よろしいですか？")) { save(action, false); }
    });
  });

  function start() {
    var first = loadMonth(0, 0);
    if (firstView === "list") { show("list"); return loadList(); }
    if (firstView === "today") { return first.then(function () { return openDay(todayIso(), "calendar"); }); }
    show("calendar");
    return first;
  }

  function startWithLiff() {
    // LINE のメニューから開いたとき: LINE のログイン情報（ID トークン）で本人確認する
    window.liff.init({ liffId: liffId }).then(function () {
      if (!window.liff.isLoggedIn()) { window.liff.login({ redirectUri: location.href }); return; }
      firstView = new URLSearchParams(location.search).get("view") || firstView;
      return api("POST", "/line/calendar/api/session", { id_token: window.liff.getIDToken() }).then(function (res) {
        if (res.ok) {
          try { sessionStorage.removeItem("ocRelogin"); } catch (e) {}
          token = res.token;
          return start();
        }
        var retried = false;
        try { retried = sessionStorage.getItem("ocRelogin") === "1"; sessionStorage.setItem("ocRelogin", "1"); } catch (e) { retried = true; }
        if (res.relogin && !retried) { window.liff.logout(); window.liff.login({ redirectUri: location.href }); return; }
        $("ocTitle").textContent = "";
        showMessage(res.error, true);
      });
    }).catch(function () {
      $("ocTitle").textContent = "";
      showMessage("LINE の画面を開けませんでした。LINE のメニューから開き直してください。", true);
    });
  }

  if (token) {
    start();
  } else if (liffId && window.liff) {
    startWithLiff();
  } else {
    $("ocTitle").textContent = "";
    showMessage("LINE のメニューから開いてください。", true);
  }
})();
