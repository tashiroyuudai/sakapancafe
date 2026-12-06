(function () {
  "use strict";

  function getCookie(name) {
    const cookies = document.cookie ? document.cookie.split(";") : [];
    for (let i = 0; i < cookies.length; i += 1) {
      const cookie = cookies[i].trim();
      if (cookie.startsWith(name + "=")) {
        return decodeURIComponent(cookie.substring(name.length + 1));
      }
    }
    return "";
  }

  function getCsrfToken(form) {
    const input = form ? form.querySelector('input[name="csrfmiddlewaretoken"]') : null;
    return (input && input.value) || getCookie("csrftoken");
  }

  // Turnstile（ロボット対策）の確認は1回限り有効なので、送信のたびにやり直す
  function resetTurnstile(form) {
    const widget = form ? form.querySelector(".cf-turnstile") : null;
    if (widget && window.turnstile && typeof window.turnstile.reset === "function") {
      try {
        window.turnstile.reset(widget);
      } catch (err) {
        /* 読み込み前などは何もしない */
      }
    }
  }

  function escapeHtml(str) {
    return String(str || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  // Mobile nav toggle
  const navToggle = document.getElementById("navToggle");
  const navLinks = document.getElementById("primaryNav");
  if (navToggle && navLinks) {
    navToggle.addEventListener("click", function () {
      const open = navLinks.classList.toggle("open");
      navToggle.setAttribute("aria-expanded", open ? "true" : "false");
    });
    navLinks.querySelectorAll("a").forEach(function (a) {
      a.addEventListener("click", function () {
        navLinks.classList.remove("open");
        navToggle.setAttribute("aria-expanded", "false");
      });
    });
  }

  // スマホ下部の「メニューを見る・予約」ボタン: ファーストビューが見えている間は隠す
  const mobileBar = document.querySelector(".mobile-bar");
  const heroSection = document.querySelector(".hero");
  if (mobileBar && heroSection && "IntersectionObserver" in window) {
    const setBarHidden = function (hidden) {
      mobileBar.classList.toggle("is-hidden", hidden);
      mobileBar.setAttribute("aria-hidden", hidden ? "true" : "false");
      mobileBar.querySelectorAll("a").forEach(function (a) {
        a.tabIndex = hidden ? -1 : 0;
      });
    };
    // 最初の表示でちらつかないよう、まず隠してから判定する
    setBarHidden(true);
    // 画面の上 40% にヒーローが掛かっている間は「ファーストビューが見えている」とみなす
    const barObserver = new IntersectionObserver(
      function (entries) {
        setBarHidden(entries[0].isIntersecting);
      },
      { rootMargin: "0px 0px -60% 0px" }
    );
    barObserver.observe(heroSection);
  }

  // Scroll reveal: content stays visible if JS / IntersectionObserver is unavailable
  const revealTargets = document.querySelectorAll("[data-reveal]");
  const reduceMotion = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  if (revealTargets.length && "IntersectionObserver" in window && !reduceMotion) {
    document.documentElement.classList.add("js-reveal");
    const revealObserver = new IntersectionObserver(
      function (entries) {
        entries.forEach(function (entry) {
          if (entry.isIntersecting) {
            entry.target.classList.add("is-visible");
            revealObserver.unobserve(entry.target);
          }
        });
      },
      { rootMargin: "0px 0px -8% 0px", threshold: 0.12 }
    );
    revealTargets.forEach(function (el) {
      revealObserver.observe(el);
    });
  }

  // Menu category filtering
  const filterBtns = document.querySelectorAll("[data-menu-filter]");
  const menuCards = document.querySelectorAll("[data-menu-card]");
  filterBtns.forEach(function (btn) {
    btn.addEventListener("click", function () {
      const target = btn.getAttribute("data-menu-filter");
      filterBtns.forEach(function (b) {
        b.classList.toggle("active", b === btn);
      });
      menuCards.forEach(function (card) {
        const cat = card.getAttribute("data-category");
        const visible = target === "all" || cat === target;
        card.classList.toggle("is-hidden", !visible);
      });
    });
  });

  // Reservation module
  const resRoot = document.getElementById("reservationApp");
  if (resRoot) {
    // 設定は <script type="application/json">（json_script）から読む。実行されないデータなので安全
    let cfg = {};
    const cfgEl = document.getElementById("sakapanReservationConfig");
    if (cfgEl) {
      try {
        cfg = JSON.parse(cfgEl.textContent) || {};
      } catch (err) {
        cfg = {};
      }
    }
    const closedMap = {};
    (cfg.closedDates || []).forEach(function (item) {
      closedMap[item.date] = item.reason || "休業日";
    });

    const todayIso = cfg.todayIso;
    const maxIso = cfg.maxDateIso;
    let selectedDate = cfg.defaultDateIso || todayIso;
    let selectedTime = "";
    let activeTab = cfg.seatEnabled ? "seat" : "pickup";
    let currentViewMonth = new Date(selectedDate + "T00:00:00");
    currentViewMonth.setDate(1);

    const pickupQuantities = {};
    let dayPickupStats = {};

    const tabButtons = resRoot.querySelectorAll("[data-res-tab]");
    const seatFields = document.getElementById("seatOnlyFields");
    const pickupFields = document.getElementById("pickupOnlyFields");
    const calGrid = document.getElementById("calGrid");
    const calMonthLabel = document.getElementById("calMonthLabel");
    const calPrevBtn = document.getElementById("calPrevBtn");
    const calNextBtn = document.getElementById("calNextBtn");
    const selectedDateLabel = document.getElementById("selectedDateLabel");
    const slotGrid = document.getElementById("slotGrid");
    const slotStatusMsg = document.getElementById("slotStatusMsg");
    const pickupPicker = document.getElementById("pickupPicker");
    const pickupSummaryEl = document.getElementById("pickupSummary");
    const resForm = document.getElementById("reservationForm");
    const resErrors = document.getElementById("reservationErrors");
    const resSuccess = document.getElementById("reservationSuccess");
    const resSubmitBtn = document.getElementById("reservationSubmitBtn");
    const emailLabelBadge = document.getElementById("resEmailBadge");
    const emailInput = document.getElementById("resEmail");

    function setTab(tab) {
      activeTab = tab;
      tabButtons.forEach(function (btn) {
        const isMatch = btn.getAttribute("data-res-tab") === tab;
        btn.classList.toggle("active", isMatch);
        btn.setAttribute("aria-selected", isMatch ? "true" : "false");
      });
      if (seatFields) seatFields.hidden = tab !== "seat";
      // 商品欄は両方で表示: 受け取り予約は必須、席予約は「ご注文希望（任意）」
      if (pickupFields) pickupFields.hidden = false;
      const isPickup = tab === "pickup";
      const itemsLabelText = document.getElementById("itemsLabelText");
      const itemsBadge = document.getElementById("itemsBadge");
      const itemsHelp = document.getElementById("itemsHelp");
      const itemsNote = document.getElementById("itemsNote");
      if (itemsLabelText) itemsLabelText.textContent = isPickup ? "受け取り商品・数量" : "ご注文希望・数量";
      if (itemsBadge) {
        itemsBadge.textContent = isPickup ? "1点以上選択" : "任意";
        itemsBadge.className = isPickup ? "req-badge" : "opt-badge";
      }
      if (itemsHelp) {
        itemsHelp.textContent = isPickup
          ? "受け取りは営業時間内の時間帯からお選びください。"
          : "お席だけのご予約もできます。事前にご注文を決めている場合はお選びください（ご用意しておきます）。";
      }
      if (itemsNote) {
        itemsNote.textContent = isPickup
          ? "※売り切れや対応が難しい場合は、店舗よりご連絡いたします。"
          : "※当日の追加注文ももちろん承ります。";
      }
      renderPickupItems();

      const isEmailReq = tab === "seat" ? cfg.seatEmailRequired : cfg.pickupEmailRequired;
      if (emailLabelBadge) {
        emailLabelBadge.textContent = isEmailReq ? "必須" : "任意";
        emailLabelBadge.className = isEmailReq ? "req-badge" : "opt-badge";
      }
      if (emailInput) {
        emailInput.required = Boolean(isEmailReq);
      }
      renderSlots(lastDayData);
    }

    tabButtons.forEach(function (btn) {
      btn.addEventListener("click", function () {
        setTab(btn.getAttribute("data-res-tab"));
      });
    });

    function toIso(d) {
      const y = d.getFullYear();
      const m = String(d.getMonth() + 1).padStart(2, "0");
      const day = String(d.getDate()).padStart(2, "0");
      return y + "-" + m + "-" + day;
    }

    function renderCalendar() {
      if (!calGrid) return;
      const year = currentViewMonth.getFullYear();
      const month = currentViewMonth.getMonth();
      calMonthLabel.textContent = year + "年" + (month + 1) + "月";

      const minMonth = new Date(todayIso + "T00:00:00");
      minMonth.setDate(1);
      const maxMonth = new Date(maxIso + "T00:00:00");
      maxMonth.setDate(1);

      if (calPrevBtn) calPrevBtn.disabled = currentViewMonth <= minMonth;
      if (calNextBtn) calNextBtn.disabled = currentViewMonth >= maxMonth;

      const dows = ["日", "月", "火", "水", "木", "金", "土"];
      let html = dows
        .map(function (w) {
          return '<div class="cal-dow">' + w + "</div>";
        })
        .join("");

      const firstDow = new Date(year, month, 1).getDay();
      const daysInMonth = new Date(year, month + 1, 0).getDate();

      for (let i = 0; i < firstDow; i += 1) {
        html += '<div class="cal-day empty"></div>';
      }

      for (let d = 1; d <= daysInMonth; d += 1) {
        const dt = new Date(year, month, d);
        const iso = toIso(dt);
        const outOfRange = iso < todayIso || iso > maxIso;
        const closedReason = closedMap[iso];
        const isClosed = Boolean(closedReason);
        const isDisabled = outOfRange || isClosed;
        const classes = ["cal-day"];
        if (iso === todayIso) classes.push("today");
        if (iso === selectedDate) classes.push("selected");
        if (isClosed) classes.push("closed");

        const title = isClosed ? closedReason : iso;
        html +=
          '<button type="button" class="' +
          classes.join(" ") +
          '" data-cal-date="' +
          iso +
          '" title="' +
          escapeHtml(title) +
          '"' +
          (isDisabled ? " disabled" : "") +
          ">" +
          d +
          "</button>";
      }

      calGrid.innerHTML = html;
      calGrid.querySelectorAll("[data-cal-date]").forEach(function (btn) {
        btn.addEventListener("click", function () {
          selectedDate = btn.getAttribute("data-cal-date");
          selectedTime = "";
          renderCalendar();
          fetchDayAvailability(selectedDate);
        });
      });
    }

    if (calPrevBtn) {
      calPrevBtn.addEventListener("click", function () {
        currentViewMonth.setMonth(currentViewMonth.getMonth() - 1);
        renderCalendar();
      });
    }
    if (calNextBtn) {
      calNextBtn.addEventListener("click", function () {
        currentViewMonth.setMonth(currentViewMonth.getMonth() + 1);
        renderCalendar();
      });
    }

    let lastDayData = null;

    function renderSlots(data) {
      if (!slotGrid || !slotStatusMsg) return;
      if (selectedDateLabel) {
        selectedDateLabel.textContent = selectedDate;
      }
      if (!data) {
        slotStatusMsg.textContent = "空き状況を読み込み中です...";
        slotGrid.innerHTML = "";
        return;
      }
      if (!data.is_open) {
        slotStatusMsg.textContent = data.closed_reason || "この日は受付対象外です。";
        slotGrid.innerHTML = "";
        return;
      }

      const slots = data.slots || [];
      if (!slots.length) {
        slotStatusMsg.textContent = "選択可能な時間枠がありません。";
        slotGrid.innerHTML = "";
        return;
      }

      slotStatusMsg.textContent =
        (data.hours_note ? data.hours_note + " " : "") +
        (activeTab === "seat"
          ? "ご希望の来店時間をお選びください。"
          : "ご希望の商品受け取り時間をお選びください。");

      const isSelectedStillValid = slots.some(function (s) {
        const ok = activeTab === "seat" ? s.seat_available : s.pickup_available;
        return s.time === selectedTime && ok;
      });
      if (!isSelectedStillValid) {
        const firstOk = slots.find(function (s) {
          return activeTab === "seat" ? s.seat_available : s.pickup_available;
        });
        selectedTime = firstOk ? firstOk.time : "";
      }

      slotGrid.innerHTML = slots
        .map(function (s) {
          const ok = activeTab === "seat" ? s.seat_available : s.pickup_available;
          const isSel = s.time === selectedTime && ok;
          let capText = "";
          if (!ok) {
            capText = s.reason || "受付終了";
          } else if (activeTab === "seat") {
            capText = "残" + s.remaining_seats + "席";
          } else {
            capText = "受取可";
          }
          return (
            '<button type="button" class="slot-btn' +
            (isSel ? " selected" : "") +
            '" data-slot-time="' +
            escapeHtml(s.time) +
            '"' +
            (ok ? "" : " disabled") +
            '><span class="slot-time">' +
            escapeHtml(s.time) +
            '</span><span class="slot-cap">' +
            escapeHtml(capText) +
            "</span></button>"
          );
        })
        .join("");

      slotGrid.querySelectorAll("[data-slot-time]").forEach(function (btn) {
        btn.addEventListener("click", function () {
          selectedTime = btn.getAttribute("data-slot-time");
          renderSlots(lastDayData);
        });
      });
    }

    function renderPickupItems() {
      if (!pickupPicker) return;
      const menus = cfg.pickupMenus || [];
      if (!menus.length) {
        pickupPicker.innerHTML = '<div class="pickup-meta">現在、受取予約対象のメニューはありません。</div>';
        return;
      }

      let totalCount = 0;
      let totalEstimate = 0;
      let hasUnpriced = false;

      pickupPicker.innerHTML = menus
        .map(function (m) {
          const stat = dayPickupStats[m.id];
          // 席予約の注文希望は店舗で在庫を確保するため、売り切れ・残数の制限をかけない
          const limitApplies = activeTab === "pickup";
          const isSoldOut = limitApplies && (stat ? stat.is_sold_out : m.is_sold_out);
          const remaining = limitApplies ? (stat ? stat.remaining : m.daily_pickup_limit) : null;
          let qty = pickupQuantities[m.id] || 0;
          if (isSoldOut) {
            qty = 0;
            pickupQuantities[m.id] = 0;
          } else if (remaining !== null && remaining !== undefined && qty > remaining) {
            qty = remaining;
            pickupQuantities[m.id] = remaining;
          }

          if (qty > 0) {
            totalCount += qty;
            if (m.price !== null && m.price !== undefined) {
              totalEstimate += Number(m.price) * qty;
            } else {
              hasUnpriced = true;
            }
          }

          let stockLabel = m.display_price + (m.price !== null && m.price !== undefined ? "（税込）" : "");
          if (isSoldOut) {
            stockLabel += " ・ 売り切れ";
          } else if (remaining !== null && remaining !== undefined) {
            stockLabel += " ・ 本日残り" + remaining + "点";
          }

          const plusDisabled = isSoldOut || (remaining !== null && remaining !== undefined && qty >= remaining);

          return (
            '<div class="pickup-row">' +
            '<div class="pickup-info">' +
            '<div class="pickup-name">' +
            escapeHtml(m.title) +
            "</div>" +
            '<div class="pickup-meta">' +
            escapeHtml(stockLabel) +
            "</div>" +
            "</div>" +
            '<div class="qty-stepper">' +
            '<button type="button" class="qty-btn" data-qty-dec="' +
            m.id +
            '"' +
            (qty <= 0 ? " disabled" : "") +
            ">−</button>" +
            '<span class="qty-val">' +
            qty +
            "</span>" +
            '<button type="button" class="qty-btn" data-qty-inc="' +
            m.id +
            '"' +
            (plusDisabled ? " disabled" : "") +
            ">＋</button>" +
            "</div>" +
            "</div>"
          );
        })
        .join("");

      pickupPicker.querySelectorAll("[data-qty-dec]").forEach(function (btn) {
        btn.addEventListener("click", function () {
          const id = Number(btn.getAttribute("data-qty-dec"));
          pickupQuantities[id] = Math.max(0, (pickupQuantities[id] || 0) - 1);
          renderPickupItems();
        });
      });

      pickupPicker.querySelectorAll("[data-qty-inc]").forEach(function (btn) {
        btn.addEventListener("click", function () {
          const id = Number(btn.getAttribute("data-qty-inc"));
          pickupQuantities[id] = (pickupQuantities[id] || 0) + 1;
          renderPickupItems();
        });
      });

      if (pickupSummaryEl) {
        if (totalCount === 0) {
          pickupSummaryEl.textContent = "選択中：0点";
        } else {
          let txt = "選択中：" + totalCount + "点";
          if (totalEstimate > 0) {
            txt += "（参考合計 " + totalEstimate.toLocaleString() + "円・税込" + (hasUnpriced ? "＋確認中商品" : "") + "）";
          }
          pickupSummaryEl.textContent = txt;
        }
      }
    }

    function fetchDayAvailability(dateIso) {
      renderSlots(null);
      fetch("/api/availability/?date=" + encodeURIComponent(dateIso))
        .then(function (r) {
          return r.json();
        })
        .then(function (data) {
          lastDayData = data;
          dayPickupStats = {};
          (data.pickup_items || []).forEach(function (item) {
            dayPickupStats[item.id] = item;
          });
          renderSlots(data);
          renderPickupItems();
        })
        .catch(function () {
          if (slotStatusMsg) {
            slotStatusMsg.textContent = "空き状況の取得に失敗しました。再読み込みしてください。";
          }
        });
    }

    // Menu card shortcut: "受取予約に追加"
    document.querySelectorAll("[data-add-pickup]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        const menuId = Number(btn.getAttribute("data-add-pickup"));
        setTab("pickup");
        pickupQuantities[menuId] = (pickupQuantities[menuId] || 0) + 1;
        renderPickupItems();
        const targetEl = document.getElementById("reservation");
        if (targetEl) targetEl.scrollIntoView({ behavior: "smooth" });
      });
    });

    if (resForm) {
      resForm.addEventListener("submit", function (e) {
        e.preventDefault();
        if (resErrors) {
          resErrors.hidden = true;
          resErrors.innerHTML = "";
        }
        if (resSuccess) {
          resSuccess.hidden = true;
          resSuccess.innerHTML = "";
        }

        const payload = {
          reservation_type: activeTab,
          date: selectedDate,
          time_slot: selectedTime,
          guests: Number((document.getElementById("resGuests") || {}).value || 1),
          seating_preference: (document.getElementById("resSeatingPref") || {}).value || "any",
          name: ((document.getElementById("resName") || {}).value || "").trim(),
          phone: ((document.getElementById("resPhone") || {}).value || "").trim(),
          email: ((document.getElementById("resEmail") || {}).value || "").trim(),
          note: ((document.getElementById("resNote") || {}).value || "").trim(),
          website: ((resForm.querySelector('input[name="website"]') || {}).value || "").trim(),
          items: Object.keys(pickupQuantities)
            .filter(function (id) {
              return pickupQuantities[id] > 0;
            })
            .map(function (id) {
              return { menu_id: Number(id), quantity: pickupQuantities[id] };
            }),
        };

        const turnstileInput = resForm.querySelector('input[name="cf-turnstile-response"]');
        if (turnstileInput) {
          payload.cf_turnstile_response = turnstileInput.value;
        }

        const originalBtnText = resSubmitBtn ? resSubmitBtn.textContent : "";
        if (resSubmitBtn) {
          resSubmitBtn.disabled = true;
          resSubmitBtn.textContent = "送信中...";
        }

        fetch("/api/reservations/", {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            "X-CSRFToken": getCsrfToken(resForm),
          },
          body: JSON.stringify(payload),
        })
          .then(function (r) {
            return r.json().then(function (body) {
              return { status: r.status, body: body };
            });
          })
          .then(function (res) {
            if (!res.body.ok) {
              const errs = res.body.errors || { _form: "入力内容をご確認ください。" };
              const list = Object.keys(errs)
                .map(function (k) {
                  return "<li>" + escapeHtml(errs[k]) + "</li>";
                })
                .join("");
              if (resErrors) {
                resErrors.innerHTML = "<strong>送信できませんでした：</strong><ul style='margin:6px 0 0;padding-left:18px;'>" + list + "</ul>";
                resErrors.hidden = false;
              }
              return;
            }

            const b = res.body;
            const itemsHtml =
              b.items && b.items.length
                ? "<ul style='margin:6px 0 0;padding-left:18px;'>" +
                  b.items
                    .map(function (it) {
                      return "<li>" + escapeHtml(it.title) + " × " + it.quantity + "</li>";
                    })
                    .join("") +
                  "</ul>"
                : "";

            const confirmNote = b.require_store_confirmation
              ? "<p style='margin:8px 0 0;'><strong>※現在「店舗確認待ち」です。</strong>お店からの確認をもってご予約確定となります。</p>"
              : "";

            const demoBanner =
              b.notification_status === "demo"
                ? '<div class="alert alert-demo">' + escapeHtml(b.notice) + "</div>"
                : "";

            if (resSuccess) {
              resSuccess.innerHTML =
                "<strong>ご予約を受け付けました（予約番号：" +
                escapeHtml(b.booking_code) +
                "）</strong>" +
                "<div style='margin-top:8px;'>種別：" +
                escapeHtml(b.reservation_type_label) +
                "<br>日時：" +
                escapeHtml(b.date) +
                " " +
                escapeHtml(b.time_slot) +
                (b.reservation_type === "seat"
                  ? "<br>人数：" + b.guests + "名（" + escapeHtml(b.seating_preference_label) + "）"
                  : "") +
                itemsHtml +
                "</div>" +
                confirmNote +
                demoBanner;
              resSuccess.hidden = false;
              resSuccess.scrollIntoView({ behavior: "smooth", block: "nearest" });
            }

            resForm.reset();
            Object.keys(pickupQuantities).forEach(function (k) {
              pickupQuantities[k] = 0;
            });
            fetchDayAvailability(selectedDate);
          })
          .catch(function () {
            if (resErrors) {
              resErrors.innerHTML = "通信エラーが発生しました。時間をおいて再度お試しください。";
              resErrors.hidden = false;
            }
          })
          .finally(function () {
            resetTurnstile(resForm);
            if (resSubmitBtn) {
              resSubmitBtn.disabled = false;
              resSubmitBtn.textContent = originalBtnText;
            }
          });
      });
    }

    setTab(activeTab);
    renderCalendar();
    renderPickupItems();
    fetchDayAvailability(selectedDate);
  }

  // Contact form
  const contactForm = document.getElementById("contactForm");
  if (contactForm) {
    const contactErrors = document.getElementById("contactErrors");
    const contactSuccess = document.getElementById("contactSuccess");
    const contactSubmitBtn = document.getElementById("contactSubmitBtn");

    contactForm.addEventListener("submit", function (e) {
      e.preventDefault();
      if (contactErrors) {
        contactErrors.hidden = true;
        contactErrors.innerHTML = "";
      }
      if (contactSuccess) {
        contactSuccess.hidden = true;
        contactSuccess.innerHTML = "";
      }

      const payload = {
        name: ((document.getElementById("contactName") || {}).value || "").trim(),
        email: ((document.getElementById("contactEmail") || {}).value || "").trim(),
        phone: ((document.getElementById("contactPhone") || {}).value || "").trim(),
        message: ((document.getElementById("contactMessage") || {}).value || "").trim(),
        website: ((contactForm.querySelector('input[name="website"]') || {}).value || "").trim(),
      };

      const turnstileInput = contactForm.querySelector('input[name="cf-turnstile-response"]');
      if (turnstileInput) {
        payload.cf_turnstile_response = turnstileInput.value;
      }

      const origText = contactSubmitBtn ? contactSubmitBtn.textContent : "";
      if (contactSubmitBtn) {
        contactSubmitBtn.disabled = true;
        contactSubmitBtn.textContent = "送信中...";
      }

      fetch("/api/contact/", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-CSRFToken": getCsrfToken(contactForm),
        },
        body: JSON.stringify(payload),
      })
        .then(function (r) {
          return r.json().then(function (body) {
            return { status: r.status, body: body };
          });
        })
        .then(function (res) {
          if (!res.body.ok) {
            const errs = res.body.errors || { _form: "入力内容をご確認ください。" };
            const list = Object.keys(errs)
              .map(function (k) {
                return "<li>" + escapeHtml(errs[k]) + "</li>";
              })
              .join("");
            if (contactErrors) {
              contactErrors.innerHTML = "<strong>送信できませんでした：</strong><ul style='margin:6px 0 0;padding-left:18px;'>" + list + "</ul>";
              contactErrors.hidden = false;
            }
            return;
          }

          const demoBanner =
            res.body.notification_status === "demo"
              ? '<div class="alert alert-demo">' + escapeHtml(res.body.notice) + "</div>"
              : "";
          if (contactSuccess) {
            contactSuccess.innerHTML =
              "<strong>お問い合わせを送信しました。</strong><p style='margin:6px 0 0;'>ご連絡ありがとうございます。内容を確認のうえお返事いたします。</p>" +
              demoBanner;
            contactSuccess.hidden = false;
          }
          contactForm.reset();
        })
        .catch(function () {
          if (contactErrors) {
            contactErrors.innerHTML = "通信エラーが発生しました。時間をおいて再度お試しください。";
            contactErrors.hidden = false;
          }
        })
        .finally(function () {
          resetTurnstile(contactForm);
          if (contactSubmitBtn) {
            contactSubmitBtn.disabled = false;
            contactSubmitBtn.textContent = origText;
          }
        });
    });
  }

  // X（旧Twitter）の公式タイムライン埋め込み。
  // 欄の近くまでスクロールされたときに初めて X のスクリプトを読み込む（トップの表示を遅くしない）。
  // ログインしていない人には何も出ないことがあるので、10秒たっても表示されなければ枠ごと隠す
  // （上の「最新の投稿を見る」ボタンは常に残る）。
  const xBox = document.querySelector("[data-x-timeline]");
  if (xBox) {
    const loadX = function () {
      const s = document.createElement("script");
      s.src = "https://platform.twitter.com/widgets.js";
      s.async = true;
      s.charset = "utf-8";
      s.onerror = function () {
        xBox.hidden = true;
      };
      document.body.appendChild(s);
      window.setTimeout(function () {
        const frame = xBox.querySelector("iframe");
        if (!frame || frame.offsetHeight < 120) {
          xBox.hidden = true;
        }
      }, 10000);
    };
    if ("IntersectionObserver" in window) {
      const io = new IntersectionObserver(
        function (entries) {
          if (entries.some(function (e) { return e.isIntersecting; })) {
            io.disconnect();
            loadX();
          }
        },
        { rootMargin: "300px" }
      );
      io.observe(xBox);
    } else {
      loadX();
    }
  }
})();
