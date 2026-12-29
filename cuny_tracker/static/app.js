"use strict";

(function () {
  const form = document.getElementById("track-form");
  const container = form.closest("main");
  const check = document.getElementById("check-btn");
  const track = document.getElementById("subscribe-btn");
  const message = document.getElementById("message");
  const messageText = message.querySelector("span");
  const result = document.getElementById("result");
  const share = document.getElementById("share");

  share.addEventListener("click", async () => {
    const link = "https://cunytracker.com/";
    try {
      await navigator.clipboard.writeText(link);
      share.disabled = true;
      setTimeout(() => { share.disabled = false; }, 1800);
    } catch {
      window.prompt("Copy the cunytracker link", link);
    }
  });

  function notify(text, kind = "err") {
    messageText.textContent = text.endsWith(".") ? text : text + ".";
    message.className = "message " + kind;
    message.hidden = false;
    message.scrollIntoView({ block: "nearest" });
  }

  function showResult(data) {
    const title = [data.course_name, data.course_title].filter(Boolean).join(" ");
    result.querySelector(".course-title").textContent = title || "Class";
    const badge = result.querySelector(".status");
    badge.textContent = data.status || "Unknown";
    badge.dataset.status = badge.textContent;
    for (const field of result.querySelectorAll("dd")) {
      field.textContent = data[field.dataset.field] ?? "";
    }
    result.hidden = false;
    result.scrollIntoView({ block: "nearest" });
  }

  async function submit(button) {
    const tracking = button === track;
    const { email, ...course } = Object.fromEntries(new FormData(form));
    course.class_number = course.class_number.trim();
    message.hidden = true;
    messageText.textContent = "";

    function fail(text) {
      if (!tracking) result.hidden = true;
      notify(text);
    }

    if (!course.class_number) return fail("Enter a class number");
    if (!/^\d+$/.test(course.class_number)) return fail("Invalid class number");
    if (!course.institution) return fail("Select an institution");
    if (tracking && !/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(email.trim())) {
      form.elements.email.focus();
      return fail("Enter an email address");
    }

    const label = button.textContent;
    button.textContent = tracking ? "Tracking…" : "Checking…";
    check.disabled = track.disabled = true;
    try {
      const response = tracking
        ? await fetch("/subscribe", {
            method: "POST",
            headers: { "Content-Type": "application/json", Accept: "application/json" },
            body: JSON.stringify({ ...course, year: Number(course.year), email: email.trim() }),
          })
        : await fetch("/status?" + new URLSearchParams(course), {
            headers: { Accept: "application/json" },
          });
      const data = await response.json();
      if (tracking) {
        if (data.info) {
          if (!result.hidden) showResult(data);
          return notify(data.info, "info");
        }
        if (!data.ok) return fail(data.error || "Something went wrong");
        notify(data.message || "You're subscribed.", data.already ? "info" : "ok");
      } else if (data.found) {
        showResult(data);
      } else {
        fail(data.error || "Invalid class number");
      }
    } catch {
      fail("Network error");
    } finally {
      button.textContent = label;
      check.disabled = track.disabled = false;
    }
  }

  form.addEventListener("submit", event => {
    event.preventDefault();
    submit(check);
  });
  track.addEventListener("click", () => submit(track));

  let closeMenu;

  function setupDropdown(wrapper) {
    const select = wrapper.querySelector("select");
    const control = wrapper.querySelector(".dropdown-input");
    const menu = wrapper.querySelector("ul");
    const empty = menu.querySelector(".dropdown-empty");
    const searchable = control instanceof HTMLInputElement;
    const placeholder = control.placeholder;
    const options = Array.from(select.options).filter(option => !option.disabled);
    const items = options.map(option => {
      const item = document.createElement("li");
      item.id = select.id + "-option-" + option.index;
      item.className = "dropdown-option";
      item.setAttribute("role", "option");
      item.textContent = option.text;
      item.dataset.value = option.value;
      return item;
    });
    let visible = items;
    let active = null;

    function sync() {
      if (searchable) {
        control.value = select.value;
        control.placeholder = placeholder;
      } else {
        control.textContent = select.value;
      }
      for (const item of items) {
        item.setAttribute("aria-selected", item.dataset.value === select.value);
      }
    }

    function highlight(item) {
      active?.classList.remove("is-active");
      active = item;
      if (!item) {
        control.removeAttribute("aria-activedescendant");
        return;
      }
      item.classList.add("is-active");
      control.setAttribute("aria-activedescendant", item.id);
      const bottom = item.offsetTop + item.offsetHeight;
      if (item.offsetTop < menu.scrollTop) menu.scrollTop = item.offsetTop;
      else if (bottom > menu.scrollTop + menu.clientHeight) menu.scrollTop = bottom - menu.clientHeight;
    }

    function filter(query) {
      const search = query.trim().toLowerCase();
      const prefix = [];
      const rest = [];
      for (const item of items) {
        const text = item.textContent.toLowerCase();
        if (text.startsWith(search)) prefix.push(item);
        else if (text.includes(search)) rest.push(item);
      }
      visible = prefix.concat(rest);
      menu.replaceChildren(...(visible.length ? visible : [empty]));
      const selected = visible.find(item => item.dataset.value === select.value);
      highlight(search ? visible[0] : selected || visible[0]);
    }

    function close() {
      if (menu.hidden) return;
      menu.hidden = true;
      control.setAttribute("aria-expanded", "false");
      highlight(null);
      closeMenu = null;
      sync();
    }

    function open() {
      if (!menu.hidden) return;
      closeMenu?.();
      closeMenu = close;
      if (searchable) {
        control.placeholder = select.value || placeholder;
        control.value = "";
      }
      const rect = control.getBoundingClientRect();
      const below = Math.min(window.innerHeight, container.clientHeight) - rect.bottom;
      menu.classList.toggle("open-up", below < 240 && rect.top > below);
      menu.hidden = false;
      control.setAttribute("aria-expanded", "true");
      filter("");
    }

    function choose(item) {
      if (!item) return;
      select.value = item.dataset.value;
      close();
      select.dispatchEvent(new Event("change", { bubbles: true }));
    }

    menu.addEventListener("mousedown", event => event.preventDefault());
    menu.addEventListener("mouseover", event => {
      if (event.target.matches(".dropdown-option")) highlight(event.target);
    });
    menu.addEventListener("click", event => {
      if (event.target.matches(".dropdown-option")) choose(event.target);
    });

    if (searchable) {
      control.addEventListener("focus", open);
      control.addEventListener("mousedown", () => {
        if (document.activeElement === control) open();
      });
      control.addEventListener("input", () => {
        const query = control.value;
        open();
        control.value = query;
        filter(query);
      });
    } else {
      control.addEventListener("click", () => menu.hidden ? open() : close());
    }

    control.addEventListener("keydown", event => {
      const { key } = event;
      if (key === "ArrowUp" || key === "ArrowDown") {
        event.preventDefault();
        if (menu.hidden) return open();
        const index = visible.indexOf(active) + (key === "ArrowDown" ? 1 : -1);
        if (visible[index]) highlight(visible[index]);
      } else if ((key === "Enter" && !menu.hidden) || (key === " " && !searchable)) {
        event.preventDefault();
        if (menu.hidden) open();
        else choose(active);
      } else if (key === "Escape" && !menu.hidden) {
        event.preventDefault();
        close();
      } else if (key === "Tab") {
        close();
      } else if (searchable && menu.hidden && key === "Backspace") {
        event.preventDefault();
        open();
      } else if (searchable && menu.hidden && key.length === 1 &&
                 !event.ctrlKey && !event.metaKey && !event.altKey) {
        open();
      }
    });

    wrapper.addEventListener("focusout", event => {
      if (!wrapper.contains(event.relatedTarget)) close();
    });
    select.addEventListener("change", sync);
    select.labels[0].htmlFor = control.id;
    select.hidden = true;
    control.hidden = false;
    sync();
  }

  form.querySelectorAll(".dropdown").forEach(setupDropdown);
  document.addEventListener("mousedown", event => {
    if (!event.target.closest(".dropdown")) closeMenu?.();
  });
})();
