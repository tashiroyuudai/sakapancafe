/* お客様の「ご予約についてのご連絡」ページ。鍵は URL の # の後ろ（t=...）。
 * 表示する文字はすべて textContent で入れる。 */
(function () {
  "use strict";
  var token = (new URLSearchParams(location.hash.slice(1))).get("t") || "";
  var $ = function (id) { return document.getElementById(id); };

  function showError(text) {
    $("replyLoading").hidden = true;
    $("replyError").textContent = text;
    $("replyError").hidden = !text;
  }

  function api(method, url, body) {
    var opts = { method: method, headers: { "X-Reply-Token": token }, cache: "no-store" };
    if (body) { opts.headers["Content-Type"] = "application/json"; opts.body = JSON.stringify(body); }
    return fetch(url, opts).then(function (res) {
      return res.json().catch(function () { return { ok: false, error: "通信エラーが起きました。時間をおいてお試しください。" }; });
    }, function () {
      return { ok: false, error: "通信できませんでした。時間をおいてお試しください。" };
    });
  }

  function resetTurnstile() {
    var w = document.querySelector(".cf-turnstile");
    if (w && window.turnstile && window.turnstile.reset) { try { window.turnstile.reset(w); } catch (e) {} }
  }

  function render(d) {
    $("replyLoading").hidden = true;
    $("rName").textContent = d.name;
    $("rStatus").textContent = d.status;
    $("rDate").textContent = d.date;
    $("rType").textContent = d.type + (d.guests ? "（" + d.guests + "名）" : "");
    $("rItems").textContent = d.items.length ? d.items.join("、") : "なし";
    $("rCode").textContent = d.code;
    $("rQuestion").textContent = d.question;
    $("rQuestionBox").hidden = !d.question;
    $("rWaiting").hidden = !d.waiting;
    $("replyMessageLabel").textContent = d.question ? "お店へのご返事" : "お店へのメッセージ";
    $("replyBody").hidden = false;
  }

  function send(cancel) {
    var message = $("replyMessage").value.trim();
    if (!cancel && !message) { showError("お店へのメッセージを入力してください。"); return; }
    if (cancel && !window.confirm("ご予約のキャンセルをお店にお願いします。よろしいですか？\n（お店が確認してから確定します）")) { return; }
    var t = document.querySelector('input[name="cf-turnstile-response"]');
    var body = { message: message, cancel: cancel, website: $("replyWebsite").value, cf_turnstile_response: t ? t.value : "" };
    $("replySend").disabled = true; $("replyCancel").disabled = true;
    api("POST", "/api/reservation-reply/send", body).then(function (res) {
      $("replySend").disabled = false; $("replyCancel").disabled = false;
      if (!res.ok) { showError(res.error); resetTurnstile(); return; }
      showError("");
      $("replyBody").hidden = true;
      $("replyDone").textContent = res.message;
      $("replyDone").hidden = false;
      window.scrollTo(0, 0);
    });
  }

  $("replyForm").addEventListener("submit", function (e) { e.preventDefault(); send(false); });
  $("replyCancel").addEventListener("click", function () { send(true); });

  if (!token) {
    showError("このページは、お店からのメールに書かれたリンクから開いてください。");
  } else {
    api("GET", "/api/reservation-reply/info").then(function (d) {
      if (!d.ok) { showError(d.error); return; }
      render(d);
    });
  }
})();
