document.querySelectorAll("form[method=post]").forEach(form => {
  form.addEventListener("submit", () => {
    const button = form.querySelector("button[type=submit]");
    button.disabled = true;
    button.classList.add("opacity-70");
    button.textContent = button.dataset.pending;
  });
});
window.addEventListener("pageshow", () => {
  document.querySelectorAll("button[data-label]").forEach(button => {
    button.disabled = false;
    button.classList.remove("opacity-70");
    button.textContent = button.dataset.label;
  });
});
const categorySets = document.querySelectorAll("[data-kind-options]");
document.querySelectorAll("input[name=kind]").forEach(input => {
  input.addEventListener("change", () => {
    categorySets.forEach(select => {
      const active = select.dataset.kindOptions === input.value;
      select.disabled = !active;
      select.hidden = !active;
    });
  });
});

const keyboardField = 'textarea, input:not([type]), input[type="text"], input[type="number"]';
const amountField = document.querySelector("[data-focus-amount]");
if (amountField && window.BalanceKeyboard) {
  amountField.focus({preventScroll: true});
  if (document.activeElement === amountField) window.BalanceKeyboard.show();
}

let outsideTap;
document.addEventListener("pointerdown", event => {
  outsideTap = undefined;
  const field = document.activeElement;
  if (!event.isPrimary || event.button !== 0 || !field?.matches(keyboardField)) return;
  if (event.target.closest("input, textarea, select, label")) return;
  outsideTap = {field, x: event.clientX, y: event.clientY};
}, true);

document.addEventListener("pointercancel", () => { outsideTap = undefined; }, true);
document.addEventListener("click", event => {
  const tap = outsideTap;
  outsideTap = undefined;
  if (!tap || event.detail === 0 || event.target.closest("input, textarea, select, label")) return;
  if (Math.hypot(event.clientX - tap.x, event.clientY - tap.y) > 10) return;
  tap.field.blur();
  window.BalanceKeyboard?.hide();
}, true);

const wishlist = document.querySelector("[data-wishlist]");
if (wishlist) {
  const choices = [...wishlist.querySelectorAll("[data-wishlist-amount]")];
  const total = wishlist.querySelector("[data-wishlist-total]");
  const after = wishlist.querySelector("[data-wishlist-after]");
  const shortage = wishlist.querySelector("[data-wishlist-shortage]");
  const calendar = wishlist.querySelector("[data-wishlist-calendar]");
  const calendarChoices = calendar.querySelector('[name="choices"]');
  const free = Number(wishlist.dataset.free);
  const days = Number(wishlist.dataset.days);
  const rubles = new Intl.NumberFormat("ru-RU", {
    minimumFractionDigits: 0,
    maximumFractionDigits: 0,
  });
  const money = cents => {
    const fraction = String(cents % 100).padStart(2, "0");
    return rubles.format(Math.floor(cents / 100)) + (fraction === "00" ? "" : `,${fraction}`) + " ₽";
  };
  const selectionKey = "balance-wishlist-selection";
  const update = () => {
    const selected = choices.filter(choice => choice.checked);
    const ids = selected.map(choice => choice.value).join(",");
    calendar.hidden = !ids;
    calendarChoices.value = ids;
    const cost = selected.reduce((sum, choice) => sum + Number(choice.dataset.wishlistAmount), 0);
    total.textContent = money(cost);
    if (days > 0) {
      const remaining = free - cost;
      after.textContent = money(Math.floor(Math.max(0, remaining) / days));
      shortage.hidden = remaining >= 0;
      shortage.textContent = remaining < 0 ? `Не хватает ${money(-remaining)}.` : "";
    }
    try {
      sessionStorage.setItem(selectionKey, ids);
    } catch {
      // The calculation still works when storage is disabled.
    }
  };
  let savedSelection = "";
  try {
    savedSelection = sessionStorage.getItem(selectionKey) || "";
  } catch {
    // Keep an empty selection when storage is disabled.
  }
  const selectedIds = new Set(savedSelection.split(","));
  choices.forEach(choice => {
    choice.checked = selectedIds.has(choice.value);
    choice.addEventListener("change", update);
  });
  update();
}

if ("serviceWorker" in navigator) {
  navigator.serviceWorker.register("/sw.js").catch(() => {});
}
