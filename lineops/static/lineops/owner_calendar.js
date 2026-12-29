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
    $("viewInquiries").hidden = view !== "inquiries";
    $("viewNotice").hidden = view !== "notice";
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
      $("ocIssue").textContent = data.month + "月のカレンダーを発行する";
      $("ocInqTab").hidden = !data.developer;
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

  // ---- 予約の追加（電話・店頭で受けた予約） ----
  function choiceRow(options, value, onChange) {
    var row = el("div", "oc-choice");
    var buttons = [];
    options.forEach(function (o) {
      var b = el("button", "oc-small", o[1]);
      b.type = "button";
      b.addEventListener("click", function () { set(o[0]); });
      buttons.push([o[0], b]);
      row.appendChild(b);
    });
    function set(v) {
      value = v;
      buttons.forEach(function (x) { x[1].setAttribute("aria-pressed", String(x[0] === v)); });
      onChange(v);
    }
    set(value);
    return row;
  }

  function openAdd() {
    var panel = $("ocAddPanel");
    var date = state.dayDate;
    busy(true);
    var menusReq = state.menus ? Promise.resolve({ ok: true, menus: state.menus }) : api("GET", "/line/calendar/api/menus");
    Promise.all([menusReq, api("GET", "/line/calendar/api/slots?date=" + date)]).then(function (results) {
      busy(false);
      var menus = results[0], slots = results[1];
      if (!menus.ok) { showMessage(menus.error, true); return; }
      if (!slots.ok) { showMessage(slots.error, true); return; }
      state.menus = menus.menus;
      buildAdd(panel, date, menus.menus, slots);
    });
  }

  function buildAdd(panel, date, menus, slots) {
    panel.textContent = "";
    var f = { type: "seat", source: "phone", guests: 2, seating: "any", order: [] };

    panel.appendChild(el("h4", null, "どこで受けましたか"));
    panel.appendChild(choiceRow([["phone", "電話"], ["store", "お店で"], ["other", "その他"]], f.source, function (v) { f.source = v; }));

    panel.appendChild(el("h4", null, "予約の種類"));
    var seatBox = el("div");
    panel.appendChild(choiceRow([["seat", "お席"], ["pickup", "持ち帰り"]], f.type, function (v) {
      f.type = v;
      seatBox.hidden = v !== "seat";
    }));

    panel.appendChild(el("h4", null, "時間"));
    var timeSel = el("select", "oc-select");
    slots.slots.forEach(function (t) {
      var o = el("option", null, t);
      o.value = t;
      timeSel.appendChild(o);
    });
    panel.appendChild(timeSel);

    seatBox.appendChild(el("h4", null, "人数"));
    var g = el("div", "oc-edit-row");
    g.appendChild(el("span", null, "人数（名）"));
    g.appendChild(stepper(f.guests, 1, Math.max(1, slots.seat_total), function (v) { f.guests = v; }));
    seatBox.appendChild(g);
    seatBox.appendChild(el("h4", null, "お席の希望"));
    seatBox.appendChild(choiceRow([["any", "どこでも"], ["table", "テーブル"], ["counter", "カウンター"]], f.seating, function (v) { f.seating = v; }));
    panel.appendChild(seatBox);

    panel.appendChild(el("h4", null, "ご注文（お席はなくてもかまいません）"));
    var list = el("div");
    panel.appendChild(list);
    var addRow = el("div", "oc-add");
    var addSel = el("select", "oc-select");
    var addBtn = el("button", "oc-small", "追加する");
    addBtn.type = "button";
    function drawItems() {
      list.textContent = "";
      f.order.forEach(function (o) {
        var row = el("div", "oc-edit-row");
        row.appendChild(el("span", null, o.name));
        row.appendChild(stepper(o.qty, 0, 99, function (v) { o.qty = v; }));
        list.appendChild(row);
      });
      addSel.textContent = "";
      var first = el("option", null, "商品を選んでください");
      first.value = "";
      addSel.appendChild(first);
      menus.forEach(function (m) {
        if (f.order.some(function (o) { return o.menu_id === m.id; })) { return; }
        var opt = el("option", null, m.title);
        opt.value = String(m.id);
        addSel.appendChild(opt);
      });
    }
    addBtn.addEventListener("click", function () {
      var id = parseInt(addSel.value, 10);
      if (!id) { return; }
      var m = menus.filter(function (x) { return x.id === id; })[0];
      f.order.push({ menu_id: id, name: m.title, qty: 1 });
      drawItems();
    });
    addRow.appendChild(addSel);
    addRow.appendChild(addBtn);
    drawItems();
    panel.appendChild(addRow);

    panel.appendChild(el("h4", null, "お名前"));
    var nameIn = el("input", "oc-memo-input");
    nameIn.maxLength = 80;
    nameIn.placeholder = "例：山田さま";
    panel.appendChild(nameIn);
    panel.appendChild(el("h4", null, "電話番号（わかれば）"));
    var phoneIn = el("input", "oc-memo-input");
    phoneIn.type = "tel";
    phoneIn.maxLength = 20;
    panel.appendChild(phoneIn);
    panel.appendChild(el("h4", null, "メモ（アレルギー・ご要望など）"));
    var memoIn = el("textarea", "oc-memo-input");
    memoIn.rows = 3;
    memoIn.maxLength = 500;
    panel.appendChild(memoIn);
    panel.appendChild(el("p", "oc-help", "お名前・電話番号・メモは、ホームページからの予約と同じく、予約日の翌日に自動で消えます。"));

    function send(confirmed) {
      var items = f.order.filter(function (o) { return o.qty > 0; }).map(function (o) { return { menu_id: o.menu_id, qty: o.qty }; });
      if (!nameIn.value.trim()) { showMessage("お名前を入れてください。", true); return; }
      if (f.type === "pickup" && !items.length) { showMessage("持ち帰りの予約は、商品を1つ以上にしてください。", true); return; }
      var body = {
        date: date, type: f.type, source: f.source, time: timeSel.value, guests: f.guests, seating: f.seating,
        items: items, name: nameIn.value, phone: phoneIn.value, memo: memoIn.value, confirm: !!confirmed
      };
      busy(true, "登録しています…");
      api("POST", "/line/calendar/api/add-reservation", body).then(function (res) {
        busy(false);
        if (res.confirm) {
          if (window.confirm(res.confirm)) { send(true); }
          return;
        }
        if (!res.ok) { showMessage(res.error, true); return; }
        renderDay(res, state.day);
        showMessage(res.message, false);
      });
    }
    var save = el("button", "oc-btn hours", "この内容で登録する");
    save.type = "button";
    save.addEventListener("click", function () { send(false); });
    var cancel = el("button", "oc-btn regular", "やめる");
    cancel.type = "button";
    cancel.addEventListener("click", function () { panel.hidden = true; panel.textContent = ""; });
    panel.appendChild(save);
    panel.appendChild(cancel);
    panel.hidden = false;
  }

  // ---- 開発者による立て直し ----
  var FIX_ACTIONS = [
    ["message", "お客様にメールだけ送る（状態は変えない）"],
    ["confirm", "確定にする"],
    ["decline", "お断りにする"],
    ["cancel", "キャンセルにする"],
    ["pending", "確認待ちに戻す（店主にもう一度聞く）"]
  ];

  // 下書き → 確認 → 送信 の共通部品。build(send) が送る中身を返す
  function fixPanel(panel, url, build, onDone, needsText) {
    var area = el("div", "oc-fix-preview");
    var go = el("button", "oc-btn hours", "下書きを見る");
    go.type = "button";
    var run = el("button", "oc-btn closed", "この内容で実行する");
    run.type = "button";
    run.hidden = true;
    panel.appendChild(go);
    panel.appendChild(area);
    panel.appendChild(run);
    go.addEventListener("click", function () {
      var body = build(false);
      if (!body) { return; }
      busy(true);
      api("POST", url, body).then(function (res) {
        busy(false);
        area.textContent = "";
        if (!res.ok) { showMessage(res.error, true); return; }
        if (res.preview) {
          area.appendChild(el("div", "oc-inq-subj", "件名：" + res.preview.subject));
          area.appendChild(el("pre", null, res.preview.body));
        } else {
          area.appendChild(el("p", "oc-help", "お客様へのメールは送りません。"));
        }
        run.hidden = false;
      });
    });
    // 下書きを見たあとに中身を変えたら、もう一度下書きを見てから実行する
    panel.addEventListener("input", function () { run.hidden = true; area.textContent = ""; });
    panel.addEventListener("change", function () { run.hidden = true; area.textContent = ""; });
    run.addEventListener("click", function () {
      var body = build(true);
      if (!body) { return; }
      if (!window.confirm("本当に実行しますか？")) { return; }
      busy(true, "実行しています…");
      api("POST", url, body).then(function (res) {
        busy(false);
        if (!res.ok) { showMessage(res.error, true); return; }
        onDone(res);
        showMessage(res.message, false);
      });
    });
  }

  function addFixButton(card, r) {
    var btn = el("button", "oc-small oc-fix-btn", "直す（開発者）");
    btn.type = "button";
    card.appendChild(btn);
    var panel = el("div", "oc-panel oc-fix");
    panel.hidden = true;
    card.appendChild(panel);
    btn.addEventListener("click", function () {
      panel.textContent = "";
      panel.hidden = false;
      panel.appendChild(el("h4", null, "どうしますか"));
      var sel = el("select", "oc-select");
      FIX_ACTIONS.forEach(function (a) {
        var o = el("option", null, a[1]);
        o.value = a[0];
        sel.appendChild(o);
      });
      panel.appendChild(sel);
      var mailRow = el("label", "oc-fix-check");
      var mailBox = el("input");
      mailBox.type = "checkbox";
      mailBox.checked = true;
      mailRow.appendChild(mailBox);
      mailRow.appendChild(document.createTextNode(" お客様にメールを送る"));
      panel.appendChild(mailRow);
      panel.appendChild(el("h4", null, "店からのひとこと（メールに入ります）"));
      var ta = el("textarea", "oc-memo-input");
      ta.rows = 4;
      ta.maxLength = 2000;
      panel.appendChild(ta);
      function sync() {
        mailRow.hidden = sel.value === "pending" || sel.value === "message";
      }
      sel.addEventListener("change", sync);
      sync();
      fixPanel(panel, "/line/calendar/api/fix/reservation", function (send) {
        return { id: r.id, action: sel.value, mail: sel.value === "message" || mailBox.checked, text: ta.value, send: send };
      }, function (res) { renderDay(res, state.day); });
    });
  }

  function addInquiryFix(card, q) {
    var row = el("div", "oc-card-actions");
    var replyBtn = el("button", "oc-small", q.status === "replied" ? "もう一度返信する" : "返信を書く");
    replyBtn.type = "button";
    row.appendChild(replyBtn);
    if (q.status !== "open") {
      var reopen = el("button", "oc-small", "未対応に戻す");
      reopen.type = "button";
      reopen.addEventListener("click", function () {
        if (!window.confirm("未対応に戻して、店主にもう一度返事をしてもらいますか？")) { return; }
        busy(true);
        api("POST", "/line/calendar/api/fix/inquiry", { id: q.id, action: "reopen" }).then(function (res) {
          busy(false);
          if (!res.ok) { showMessage(res.error, true); return; }
          loadInquiries().then(function () { showMessage(res.message, false); });
        });
      });
      row.appendChild(reopen);
    }
    card.appendChild(row);
    var panel = el("div", "oc-panel oc-fix");
    panel.hidden = true;
    card.appendChild(panel);
    replyBtn.addEventListener("click", function () {
      panel.textContent = "";
      panel.hidden = false;
      panel.appendChild(el("h4", null, "返事の文"));
      var ta = el("textarea", "oc-memo-input");
      ta.rows = 5;
      ta.maxLength = 2000;
      ta.value = q.reply || "";
      panel.appendChild(ta);
      fixPanel(panel, "/line/calendar/api/fix/inquiry", function (send) {
        if (!ta.value.trim()) { showMessage("返事の文を書いてください。", true); return null; }
        return { id: q.id, text: ta.value, send: send };
      }, function (res) {
        loadInquiries().then(function () { showMessage(res.message, false); });
      });
    });
  }

  // ---- お問い合わせの履歴（開発者だけ） ----
  var INQ_STATUS = { open: "未対応", replied: "返信済み", dismissed: "返事なしで終了" };

  function field(box, label, text) {
    if (!text) { return; }
    var p = el("div", "oc-inq-field");
    p.appendChild(el("b", null, label));
    p.appendChild(document.createTextNode(text));
    box.appendChild(p);
  }

  function loadInquiries() {
    busy(true);
    return api("GET", "/line/calendar/api/inquiries").then(function (data) {
      busy(false);
      if (!data.ok) { showMessage(data.error, true); return; }
      var box = $("ocInqList");
      box.textContent = "";
      if (!data.inquiries.length) {
        box.appendChild(el("p", "oc-empty-msg", "この30日間のお問い合わせはありません。"));
        return;
      }
      data.inquiries.forEach(function (q) {
        var card = el("div", "oc-card oc-inq " + q.status);
        var head = el("div", "head");
        head.appendChild(el("span", "oc-inq-time", q.received));
        head.appendChild(el("span", "pending oc-inq-st", INQ_STATUS[q.status] || q.status));
        if (q.test) { head.appendChild(el("span", "kind", "テスト")); }
        card.appendChild(head);
        card.appendChild(el("div", "who", q.name ? q.name + " 様" : "（お名前なし）"));
        field(card, "メール", q.email);
        field(card, "電話", q.phone);
        var msg = el("div", "note");
        msg.appendChild(el("b", null, "お問い合わせ内容"));
        msg.appendChild(document.createTextNode(q.message));
        card.appendChild(msg);
        if (q.handled) {
          field(card, "店の対応", q.handled + "（" + q.handled_by + "）" + (q.status === "dismissed" ? "：返事をしないで終わりにした" : ""));
        }
        if (q.mail) {
          var det = el("details", "oc-inq-mail");
          det.appendChild(el("summary", null, "送ったメールを見る" + (q.reply ? "" : "（店からのひとことなし）")));
          det.appendChild(el("div", "oc-inq-subj", "件名：" + q.mail.subject));
          det.appendChild(el("pre", null, q.mail.body));
          card.appendChild(det);
        }
        addInquiryFix(card, q);
        box.appendChild(card);
      });
    });
  }

  // ---- お客様へのお知らせ ----
  var notice = { photo: "", key: "", loaded: false };

  function newKey() {
    if (window.crypto && crypto.randomUUID) { return crypto.randomUUID(); }
    var h = "0123456789abcdef", s = "";
    for (var i = 0; i < 36; i++) { s += (i === 8 || i === 13 || i === 18 || i === 23) ? "-" : h[Math.floor(Math.random() * 16)]; }
    return s;
  }

  function noticeChanged() {
    notice.key = "";  // 中身が変わったら、別のお知らせとして扱う
    var text = $("ocNoticeText").value;
    $("ocNoticeLen").textContent = text.length + " / 1000文字";
    var box = $("ocNoticePreview");
    box.textContent = "";
    if (!text.trim() && !notice.photo) {
      box.appendChild(el("p", "oc-help", "文を入れると、ここに表示されます。"));
      return;
    }
    if (text.trim()) { box.appendChild(el("div", "bubble", text.trim())); }
    if (notice.photo) {
      var img = el("img");
      img.src = notice.photo;
      img.alt = "つける写真";
      box.appendChild(img);
    }
  }

  function loadNotice() {
    busy(true);
    return api("GET", "/line/calendar/api/notice").then(function (data) {
      busy(false);
      if (!data.ok) { showMessage(data.error, true); return; }
      $("ocNoticeOff").hidden = data.enabled;
      $("ocNoticeForm").hidden = !data.enabled;
      var c = $("ocNoticeCount");
      if (data.enabled) {
        var who = data.followers === null ? "友だちの人数を確かめられませんでした" : "いまの友だち：" + data.followers + "人";
        var left = data.unlimited ? "（送れる数の上限なし）" : (data.quota_left === null ? "" : "／今月あと" + data.quota_left + "通送れます");
        c.textContent = who + left;
        var ng = data.followers !== null && data.quota_left !== null && !data.unlimited && data.followers > data.quota_left;
        c.className = "oc-notice-count" + (ng ? " ng" : "");
        if (ng) { c.textContent += "。今月の残りが足りないため、全員には送れません。"; }
      }
      var box = $("ocNoticeHistory");
      box.textContent = "";
      if (!data.history.length) { box.appendChild(el("p", "oc-empty-msg", "まだ送ったお知らせはありません。")); return; }
      data.history.forEach(function (b) {
        var card = el("div", "oc-card oc-notice-item");
        var head = el("div", "head");
        head.appendChild(el("span", null, b.at + "　" + b.who));
        head.appendChild(el("span", "pending", b.status_label + (b.status === "sent" && b.recipients !== null ? "（" + b.recipients + "人）" : "")));
        card.appendChild(head);
        if (b.text) { card.appendChild(el("div", "note", b.text)); }
        if (b.image) { var img = el("img"); img.src = b.image; img.alt = "送った写真"; card.appendChild(img); }
        if (b.error) { card.appendChild(el("p", "oc-help", "理由：" + b.error)); }
        box.appendChild(card);
      });
    });
  }

  function shrinkPhoto(file) {
    return new Promise(function (resolve, reject) {
      var reader = new FileReader();
      reader.onerror = reject;
      reader.onload = function () {
        var img = new Image();
        img.onerror = reject;
        img.onload = function () {
          var scale = Math.min(1, 1600 / Math.max(img.width, img.height));
          var canvas = document.createElement("canvas");
          canvas.width = Math.round(img.width * scale);
          canvas.height = Math.round(img.height * scale);
          canvas.getContext("2d").drawImage(img, 0, 0, canvas.width, canvas.height);
          resolve(canvas.toDataURL("image/jpeg", 0.85));
        };
        img.src = reader.result;
      };
      reader.readAsDataURL(file);
    });
  }

  function sendNotice(mode, confirmed) {
    var text = $("ocNoticeText").value.trim();
    if (!text && !notice.photo) { showMessage("お知らせの文か写真を入れてください。", true); return; }
    if (!notice.key) { notice.key = newKey(); }
    var body = { mode: mode, text: text, image: notice.photo, key: notice.key, confirm: !!confirmed };
    busy(true, mode === "test" ? "試しに送っています…" : "確かめています…");
    api("POST", "/line/calendar/api/notice/send", body).then(function (res) {
      busy(false);
      if (!res.ok && res.confirm) {
        if (window.confirm(res.confirm + "\n\n送ったお知らせは取り消せません。")) { sendNotice(mode, true); }
        return;
      }
      showMessage(res.ok ? res.message : res.error, !res.ok);
      if (res.ok && mode === "all") {
        $("ocNoticeText").value = "";
        notice.photo = "";
        $("ocNoticePhotoBox").hidden = true;
        noticeChanged();
      }
      if (mode === "test") { notice.key = ""; }
      loadNotice();
    });
  }

  $("ocNoticeText").addEventListener("input", noticeChanged);
  $("ocNoticePhoto").addEventListener("change", function () {
    var file = this.files && this.files[0];
    this.value = "";
    if (!file) { return; }
    busy(true, "写真を読み込んでいます…");
    shrinkPhoto(file).then(function (data) {
      busy(false);
      notice.photo = data;
      $("ocNoticePhotoBox").hidden = false;
      noticeChanged();
    }, function () {
      busy(false);
      showMessage("写真を読み込めませんでした。別の写真でお試しください。", true);
    });
  });
  $("ocNoticePhotoClear").addEventListener("click", function () {
    notice.photo = "";
    $("ocNoticePhotoBox").hidden = true;
    noticeChanged();
  });
  $("ocNoticeSend").addEventListener("click", function () { sendNotice("all", false); });
  $("ocNoticeTest").addEventListener("click", function () { sendNotice("test", false); });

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
    state.dayDate = detail.date;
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
      if (r.status === "rejected" || r.status === "cancelled") {
        card.className += " closed-resv";
        head.appendChild(el("span", "pending", r.status_label + "（開発者だけに表示）"));
      }
      card.appendChild(head);
      if (r.memo) {
        var memo = el("div", "memo");
        memo.appendChild(el("b", null, "お店のメモ"));
        memo.appendChild(document.createTextNode(r.memo));
        card.appendChild(memo);
      }
      card.appendChild(el("div", "who", r.name ? r.name + " 様" : "予約番号 " + r.code));
      if (r.source) { card.appendChild(el("div", "meta", r.source + "で受付")); }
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
      if (r.editable && (r.status === "received" || r.status === "confirmed")) { addEditButtons(card, r); }
      if (r.fixable) { addFixButton(card, r); }
      box.appendChild(card);
    });

    // 予約の追加（今日以降）
    var canAdd = detail.date >= todayIso();
    $("ocAddBtn").hidden = !canAdd;
    $("ocAddHelp").hidden = !canAdd;
    $("ocAddPanel").hidden = true;
    $("ocAddPanel").textContent = "";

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

  // ---- 予約のメモ・内容の変更 ----
  function addEditButtons(card, r) {
    var row = el("div", "oc-card-actions");
    var memoBtn = el("button", "oc-small", r.memo ? "メモを直す" : "メモを書く");
    memoBtn.type = "button";
    var editBtn = el("button", "oc-small", "内容を変える");
    editBtn.type = "button";
    row.appendChild(memoBtn);
    row.appendChild(editBtn);
    card.appendChild(row);
    var panel = el("div", "oc-panel");
    panel.hidden = true;
    card.appendChild(panel);
    memoBtn.addEventListener("click", function () { openMemo(panel, r); });
    editBtn.addEventListener("click", function () { openEditor(panel, r); });
  }

  function panelButtons(panel, onSave) {
    var save = el("button", "oc-btn hours", "保存する");
    save.type = "button";
    var cancel = el("button", "oc-btn regular", "やめる");
    cancel.type = "button";
    save.addEventListener("click", onSave);
    cancel.addEventListener("click", function () { panel.hidden = true; panel.textContent = ""; });
    panel.appendChild(save);
    panel.appendChild(cancel);
  }

  function sendEdit(body, doneText) {
    busy(true, "保存しています…");
    return api("POST", "/line/calendar/api/reservation", body).then(function (res) {
      busy(false);
      if (!res.ok) { showMessage(res.error, true); return; }
      renderDay(res, state.day);
      showMessage(doneText, false);
    });
  }

  function openMemo(panel, r) {
    panel.textContent = "";
    panel.appendChild(el("p", "oc-help", "アレルギーやご要望など、忘れないように書いておけます。お客様には見えません。"));
    var ta = el("textarea", "oc-memo-input");
    ta.rows = 4;
    ta.maxLength = 500;
    ta.value = r.memo || "";
    ta.placeholder = "例：卵アレルギーあり。誕生日のプレートを希望。";
    panel.appendChild(ta);
    panelButtons(panel, function () {
      sendEdit({ id: r.id, memo: ta.value }, ta.value.trim() ? "メモを保存しました。" : "メモを消しました。");
    });
    panel.hidden = false;
    ta.focus();
  }

  function stepper(value, min, max, onChange) {
    var wrap = el("span", "oc-stepper");
    var minus = el("button", "oc-step", "－");
    var num = el("span", "oc-step-num", String(value));
    var plus = el("button", "oc-step", "＋");
    minus.type = plus.type = "button";
    function set(v) {
      value = Math.max(min, Math.min(max, v));
      num.textContent = String(value);
      minus.disabled = value <= min;
      plus.disabled = value >= max;
      onChange(value);
    }
    minus.addEventListener("click", function () { set(value - 1); });
    plus.addEventListener("click", function () { set(value + 1); });
    wrap.appendChild(minus);
    wrap.appendChild(num);
    wrap.appendChild(plus);
    set(value);
    return wrap;
  }

  function openEditor(panel, r) {
    busy(true);
    var menusReq = state.menus ? Promise.resolve({ ok: true, menus: state.menus }) : api("GET", "/line/calendar/api/menus");
    Promise.all([menusReq, api("GET", "/line/calendar/api/slots?date=" + r.date)]).then(function (results) {
      busy(false);
      var menus = results[0], slots = results[1];
      if (!menus.ok) { showMessage(menus.error, true); return; }
      if (!slots.ok) { showMessage(slots.error, true); return; }
      state.menus = menus.menus;
      buildEditor(panel, r, menus.menus, slots);
    });
  }

  function buildEditor(panel, r, menus, slots) {
    panel.textContent = "";
    var order = r.items.map(function (i) { return { menu_id: i.menu_id, name: i.name, qty: i.qty }; });
    var guests = r.guests || 1;

    panel.appendChild(el("h4", null, "時間"));
    var timeSel = el("select", "oc-select");
    var times = slots.slots.slice();
    if (times.indexOf(r.time) < 0) { times.unshift(r.time); }
    times.forEach(function (t) {
      var o = el("option", null, t);
      o.value = t;
      if (t === r.time) { o.selected = true; }
      timeSel.appendChild(o);
    });
    panel.appendChild(timeSel);

    if (r.type === "seat") {
      panel.appendChild(el("h4", null, "人数"));
      var g = el("div", "oc-edit-row");
      g.appendChild(el("span", null, "人数（名）"));
      g.appendChild(stepper(guests, 1, Math.max(1, slots.seat_total), function (v) { guests = v; }));
      panel.appendChild(g);
    }

    panel.appendChild(el("h4", null, r.type === "seat" ? "ご注文" : "持ち帰りの商品"));
    panel.appendChild(el("p", "oc-help", "数を 0 にすると、その商品は外れます。"));
    var list = el("div");
    panel.appendChild(list);
    function drawItems() {
      list.textContent = "";
      order.forEach(function (o) {
        var row = el("div", "oc-edit-row");
        row.appendChild(el("span", null, o.name));
        row.appendChild(stepper(o.qty, 0, 99, function (v) { o.qty = v; }));
        list.appendChild(row);
      });
      addSel.textContent = "";
      var first = el("option", null, "商品を選んでください");
      first.value = "";
      addSel.appendChild(first);
      menus.forEach(function (m) {
        if (order.some(function (o) { return o.menu_id === m.id; })) { return; }
        var opt = el("option", null, m.title);
        opt.value = String(m.id);
        addSel.appendChild(opt);
      });
    }
    var addRow = el("div", "oc-add");
    var addSel = el("select", "oc-select");
    var addBtn = el("button", "oc-small", "追加する");
    addBtn.type = "button";
    addBtn.addEventListener("click", function () {
      var id = parseInt(addSel.value, 10);
      if (!id) { return; }
      var m = menus.filter(function (x) { return x.id === id; })[0];
      order.push({ menu_id: id, name: m.title, qty: 1 });
      drawItems();
    });
    addRow.appendChild(addSel);
    addRow.appendChild(addBtn);
    drawItems();
    panel.appendChild(addRow);

    panel.appendChild(el("p", "oc-help", "保存しても、お客様には自動では知らせません。"));
    panelButtons(panel, function () {
      var items = order.filter(function (o) { return o.qty > 0; }).map(function (o) { return { menu_id: o.menu_id, qty: o.qty }; });
      if (r.type === "pickup" && !items.length) { showMessage("持ち帰りの予約は、商品を1つ以上にしてください。", true); return; }
      sendEdit({ id: r.id, items: items, guests: guests, time: timeSel.value }, "予約の内容を変えました。");
    });
    panel.hidden = false;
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
      if (v === "inquiries") { loadInquiries(); }
      if (v === "notice") { loadNotice(); }
    });
  });
  $("ocAddBtn").addEventListener("click", openAdd);
  $("ocIssue").addEventListener("click", function () {
    if (!state.year) { return; }
    var label = state.year + "年" + state.month + "月";
    if (!window.confirm(label + "の営業日カレンダーを作って、LINE に送りますか？")) { return; }
    busy(true, "カレンダーを作っています…");
    api("POST", "/line/calendar/api/issue-image", { year: state.year, month: state.month }).then(function (res) {
      busy(false);
      showMessage(res.ok ? res.message : res.error, !res.ok);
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
