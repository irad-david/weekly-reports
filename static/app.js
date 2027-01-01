// Page behaviour. Every form still works without JavaScript, except adding
// new rows on the "My week" page.
(function () {
  "use strict";

  var $ = function (sel, root) { return (root || document).querySelector(sel); };
  var $$ = function (sel, root) { return Array.prototype.slice.call((root || document).querySelectorAll(sel)); };

  // ---- show/hide blocks from a checkbox (data-toggle / data-untoggle) -----
  document.addEventListener("change", function (e) {
    var box = e.target;
    if (!box.matches || !box.matches("input[type=checkbox][data-toggle]")) return;
    var on = document.getElementById(box.dataset.toggle);
    if (on) on.hidden = !box.checked;
    var off = box.dataset.untoggle && document.getElementById(box.dataset.untoggle);
    if (off) off.hidden = box.checked;
    // "Continue next week": suggest the next action as next week's title.
    if (box.dataset.carryFor && box.checked) {
      var id = box.dataset.carryFor;
      var title = $("[data-ctitle-for='" + id + "']");
      var next = $("[data-next-for='" + id + "']");
      if (title && next && !title.value.trim()) title.value = next.value.trim();
    }
    if (box.dataset.carryFor) updatePlanCount();
  });

  // ---- My week: what happened and next week's plan are separate tabs -------
  // The tabs are ordinary links; this only saves reloading the page.
  var tabLinks = $$(".week-tabs a");
  function openTab(name) {
    tabLinks.forEach(function (link) {
      var on = link.dataset.tab === name;
      document.getElementById(link.dataset.tab).hidden = !on;
      if (on) { link.setAttribute("aria-current", "true"); history.replaceState(null, "", link.href); }
      else link.removeAttribute("aria-current");
    });
  }
  document.addEventListener("click", function (e) {
    var link = e.target.closest("[data-tab]");
    if (!link || e.ctrlKey || e.metaKey || e.shiftKey) return;
    e.preventDefault();
    openTab(link.dataset.tab);
    // The link clicked may have just been hidden, and may be far down the page.
    var tab = $(".week-tabs [aria-current]");
    tab.focus({ preventScroll: true });
    tab.scrollIntoView({ block: "nearest" });
  });
  function updatePlanCount() {
    var count = $("[data-plan-count]");
    if (count) count.textContent = $$("#plan article:not([hidden])").length + " planned";
  }

  // ---- add / remove new activity cards -----------------------------------
  var counter = 0;
  $$("button[data-add]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      var tpl = document.getElementById("tpl-" + btn.dataset.add);
      var holder = document.getElementById("new-" + btn.dataset.add);
      if (!tpl || !holder) return;
      var wrapper = document.createElement("div");
      wrapper.innerHTML = tpl.innerHTML.replace(/__K__/g, String(counter++));
      var card = wrapper.firstElementChild;
      var key = card.querySelector("input[name$='-key']");
      if (key) key.value = Date.now().toString(36) + Math.random().toString(36).slice(2);
      holder.appendChild(card);
      var first = card.querySelector("input:not([type=hidden])");
      if (first) first.focus();
      updatePlanCount();
    });
  });

  document.addEventListener("click", function (e) {
    var remove = e.target.closest("[data-remove]");
    if (remove) { remove.closest("article").remove(); updatePlanCount(); }
    var confirmBtn = e.target.closest("[data-confirm-click]");
    if (confirmBtn && !window.confirm(confirmBtn.dataset.confirmClick)) e.preventDefault();
  });

  // ---- forms: confirm destructive actions, show a busy state, no double submit
  document.addEventListener("submit", function (e) {
    var form = e.target;
    if (form.dataset.confirm && !window.confirm(form.dataset.confirm)) { e.preventDefault(); return; }
    if (form.dataset.submitting) { e.preventDefault(); return; }
    form.dataset.submitting = "1";
    var btn = e.submitter;
    if (btn && btn.dataset.busyLabel) {
      btn.setAttribute("aria-busy", "true");
      btn.innerHTML = '<span class="spinner" aria-hidden="true"></span>' + btn.dataset.busyLabel;
    }
    // Allow a retry if the page is still here after a while (e.g. offline).
    setTimeout(function () { delete form.dataset.submitting; if (btn) btn.removeAttribute("aria-busy"); }, 8000);
  });

  // ---- account menu: close on outside click or Escape ----------------------
  var menu = $("details[data-menu]");
  if (menu) {
    document.addEventListener("click", function (e) { if (menu.open && !menu.contains(e.target)) menu.open = false; });
    document.addEventListener("keydown", function (e) {
      if (e.key === "Escape" && menu.open) { menu.open = false; menu.querySelector("summary").focus(); }
    });
  }

  // ---- toasts: success messages leave after 5s (paused while hovered) ------
  function dismiss(toast) {
    if (toast.classList.contains("leaving")) return;
    toast.classList.add("leaving");
    setTimeout(function () { toast.remove(); }, 160);
  }
  $$(".toast").forEach(function (toast) {
    toast.querySelector(".toast-close").addEventListener("click", function () { dismiss(toast); });
    if (!toast.hasAttribute("data-autohide")) return;
    var timer, left = 5000, started;
    function start() { started = Date.now(); timer = setTimeout(function () { dismiss(toast); }, left); }
    function pause() { clearTimeout(timer); left -= Date.now() - started; }
    toast.addEventListener("mouseenter", pause);
    toast.addEventListener("mouseleave", start);
    toast.addEventListener("focusin", pause);
    toast.addEventListener("focusout", start);
    document.addEventListener("visibilitychange", function () { document.hidden ? pause() : start(); });
    start();
  });

  // ---- My week: live progress and the state rail on each activity ----------
  var GROUP = { completed: "done", ongoing: "progress", partial: "progress", not_started: "progress", not_undertaken: "missed" };
  var progress = $("[data-progress]");
  function updateProgress() {
    if (!progress) return;
    var cards = $$("article[data-activity]");
    var done = cards.filter(function (c) { return c.querySelector("input[type=radio]:checked"); }).length;
    var total = cards.length;
    var ratio = total ? done / total : 0;
    $("[data-progress-count]", progress).textContent = done + " of " + total;
    var fill = $("[data-progress-fill]", progress);
    fill.classList.toggle("full", total > 0 && done === total);
    if (window.weeklyMotion) window.weeklyMotion.meter(fill, ratio);
    else fill.style.transform = "scaleX(" + ratio + ")";
    $("[data-tab-progress]").textContent = done + " of " + total + " updated";
  }
  document.addEventListener("change", function (e) {
    var radio = e.target;
    if (!radio.matches || !radio.matches("[data-status-group] input[type=radio]")) return;
    var card = radio.closest("article");
    if (card) card.dataset.state = GROUP[radio.value] || "";
    if (card && card.hasAttribute("data-activity")) updateProgress();
  });

  // ---- My week: keep an unsaved draft on this device ----------------------
  var form = $("#week-form");
  if (form && !form.hasAttribute("data-locked")) {
    // A browser cannot point at a required field on a hidden tab, and would
    // refuse to save without saying why.
    form.addEventListener("invalid", function (e) {
      var panel = e.target.closest("[data-panel]");
      if (panel.hidden) openTab(panel.id);
    }, true);

    var key = form.dataset.draftKey;
    var store = {
      get: function () { try { return JSON.parse(localStorage.getItem(key) || "null"); } catch (_) { return null; } },
      set: function (v) { try { localStorage.setItem(key, JSON.stringify(v)); } catch (_) {} },
      clear: function () { try { localStorage.removeItem(key); } catch (_) {} }
    };
    var fields = function () {
      return $$("input[name], textarea[name], select[name]", form).filter(function (el) {
        return el.type !== "hidden" && el.name.indexOf("new-") !== 0;
      });
    };
    var snapshot = function () {
      var data = {};
      fields().forEach(function (el) {
        if (el.type === "radio") { if (el.checked) data[el.name] = el.value; else if (!(el.name in data)) data[el.name] = ""; }
        else if (el.type === "checkbox") { data[el.name + "|" + el.value] = el.checked; }
        else data[el.name] = el.value;
      });
      return data;
    };
    var original = JSON.stringify(snapshot());
    var draft = store.get();
    var fresh = draft && Date.now() - draft.at < 7 * 864e5;
    if (fresh && JSON.stringify(draft.data) !== original) {
      var banner = $("[data-draft-banner]");
      banner.hidden = false;
      $("[data-draft-restore]", banner).addEventListener("click", function () {
        fields().forEach(function (el) {
          var box = el.type === "radio" || el.type === "checkbox";
          var before = box ? el.checked : el.value;
          if (el.type === "radio") el.checked = draft.data[el.name] === el.value;
          else if (el.type === "checkbox") { var k = el.name + "|" + el.value; if (k in draft.data) el.checked = draft.data[k]; }
          else if (el.name in draft.data) el.value = draft.data[el.name];
          // Only what really changes is marked, and so sent to the server.
          if ((box ? el.checked : el.value) !== before && (el.type !== "radio" || el.checked)) {
            el.dispatchEvent(new Event("change", { bubbles: true }));
          }
        });
        banner.hidden = true;
        updateProgress();
      });
      $("[data-draft-discard]", banner).addEventListener("click", function () { store.clear(); banner.hidden = true; });
    } else if (draft) {
      store.clear();
    }

    // ---- My week: save to the server as the officer types ------------------
    // Only the rows changed since the last save are sent, so a colleague's
    // update on a shared activity is not overwritten. The copy on this device
    // stays until the server has the changes.
    var saveState = $("[data-autosave]");
    var unsaved = {}, sentRows = {};
    var saveTimer, draftTimer, saving = false, gaveUp = false, trouble = false, submitted = false, attempts = 0;
    var rowOf = function (name) {
      var match = /^(s-\d+-|p-\d+-|new-\d+-)/.exec(name || "");
      return match ? match[1] : /^away/.test(name || "") ? "away" : "";
    };
    var hasUnsaved = function () { return Object.keys(unsaved).length > 0; };
    var show = function (text, problem) {
      saveState.textContent = text;
      saveState.classList.toggle("problem", !!problem);
    };
    var saveLater = function (delay) { clearTimeout(saveTimer); saveTimer = setTimeout(function () { save(); }, delay); };
    var whenSaved = function () {
      attempts = 0;
      trouble = false;
      if (hasUnsaved()) { saveLater(400); return; }
      var time = new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
      var ticked = $$("input[name$='-delete']:checked", form).length > 0;
      if (!ticked) store.clear();
      show("All changes saved at " + time + "." + (ticked ? " Click Save draft to remove the ticked activities." : ""));
    };
    var whenFailed = function (rows, status) {
      Object.keys(rows).forEach(function (row) { unsaved[row] = true; });
      trouble = true;
      if (status === 409) {
        gaveUp = true;
        show("This week has been finalised, so changes can no longer be saved. Ask the senior officer to reopen it.", true);
      } else if (status === 400 || status === 401 || status === 403 || status === 0) {
        gaveUp = true;
        show("Not saved: you need to sign in again. Reload the page. Your changes are kept on this device.", true);
      } else {
        attempts = Math.min(attempts + 1, 6);
        show("Not saved yet. Trying again… Your changes are kept on this device.", true);
        saveLater(5000 * attempts);
      }
    };
    var save = function (leaving) {
      clearTimeout(saveTimer);
      if (gaveUp || submitted || (saving && !leaving) || !hasUnsaved()) return;
      var rows = unsaved, body = new FormData();
      unsaved = {};
      new FormData(form).forEach(function (value, name) {
        if (name === "csrf_token" || name === "removed_row" || rows[rowOf(name)]) body.append(name, value);
      });
      if (rows.away) body.append("away_section", "1");
      Object.keys(rows).forEach(function (row) { sentRows[row] = true; });
      saving = true;
      show("Saving…");
      fetch(form.dataset.autosaveUrl, { method: "POST", body: body, credentials: "same-origin", redirect: "manual", keepalive: !!leaving })
        .then(function (r) {
          saving = false;
          if (r.ok) whenSaved(); else whenFailed(rows, r.status);
        })
        .catch(function () { saving = false; whenFailed(rows); });
    };

    show("Changes save automatically as you type.");
    var edited = function (el, delay) {
      var row = rowOf(el.name);
      if (!row) return;
      unsaved[row] = true;
      // At once, so "All changes saved" never shows over newer typing.
      if (!gaveUp && !trouble) show("Saving…");
      saveLater(delay);
    };
    form.addEventListener("input", function (e) {
      edited(e.target, 1500);
      clearTimeout(draftTimer);
      draftTimer = setTimeout(function () { store.set({ at: Date.now(), data: snapshot() }); }, 400);
    });
    form.addEventListener("change", function (e) {
      edited(e.target, 300);
      store.set({ at: Date.now(), data: snapshot() });
    });
    // Removing a new row that has already been saved removes it from the server too.
    document.addEventListener("click", function (e) {
      var remove = e.target.closest("[data-remove]");
      if (!remove) return;
      var key = $("input[name$='-key']", remove.closest("article"));
      var row = rowOf(key.name);
      delete unsaved[row];
      if (sentRows[row]) {
        var gone = document.createElement("input");
        gone.type = "hidden";
        gone.name = "removed_row";
        gone.value = key.value;
        form.appendChild(gone);
        unsaved.removed = true;
        saveLater(300);
      }
    }, true);
    form.addEventListener("submit", function () {
      submitted = true;
      clearTimeout(saveTimer);
      store.clear();
      // Still here after a while (offline): carry on saving.
      setTimeout(function () { submitted = false; if (hasUnsaved()) saveLater(0); }, 8000);
    });
    window.addEventListener("online", function () { if (hasUnsaved()) save(); });
    document.addEventListener("visibilitychange", function () { if (document.hidden) save(true); });
    window.addEventListener("pagehide", function () { save(true); });
    window.addEventListener("beforeunload", function (e) {
      if (trouble && hasUnsaved() && !submitted) { e.preventDefault(); e.returnValue = ""; }
    });
  }
})();
