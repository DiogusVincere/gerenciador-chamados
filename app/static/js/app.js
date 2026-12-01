/**
 * app.js — Funções globais de UI, Toast Notifications e SortableJS (PC + Toque Mobile)
 */

function showToast(message, type = "success") {
  const container = document.getElementById("toast-container");
  if (!container) return;

  const el = document.createElement("div");
  const bg =
    type === "error"
      ? "bg-rose-600 text-white"
      : type === "info"
      ? "bg-blue-600 text-white"
      : "bg-emerald-600 text-white";

  el.className = `${bg} px-4 py-3 rounded-xl shadow-lg text-sm font-medium flex items-center justify-between gap-3 transition-all duration-300`;
  el.innerHTML = `
    <span>${message}</span>
    <button onclick="this.parentElement.remove()" class="opacity-80 hover:opacity-100 font-bold text-base leading-none">&times;</button>
  `;
  container.appendChild(el);
  setTimeout(() => {
    if (el && el.parentElement) el.remove();
  }, 4000);
}

/**
 * Inicializa todas as listas que possuem [data-sortable-url]
 * Funciona tanto com mouse no PC quanto com o toque do dedo no celular.
 */
function initSortableLists() {
  document.querySelectorAll("[data-sortable-url]").forEach((listEl) => {
    if (listEl._sortableInitialized) return;
    listEl._sortableInitialized = true;
    const items = () => [...listEl.children].filter((item) => item.hasAttribute("data-sort-item"));
    let queue = Promise.resolve();

    function updateButtons() {
      const rows = items();
      rows.forEach((row, index) => {
        const up = row.querySelector("[data-sort-move=up]");
        const down = row.querySelector("[data-sort-move=down]");
        if (up) up.disabled = index === 0;
        if (down) down.disabled = index === rows.length - 1;
      });
    }

    function saveOrder() {
      updateButtons();
      const values = items().map((item) => item.dataset.sortItem);
      const payload = listEl.dataset.sortableMode === "keys"
        ? { ordered_keys: values }
        : { ordered_ids: values.map(Number) };
      queue = queue.then(async () => {
        try {
          const response = await fetch(listEl.dataset.sortableUrl, {
            method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload),
          });
          if (!response.ok) throw new Error("order");
          showToast("Ordem salva.", "info");
        } catch {
          showToast("A ordem não foi salva. Atualize a página e tente novamente.", "error");
        }
      });
    }

    if (typeof Sortable !== "undefined") {
      new Sortable(listEl, {
        handle: ".drag-handle", draggable: "[data-sort-item]", animation: 180,
        ghostClass: "sortable-ghost", dragClass: "sortable-drag",
        delay: 60, delayOnTouchOnly: true, touchStartThreshold: 4,
        onEnd: (event) => { if (event.oldIndex !== event.newIndex) saveOrder(); },
      });
    }

    listEl.addEventListener("click", (event) => {
      const button = event.target.closest("[data-sort-move]");
      if (!button || button.closest("[data-sortable-url]") !== listEl) return;
      const row = button.closest("[data-sort-item]");
      const rows = items();
      const index = rows.indexOf(row);
      const up = button.dataset.sortMove === "up";
      const neighbor = rows[index + (up ? -1 : 1)];
      if (!neighbor) return;
      if (up) neighbor.before(row);
      else neighbor.after(row);
      saveOrder();
      if (button.disabled) row.querySelector(up ? "[data-sort-move=down]" : "[data-sort-move=up]")?.focus();
      else button.focus();
    });
    updateButtons();
  });
}

function initTicketQuickRegistration() {
  const dialog = document.getElementById("quick-registration");
  if (!dialog) return;

  const frame = dialog.querySelector("iframe");
  const tabs = [...dialog.querySelectorAll("[data-quick-tab]")];
  const feedback = document.querySelector("[data-quick-status]");
  const contactForm = document.querySelector("[data-quick-contacts]");
  let feedbackTimer;
  let targetId;

  function showFeedback(message) {
    clearTimeout(feedbackTimer);
    feedback.textContent = message;
    feedbackTimer = setTimeout(() => { feedback.textContent = ""; }, 6000);
  }

  function openTab(tab) {
    tabs.forEach((item) => item.setAttribute("aria-pressed", String(item === tab)));
    if (frame.getAttribute("src") !== tab.dataset.quickTab) frame.src = tab.dataset.quickTab;
  }

  function setOption(select, value, label, selectValue = true) {
    let option = [...select.options].find((item) => item.value === String(value));
    if (!option) {
      option = new Option(label, value);
      select.add(option);
    }
    if (selectValue) select.value = String(value);
    return option;
  }

  tabs.forEach((tab) => tab.addEventListener("click", () => openTab(tab)));
  document.addEventListener("click", (event) => {
    const button = event.target.closest("[data-quick-open]");
    if (button) {
      targetId = button.dataset.quickTarget;
      openTab(tabs.find((tab) => tab.dataset.quickTab === button.dataset.quickOpen) || tabs[0]);
      dialog.showModal();
    }
    if (event.target.closest("[data-open-ticket-items]")) {
      const picker = document.getElementById("ticket-add-item");
      if (picker) picker.open = true;
    }
  });
  dialog.addEventListener("close", () => frame.removeAttribute("src"));

  window.addEventListener("message", (event) => {
    if (!dialog.open || event.origin !== window.location.origin || event.source !== frame.contentWindow) return;
    const { channel, result } = event.data || {};
    if (channel !== "ticket-quick-registration" || !result) return;

    if (result.kind === "user") {
      document.querySelectorAll("select[data-quick-user]").forEach((select) => {
        const kind = select.dataset.quickUser;
        setOption(select, kind === "holder" ? result.holder : result.registration, result.holder,
                  targetId ? select.id === targetId : kind === "registration" || (kind === "holder" && !select.value));
      });
      const itemTemplate = document.querySelector("template[data-opening-items]");
      const itemSelect = itemTemplate?.content.querySelector("[data-quick-user=item-registration]");
      if (itemSelect) setOption(itemSelect, result.registration, result.holder, false);
      if (targetId) {
        document.getElementById(targetId)?.dispatchEvent(new Event("change", { bubbles: true }));
        showFeedback("Pessoa cadastrada e escolhida.");
      } else {
        const phaseUser = document.querySelector("[data-quick-phase-user]:not(:disabled)");
        if (phaseUser && !phaseUser.value) phaseUser.value = result.holder;
        if (result.hierarchy_id) {
          const label = [result.cr_code, result.cr_name].filter(Boolean).join(" - ");
          document.querySelectorAll("[data-quick-phase-cr]:not(:disabled)").forEach((select) => {
            setOption(select, result.hierarchy_id, label, !select.value);
          });
        }
        showFeedback("Usuário cadastrado.");
      }
    } else if (result.kind === "line") {
      document.querySelectorAll("[data-item-line]").forEach((select) => {
        setOption(select, result.number, result.number, select.id === targetId);
      });
      if (targetId) {
        document.getElementById(targetId)?.dispatchEvent(new Event("change", { bubbles: true }));
        showFeedback("Linha cadastrada e escolhida.");
      } else {
        document.querySelectorAll("[data-quick-line]").forEach((select) => setOption(select, result.number, result.number));
        const phaseLine = document.querySelector("[data-quick-phase-line]:not(:disabled)");
        if (phaseLine && !phaseLine.value) phaseLine.value = result.number;
        if (contactForm) contactForm.closest("details").open = true;
        showFeedback(contactForm ? "Linha cadastrada. Salve os dados do atendimento para vinculá-la." : "Linha cadastrada e selecionada.");
      }
    } else if (result.kind === "asset") {
      const search = document.getElementById("stock-search");
      if (search) {
        // Mostra o item recém-cadastrado na busca, pronto para "+ Adicionar"
        search.value = (result.label || "").split(" · ")[1] || "";
        search.dispatchEvent(new Event("search", { bubbles: true }));
        showFeedback("Item cadastrado. Clique em + Adicionar.");
      } else {
        showFeedback("Item cadastrado no estoque.");
      }
    } else {
      return;
    }

    dialog.close();
  });

  contactForm?.addEventListener("submit", async (event) => {
    event.preventDefault();
    const submit = contactForm.querySelector("button");
    submit.disabled = true;
    try {
      const response = await fetch(contactForm.action, { method: "POST", body: new FormData(contactForm) });
      const result = await response.json();
      if (!response.ok) {
        showFeedback(result.error || "Falha ao salvar os dados do atendimento.");
        return;
      }
      document.querySelector("[data-quick-line-summary]").textContent = result.line || "Sem linha";
      if (result.user !== null) {
        document.querySelector("[data-quick-user-summary]").textContent = result.user || "Em aberto";
      }
      if (result.cr) {
        document.querySelector("[data-quick-cr-summary]").textContent = result.cr;
        document.querySelectorAll("[data-quick-phase-cr]:not(:disabled)").forEach((select) => {
          setOption(select, result.cr_id, result.cr, !select.value);
        });
      }
      const phaseLine = document.querySelector("[data-quick-phase-line]");
      if (phaseLine && !phaseLine.value && result.line) phaseLine.value = result.line;
      if (result.followup) updateTicketFollowup(result.followup);
      showFeedback(result.message);
    } catch (error) {
      showFeedback("Falha ao salvar os dados do atendimento.");
    } finally {
      submit.disabled = false;
    }
  });
}

/* Resumo do chamado: guarda os valores antes de atualizar e destaca o que mudou. */
function snapshotSummary() {
  const values = {};
  document.querySelectorAll("#ticket-followup [data-k]").forEach((el) => { values[el.dataset.k] = el.textContent.trim(); });
  return values;
}

function flashSummaryChanges(before) {
  if (!before) return;
  document.querySelectorAll("#ticket-followup [data-k]").forEach((el) => {
    if (before[el.dataset.k] === el.textContent.trim()) return;
    el.classList.remove("resumo-flash");
    void el.offsetWidth;
    el.classList.add("resumo-flash");
  });
}

function updateTicketFollowup(html) {
  const panel = document.getElementById("ticket-followup");
  const updated = new DOMParser().parseFromString(html, "text/html").getElementById("ticket-followup");
  if (!panel || !updated) return;
  const before = snapshotSummary();
  panel.replaceWith(updated);
  flashSummaryChanges(before);
}

let summaryBeforeRequest;
document.addEventListener("htmx:beforeRequest", () => { summaryBeforeRequest = snapshotSummary(); });
document.addEventListener("htmx:afterSettle", () => { flashSummaryChanges(summaryBeforeRequest); summaryBeforeRequest = undefined; });

document.addEventListener("click", async (event) => {
  const button = event.target.closest("[data-copy-summary]");
  if (!button) return;
  const text = button.closest("#ticket-followup").querySelector("[data-summary-text]").value
    .replace(/\n{3,}/g, "\n\n").trim();
  try {
    await navigator.clipboard.writeText(text);
  } catch {
    // Pela rede local (http) o navegador bloqueia a área de transferência; usa o método antigo.
    const area = Object.assign(document.createElement("textarea"), { value: text });
    document.body.appendChild(area);
    area.select();
    document.execCommand("copy");
    area.remove();
  }
  showToast("Resumo copiado! Cole no sistema da empresa.");
});

function initTicketChecklist() {
  const form = document.querySelector("[data-checklist-url]");
  const status = form && document.querySelector("[data-checklist-status]");
  if (!status) return;

  const tasks = [...form.querySelectorAll("[name=checked_tasks]")];
  let queue = Promise.resolve();
  let pending = 0;
  let failed = false;
  let timer;
  let submitted = false;
  let touched = false;

  function updateStatus() {
    const checked = tasks.filter((task) => task.checked).length;
    status.textContent = pending || timer ? "Salvando…" : failed
      ? "⚠ Não salvou. Confira a conexão."
      : touched ? "✓ Salvo automaticamente" : "";
    status.classList.toggle("text-rose-700", failed && !pending && !timer);
  }

  function enqueue(run) {
    touched = true;
    failed = false;
    pending += 1;
    updateStatus();
    queue = queue.then(async () => {
      try {
        await run();
      } catch {
        failed = true;
      } finally {
        pending -= 1;
        updateStatus();
      }
    });
  }

  function draftBody() {
    const body = new URLSearchParams({ action_mode: "save_inline" });
    for (const [name, value] of new FormData(form)) {
      if (name.startsWith("field__") || name === "phase_notes" || name === "boolean_field") body.append(name, value);
    }
    return body;
  }

  function scheduleFollowup() {
    clearTimeout(timer);
    timer = setTimeout(() => {
      timer = undefined;
      const body = draftBody();
      enqueue(async () => {
        const response = await fetch(form.action, { method: "POST", body });
        if (!response.ok) throw new Error("draft");
        updateTicketFollowup(await response.text());
      });
    }, 450);
    updateStatus();
  }

  form.addEventListener("change", (event) => {
    const task = event.target;
    if (task.name !== "checked_tasks") return;
    const body = new URLSearchParams({ task_id: task.value, done: task.checked ? "1" : "0" });
    enqueue(async () => {
      const response = await fetch(form.dataset.checklistUrl, { method: "POST", body });
      if (!response.ok) throw new Error("task");
    });
    scheduleFollowup();
  });
  form.addEventListener("input", (event) => {
    if (event.target.name?.startsWith("field__") || event.target.name === "phase_notes") scheduleFollowup();
  });
  form.addEventListener("submit", () => {
    submitted = true;
    clearTimeout(timer);
  });
  window.addEventListener("pagehide", () => {
    if (timer && !submitted) fetch(form.action, { method: "POST", body: draftBody(), keepalive: true }).catch(() => {});
  });
  updateStatus();
}

/* Rastreio: copia o código antes de abrir o site dos Correios. */
document.addEventListener("click", (event) => {
  const link = event.target.closest("[data-copy-code]");
  if (!link) return;
  navigator.clipboard?.writeText(link.dataset.copyCode).catch(() => {});
  showToast(link.dataset.copyMsg || "Código copiado. Cole no site dos Correios.", "info");
});

/* Campo "pessoa": mostra os dados cadastrais de quem foi escolhido. */
function renderPersonCards() {
  document.querySelectorAll("select[data-person-field]").forEach((select) => {
    const card = select.closest("div").parentElement.querySelector("[data-person-card]");
    const option = select.selectedOptions[0];
    if (!card) return;
    card.innerHTML = "";
    if (!option?.value) return;
    const locked = select.disabled || Boolean(select.closest("fieldset")?.disabled);
    const box = document.createElement("div");
    box.className = "grid gap-3 rounded-xl bg-slate-50 p-4 text-sm ring-1 ring-slate-200 sm:grid-cols-3";
    const fixed = [["Nome", option.dataset.name], ["Matrícula", option.value], ["CR", option.dataset.cr]];
    fixed.forEach(([label, value]) => {
      const cell = document.createElement("div");
      cell.innerHTML = `<p class="text-xs font-semibold text-slate-500"></p><p class="font-semibold text-slate-900"></p>`;
      cell.children[0].textContent = label;
      cell.children[1].textContent = value || "falta preencher";
      if (!value) cell.children[1].className = "font-semibold text-amber-700";
      box.appendChild(cell);
    });
    const editable = [["role", "Cargo", "Ex.: Gerente de unidade"], ["email", "E-mail", "nome@empresa.com.br"],
                      ["address", "Endereço de entrega", "Rua, nº, bairro, cidade - UF, CEP"]];
    editable.forEach(([key, label, hint]) => {
      const cell = document.createElement("label");
      cell.className = key === "address" ? "sm:col-span-3" : key === "email" ? "sm:col-span-2" : "";
      cell.innerHTML = `<span class="text-xs font-semibold text-slate-500"></span>
        <input class="mt-1 block w-full rounded-lg border bg-white px-2.5 py-2 text-sm focus:border-blue-500 focus:outline-none" />`;
      cell.children[0].textContent = label + (option.dataset[key] ? "" : " · falta preencher");
      if (!option.dataset[key]) cell.children[0].className = "text-xs font-semibold text-amber-700";
      const input = cell.querySelector("input");
      input.value = option.dataset[key] || "";
      input.placeholder = hint;
      input.disabled = locked;
      input.className += option.dataset[key] ? " border-slate-300" : " border-amber-300";
      input.dataset.personSave = key;
      box.appendChild(cell);
    });
    card.appendChild(box);
  });
}

/* Salva cargo, e-mail ou endereço da pessoa direto no chamado. */
document.addEventListener("change", async (event) => {
  const input = event.target.closest("[data-person-save]");
  if (!input) return;
  const select = input.closest("div").parentElement.querySelector("select[data-person-field]")
    || document.querySelector("select[data-person-field]");
  const option = select.selectedOptions[0];
  const body = new URLSearchParams({ registration: option.value, [input.dataset.personSave]: input.value.trim() });
  const response = await fetch(select.dataset.personUrl, { method: "POST", body });
  const result = await response.json().catch(() => ({}));
  if (!response.ok) {
    showToast(result.error || "Não foi possível salvar.", "error");
    return;
  }
  option.dataset[input.dataset.personSave] = input.value.trim();
  if (result.followup) updateTicketFollowup(result.followup);
  renderPersonCards();
  showToast("Cadastro da pessoa atualizado.");
});

document.addEventListener("change", (event) => {
  if (event.target.matches("select[data-person-field]")) renderPersonCards();
  if (event.target.name === "checked_tasks") {
    const counter = document.querySelector("[data-tasks-done]");
    const required = [...document.querySelectorAll("[name=checked_tasks][data-required]")];
    if (counter) counter.textContent = required.filter((task) => task.checked).length;
  }
});

document.addEventListener("DOMContentLoaded", () => {
  renderPersonCards();
  initSortableLists();
  initTicketQuickRegistration();
  initTicketChecklist();
});

document.addEventListener("htmx:afterSwap", () => {
  initSortableLists();
  const stock = document.getElementById("stock-choice");
  if (stock) {
    const types = stock.dataset.acceptedTypes.split(",").filter(Boolean);
    window.dispatchEvent(new CustomEvent("opening-stock-updated", { detail: types }));
  }
});

/* Planilha na tela (entrada no estoque e pessoas em lote).
   - Leitor de código: o Enter pula para a mesma coluna da próxima linha (cria a linha se precisar).
   - Colar do Excel: linhas e colunas são distribuídas a partir da célula onde colou.
   - Repetidos na 1ª coluna-chave ficam em vermelho. */
window.gridTable = function gridTable({ columns, rows, single = false, key = null }) {
  const blank = () => Object.fromEntries(columns.map((c) => [c, ""]));
  const keyCol = key || columns.find((c) => /imei_1|iccid|imei_serial|registration|tag_code/.test(c)) || columns[0];
  return {
    rows: (rows && rows.length ? rows : [{}]).map((row) => ({ ...blank(), ...row })),
    get filled() { return this.rows.filter((row) => columns.some((c) => String(row[c] || "").trim())).length; },
    get duplicates() {
      const seen = this.rows.map((row) => String(row[keyCol] || "").trim()).filter(Boolean);
      return seen.length !== new Set(seen).size;
    },
    isDuplicate(col, value) {
      const v = String(value || "").trim();
      return col === keyCol && v !== "" && this.rows.filter((row) => String(row[col] || "").trim() === v).length > 1;
    },
    add() { if (!single) this.rows.push(blank()); },
    remove(index) {
      this.rows.splice(index, 1);
      if (!this.rows.length) this.rows.push(blank());
    },
    focus(r, c) {
      this.$nextTick(() => {
        const input = this.$root.querySelectorAll("tbody tr")[r]?.querySelectorAll("input")[c];
        input?.focus();
      });
    },
    next(r, c) {
      if (single) return;
      if (r === this.rows.length - 1) this.rows.push(blank());
      this.focus(r + 1, c);
    },
    paste(event, r, c) {
      const text = (event.clipboardData || window.clipboardData).getData("text");
      if (!/[\t\n]/.test(text.trim())) return; // um valor só: colagem normal
      event.preventDefault();
      const lines = text.replace(/\r/g, "").split("\n").filter((line) => line.trim() !== "");
      lines.forEach((line, i) => {
        if (single && i > 0) return;
        if (!this.rows[r + i]) this.rows.push(blank());
        line.split("\t").forEach((cell, j) => {
          const col = columns[c + j];
          if (col) this.rows[r + i][col] = cell.trim();
        });
      });
      showToast(`${lines.length} linha(s) coladas.`, "info");
    },
  };
};

/* Tecla "/" em qualquer tela: vai para a busca geral. */
document.addEventListener("keydown", (event) => {
  if (event.key !== "/" || event.ctrlKey || event.metaKey) return;
  const tag = (event.target.tagName || "").toLowerCase();
  if (["input", "textarea", "select"].includes(tag) || event.target.isContentEditable) return;
  const box = document.getElementById("busca-geral");
  event.preventDefault();
  if (box && box.offsetParent) box.focus();
  else window.location.href = "/buscar";
});
