"use strict";

(function () {
  const form = document.getElementById("track-form");
  const checkBtn = document.getElementById("check-btn");
  const subBtn = document.getElementById("subscribe-btn");
  const messageEl = document.getElementById("message");
  const resultEl = document.getElementById("result");

  const fields = {
    class_number: document.getElementById("class_number"),
    institution: document.getElementById("institution"),
    term: document.getElementById("term"),
    year: document.getElementById("year"),
    session: document.getElementById("session"),
    email: document.getElementById("email"),
  };

  function values() {
    return {
      class_number: fields.class_number.value.trim(),
      institution: fields.institution.value,
      term: fields.term.value,
      year: fields.year.value,
      session: fields.session.value,
      email: fields.email.value.trim(),
    };
  }

  function showMessage(text, kind) {
    messageEl.textContent = text;
    messageEl.className = "message " + (kind || "info");
    messageEl.hidden = false;
  }

  function clearMessage() {
    messageEl.hidden = true;
    messageEl.textContent = "";
  }

  function setBusy(btn, busy, busyLabel) {
    if (busy) {
      btn.dataset.label = btn.textContent;
      btn.textContent = busyLabel;
    } else if (btn.dataset.label) {
      btn.textContent = btn.dataset.label;
    }
    checkBtn.disabled = busy;
    subBtn.disabled = busy;
  }

  function validateCore(v) {
    if (!v.class_number) return "Enter a class number";
    if (!/^\d+$/.test(v.class_number)) return "Class number must be digits only.";
    if (!v.institution) return "Select an institution.";
    return null;
  }

  function row(dl, label, value) {
    if (value === undefined || value === null || value === "") return;
    const dt = document.createElement("dt");
    dt.textContent = label;
    const dd = document.createElement("dd");
    dd.textContent = value;
    dl.appendChild(dt);
    dl.appendChild(dd);
  }

  function renderResult(data) {
    resultEl.innerHTML = "";

    const h = document.createElement("h3");
    h.textContent =
      [data.course_name, data.course_title].filter(Boolean).join(" ") || "Class";
    resultEl.appendChild(h);

    if (data.course_number) {
      const sub = document.createElement("p");
      sub.className = "sub";
      sub.textContent =
        "Class #" + data.course_number + " · " + data.institution +
        " · " + data.term + " " + data.year;
      resultEl.appendChild(sub);
    }

    const dl = document.createElement("dl");
    row(dl, "Current Status", data.status || "Unknown");
    row(dl, "Instructor", data.instructor);
    row(dl, "Room", data.room);
    row(dl, "Meets", data.days_and_times);
    resultEl.appendChild(dl);

    resultEl.hidden = false;
  }

  async function checkStatus() {
    clearMessage();
    const v = values();
    const err = validateCore(v);
    if (err) {
      resultEl.hidden = true;
      showMessage(err, "err");
      return;
    }

    const qs = new URLSearchParams({
      class_number: v.class_number,
      institution: v.institution,
      term: v.term,
      year: v.year,
      session: v.session,
    });

    setBusy(checkBtn, true, "Checking…");
    try {
      const res = await fetch("/status?" + qs.toString(), {
        headers: { Accept: "application/json" },
      });
      const data = await res.json();
      if (data.found) {
        clearMessage();
        renderResult(data);
      } else {
        resultEl.hidden = true;
        showMessage(data.error || "No class found for those details.", "err");
      }
    } catch (e) {
      resultEl.hidden = true;
      showMessage("Network error. Check your connection and try again.", "err");
    } finally {
      setBusy(checkBtn, false);
    }
  }

  async function subscribe() {
    clearMessage();
    const v = values();
    const err = validateCore(v);
    if (err) {
      showMessage(err, "err");
      return;
    }
    if (!/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(v.email)) {
      showMessage("Enter a valid email address", "err");
      fields.email.focus();
      return;
    }

    setBusy(subBtn, true, "Tracking…");
    try {
      const res = await fetch("/subscribe", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Accept: "application/json",
        },
        body: JSON.stringify({
          class_number: v.class_number,
          institution: v.institution,
          term: v.term,
          year: Number(v.year),
          session: v.session,
          email: v.email,
        }),
      });
      const data = await res.json();
      if (data.ok) {
        showMessage(data.message || "You're subscribed.", data.already ? "info" : "ok");
      } else {
        showMessage(data.error || "Couldn't subscribe. Try again.", "err");
      }
    } catch (e) {
      showMessage("Network error. Check your connection and try again.", "err");
    } finally {
      setBusy(subBtn, false);
    }
  }

  const openMenus = [];

  function closeAllMenus(except) {
    openMenus.forEach(function (closeFn) {
      if (closeFn !== except) closeFn();
    });
  }

  function enhanceDropdown(select, searchable) {
    const wrap = document.createElement("div");
    wrap.className = "dropdown";

    const placeholderOpt = Array.from(select.options).find(function (opt) {
      return opt.disabled;
    });
    const defaultPlaceholder = placeholderOpt ? placeholderOpt.textContent : "";

    const control = document.createElement(searchable ? "input" : "button");
    if (searchable) {
      control.type = "text";
      control.className = "dropdown-input";
      control.autocomplete = "off";
      control.setAttribute("role", "combobox");
      control.setAttribute("aria-autocomplete", "list");
      control.placeholder = defaultPlaceholder;
    } else {
      control.type = "button";
      control.className = "dropdown-input dropdown-toggle";
      control.setAttribute("aria-haspopup", "listbox");
    }
    control.setAttribute("aria-expanded", "false");

    const menu = document.createElement("ul");
    menu.className = "dropdown-menu";
    menu.setAttribute("role", "listbox");
    menu.tabIndex = -1;
    menu.hidden = true;

    const options = Array.from(select.options).filter(function (opt) {
      return !opt.disabled;
    });

    let visibleItems = [];
    let activeIndex = -1;

    function sync() {
      const sel = select.options[select.selectedIndex];
      const hasVal = Boolean(select.value);
      if (searchable) {
        control.value = hasVal && sel ? sel.textContent : "";
        control.placeholder = defaultPlaceholder;
      } else {
        control.textContent = sel ? sel.textContent : "";
        control.classList.toggle("is-placeholder", !hasVal);
      }
    }

    function setActive(idx) {
      if (idx < 0 || idx >= visibleItems.length) {
        activeIndex = -1;
        return;
      }
      activeIndex = idx;
      const children = menu.querySelectorAll(".dropdown-option");
      children.forEach(function (li, i) {
        li.classList.toggle("is-active", i === idx);
      });
      const item = children[idx];
      if (!item) return;
      if (item.offsetTop < menu.scrollTop) {
        menu.scrollTop = item.offsetTop;
      } else if (item.offsetTop + item.offsetHeight > menu.scrollTop + menu.clientHeight) {
        menu.scrollTop = item.offsetTop + item.offsetHeight - menu.clientHeight;
      }
    }

    function filterOptions(query) {
      const q = query.trim().toLowerCase();
      if (!q) return options.slice();
      const prefix = [];
      const substr = [];
      options.forEach(function (opt) {
        const text = opt.textContent.toLowerCase();
        if (text.startsWith(q)) prefix.push(opt);
        else if (text.includes(q)) substr.push(opt);
      });
      return prefix.concat(substr);
    }

    function showMenu() {
      const rect = control.getBoundingClientRect();
      const spaceBelow = window.innerHeight - rect.bottom;
      menu.classList.toggle("open-up", spaceBelow < 240 && rect.top > spaceBelow);
      menu.hidden = false;
      control.setAttribute("aria-expanded", "true");
    }

    function renderMenu(query) {
      menu.innerHTML = "";
      visibleItems = searchable ? filterOptions(query) : options.slice();

      if (!visibleItems.length) {
        const empty = document.createElement("li");
        empty.className = "dropdown-empty";
        empty.textContent = "No matches";
        menu.appendChild(empty);
        activeIndex = -1;
        return;
      }

      visibleItems.forEach(function (opt, idx) {
        const li = document.createElement("li");
        li.className = "dropdown-option";
        li.setAttribute("role", "option");
        const selected = opt.value === select.value;
        li.classList.toggle("is-selected", selected);
        li.setAttribute("aria-selected", selected ? "true" : "false");
        li.textContent = opt.textContent;
        li.addEventListener("mouseenter", function () {
          setActive(idx);
        });
        li.addEventListener("mousedown", function (e) {
          e.preventDefault();
        });
        li.addEventListener("click", function () {
          choose(visibleItems[idx]);
        });
        menu.appendChild(li);
      });

      const current = visibleItems.findIndex(function (o) {
        return o.value === select.value;
      });
      setActive(searchable && query.trim() ? 0 : (current >= 0 ? current : 0));
    }

    function open() {
      closeAllMenus(close);
      if (searchable) {
        const sel = select.options[select.selectedIndex];
        control.placeholder = select.value && sel ? sel.textContent : defaultPlaceholder;
        control.value = "";
      }
      showMenu();
      renderMenu("");
    }

    function close() {
      if (menu.hidden) return;
      menu.hidden = true;
      control.setAttribute("aria-expanded", "false");
      sync();
    }

    function choose(opt) {
      if (!opt) return;
      select.value = opt.value;
      close();
      select.dispatchEvent(new Event("change", { bubbles: true }));
    }

    openMenus.push(close);

    select.parentNode.insertBefore(wrap, select);
    wrap.appendChild(select);
    wrap.appendChild(control);
    wrap.appendChild(menu);

    select.classList.add("sr-only");
    select.tabIndex = -1;
    select.setAttribute("aria-hidden", "true");

    sync();

    if (searchable) {
      control.addEventListener("focus", function () {
        if (menu.hidden) open();
      });
      control.addEventListener("mousedown", function () {
        if (menu.hidden && document.activeElement === control) open();
      });
      control.addEventListener("input", function () {
        if (menu.hidden) showMenu();
        renderMenu(control.value);
      });
    } else {
      control.addEventListener("click", function () {
        if (menu.hidden) open();
        else close();
      });
    }

    control.addEventListener("keydown", function (e) {
      if (e.key === "ArrowDown") {
        e.preventDefault();
        if (menu.hidden) open();
        else setActive(Math.min(visibleItems.length - 1, activeIndex + 1));
      } else if (e.key === "ArrowUp") {
        e.preventDefault();
        if (menu.hidden) open();
        else setActive(Math.max(0, activeIndex - 1));
      } else if (!searchable && e.key === " ") {
        e.preventDefault();
        if (menu.hidden) open();
        else if (activeIndex >= 0 && visibleItems[activeIndex]) choose(visibleItems[activeIndex]);
      } else if (e.key === "Enter" && !menu.hidden) {
        e.preventDefault();
        if (activeIndex >= 0 && visibleItems[activeIndex]) {
          choose(visibleItems[activeIndex]);
        }
      } else if (e.key === "Escape" && !menu.hidden) {
        e.preventDefault();
        close();
      } else if (e.key === "Tab") {
        close();
      } else if (searchable && menu.hidden && e.key === "Backspace") {
        e.preventDefault();
        open();
      } else if (searchable && menu.hidden && e.key.length === 1 && !e.ctrlKey && !e.metaKey && !e.altKey) {
        open();
      }
    });

    wrap.addEventListener("focusout", function (e) {
      if (!e.relatedTarget || !wrap.contains(e.relatedTarget)) {
        close();
      }
    });

    select.addEventListener("change", sync);
    select.addEventListener("focus", function () {
      control.focus();
    });
  }

  enhanceDropdown(fields.institution, true);
  enhanceDropdown(fields.term, false);
  enhanceDropdown(fields.year, false);
  enhanceDropdown(fields.session, true);

  document.addEventListener("mousedown", function (e) {
    if (!e.target.closest(".dropdown")) closeAllMenus(null);
  });

  form.addEventListener("submit", function (e) {
    e.preventDefault();
    checkStatus();
  });
  subBtn.addEventListener("click", function (e) {
    e.preventDefault();
    subscribe();
  });
})();
