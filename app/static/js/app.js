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
  if (typeof Sortable === "undefined") return;

  document.querySelectorAll("[data-sortable-url]").forEach((listEl) => {
    if (listEl._sortableInitialized) return;
    listEl._sortableInitialized = true;

    const url = listEl.getAttribute("data-sortable-url");
    const mode = listEl.getAttribute("data-sortable-mode") || "ids"; // 'ids' ou 'keys'

    new Sortable(listEl, {
      handle: ".drag-handle",
      animation: 180,
      ghostClass: "sortable-ghost",
      dragClass: "sortable-drag",
      delay: 60,
      delayOnTouchOnly: true,
      touchStartThreshold: 4,
      onEnd: async function () {
        const items = Array.from(listEl.querySelectorAll("[data-sort-item]"));
        const values = items.map((el) => el.getAttribute("data-sort-item"));

        const payload =
          mode === "keys"
            ? { ordered_keys: values }
            : { ordered_ids: values.map((v) => parseInt(v, 10)) };

        try {
          const resp = await fetch(url, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(payload),
          });
          if (resp.ok) {
            showToast("Ordem salva automaticamente!", "info");
          } else {
            showToast("Erro ao salvar a nova ordem.", "error");
          }
        } catch (err) {
          console.error(err);
          showToast("Falha de conexão ao salvar ordem.", "error");
        }
      },
    });
  });
}

document.addEventListener("DOMContentLoaded", () => {
  initSortableLists();
});

document.addEventListener("htmx:afterSwap", () => {
  initSortableLists();
});
