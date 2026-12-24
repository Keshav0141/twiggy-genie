// Group order page, /g/<code>. Friends join with a name and get a key kept in this browser; the host
// is recognised by their normal login. The server decides who may do what; this page only shows it.

const code = decodeURIComponent(location.pathname.split("/")[2] || "");
const KEY = `twiggy_group_${code}`;
const POLL_MS = 4000;
const STATUS = {
  PLACED: "Order placed", ACCEPTED: "The restaurant accepted the order", PREPARING: "The food is being prepared",
  OUT_FOR_DELIVERY: "Out for delivery", DELIVERED: "Delivered. Enjoy your meal!", CANCELLED: "The order was cancelled",
};
let group = null, dishes = [], preview = null, saving = false;

async function api(path = "", method = "GET", body) {
  const token = localStorage.getItem("twiggy_token"), key = localStorage.getItem(KEY);
  const res = await fetch(`/api/groups/${encodeURIComponent(code)}${path}`, {
    method,
    headers: {
      "Content-Type": "application/json",
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
      ...(key ? { "X-Group-Key": key } : {}),
    },
    body: body ? JSON.stringify(body) : undefined,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw Object.assign(new Error(data.message || data.detail?.[0]?.msg || data.detail || `HTTP ${res.status}`), { status: res.status });
  return data;
}
const showError = (err) => { $("#error").textContent = err ? err.message : ""; };
const show = (sel, on) => $(sel).classList.toggle("hidden", !on);

// ---------- rendering ----------
function render() {
  const open = group.status === "open";
  $("#title").textContent = group.you_are_host ? `Your group order from ${group.restaurant_name}`
    : `${group.host_name}'s group order from ${group.restaurant_name}`;
  $("#subtitle").textContent = {
    open: group.you_are_host ? "Send the link to your friends. When everyone has picked, review and place the order."
      : `Pick what you want. ${group.host_name} places the order for everyone.`,
    placed: STATUS[group.order_status] || "Order placed",
    cancelled: "This group order was cancelled.",
    expired: "This group order has expired.",
  }[group.status];
  show("#share", open && group.joined);
  show("#join-card", open && !group.joined);
  show("#menu-card", open && group.joined);
  show("#people-card", true);
  show("#host-card", open && group.you_are_host);
  renderPeople();
  renderMenu();
}

function renderPeople() {
  $("#people").innerHTML = group.members.map((m) => `<div class="person">
      <div class="person-head"><strong>${esc(m.name)}</strong>${m.is_host ? ' <span class="chip">host</span>' : ""}${m.is_you ? ' <span class="chip">you</span>' : ""}
        <span class="num">${rupees(m.subtotal)}</span></div>
      ${m.items.length ? m.items.map((i) => `<div class="small">${i.quantity} × ${esc(i.name)}</div>`).join("")
        : '<div class="small muted">Nothing yet</div>'}
    </div>`).join("") + `<div class="person person-head total"><span>Total</span><span class="num">${rupees(group.total)}</span></div>`;
}

const myQty = (id) => group.members.find((m) => m.is_you)?.items.find((i) => i.dish_id === id)?.quantity || 0;

function renderMenu() {
  const q = $("#filter").value.trim().toLowerCase();
  const list = dishes.filter((d) => d.name.toLowerCase().includes(q));
  $("#menu").innerHTML = list.map((d) => {
    const n = myQty(d.id);
    return `<div class="dish"><div><div>${esc(d.name)}</div>
        <div class="small muted">${rupees(d.price)} · ${esc(d.veg_type)} · spice ${d.spice_level}/5${d.allergens.length ? ` · contains ${esc(d.allergens.join(", ").replaceAll("_", " "))}` : ""}</div></div>
      <div class="qty">${n ? `<button data-id="${esc(d.id)}" data-n="${n - 1}" aria-label="One less ${esc(d.name)}">−</button><span>${n}</span>` : ""}
        <button data-id="${esc(d.id)}" data-n="${n + 1}" aria-label="Add ${esc(d.name)}">${n ? "+" : "Add"}</button></div></div>`;
  }).join("") || '<p class="muted">No dish matches.</p>';
}

function renderReview() {
  $("#review-btn").textContent = !preview ? "Review order"
    : preview.secondAsk ? `Yes, I'm sure: ${rupees(preview.total)}` : `Yes, place order · ${rupees(preview.total)}`;
  $("#review").innerHTML = !preview ? '<p class="muted small">You pay for everyone. Nothing is ordered until you confirm.</p>'
    : `<table class="cart">${preview.items.map((i) => `<tr><td>${i.quantity} × ${esc(i.name)}</td><td class="num">${rupees(i.line_total)}</td></tr>`).join("")}
      <tr class="total"><td>Total</td><td class="num">${rupees(preview.total)}</td></tr></table>
      <div class="small muted">ETA ~${preview.eta_minutes} min · deliver to ${esc(preview.deliver_to)}</div>
      ${preview.over_budget ? `<p class="warn">Above your budget of ${rupees(preview.budget)}. Confirming means you're OK with that.</p>` : ""}
      ${preview.requires_high_value_ack ? `<p class="warn">${preview.secondAsk ? `Please confirm once more: this order is ${rupees(preview.total)}.` : "Above ₹2,000: you'll be asked to confirm twice."}</p>` : ""}`;
}

// ---------- data ----------
function setGroup(next) {
  // A preview is only good for the picks it showed. The server refuses a stale one as well.
  if (preview && JSON.stringify(next.members) !== JSON.stringify(group.members)) {
    preview = null;
    renderReview();
    if (next.status === "open") showError(new Error("Someone changed their picks. Please review the order again."));
  }
  const changed = JSON.stringify(next) !== JSON.stringify(group);
  group = next;
  if (changed) render(); // leave the page alone otherwise, so a poll never steals focus or a click
}
async function loadMenu() {
  const m = await api("/menu");
  dishes = m.dishes;
  $("#hidden-note").textContent = m.hidden_count ? `${m.hidden_count} dishes hidden because of your diet or allergies.` : "";
  renderMenu();
}
async function poll() {
  const done = group && (["cancelled", "expired"].includes(group.status) || ["DELIVERED", "CANCELLED"].includes(group.order_status));
  if (done) return;
  if (!document.hidden && !saving) {
    try {
      const next = await api();
      if (!saving) setGroup(next); // a save that started meanwhile has newer data
    } catch { /* offline for a moment: try again next time */ }
  }
  setTimeout(poll, POLL_MS);
}

// ---------- actions ----------
$("#form-join").addEventListener("submit", async (e) => {
  e.preventDefault();
  showError(null);
  const fd = new FormData(e.target);
  try {
    const out = await api("/members", "POST", { name: fd.get("name"), diet: fd.get("diet"), allergens: fd.getAll("allergens") });
    localStorage.setItem(KEY, out.member_key);
    setGroup(out.group);
    await loadMenu();
  } catch (err) { showError(err); }
});
$("#menu").addEventListener("click", async (e) => {
  const b = e.target.closest("button");
  if (!b || saving) return;
  saving = true;
  showError(null);
  try { setGroup(await api(`/items/${encodeURIComponent(b.dataset.id)}`, "PUT", { quantity: Number(b.dataset.n) })); }
  catch (err) { showError(err); }
  finally { saving = false; }
});
$("#filter").addEventListener("input", renderMenu);
$("#copy").addEventListener("click", async () => {
  try { await navigator.clipboard.writeText($("#link").value); $("#copy").textContent = "Copied"; }
  catch { $("#link").select(); $("#copy").textContent = "Press Ctrl+C"; }
  setTimeout(() => ($("#copy").textContent = "Copy link"), 2000);
});
$("#review-btn").addEventListener("click", async () => {
  showError(null);
  $("#review-btn").disabled = true;
  try {
    if (!preview) preview = await api("/preview", "POST");
    else if (preview.requires_high_value_ack && !preview.secondAsk) preview.secondAsk = true;
    else {
      await api("/orders", "POST", {
        confirmation_id: preview.confirmation_id, high_value_ack: !!preview.secondAsk, budget_ack: preview.over_budget,
      });
      preview = null;
      setGroup(await api());
    }
  } catch (err) { preview = null; showError(err); }
  finally {
    renderReview();
    // The same button reviews, confirms and confirms again, so a double-click must not skip a step.
    setTimeout(() => ($("#review-btn").disabled = false), 800);
  }
});
// Two clicks, since everyone's picks are lost.
$("#cancel-btn").addEventListener("click", async (e) => {
  if (!e.target.dataset.sure) {
    e.target.dataset.sure = "1";
    e.target.textContent = "Really cancel for everyone?";
    return;
  }
  try { setGroup(await api("", "DELETE")); } catch (err) { showError(err); }
});

// ---------- boot ----------
(async () => {
  fillSelects();
  $("#link").value = location.href.split(/[?#]/)[0];
  try {
    group = await api();
    render();
    renderReview();
    if (group.joined && group.status === "open") await loadMenu();
    poll();
  } catch (err) {
    $("#title").textContent = err.status === 404 ? "This group order link is not valid" : "Couldn't load the group order";
    $("#subtitle").textContent = err.status === 404 ? "Ask your friend to send the link again." : err.message;
  }
})();
