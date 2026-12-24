// Shared by the chat page (app.js) and the group order page (group.js).

const CITIES = ["Bengaluru", "Mumbai", "Delhi", "Hyderabad", "Chennai", "Pune"];
const DIETS = [["veg", "Vegetarian"], ["jain", "Jain"], ["eggetarian", "Eggetarian"], ["nonveg", "Non-veg"]];
const ALLERGENS = ["peanut", "tree_nut", "dairy", "gluten", "soy", "egg", "shellfish"];
const $ = (sel) => document.querySelector(sel);

function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

function rupees(n) { return "₹" + Number(n || 0).toLocaleString("en-IN"); }

function fillSelects() {
  document.querySelectorAll(".city-select").forEach((s) => (s.innerHTML = CITIES.map((c) => `<option>${c}</option>`).join("")));
  document.querySelectorAll(".diet-select").forEach((s) => (s.innerHTML = DIETS.map(([v, l]) => `<option value="${v}">${l}</option>`).join("")));
  document.querySelectorAll("fieldset.allergens").forEach((f) => {
    f.insertAdjacentHTML("beforeend", ALLERGENS.map((a) =>
      `<label><input type="checkbox" name="allergens" value="${a}"> ${a.replace("_", " ")}</label>`).join(""));
  });
}
