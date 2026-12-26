// Adventure suggestions, player picker, list filters, and confirm prompts.
(() => {
  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];

  // --- selects that submit their form on change (rank pickers, activity window) ---
  document.addEventListener("change", (event) => {
    if (event.target.matches("select[data-autosubmit]")) event.target.form.submit();
  });

  // --- confirm prompts on destructive buttons ---
  document.addEventListener("click", (event) => {
    const button = event.target.closest("[data-confirm]");
    if (button && !confirm(button.dataset.confirm)) event.preventDefault();
  });

  // --- adventure suggestions (admin Wishlist tab and the player page) ---
  const input = $("#adventure-input");
  if (input) {
    const list = $("#suggestions");
    const fitsTwoHours = $("#fits-2h");
    let timer = null;
    let active = -1;

    const hide = () => { list.hidden = true; active = -1; };
    const choose = (value) => { input.value = value; hide(); };

    async function load() {
      const anyLength = fitsTwoHours.checked ? "" : "&any_length=1";
      const response = await fetch(`/api/suggest?q=${encodeURIComponent(input.value)}${anyLength}`);
      if (!response.ok) return hide();
      const items = await response.json();
      list.replaceChildren(...items.map(({ label, value }) => {
        const li = document.createElement("li");
        li.textContent = label;
        li.dataset.value = value;
        li.addEventListener("mousedown", (e) => { e.preventDefault(); choose(value); });
        return li;
      }));
      active = -1;
      list.hidden = items.length === 0;
    }

    input.addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(load, 150); });
    input.addEventListener("focus", load);
    fitsTwoHours.addEventListener("change", () => input.focus());
    input.addEventListener("blur", () => setTimeout(hide, 100));
    input.addEventListener("keydown", (event) => {
      const items = $$("li", list);
      if (list.hidden || !items.length) return;
      if (event.key === "ArrowDown" || event.key === "ArrowUp") {
        event.preventDefault();
        active = (active + (event.key === "ArrowDown" ? 1 : -1) + items.length) % items.length;
        items.forEach((li, i) => li.classList.toggle("active", i === active));
        items[active].scrollIntoView({ block: "nearest" });
      } else if (event.key === "Enter" && active >= 0) {
        event.preventDefault();
        choose(items[active].dataset.value);
      } else if (event.key === "Escape") {
        hide();
      }
    });

  }

  // --- player picker (admin Wishlist tab only) ---
  const picker = $("#picker");
  if (picker) {
    const pickedCount = $("#picked-count");
    const updateCount = () => {
      const n = $$("input:checked", picker).length;
      pickedCount.textContent = n ? `(${n} selected)` : "";
      $$("label", picker).forEach((label) => label.classList.toggle("checked", label.firstElementChild.checked));
    };
    // Name filter plus "played in the last N weeks"; checked players always stay visible.
    const playerFilter = $("#player-filter");
    const activeFilter = $("#player-active");
    const filterPlayers = () => {
      const q = playerFilter.value.trim().toLowerCase();
      const maxDays = activeFilter.value === "" ? null : Number(activeFilter.value);
      let shown = 0;
      $$("label", picker).forEach((label) => {
        const days = label.dataset.playedDays;
        const nameOk = !q || label.dataset.name.includes(q);
        const activeOk = maxDays === null || (days !== "" && Number(days) <= maxDays);
        label.hidden = !(label.firstElementChild.checked || (nameOk && activeOk));
        if (!label.hidden) shown += 1;
      });
      $("#picker-empty").hidden = shown > 0;
    };
    picker.addEventListener("change", updateCount);
    updateCount();
    playerFilter.addEventListener("input", filterPlayers);
    activeFilter.addEventListener("change", filterPlayers);
    filterPlayers();
    $("#clear-picks").addEventListener("click", () => {
      $$("input:checked", picker).forEach((box) => { box.checked = false; });
      updateCount();
      filterPlayers();
    });

    const focusAddForm = () => {
      $("#add-panel").scrollIntoView({ behavior: "smooth", block: "start" });
    };
    document.addEventListener("click", (event) => {
      const fillAdventure = event.target.closest("[data-fill-adventure]");
      if (fillAdventure) {
        input.value = fillAdventure.dataset.fillAdventure;
        focusAddForm();
        $("#player-filter").focus({ preventScroll: true });
      }
      const fillPlayer = event.target.closest("[data-fill-player]");
      if (fillPlayer) {
        const box = $(`input[value="${fillPlayer.dataset.fillPlayer}"]`, picker);
        if (box) { box.checked = true; updateCount(); filterPlayers(); }
        focusAddForm();
        input.focus({ preventScroll: true });
      }
    });
    // Arriving from Plan with an adventure filled in: go straight to picking players.
    if (input.value) $("#player-filter").focus();
  }

  if ($("#list-filter")) {
    // --- list filters ---
    const listFilter = $("#list-filter");
    let mode = "all";
    const applyFilters = () => {
      const q = listFilter.value.trim().toLowerCase();
      $$(".list .row").forEach((row) => {
        const textOk = !q || row.dataset.search.includes(q);
        const modeOk = mode === "all" || row.dataset[mode] === "1";
        row.hidden = !(textOk && modeOk);
      });
    };
    listFilter.addEventListener("input", applyFilters);
    $$("#row-filters button").forEach((button) => button.addEventListener("click", () => {
      mode = button.dataset.filter;
      $$("#row-filters button").forEach((b) => b.setAttribute("aria-pressed", String(b === button)));
      applyFilters();
    }));
  }

  // --- "Played it" checkboxes ---
  const playedForm = $("#played-form");
  if (playedForm) {
    const boxes = $$('input[name="entry"]', playedForm);
    const removeButton = $("#remove-played");
    const sync = () => {
      const n = boxes.filter((box) => box.checked).length;
      removeButton.disabled = n === 0;
      removeButton.textContent = n ? `Remove ${n} checked` : "Remove checked";
      removeButton.dataset.confirm = `Remove ${n} ${n === 1 ? "entry" : "entries"} from the wishlist?`;
    };
    playedForm.addEventListener("change", sync);
    $$("[data-check-all]", playedForm).forEach((button) => button.addEventListener("click", () => {
      boxes.forEach((box) => { box.checked = button.dataset.checkAll === "true"; });
      sync();
    }));
    sync();
  }

  // Drop ?msg= from the address bar so a reload doesn't show it again.
  if (location.search.includes("msg=")) {
    const url = new URL(location.href);
    url.searchParams.delete("msg");
    url.searchParams.delete("kind");
    history.replaceState(null, "", url);
  }
})();
