// Twiggy Genie web client: plain JS, no build step.
// All server text is inserted with textContent or escaped first (restaurant data is untrusted).

const CITIES = ["Bengaluru", "Mumbai", "Delhi", "Hyderabad", "Chennai", "Pune"];
const DIETS = [["veg", "Vegetarian"], ["jain", "Jain"], ["eggetarian", "Eggetarian"], ["nonveg", "Non-veg"]];
const ALLERGENS = ["peanut", "tree_nut", "dairy", "gluten", "soy", "egg", "shellfish"];
const LIFECYCLE = ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"];

const $ = (sel) => document.querySelector(sel);
const state = {
  token: localStorage.getItem("twiggy_token"),
  sessionId: localStorage.getItem("twiggy_session"),
  busy: false,
  tracking: new Set(),
};

// ---------- helpers ----------
function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}
function md(s) { return esc(s).replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>"); }
function rupees(n) { return "₹" + Number(n || 0).toLocaleString("en-IN"); }

async function api(path, { method = "GET", body } = {}) {
  const res = await fetch(path, {
    method,
    headers: { "Content-Type": "application/json", ...(state.token ? { Authorization: `Bearer ${state.token}` } : {}) },
    body: body ? JSON.stringify(body) : undefined,
  });
  const data = await res.json().catch(() => ({}));
  if (res.status === 401 && state.token) { logout(); }
  if (!res.ok) throw new Error(data.message || data.detail?.[0]?.msg || data.detail || `HTTP ${res.status}`);
  return data;
}

// Read a Server-Sent Events response from fetch (fetch, unlike EventSource, can send the auth header).
async function readSSE(res, onEvent) {
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buf = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buf += decoder.decode(value, { stream: true });
    let i;
    while ((i = buf.indexOf("\n\n")) >= 0) {
      const chunk = buf.slice(0, i);
      buf = buf.slice(i + 2);
      if (chunk.startsWith("data: ")) onEvent(JSON.parse(chunk.slice(6)));
    }
  }
}

// ---------- forms setup ----------
function fillSelects() {
  document.querySelectorAll(".city-select").forEach((s) => (s.innerHTML = CITIES.map((c) => `<option>${c}</option>`).join("")));
  document.querySelectorAll(".diet-select").forEach((s) => (s.innerHTML = DIETS.map(([v, l]) => `<option value="${v}">${l}</option>`).join("")));
  document.querySelectorAll("fieldset.allergens").forEach((f) => {
    f.insertAdjacentHTML("beforeend", ALLERGENS.map((a) =>
      `<label><input type="checkbox" name="allergens" value="${a}"> ${a.replace("_", " ")}</label>`).join(""));
  });
}
function formData(form) {
  const fd = new FormData(form);
  const out = Object.fromEntries([...fd.entries()].filter(([k]) => k !== "allergens"));
  out.allergens = fd.getAll("allergens");
  if (out.budget) out.budget = Number(out.budget);
  return out;
}

document.querySelectorAll(".tab").forEach((t) => t.addEventListener("click", () => {
  document.querySelectorAll(".tab").forEach((x) => x.classList.toggle("active", x === t));
  ["login", "signup", "demo"].forEach((n) => $(`#form-${n}`).classList.toggle("hidden", n !== t.dataset.tab));
  $("#auth-error").textContent = "";
}));

async function authSubmit(e, path, build) {
  e.preventDefault();
  $("#auth-error").textContent = "";
  try {
    const { token } = await api(path, { method: "POST", body: build(e.target) });
    state.token = token;
    localStorage.setItem("twiggy_token", token);
    newSession();
    await enterApp();
  } catch (err) { $("#auth-error").textContent = err.message; }
}
$("#form-login").addEventListener("submit", (e) => authSubmit(e, "/api/auth/login", formData));
$("#form-signup").addEventListener("submit", (e) => authSubmit(e, "/api/auth/signup", formData));
$("#form-demo").addEventListener("submit", (e) => authSubmit(e, "/api/eval/token", formData));

function logout() {
  localStorage.removeItem("twiggy_token");
  localStorage.removeItem("twiggy_session");
  location.reload();
}
$("#logout").addEventListener("click", logout);

function newSession() { state.sessionId = null; localStorage.removeItem("twiggy_session"); }

// ---------- app ----------
async function enterApp() {
  const me = await api("/api/me");
  $("#auth").classList.add("hidden");
  $("#app").classList.remove("hidden");
  $("#who").classList.remove("hidden");
  const diet = DIETS.find(([v]) => v === me.diet)?.[1] || me.diet;
  $("#who-text").textContent = `${me.name || me.email} · ${diet} · ${me.city}` +
    (me.allergens.length ? ` · no ${me.allergens.join(", ")}` : "");
  fillProfile(me);

  const status = await api("/api/genie/status");
  if (!status.llm_configured) {
    const w = $("#llm-warning");
    w.textContent = `Genie's language model is not configured on this server (${status.provider}). ` +
      "The cart, menus and MCP server still work.";
    w.classList.remove("hidden");
  }

  renderCart(await api("/api/cart"));
  await loadOrders();
  if (state.sessionId) {
    try {
      const s = await api(`/api/genie/sessions/${state.sessionId}`);
      s.messages.forEach((m) => addMsg(m.role === "user" ? "user" : "bot", m.content));
    } catch { newSession(); }
  }
  if (!$("#messages").children.length) {
    addMsg("bot", `Hi! I'm Genie. Tell me what you feel like eating: a dish, a cuisine, a budget or how fast you need it.`);
  }
}

function fillProfile(me) {
  const f = $("#form-profile");
  f.diet.value = me.diet;
  f.budget.value = me.budget;
  f.city.value = me.city;
  f.address_line.value = me.address_line;
  f.querySelectorAll("input[name=allergens]").forEach((c) => (c.checked = me.allergens.includes(c.value)));
}
$("#form-profile").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    const me = await api("/api/me", { method: "PUT", body: formData(e.target) });
    $("#profile-saved").textContent = "Saved";
    $("#who-text").textContent = `${me.name || me.email} · ${me.diet} · ${me.city}` +
      (me.allergens.length ? ` · no ${me.allergens.join(", ")}` : "");
    renderCart(await api("/api/cart"));
  } catch (err) { $("#profile-saved").textContent = err.message; }
});

// ---------- chat rendering ----------
function addMsg(kind, text) {
  const el = document.createElement("div");
  el.className = `msg ${kind}`;
  el.innerHTML = md(text);
  $("#messages").appendChild(el);
  el.scrollIntoView({ block: "end" });
  return el;
}
function addTrace() {
  const el = document.createElement("div");
  el.className = "trace";
  $("#messages").appendChild(el);
  return el;
}
function traceCall(traceEl, ev) {
  const step = document.createElement("div");
  step.className = "step";
  step.id = `step-${ev.id}`;
  const who = ev.by === "genie" ? '<span class="by-genie">genie code →</span> ' : "";
  step.innerHTML = `${who}<strong>${esc(ev.name)}</strong> <span class="args">${esc(JSON.stringify(ev.args))}</span><div class="res">…</div>`;
  traceEl.appendChild(step);
  step.scrollIntoView({ block: "end" });
}
function traceResult(ev) {
  const step = document.getElementById(`step-${ev.id}`);
  if (!step) return;
  step.classList.add(ev.blocked ? "blocked" : ev.ok ? "ok" : "fail");
  step.querySelector(".res").textContent = (ev.blocked ? "⛔ " : ev.ok ? "✓ " : "✗ ") + ev.summary;
}

function renderCart(cart) {
  const el = $("#cart");
  if (!cart || !cart.items || !cart.items.length) { el.innerHTML = '<p class="muted">Empty</p>'; return; }
  el.innerHTML = `<div class="small muted">${esc(cart.restaurant_name || "")}${cart.eta_minutes ? ` · ~${cart.eta_minutes} min` : ""}</div>
    <table>${cart.items.map((i) => `<tr><td>${i.quantity} × ${esc(i.name)}<div class="small muted">${esc(i.dish_id)}</div></td>
      <td class="num">${rupees(i.line_total)}</td></tr>`).join("")}
      <tr class="total"><td>Subtotal</td><td class="num">${rupees(cart.subtotal)}</td></tr></table>
    ${(cart.warnings || []).map((w) => `<p class="warn">${esc(w)}</p>`).join("")}`;
}

function renderPreview(p) {
  if (!p) { $("#preview-card").classList.add("hidden"); return; }
  $("#preview").innerHTML = `<div><strong>${esc(p.restaurant_name)}</strong></div>
    <table class="cart">${p.items.map((i) => `<tr><td>${i.quantity} × ${esc(i.name)}</td><td class="num">${rupees(i.line_total)}</td></tr>`).join("")}
    <tr class="total"><td>Total</td><td class="num">${rupees(p.total)}</td></tr></table>
    <div class="small muted">ETA ~${p.eta_minutes} min · deliver to ${esc(p.deliver_to)}</div>
    ${p.over_budget ? `<p class="warn">Above your budget of ${rupees(p.budget)}</p>` : ""}
    ${p.requires_high_value_ack ? `<p class="warn">Above ₹2,000: you'll be asked to confirm twice.</p>` : ""}`;
  $("#preview-card").classList.remove("hidden");
}
$("#yes").addEventListener("click", () => send("yes"));
$("#no").addEventListener("click", () => send("not yet"));

// ---------- orders ----------
function orderHtml(o) {
  const idx = LIFECYCLE.indexOf(o.status);
  return `<div class="order" id="order-${esc(o.order_id)}">
    <div><span class="status ${esc(o.status)}">${esc(o.status.replaceAll("_", " "))}</span> · ${rupees(o.total)}</div>
    <div class="small muted">${esc(o.restaurant_name)} · ${esc(o.order_id)}</div>
    <div class="steps">${LIFECYCLE.map((_, i) => `<span class="${o.status !== "CANCELLED" && i <= idx ? "on" : ""}"></span>`).join("")}</div>
  </div>`;
}
function upsertOrder(o) {
  const existing = document.getElementById(`order-${o.order_id}`);
  if (existing) existing.outerHTML = orderHtml(o);
  else {
    const box = $("#orders");
    if (box.querySelector(".muted")) box.innerHTML = "";
    box.insertAdjacentHTML("afterbegin", orderHtml(o));
  }
}
async function loadOrders() {
  const { orders } = await api("/api/orders");
  if (orders.length) $("#orders").innerHTML = "";
  orders.slice().reverse().forEach(upsertOrder);
  orders.filter((o) => !["DELIVERED", "CANCELLED"].includes(o.status)).forEach((o) => track(o.order_id, false));
}
const STATUS_TEXT = {
  ACCEPTED: "✅ The restaurant accepted your order.",
  PREPARING: "👩‍🍳 Your food is being prepared.",
  OUT_FOR_DELIVERY: "🛵 Your order is out for delivery.",
  DELIVERED: "🎉 Delivered. Enjoy your meal!",
  CANCELLED: "Your order was cancelled.",
};
async function track(orderId, announce = true) {
  if (state.tracking.has(orderId)) return;
  state.tracking.add(orderId);
  let first = true;
  try {
    const res = await fetch(`/api/orders/${encodeURIComponent(orderId)}/events`, { headers: { Authorization: `Bearer ${state.token}` } });
    if (!res.ok) return;
    await readSSE(res, (ev) => {
      if (ev.type !== "order_status") return;
      upsertOrder(ev.order);
      if ((announce || !first) && STATUS_TEXT[ev.order.status]) addMsg("system", `${STATUS_TEXT[ev.order.status]} (${ev.order.order_id})`);
      first = false;
    });
  } finally { state.tracking.delete(orderId); }
}

// ---------- sending ----------
async function send(text) {
  text = (text || "").trim();
  if (!text || state.busy) return;
  state.busy = true;
  $("#send").disabled = true;
  $("#suggestions").classList.add("hidden");
  addMsg("user", text);
  $("#input").value = "";

  let trace = null;
  let bot = null;
  let replyText = "";
  const ensureBot = () => {
    if (!bot) { bot = addMsg("bot", ""); bot.classList.add("typing"); }
    return bot;
  };
  try {
    const res = await fetch("/api/genie/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json", Authorization: `Bearer ${state.token}` },
      body: JSON.stringify({ message: text, session_id: state.sessionId }),
    });
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      throw new Error(err.detail || err.message || `HTTP ${res.status}`);
    }
    await readSSE(res, (ev) => {
      switch (ev.type) {
        case "session":
          state.sessionId = ev.session_id;
          localStorage.setItem("twiggy_session", ev.session_id);
          break;
        case "token":
          if (!bot && !ev.text.trim()) break; // don't open an empty bubble for whitespace
          replyText += ev.text;
          ensureBot().innerHTML = md(replyText);
          bot.scrollIntoView({ block: "end" });
          break;
        case "tool_call":
          if (bot && replyText) { bot.classList.remove("typing"); bot = null; replyText = ""; }
          if (!trace) trace = addTrace();
          traceCall(trace, ev);
          break;
        case "tool_result": traceResult(ev); break;
        case "cart": renderCart(ev.cart); break;
        case "preview": renderPreview(ev.preview); break;
        case "order": renderPreview(null); upsertOrder(ev.order); track(ev.order.order_id); break;
        case "error": addMsg("system", ev.message); break;
        case "done": {
          if (!ev.pending) renderPreview(null);
          const m = ev.metrics || {};
          const meta = document.createElement("div");
          meta.className = "metrics";
          meta.textContent = `${m.tool_calls ?? 0} tool calls · ${m.llm_calls ?? 0} LLM calls · ${((m.latency_ms || 0) / 1000).toFixed(1)}s` +
            (m.cost_usd ? ` · $${m.cost_usd.toFixed(5)}` : "");
          $("#messages").appendChild(meta);
          break;
        }
      }
    });
    if (bot) { bot.classList.remove("typing"); speak(replyText); }
  } catch (err) {
    addMsg("system", `Something went wrong: ${err.message}`);
  } finally {
    state.busy = false;
    $("#send").disabled = false;
    $("#input").focus();
  }
}
$("#composer").addEventListener("submit", (e) => { e.preventDefault(); send($("#input").value); });
$("#suggestions").addEventListener("click", (e) => { if (e.target.tagName === "BUTTON") send(e.target.textContent); });

// ---------- voice (bonus): browser speech recognition and synthesis ----------
const Recognition = window.SpeechRecognition || window.webkitSpeechRecognition;
if (!Recognition) $("#mic").classList.add("hidden");
$("#mic").addEventListener("click", () => {
  const rec = new Recognition();
  rec.lang = "en-IN";
  rec.interimResults = false;
  $("#mic").classList.add("listening");
  rec.onresult = (e) => send(e.results[0][0].transcript);
  rec.onend = () => $("#mic").classList.remove("listening");
  rec.start();
});
function speak(text) {
  if (!$("#speak").checked || !window.speechSynthesis) return;
  const u = new SpeechSynthesisUtterance(text.replace(/\*\*/g, ""));
  u.lang = "en-IN";
  speechSynthesis.cancel();
  speechSynthesis.speak(u);
}

// ---------- boot ----------
fillSelects();
if (state.token) enterApp().catch(() => logout());
