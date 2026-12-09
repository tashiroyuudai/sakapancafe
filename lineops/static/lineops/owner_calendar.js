/* 店主用「休み・営業時間の変更」画面。
 * 鍵は URL の # の後ろ（t=...）。サーバーにはヘッダー X-Owner-Token で送る。
 * 表示する文字はすべて textContent で入れる（HTML として解釈させない）。 */
(function () {
  "use strict";
  var WEEKDAYS = "月火水木金土日";
  var token = (new URLSearchParams(location.hash.slice(1))).get("t") || "";
  var liffId = document.getElementById("ocConfig").getAttribute("data-liff-id") || "";
  // 鍵をアドレス欄・履歴に残さない
  if (token && history.replaceState) { history.replaceState(null, "", location.pathname); }

  var state = { year: 0, month: 0, data: null, day: null };
  var $ = function (id) { return document.getElementById(id); };

  function showMessage(text, isError) {
    var el = $("ocMessage");
    el.textContent = text;
    el.className = "oc-message" + (isError ? " error" : "");
    el.hidden = !text;
    if (text) { el.scrollIntoView({ behavior: "smooth", block: "center" }); }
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

  function load(year, month) {
    var ym = year ? (year + "-" + month) : "";
    $("ocTitle").textContent = "読み込み中…";
    return api("GET", "/line/calendar/api/month" + (ym ? "?ym=" + ym : "")).then(function (data) {
      if (!data.ok) {
        $("ocTitle").textContent = "";
        showMessage(data.error, true);
        return;
      }
      state.year = data.year; state.month = data.month; state.data = data;
      render();
    });
  }

  function render() {
    var data = state.data;
    $("ocTitle").textContent = data.year + "年" + data.month + "月";
    $("ocPrev").disabled = !data.prev;
    $("ocNext").disabled = !data.next;
    var grid = $("ocDays");
    grid.textContent = "";
    var todayIso = new Date(Date.now() + 9 * 3600 * 1000).toISOString().slice(0, 10);
    for (var i = 0; i < data.days[0].weekday; i++) {
      var empty = document.createElement("span");
      empty.className = "oc-empty";
      grid.appendChild(empty);
    }
    data.days.forEach(function (d) {
      var b = document.createElement("button");
      b.type = "button";
      b.className = "oc-day " + d.status + (d.editable ? "" : " past") + (d.date === todayIso ? " today" : "");
      var num = document.createElement("span");
      num.className = "num";
      num.textContent = d.day;
      b.appendChild(num);
      if (d.label) {
        var lbl = document.createElement("span");
        lbl.className = "lbl";
        lbl.textContent = d.label;
        b.appendChild(lbl);
      }
      if (d.reservations) {
        var dot = document.createElement("span");
        dot.className = "dot";
        b.appendChild(dot);
      }
      if (d.editable) {
        b.addEventListener("click", function () { openSheet(d); });
      } else {
        b.disabled = true;
      }
      grid.appendChild(b);
    });
  }

  function stateText(d) {
    var t = { open: "いつもどおり営業（" + state.data.regular[0] + "〜" + state.data.regular[1] + "）",
              closed: "お休み", hours: "営業時間の変更（" + d.label.replace("-", "〜") + "）", regular: "定休日" }[d.status];
    if (d.reservations) { t += "\n予約が " + d.reservations + " 件あります"; }
    return t;
  }

  function fillTimes(select, value) {
    select.textContent = "";
    for (var m = 7 * 60; m <= 22 * 60; m += 30) {
      var v = Math.floor(m / 60) + ":" + (m % 60 === 0 ? "00" : "30");
      var opt = document.createElement("option");
      opt.value = v;
      opt.textContent = v;
      if (v === value.replace(/^0/, "")) { opt.selected = true; }
      select.appendChild(opt);
    }
  }

  function openSheet(d) {
    state.day = d;
    var dt = new Date(d.date + "T00:00:00");
    $("ocSheetTitle").textContent = (dt.getMonth() + 1) + "月" + dt.getDate() + "日（" + WEEKDAYS[d.weekday] + "）";
    $("ocSheetState").textContent = "いまの設定：" + stateText(d);
    $("ocSheetState").style.whiteSpace = "pre-wrap";
    var lockedText = d.locked || (d.regular_closed ? "定休日です。定休日に営業する場合は、開発担当にお知らせください。" : "");
    $("ocSheetLocked").textContent = lockedText;
    $("ocSheetLocked").hidden = !lockedText;
    $("ocActions").hidden = !!d.locked || d.regular_closed;
    $("ocHours").hidden = true;
    var range = d.status === "hours" ? d.label.split("-") : state.data.regular;
    fillTimes($("ocOpen"), range[0]);
    fillTimes($("ocClose"), range[1]);
    $("ocSheet").hidden = false;
  }

  function closeSheet() { $("ocSheet").hidden = true; }

  function save(action, confirmed) {
    var d = state.day;
    var body = { date: d.date, action: action, confirm: !!confirmed };
    if (action === "hours") {
      body.open = $("ocOpen").value;
      body.close = $("ocClose").value;
    }
    $("ocBusy").hidden = false;
    return api("POST", "/line/calendar/api/day", body).then(function (res) {
      $("ocBusy").hidden = true;
      if (res.confirm) {
        if (window.confirm(res.confirm)) { return save(action, true); }
        return;
      }
      closeSheet();
      if (!res.ok) { showMessage(res.error, true); return; }
      showMessage(res.message, false);
      return load(state.year, state.month).then(function () { showMessage(res.message, false); });
    });
  }

  $("ocPrev").addEventListener("click", function () {
    var m = state.month - 1, y = state.year;
    if (m < 1) { m = 12; y -= 1; }
    showMessage("");
    load(y, m);
  });
  $("ocNext").addEventListener("click", function () {
    var m = state.month + 1, y = state.year;
    if (m > 12) { m = 1; y += 1; }
    showMessage("");
    load(y, m);
  });
  $("ocShowHours").addEventListener("click", function () { $("ocHours").hidden = false; });
  $("ocClose2").addEventListener("click", closeSheet);
  $("ocSheet").addEventListener("click", function (e) { if (e.target === $("ocSheet")) { closeSheet(); } });
  Array.prototype.forEach.call(document.querySelectorAll("[data-action]"), function (btn) {
    btn.addEventListener("click", function () {
      var action = btn.getAttribute("data-action");
      var label = { closed: "休みにします", hours: "営業時間を " + $("ocOpen").value + "〜" + $("ocClose").value + " にします", regular: "いつもどおりに戻します" }[action];
      if (window.confirm($("ocSheetTitle").textContent + "を" + label + "。よろしいですか？")) { save(action, false); }
    });
  });

  function startWithLiff() {
    // LINE のメニューから開いたとき: LINE のログイン情報（ID トークン）で本人確認する
    window.liff.init({ liffId: liffId }).then(function () {
      if (!window.liff.isLoggedIn()) { window.liff.login({ redirectUri: location.href }); return; }
      var idToken = window.liff.getIDToken();
      return api("POST", "/line/calendar/api/session", { id_token: idToken }).then(function (res) {
        if (res.ok) {
          try { sessionStorage.removeItem("ocRelogin"); } catch (e) {}
          token = res.token;
          return load(0, 0);
        }
        var retried = false;
        try { retried = sessionStorage.getItem("ocRelogin") === "1"; sessionStorage.setItem("ocRelogin", "1"); } catch (e) { retried = true; }
        if (res.relogin && !retried) { window.liff.logout(); window.liff.login({ redirectUri: location.href }); return; }
        $("ocTitle").textContent = "";
        showMessage(res.error, true);
      });
    }).catch(function () {
      $("ocTitle").textContent = "";
      showMessage("LINE の画面を開けませんでした。LINE のメニュー「カレンダー」から開き直してください。", true);
    });
  }

  if (token) {
    load(0, 0);
  } else if (liffId && window.liff) {
    startWithLiff();
  } else {
    $("ocTitle").textContent = "";
    showMessage("LINE のメニュー「カレンダー」から開いてください。", true);
  }
})();
