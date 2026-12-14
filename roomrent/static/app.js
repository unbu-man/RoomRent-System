"use strict";

const root = document.querySelector("#root");
const modal = document.querySelector("#dialog");
const toast = document.querySelector("#toast");
const state = {session: null, overview: null, page: "", floor: "", meterFloor: "", excel: null, meterImport: null,
  tenantImport: null, billSearch: "", billFilter: "", billFrom: "", billTo: "", roomSearch: "", roomFilter: "",
  accountingMonth: "", khrPerUsd: "", accounting: null, tenantDetails: false, billReportMonth: "", billReportYear: "", billReportPeriod: "month",
  readingMonth: "", monthlyReadings: null};
const icons = {
  house: '<path d="M3 10 12 3l9 7v10H3z"/><path d="M9 20v-7h6v7"/>',
  grid: '<rect x="3" y="3" width="7" height="7" rx="1"/><rect x="14" y="3" width="7" height="7" rx="1"/><rect x="3" y="14" width="7" height="7" rx="1"/><rect x="14" y="14" width="7" height="7" rx="1"/>',
  room: '<path d="M4 21h16M6 21V3h12v18m-5-8h2"/>',
  users: '<circle cx="9" cy="7" r="3"/><path d="M3 20v-3a4 4 0 0 1 4-4h4a4 4 0 0 1 4 4v3m1-16a3 3 0 0 1 0 6m2 3a4 4 0 0 1 3 4v3"/>',
  meter: '<path d="M3 18a9 9 0 0 1 18 0v2H3zM12 17l4-6M7 15h.01M12 11h.01M17 15h.01"/>',
  bill: '<path d="M5 3h14v18l-3-2-4 2-4-2-3 2zM8 8h8M8 12h8M8 16h4"/>',
  sheet: '<path d="M5 3h10l4 4v14H5zM15 3v5h4M8 11h8M8 15h8M12 11v7"/>',
  gear: '<circle cx="12" cy="12" r="3"/><path d="M9 3h6l1 3 3 1 2 4-2 2v4l-4 3-3-1-3 1-4-3v-4l-2-2 2-4 3-1z"/>',
  plus: '<path d="M12 5v14M5 12h14"/>',
  up: '<path d="M12 16V4m-4 4 4-4 4 4M4 15v5h16v-5"/>',
  tasks: '<path d="M8 5H5v16h14V5h-3M8 3h8v5H8zM8 14l2 2 5-5"/>',
  out: '<path d="M10 3H4v18h6m3-5 4-4-4-4m-5 4h13"/>',
  tick: '<path d="m5 12 4 4L19 6"/>',
  arrow: '<path d="M5 12h14m-6-6 6 6-6 6"/>',
  qr: '<path d="M4 4h6v6H4zm10 0h6v6h-6zM4 14h6v6H4zm10 0h2v2h-2zm4 4h2v2h-2zm-4 2h2m4-6v2"/>',
  time: '<circle cx="12" cy="12" r="8"/><path d="M12 7v5l3 2"/>',
  wallet: '<rect x="3" y="5" width="18" height="14" rx="2"/><path d="M16 12h2"/>',
  more: '<path d="M5 12h.01m7 0h.01m7 0h.01" stroke-width="3"/>',
  print: '<path d="M7 8V3h10v5M7 17H4V9h16v8h-3M7 14h10v7H7zM16 11h1"/>',
};
function icon(name) {
  return `<svg class="icon" viewBox="0 0 24 24" stroke="currentColor" stroke-width="1.7" fill="none" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${icons[name] || ""}</svg>`;
}
const pages = {
  overview: ["Home", "house"], rooms: ["Rooms", "room"], tenants: ["Tenants", "users"],
  meters: ["Meters", "meter"], billing: ["Bills", "bill"], tasks: ["Tasks", "tasks"], excel: ["Excel records", "sheet"],
  settings: ["Settings", "gear"], "tenant-import": ["Excel import", "sheet"], accounting: ["Accounting", "wallet"],
  account: ["My account", "users"],
};
const mainPages = ["overview", "rooms", "meters", "tasks", "billing"];
const adminPages = ["tenants", "accounting", "excel", "settings"];
const taskTypes = {
  handover: "Hand over keys and check room", clean: "Clean room", inspect: "Inspect room",
  repair: "Repair", meter: "Record meter readings", other: "Other staff task",
};
const labels = {
  active: "Occupied", vacant: "Vacant", reserved: "Reserved", closed: "Moved out", cancelled: "Cancelled",
  setup: "Setup needed", "move-in-document": "Move-in invoice",
  draft: "Draft", issued: "Issued", void: "Voided", overdue: "Overdue", partial: "Part paid", paid: "Paid",
  ground: "Ground floor", upper: "First floor", unknown: "Floor to confirm",
  electricity: "Electricity", water: "Water", wifi: "Wi-Fi", trash: "Trash", rent: "Room rent",
  daily: "Daily", move_in: "Move-in", move_out: "Move-out", removed: "Replacement closing",
  installed: "Replacement opening", cash: "Cash", bank: "Bank transfer", deposit: "Deposit deduction",
  deduction: "Deduction", refund: "Refund",
};
const utilityKeys = ["electricity", "water"];
const charges = [...utilityKeys, "wifi", "trash"];
const rentalFloors = ["ground", "upper"];
const currencies = [["USD", "USD"], ["KHR", "KHR"]];
const owner = () => state.session?.role === "owner";
const developer = () => state.session?.role === "developer";
const accountRoles = {developer: "Developer", owner: "Owner", staff: "Meter staff"};
const currentDay = () => state.session.today;
const esc = value => String(value ?? "").replace(/[&<>"']/g, character => ({
  "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
})[character]);
const tx = (text, values) => esc(tr(text, values));
const label = value => tr(labels[value] || value);
const amount = (value, currency) => currency === "USD" ? (value / 100).toFixed(2) : String(value);
const money = (value, currency) => currency === "USD"
  ? `$${(value / 100).toLocaleString("en-US", {minimumFractionDigits: 2, maximumFractionDigits: 2})}`
  : `${Number(value).toLocaleString("en-US")} ៛`;
const twoMoney = values => `${money(values?.USD || 0, "USD")} <span class="suffix">/</span> ${money(values?.KHR || 0, "KHR")}`;
const invoiceNo = id => `RR-${String(id).padStart(5, "0")}`;
const unit = kind => kind === "electricity" ? "kWh" : "m³";
const chip = value => `<span class="status ${esc(value)}">${esc(label(value))}</span>`;
const empty = text => `<div class="empty">${tx(text)}</div>`;
const action = (text, command, settings = {}) => `<button class="btn ${esc(settings.classes || "")}" type="button" data-action="${esc(command)}" ${settings.id == null ? "" : `data-id="${esc(settings.id)}"`}>${settings.icon ? icon(settings.icon) : ""}${tx(text)}</button>`;
const link = (text, href, extra = "") => `<a class="btn ${esc(extra)}" href="${esc(href)}">${tx(text)}</a>`;
const table = (headings, rows, fallback) => rows.length ? `<div class="table-wrap"><table><thead><tr>${headings.map(name => `<th>${tx(name)}</th>`).join("")}</tr></thead><tbody>${rows.map(row => `<tr>${row.map(cell => `<td>${cell}</td>`).join("")}</tr>`).join("")}</tbody></table></div>` : empty(fallback);
const panel = (title, body, tools = "") => `<section class="panel"><header><h2>${tx(title)}</h2>${tools}</header>${body}</section>`;
const head = (title, description, tools = "") => `<div class="pagehead"><div><h1>${tx(title)}</h1>${description ? `<p>${tx(description)}</p>` : ""}</div>${tools ? `<div class="actions">${tools}</div>` : ""}</div>`;
const fields = (title, content) => `<details class="fields"><summary>${tx(title)}</summary><div>${content}</div></details>`;
const options = (items, selected) => items.map(([value, name]) => `<option value="${esc(value)}" ${String(value) === String(selected ?? "") ? "selected" : ""}>${tx(name)}</option>`).join("");
const input = (title, name, value = "", attrs = "") => `<label>${tx(title)}<input name="${esc(name)}" value="${esc(value)}" ${attrs}></label>`;
const select = (title, name, items, current, attrs = "") => `<label>${tx(title)}<select name="${esc(name)}" aria-label="${tx(title)}" ${attrs}>${options(items, current)}</select></label>`;
const row = (...parts) => `<div class="row">${parts.join("")}</div>`;
const phoneFormat = 'autocomplete="tel" maxlength="50"';
const decimalFormat = 'inputmode="decimal" required';
const dateFormat = 'type="date" required';
const usernameFormat = 'required maxlength="40" autocomplete="username" autocapitalize="none" spellcheck="false"';
const passwordFormat = 'type="password" required maxlength="512"';
const currentPassword = () => input("Current password", "current_password", "", `${passwordFormat} autocomplete="current-password"`);
const newPasswords = () => ["New password", "Confirm new password"].map((title, index) =>
  input(title, index ? "confirm_password" : "new_password", "", `${passwordFormat} minlength="12" autocomplete="new-password"`)).join("");

let toastTimer;
function message(text) {
  toast.textContent = localizeIssue(text);
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { toast.textContent = ""; }, 4400);
}
async function api(path, body, method = "POST", signal) {
  const config = body === undefined ? {} : {
    method, headers: {"Content-Type": "application/json", "X-CSRF-Token": state.session?.csrf || ""},
    body: JSON.stringify(body),
  };
  const response = await fetch(path, {...config, signal});
  const data = await response.json().catch(error => {
    if (signal?.aborted) throw error;
    return {};
  });
  if (!response.ok) {
    if (response.status === 401 && path !== "/api/login") { state.session = null; showLogin(); }
    throw Error(data.error || "The request could not be completed.");
  }
  return data;
}
const put = (path, body) => api(path, body, "PUT");
const formValues = form => Object.fromEntries(new FormData(form));
const byName = (form, name) => form.elements.namedItem(name);

function languageControl() {
  return `<select class="language-select" id="language-select" aria-label="${tx("Language")}">
    ${options([["en", "English"], ["km", "ខ្មែរ"]], uiLanguage)}</select>`;
}

function showLogin(mode = "sign-in", previous = {}) {
  if (modal.open) modal.close();
  state.meterImport = null;
  state.tenantImport = null;
  state.accounting = null;
  state.khrPerUsd = "";
  state.tenantDetails = false;
  state.billReportMonth = "";
  state.billReportYear = "";
  state.billReportPeriod = "month";
  state.readingMonth = "";
  state.monthlyReadings = null;
  const setup = mode === "setup";
  const reset = mode !== "sign-in";
  const invited = setup && previous.invited && !!previous.username && !!previous.code;
  const codeLabel = setup ? "Setup code" : "Recovery or setup code";
  const codeField = invited
    ? `<input type="hidden" name="code" value="${esc(previous.code)}">`
    : input(codeLabel, "code", previous.code, 'required maxlength="64" autocapitalize="none" autocomplete="off" spellcheck="false"');
  const heading = setup ? "Set up your account" : reset ? "Set a new password" : "RoomRent";
  const description = setup
    ? invited ? "Choose and confirm a password for your new account." : "Enter your username, choose a password, and enter your setup code."
    : reset ? "Use your saved code or ask the RoomRent Developer for one." : "Sign in to manage rooms and readings.";
  root.innerHTML = `<main class="login"><section class="login-card"><div class="login-heading"><span class="mark">${icon("house")}</span>${languageControl()}</div>
  <h1>${tx(heading)}</h1>
  <p class="muted">${tx(description)}</p>
  ${mode === "recovery" ? `<p>${tx("If you linked Telegram, tap Recover RoomRent password in your private bot chat.")}</p>` : ""}
  <form id="login-form">
    ${input("Username", "username", previous.username, `${usernameFormat}${invited ? ' readonly' : ''}`)}
    ${setup ? newPasswords() + codeField : reset ? codeField + newPasswords()
      : input("Password", "password", "", `${passwordFormat} autocomplete="current-password"`)}
    <button class="btn primary" type="submit">${tx(reset ? "Save new password" : "Sign in")}</button>
    ${reset ? action("Back to sign in", "back-to-login")
      : action("Set up new account", "set-up-account") + action("Forgot password?", "forgot-password")}
    <p class="form-error" role="alert"></p>
  </form></section></main>`;
  const form = root.querySelector("#login-form");
  form.dataset.mode = mode;
  form.dataset.invited = String(invited);
  for (const field of ["password", "new_password", "confirm_password"]) {
    if (byName(form, field) && previous[field]) byName(form, field).value = previous[field];
  }
  form.addEventListener("submit", async event => {
    event.preventDefault();
    const button = form.querySelector('[type="submit"]');
    const values = formValues(form);
    button.disabled = true;
    form.querySelector(".form-error").textContent = "";
    try {
      if (reset) {
        await api("/api/password/reset", values);
        showLogin("sign-in", {username: values.username});
        message("Password saved. Sign in with your new password.");
      } else {
        await api("/api/login", values);
        await openSession();
      }
    } catch (error) { form.querySelector(".form-error").textContent = localizeIssue(error.message); }
    finally { button.disabled = false; }
  });
}
async function openSession() {
  state.session = await api("/api/session");
  await render();
}
function openPasswordLink() {
  const prefix = "#set-password?";
  if (!location.hash.startsWith(prefix)) return false;
  const params = new URLSearchParams(location.hash.slice(prefix.length));
  const username = params.get("username") || "";
  const code = params.get("code") || "";
  history.replaceState(null, "", location.pathname + location.search);
  state.session = null;
  const invited = params.get("setup") === "1";
  showLogin(invited ? "setup" : "recovery", {
    username: /^[A-Za-z0-9_.-]{3,40}$/.test(username) ? username : "",
    code: /^[A-Za-z0-9_-]{32}$/.test(code) ? code : "",
    invited,
  });
  return true;
}
window.addEventListener("hashchange", () => {
  if (!openPasswordLink() && state.session) render().catch(error => message(error.message));
});

function pageLink(id, current) {
  const [name, glyph] = pages[id];
  const title = id === "overview" && !owner() ? "Monthly readings" : name;
  return `<a href="#${id}" ${current === id ? 'aria-current="page"' : ""}>${icon(glyph)}<span>${tx(title)}</span></a>`;
}
function shell(page, body) {
  const primary = developer() ? ["account"] : mainPages.filter(id => owner() || id !== "billing");
  const nav = primary.map(id => pageLink(id, page)).join("");
  const phoneNav = primary.filter(id => !owner() || id !== "meters").map(id => pageLink(id, page)).join("");
  const more = owner() ? `<button type="button" data-action="more" aria-haspopup="dialog">${icon("more")}<span>${tx("More")}</span></button>` : "";
  root.innerHTML = `<div class="layout"><aside class="sidebar">
    <a class="brand" href="#${developer() ? "account" : "overview"}"><span class="mark">${icon("house")}</span><strong>RoomRent</strong></a>
    <nav class="desktop-nav" aria-label="${tx("Main navigation")}">${nav}
      ${owner() ? '<hr>' + adminPages.map(id => pageLink(id, page)).join("") : ""}</nav>
    <footer><div><small>${tx(accountRoles[state.session.role])}</small>${languageControl()}</div>
    <a class="account-link" href="#account" ${page === "account" ? 'aria-current="page"' : ""} aria-label="${tx("My account")}" title="${tx("My account")}">${icon("users")}</a>
    <button type="button" data-action="logout" aria-label="${tx("Sign out")}" title="${tx("Sign out")}">${icon("out")}</button></footer>
    </aside><main class="workspace" id="content">${body}</main>
    <nav class="mobile-nav" aria-label="${tx("Main navigation")}">${phoneNav}${more}</nav></div>`;
}
async function render() {
  if (developer()) {
    state.page = "account";
    const [accounts, telegram] = await Promise.all([api("/api/accounts"), api("/api/account/telegram")]);
    if (developer()) shell("account", accountView(accounts, telegram));
    return;
  }
  const wanted = location.hash.slice(1);
  const page = pages[wanted] && (owner() || ["overview", "rooms", "meters", "tasks", "account"].includes(wanted)) ? wanted : "overview";
  state.page = page;
  const month = state.accountingMonth || currentDay().slice(0, 7);
  const khrPerUsd = state.khrPerUsd;
  const readingMonth = state.readingMonth || currentDay().slice(0, 7);
  const home = page === "overview";
  const staffHome = home && !owner();
  const urls = {rooms: "/api/agreements", tenants: "/api/tenants", billing: "/api/invoices?include_move_in=true",
    settings: "/api/settings", tasks: "/api/tasks",
    accounting: `/api/accounting?month=${encodeURIComponent(month)}&khr_per_usd=${encodeURIComponent(khrPerUsd)}`};
  const [overview, content, telegram] = await Promise.all([
    api(home && !staffHome ? `/api/overview?include_actions=true&meter_month=${encodeURIComponent(readingMonth)}` : "/api/overview"),
    staffHome ? api(`/api/monthly-readings?month=${encodeURIComponent(readingMonth)}`) :
      urls[page] && (owner() || page === "tasks") ? api(urls[page]) : null,
    page === "account" ? api("/api/account/telegram") : null,
  ]);
  if (state.page !== page || !state.session) return;
  if (page === "accounting" && (month !== (state.accountingMonth || currentDay().slice(0, 7)) || khrPerUsd !== state.khrPerUsd)) return;
  if (home && readingMonth !== (state.readingMonth || currentDay().slice(0, 7))) return;
  state.overview = overview;
  const views = {
    overview: staffHome ? monthlyReadingsView : overviewView, rooms: roomsView, tenants: tenantsView, meters: metersView,
    billing: billingView, excel: excelView, settings: settingsView, tasks: tasksView, "tenant-import": tenantImportView,
    accounting: accountingView, account: () => accountView(null, telegram),
  };
  shell(page, views[page](content));
  if (page === "settings") bindFloorRentDate(content);
  if (page === "billing") filterBills();
  if (page === "rooms") filterRoomCards();
}
async function done(text) {
  if (modal.open) modal.close();
  message(text);
  await render();
}
const roomStatus = room => room.needs_setup ? "setup" : room.state;

function displayMoveInDate(date) {
  return date.replace(/^(\d{4})-(\d{2})-(\d{2})$/, "$3-$2-$1");
}

function moveInField(room) {
  const date = room.needs_setup ? room.reported_move_in : room.start_on;
  return date ? [room.needs_setup ? "Reported move-in" : "Move-in date", date] : null;
}

function occupantFields(room) {
  if (!room) return [];
  const name = room.needs_setup ? room.registered_name : room.tenant;
  const moveIn = moveInField(room);
  const fields = [];
  if (name) fields.push(["Tenant", name]);
  if (moveIn) fields.push([moveIn[0], displayMoveInDate(moveIn[1])]);
  return fields;
}

function occupantSummary(room) {
  return occupantFields(room).map(([title, value]) => `${tr(title)} · ${value}`).join(" · ");
}

function floorGroups(rooms) {
  return ["ground", "upper", "unknown"].map(floor => {
    const group = rooms.filter(room => (room.floor || "unknown") === floor);
    if (!group.length) return "";
    return `<section class="room-group" data-room-group><h3 class="room-floor">${esc(label(floor))} · <span data-room-count>${group.length}</span></h3>
    <div class="room-grid">${group.map(room => {
      const status = roomStatus(room);
      const tenant = (room.needs_setup ? room.registered_name : room.tenant) || "";
      const moveIn = !owner() && moveInField(room);
      return `<button class="room-card ${esc(status)}" type="button" data-action="room" data-id="${esc(room.id)}"
        data-room-status="${esc(status)}" data-room-search="${esc(`${room.id} ${tenant}`.toLowerCase())}">
        <span class="room-card-heading"><strong>${esc(room.id)}</strong>${chip(status)}</span>
        ${tenant ? `<span class="room-tenant">${esc(tenant)}</span>` : ""}
        ${moveIn ? `<span class="room-move-in">${tx(moveIn[0])} <time datetime="${esc(moveIn[1])}">${esc(displayMoveInDate(moveIn[1]))}</time></span>` : ""}
      </button>`;
    }).join("")}</div></section>`;
  }).join("") || empty("No rooms match this filter.");
}
function metric(title, value) {
  return `<article class="metric"><span>${tx(title)}</span><strong>${value}</strong></article>`;
}
function monthlyPrintUrl(report, month, rate = "") {
  const query = rate ? `?khr_per_usd=${encodeURIComponent(rate)}` : "";
  return `/print/${report}/${encodeURIComponent(month)}${query}`;
}
function monthReportControls(report, month, rate = "") {
  const accounting = report === "profit-loss";
  const id = accounting ? "accounting-month" : "reading-month";
  return `<label class="report-month-label" for="${id}">${tx(accounting ? "Reporting month" : "Reading month")}</label>
    <div class="filters report-filters">
      <input id="${id}" type="month" name="${accounting ? "month" : "reading_month"}" value="${esc(month)}"
        min="2000-01" max="2100-12" placeholder="YYYY-MM" ${accounting ? "" : "required"}>
      <a class="btn${accounting ? "" : " small"}" data-month-report="${report}"
        href="${esc(monthlyPrintUrl(report, month, rate))}" target="_blank" rel="noopener">
        ${tx(accounting ? "Print profit and loss" : "Print meter report")}</a>
    </div>`;
}
function monthlyReadingsView(board) {
  state.monthlyReadings = board;
  const complete = row => row.meters.every(meter => meter.value !== null);
  const due = board.rooms.filter(row => row.on_date <= currentDay() && !complete(row));
  const upcoming = board.rooms.filter(row => row.on_date > currentDay());
  const recorded = board.rooms.filter(complete);
  const cards = rooms => rooms.map(row => `<article class="staff-task"><div>
    <strong>${tx("Room {room}", {room: row.room})} · ${esc(label(row.floor || "unknown"))}</strong>
    <small>${tx("Reading date")} · ${esc(row.on_date)}</small>
    <small>${esc(occupantSummary(row))}</small></div>
    <div class="actions">${row.meters.map(meter => {
      const name = esc(label(meter.kind));
      if (meter.value !== null) return `<span class="status paid">${name} · ${esc(meter.value)} ${unit(meter.kind)}</span>`;
      if (row.on_date > currentDay()) return `<span class="status draft">${name}</span>`;
      if (!meter.id) return `<span class="status draft">${name} · ${tx("Meter unavailable")}</span>`;
      return action(meter.kind === "water" ? "Record water" : "Record electricity", "monthly-reading", {
        id: `${row.lease}:${row.on_date}:${meter.kind}`, classes: "primary small",
      });
    }).join("")}</div></article>`).join("");
  return head("Monthly readings", "Record water and electricity on each room’s billing cutoff date.",
    action("Quick reading", "reading", {classes: "primary", icon: "meter"})) +
    monthReportControls("meter-report", board.month) +
    panel("Due readings", cards(due) || empty("No monthly readings are due.")) +
    (upcoming.length ? panel("Upcoming readings", cards(upcoming)) : "") +
    (recorded.length ? panel("Recorded this month", cards(recorded)) : "");
}

function overviewView() {
  const {rooms, counts, meter_progress: progress} = state.overview;
  const day = currentDay();
  const occupied = rooms.filter(room => room.state === "active" ||
    (room.needs_setup && (!room.reported_move_in || room.reported_move_in <= day))).length;
  const vacant = rooms.filter(room => roomStatus(room) === "vacant").length;
  const date = new Date(`${day}T12:00:00+07:00`).toLocaleDateString(uiLanguage === "km" ? "km-KH" : "en-GB", {
    dateStyle: "long", timeZone: "Asia/Phnom_Penh",
  });
  const start = action("Record reading", "reading", {classes: "primary", icon: "meter"}) +
    (owner() ? action("Register tenant", "register-room", {icon: "room"}) + link("Review bills", "#billing") + link("Profit and loss", "#accounting") : "") +
    link("Staff tasks", "#tasks");
  const setup = owner() && rooms.some(room => !room.floor)
    ? `<div class="setup-line"><span>${tx("Assign the 11 ground-floor rooms to finish room setup.")}</span>${action("Assign floors", "floors", {classes: "small"})}</div>`
    : "";
  return `<section class="home-banner">${head("Property overview", date)}<div class="actions">${start}</div></section>
    <div class="metrics">${metric("Occupied rooms", occupied)}${metric("Vacant rooms", vacant)}
    <article class="metric"><span>${tx("Meters read")}</span><strong>${progress.recorded} / ${progress.total}</strong>
      <div class="meter-report-controls">${input("Reading month", "reading_month", progress.month,
        'id="reading-month" type="month" min="2000-01" max="2100-12" required')}</div>
    </article>
    ${owner() ? metric("Draft bills", counts.draft) : ""}</div>
    ${setup}${owner() ? ownerActionList(state.overview.actions) : ""}
    ${panel("Rooms by floor", floorGroups(rooms), link("View rooms", "#rooms", "small"))}`;
}

function ownerActionList({overdue, readings, refunds, staff}) {
  const open = (kind, id) => action("Open", kind, {id, classes: "small"});
  const sections = [
    ["Overdue bills", ["Invoice", "Room", "Due date", "Remaining balance", ""],
      overdue.map(item => [esc(invoiceReference(item)), esc(item.room), esc(item.due_on),
        twoMoney(item.balance), open("invoice", item.id)])],
    ["Missing cutoff readings", ["Room", "Billing cutoff", "Meter", ""],
      readings.map(item => [esc(item.room), esc(item.period_end), esc(item.missing.map(label).join(", ")),
        open("invoice", item.id)])],
    ["Pending refunds", ["Room", "Details", "Amount", ""],
      refunds.map(item => [esc(item.room), tx(item.kind === "deposit" ? "Deposit to settle" : "Unused rent"),
        money(item.amount, item.currency), open("agreement", item.id)])],
    ["Overdue staff tasks", ["Room", "Task", "Staff", "Due date", ""],
      staff.map(item => [esc(item.room || "—"),
        `${tx(item.meter_request === "opening" ? "Move-in readings" :
          item.meter_request === "cutoff" ? "Invoice cutoff readings" : taskTypes[item.kind])}
          ${item.instructions ? `<small class="expense-note">${esc(item.instructions)}</small>` : ""}`,
        esc(item.assignee || "—"), esc(item.due_on), item.kind === "meter" && item.room
          ? open("task-readings", item.id) : action("Mark done", "task-complete", {id: item.id, classes: "small"})])],
  ];
  const actions = sections.filter(([, , rows]) => rows.length).map(([title, headings, rows]) =>
    fields(`${tr(title)} (${rows.length})`, table(headings, rows, ""))).join("");
  return panel("Owner action list", actions || empty("No owner actions are due."));
}
function roomsView(agreements) {
  const rooms = state.overview.rooms.filter(room => !state.floor || (room.floor || "unknown") === state.floor);
  const setupCount = rooms.filter(room => roomStatus(room) === "setup").length;
  const controls = `<div class="filters room-filters">
    <input type="search" id="room-search" value="${esc(state.roomSearch)}" aria-label="${tx("Find a room or tenant")}" placeholder="${tx("Find a room or tenant")}">
    <select aria-label="${tx("Room floor")}" data-change="room-floor">${options([["", "All floors"], ["ground", "Ground floor"], ["upper", "First floor"], ["unknown", "Floor to confirm"]], state.floor)}</select>
    <select aria-label="${tx("Room status")}" id="room-filter">${options([["", "All room statuses"],
      ...["active", "setup", "reserved", "vacant"].map(value => [value, label(value)])], state.roomFilter)}</select></div>`;
  const buttons = owner() ? link("Import tenant register", "#tenant-import") + action("Assign floors", "floors") +
    action("Register tenant", "register-room", {classes: "primary", icon: "plus"}) : "";
  const records = agreements ? agreements.filter(item => !state.floor || (item.floor || "unknown") === state.floor) : [];
  return head("Rooms", "Manage room availability and rental agreements.", buttons) +
    panel("Room list", controls + (owner() && setupCount ? `<p class="muted">${tx("{count} rooms have tenant details. Open a room to finish its agreement.", {count: setupCount})}</p>` : "") +
      (rooms.length ? floorGroups(rooms) : "") + `<div class="empty" id="room-none" hidden>${tx("No rooms match this filter.")}</div>`) + (records.length ? panel("Rental agreements",
      table(["Room", "Tenant", "Status", "Move-in", "Move-out", ""], records.map(item => [
        esc(item.room), esc(item.tenant_name), chip(item.state), esc(item.start_on || "—"), esc(item.end_on || "—"),
        action("Open", "agreement", {id: item.id, classes: "small"}),
      ]), "Rental agreements will appear here.")) : "");
}
function filterRoomCards() {
  const query = state.roomSearch.trim().toLowerCase();
  let matches = false;
  for (const group of root.querySelectorAll("[data-room-group]")) {
    let visible = 0;
    for (const card of group.querySelectorAll("[data-room-status]")) {
      card.hidden = !card.dataset.roomSearch.includes(query) || (state.roomFilter !== "" && card.dataset.roomStatus !== state.roomFilter);
      if (!card.hidden) visible += 1;
    }
    group.querySelector("[data-room-count]").textContent = visible;
    group.hidden = visible === 0;
    matches ||= !group.hidden;
  }
  root.querySelector("#room-none").hidden = matches;
}
function tenantsView(tenants) {
  const show = state.tenantDetails;
  return head("Tenants", "Register tenants and manage their contact records.",
    link("Excel import", "#tenant-import") + action("Add contact only", "tenant") +
    action("Register tenant", "register-room", {classes: "primary", icon: "plus"})) + panel("Tenant register",
    `<label class="inline tenant-detail-toggle"><input type="checkbox" id="tenant-details" ${show ? "checked" : ""}> ${tx("Show contact details")}</label>` +
    table(["Tenant", "Current rooms", ...(show ? ["Phone", "Telegram", "Gender"] : []), ""], tenants.map(item => [
      esc(item.name), esc(item.rooms || "—"),
      ...(show ? [esc(item.phone || "—"), esc(item.telegram || "—"), esc(item.gender || "—")] : []),
      action("Open", "tenant", {id: item.id, classes: "small"}),
    ]), "No tenants have been registered."), link("Excel records", "#excel", "small"));
}

function tenantImportView() {
  const result = state.tenantImport?.result;
  const upload = `<form id="tenant-workbook-import">
    <label>${tx("Tenant workbook")}<input type="file" name="file" accept=".xlsx" required></label>
    <p class="muted">${tx("Keep the column names and any existing tenant IDs. Blank contact cells keep saved values.")}</p>
    <div class="actions"><button class="btn primary" type="submit">${tx("Preview workbook")}</button>
    ${link("Download editable workbook", "/api/excel/tenant-contacts")}</div>
    <p class="form-error" role="alert"></p></form>`;
  const sections = result ? tenantImportPreview(result) : "";
  return head("Tenant Excel import", "Download the register or upload an edited workbook.", link("Back to tenants", "#tenants")) +
    panel("Tenant workbook", upload) + `<div id="tenant-import-preview">${sections}</div>`;
}

function depositPreview(item) {
  if (item.agreement_locked) return tx("Agreement unchanged");
  return [item.deposit, item.deposit_date].filter(Boolean).map(esc).join("<br>") || "—";
}

function tenantImportPreview(result) {
  const fields = {name: "Full name", phone: "Phone number", gender: "Gender", telegram: "Telegram",
    identity_number: "ID number", move_in_date: "Reported move-in", deposit: "Reported deposit", deposit_date: "Deposit date"};
  const changes = {new: "New tenant", updated: "Update", linked: "Link room", unchanged: "Unchanged"};
  const rows = result.preview.map(item => [esc(item.room || "—"), esc(item.name), depositPreview(item), tx(changes[item.status]),
    item.changes.map(change => change.field === "identity_number" ? tx("ID number added") :
      `${tx(fields[change.field])} ${esc(change.before || "—")} → ${esc(change.after ?? "—")}`).join("<br>") || "—"]);
  const problems = result.issues.length ? `<ul class="notice">${result.issues.map(issue => `<li>${esc(localizeIssue(issue))}</li>`).join("")}</ul>` : "";
  const floors = result.floor_changes.length ? `<h3>${tx("Floor changes")}</h3>` + table(["Room", "From", "To"],
    result.floor_changes.map(item => [esc(item.room), esc(label(item.before || "unknown")), esc(label(item.after))]), "") : "";
  const hasChanges = result.floor_changes.length || result.preview.some(item => item.status !== "unchanged");
  const actions = result.preview_token && hasChanges ? `<div class="actions">${action("Apply import", "apply-tenant-workbook", {classes: "primary"})}</div>` : "";
  const noChanges = !result.issues.length && !hasChanges ? `<p class="muted">${tx("No changes to apply.")}</p>` : "";
  return panel("Import preview", problems + table(["Room", "Tenant", "Reported deposit", "Action", "Changes"], rows, "No tenant rows.") +
    floors + noChanges + actions);
}

function accountingView(report) {
  state.accounting = report;
  const tools = action("Add expense", "add-expense", {classes: "primary", icon: "plus"});
  const result = report.profit_loss;
  const month = monthReportControls("profit-loss", report.month, result.khr_per_usd);
  const income = Object.entries(result.revenue).map(([kind, values]) => [
    esc(label(kind)), money(values.USD, "USD"), money(values.KHR, "KHR"),
  ]);
  const summary = [
    ["Total income", result.income], ["Cost for this month", result.expenses], ["Net profit or loss", result.net],
  ].map(([title, amounts]) => [`<strong>${tx(title)}</strong>`, money(amounts.USD, "USD"), money(amounts.KHR, "KHR")]);
  const profitLoss = table(["Description", "USD", "KHR"], [...income, ...summary], "") +
    `<div class="filters">${input("KHR per USD (optional)", "khr_per_usd", result.khr_per_usd || "",
      'id="profit-loss-rate" type="number" min="0.01" step="0.01" max="999999999999" inputmode="decimal"')}
      ${result.net_usd != null ? `<p>${tx("Combined net in USD")} <strong>${money(result.net_usd, "USD")}</strong></p>` : ""}</div>` +
    `<p class="muted">${tx("Issued bills are allocated by service days. Expenses are allocated to the months they cover.")}</p>` +
    (result.drafts ? `<p class="muted">${tx("Draft bills covering this month")} · ${result.drafts}</p>` : "");
  const totals = `<div class="expense-totals">
    ${metric("Cost for this month", twoMoney(report.covered))}${metric("Paid this month", twoMoney(report.paid))}</div>`;
  const expenses = table(["Expense", "Months covered", "Bill total", "This month's share", "Date paid", ""], report.expenses.map(item => [
    `<strong>${esc(item.description)}</strong>${item.note ? `<span class="expense-note">${esc(item.note)}</span>` : ""}`,
    esc(item.starts_in === item.ends_in ? item.starts_in : `${item.starts_in} – ${item.ends_in}`),
    money(item.amount, item.currency), money(item.covered_this_month, item.currency),
    item.paid_on ? esc(item.paid_on) : tx("Unpaid"), action("Edit", "edit-expense", {id: item.id, classes: "small"}),
  ]), "No expenses for this month.");
  const cash = report.cash;
  const cashReport = detail([
    ["Tenant payments received", twoMoney(cash.received)],
    ["Unused rent refunded", twoMoney(cash.rent_refunds)],
    ["Deposits received", twoMoney(cash.deposits_received)],
    ["Deposits refunded", twoMoney(cash.deposit_refunds)],
    ["Property expenses paid", twoMoney(report.paid)],
    ["Net cash movement", `<strong>${twoMoney(cash.net)}</strong>`],
  ]);
  return head("Accounting", "Record property bills and track which months each payment covers.", tools) +
    month + panel("Monthly profit and loss", profitLoss) + panel("Monthly cash report", `<p class="muted">${tx("Cash and bank transfers by the date received or paid.")}</p>` +
      cashReport) + panel("Property expenses", totals + expenses);
}

function openExpense(id) {
  const expense = state.accounting?.expenses.find(item => item.id === id);
  formDialog(id ? "Edit expense" : "Add expense",
    input("Expense description", "description", expense?.description, 'required maxlength="120"') +
    row(input("Total amount", "amount", expense ? amount(expense.amount, expense.currency) : "", decimalFormat),
      select("Currency", "currency", currencies, expense?.currency || "USD")) +
    row(input("First month covered", "starts_in", expense?.starts_in || state.accounting.month,
      'type="month" min="2000-01" max="2100-12" placeholder="YYYY-MM" required'),
    input("Months covered", "months", expense?.months || 1, 'type="number" min="1" step="1" required')) +
    input("Date paid", "paid_on", expense?.paid_on, `type="date" max="${esc(currentDay())}"`) +
    `<p class="muted">${tx("Leave the payment date blank for an unpaid bill. The amount is spread across the months it covers.")}</p>` +
    `<label>${tx("Note")}<textarea name="note" maxlength="400">${esc(expense?.note)}</textarea></label>`,
    "Save expense", async (_, values) => {
      if (id) await put(`/api/accounting/expenses/${id}`, values);
      else await api("/api/accounting/expenses", values);
      await done("Expense saved.");
    });
}
function metersView() {
  const {meters} = state.overview;
  const rows = meters.filter(meter => !state.meterFloor || (meter.floor || "unknown") === state.meterFloor);
  return head("Meter readings", "Photograph meter displays and keep a reading history.",
    action("Record reading", "reading", {classes: "primary", icon: "plus"})) +
    panel("Electricity and water meters", `<div class="filters"><select aria-label="${tx("Room floor")}" data-change="meter-floor">${options([["", "All floors"], ["ground", "Ground floor"], ["upper", "First floor"], ["unknown", "Floor to confirm"]], state.meterFloor)}</select></div>` +
    table(["Room", "Meter", "Physical location", "Latest reading", "Date", ""], rows.map(meter => [
      esc(meter.room), esc(label(meter.kind)), meter.location ? esc(meter.location) : tx("To confirm"),
      meter.last_value == null ? "—" : `${esc(meter.last_value)} ${unit(meter.kind)}`,
      esc(meter.last_date || "—"),
      `<div class="actions">${action("Record", "reading", {id: meter.id, classes: "small"})}${action("Open", "meter", {id: meter.id, classes: "small"})}</div>`,
    ]), "No meters match this floor."));
}
function invoiceStatus(item) {
  if (item.type === "move_in") return "move-in-document";
  if (item.status !== "issued") return item.status;
  if (!Object.values(item.balance || {}).some(Boolean)) return "paid";
  if (item.due_on < currentDay()) return "overdue";
  return Object.keys(item.balance || {}).some(key => item.balance[key] !== item.totals[key]) ? "partial" : "issued";
}
function invoiceReference(item) {
  if (item.type === "move_in") return `MI-${String(item.id).padStart(5, "0")}`;
  return item.number == null ? invoiceNo(item.id) : String(item.number).padStart(3, "0");
}
function invoiceButtons(item) {
  const print = item.status === "issued" ? action("Print invoice",
    item.type === "move_in" ? "print-move-in" : "print-invoice", {id: item.id, classes: "primary small", icon: "print"}) : "";
  return print + action(item.status === "draft" ? "Review draft" : "Details",
    item.type === "move_in" ? "agreement" : "invoice", {id: item.id, classes: "small"});
}
async function editInvoiceTemplate() {
  const template = await api("/api/invoice-template");
  formDialog("Edit invoice template", input("Monthly invoice title", "monthly_title", template.monthly_title, 'required maxlength="50"') +
    input("Move-in invoice title", "move_in_title", template.move_in_title, 'required maxlength="50"') +
    `<label>${tx("Payment reminder text")}<textarea name="payment_note" maxlength="200">${esc(template.payment_note)}</textarea></label>` +
    `<p class="muted">${tx("These changes apply to new invoices. Edit your address and payment QR in Settings.")}</p>`,
    "Save invoice template", async (_, values) => {
      await put("/api/invoice-template", values);
      await done("Invoice template saved.");
    });
}
function billingView(invoices) {
  const filter = [
    ["", "All invoices"], ["move-in-document", "Move-in invoices"], ["draft", "Drafts"], ["unpaid", "Unpaid"], ["paid", "Paid"],
  ];
  const timeline = new Map();
  for (const item of invoices) {
    const status = invoiceStatus(item);
    const filterStatus = ["issued", "partial", "overdue"].includes(status) ? "unpaid" : status;
    const name = invoiceReference(item);
    const legacyReference = item.type === "move_in" ? "" : invoiceNo(item.number ?? item.id);
    const day = item.issued_on || item.start_on || item.period_end;
    const dateLabel = item.issued_on ? "Issued" : item.type === "move_in" ? "Move-in" : "Billing cutoff";
    const month = day.slice(0, 7);
    if (!timeline.has(month)) timeline.set(month, []);
    timeline.get(month).push(`<article class="bill-row" data-bill-status="${filterStatus}" data-bill-date="${esc(day)}"
      data-bill-search="${esc(`${item.room} ${item.tenant_name} ${name} ${day} ${legacyReference}`.toLowerCase())}">
      <div><strong>${tx("Room {room}", {room: item.room})} · ${esc(item.tenant_name)}</strong>
      <small>${esc(name)} · ${item.type === "move_in" ? tx("Move-in invoice") : `${esc(item.period_start)} → ${esc(item.period_end)}`}</small>
      <small>${tx(dateLabel)} · <time datetime="${esc(day)}">${esc(day)}</time></small></div>
      <div class="bill-state">${chip(status)}${filterStatus === "unpaid" ? `<small>${tx("Amount due")} ${twoMoney(item.balance)}</small>` : ""}</div>
      <div class="actions">${invoiceButtons(item)}</div></article>`);
  }
  const monthLabel = new Intl.DateTimeFormat(uiLanguage === "km" ? "km-KH" : "en-GB", {
    month: "long", year: "numeric", timeZone: "UTC",
  });
  return head("Bills", "", action("Bill report", "bill-report", {icon: "sheet"}) +
    `<a class="btn" href="/print/test-invoice" target="_blank" rel="noopener">${icon("print")}${tx("Test print")}</a>` +
    action("Edit invoice template", "invoice-template", {icon: "gear"}) + action("Generate due drafts", "generate", {icon: "plus"})) +
    `<section class="panel"><div class="filters bill-filters">
      <input type="search" placeholder="${tx("Find room, tenant, invoice or date")}" aria-label="${tx("Find room, tenant, invoice or date")}" id="bill-search" value="${esc(state.billSearch)}">
      <select aria-label="${tx("Bill status")}" id="bill-filter">${options(filter, state.billFilter)}</select>
    </div><div class="filters report-filters bill-dates">
      ${input("From date", "bill_from", state.billFrom, 'id="bill-from" type="date"')}
      ${input("To date", "bill_to", state.billTo, 'id="bill-to" type="date"')}
      ${action("Clear dates", "clear-bill-dates", {classes: "small"})}
    </div><p class="muted bill-date-help">${tx("Filter by issue date or by billing cutoff for drafts.")}</p>
    <p class="form-error" id="bill-date-error" role="alert" hidden>${tx("The end date must be on or after the start date.")}</p>
    <div class="bill-list" id="bill-list">${[...timeline].map(([month, rows]) => `<section data-bill-month>
      <h2 class="bill-month">${esc(monthLabel.format(new Date(`${month}-01T00:00:00Z`)))}</h2>${rows.join("")}</section>`).join("")}</div>
    <div class="empty" id="bill-none" ${invoices.length ? "hidden" : ""}>${tx(invoices.length ? "No bills match." : "Complete a tenant move-in to create the first invoice.")}${invoices.length ? "" : `<div>${link("Open rooms", "#rooms", "small")}</div>`}</div></section>`;
}

function billReportTotals(invoices) {
  const totals = {USD: 0, KHR: 0};
  const balances = {USD: 0, KHR: 0};
  for (const invoice of invoices) {
    for (const [currency] of currencies) {
      totals[currency] += invoice.totals[currency] || 0;
      balances[currency] += invoice.balance[currency] || 0;
    }
  }
  return {totals, balances};
}

function billReportAmounts(totals, balances) {
  const applied = Object.fromEntries(currencies.map(([currency]) =>
    [currency, (totals[currency] || 0) - (balances[currency] || 0)]));
  return [twoMoney(totals), twoMoney(applied), twoMoney(balances)];
}

async function openBillReport() {
  const invoices = await api("/api/invoices");
  const initialMonth = state.billReportMonth || currentDay().slice(0, 7);
  const container = dialog("Bill report",
    `<div class="filters">${select("Report period", "bill_report_period", [["month", "Monthly"], ["year", "Yearly"]], state.billReportPeriod)}
      ${input("Reporting month", "bill_report_month", initialMonth, 'type="month" min="2000-01" max="2100-12" required')}
      ${input("Reporting year", "bill_report_year", state.billReportYear || initialMonth.slice(0, 4),
      'type="number" min="2000" max="2100" step="1" required')}</div>
    <p class="muted">${tx("Includes regular and final bills issued during the selected period. Amounts applied and balances are current.")}</p>
    <div id="bill-report-summary" aria-live="polite"></div>`, true);
  const period = container.querySelector('[name="bill_report_period"]');
  const month = container.querySelector('[name="bill_report_month"]');
  const year = container.querySelector('[name="bill_report_year"]');
  const summary = container.querySelector("#bill-report-summary");
  const monthLabel = new Intl.DateTimeFormat(uiLanguage === "km" ? "km-KH" : "en-GB", {
    month: "long", timeZone: "UTC",
  });
  const update = () => {
    const yearly = period.value === "year";
    month.closest("label").hidden = yearly;
    year.closest("label").hidden = !yearly;
    state.billReportPeriod = period.value;
    if (!(yearly ? year : month).validity.valid) {
      summary.innerHTML = empty(yearly ? "Choose a reporting year." : "Choose a reporting month.");
      return;
    }
    const key = yearly ? String(year.valueAsNumber) : month.value;
    if (yearly) state.billReportYear = key;
    else {
      state.billReportMonth = key;
      if (!state.billReportYear) year.value = key.slice(0, 4);
    }
    const issued = invoices.filter(item => item.status === "issued" && item.issued_on?.startsWith(key));
    const drafts = invoices.filter(item => item.status === "draft" && item.period_end.startsWith(key)).length;
    const {totals, balances} = billReportTotals(issued);
    const [billed, applied, due] = billReportAmounts(totals, balances);
    const headings = yearly ? ["Month", "Issued bills"] : ["Invoice", "Room", "Tenant"];
    const rows = yearly && issued.length ? Array.from({length: 12}, (_, index) => {
      const monthKey = `${key}-${String(index + 1).padStart(2, "0")}`;
      const bills = issued.filter(item => item.issued_on.startsWith(monthKey));
      const monthTotals = billReportTotals(bills);
      return [esc(monthLabel.format(new Date(`${monthKey}-01T00:00:00Z`))), bills.length,
        ...billReportAmounts(monthTotals.totals, monthTotals.balances)];
    }) : issued.map(item => [esc(invoiceReference(item)), esc(item.room), esc(item.tenant_name),
      ...billReportAmounts(item.totals, item.balance)]);
    summary.innerHTML = `<div class="expense-totals">${metric("Total billed", billed)}
      ${metric("Payments and credits applied", applied)}${metric("Outstanding balance", due)}
      ${metric("Issued bills", issued.length)}</div>
      <p class="muted">${tx("Drafts with a cutoff in this period: {count}", {count: drafts})}</p>` +
      table([...headings, "Invoice total", "Applied", "Amount due"], rows, "No bills were issued in this period.");
  };
  container.addEventListener("change", update);
  update();
}

function filterBills() {
  const rows = [...root.querySelectorAll("[data-bill-search]")];
  const query = state.billSearch.trim().toLowerCase();
  const from = state.billFrom;
  const to = state.billTo;
  const invalidDates = Boolean(from && to && from > to);
  for (const row of rows) {
    const day = row.dataset.billDate;
    row.hidden = invalidDates || !row.dataset.billSearch.includes(query) || (from && day < from) || (to && day > to) ||
      (state.billFilter !== "" && row.dataset.billStatus !== state.billFilter);
  }
  for (const month of root.querySelectorAll("[data-bill-month]")) {
    month.hidden = !month.querySelector(".bill-row:not([hidden])");
  }
  root.querySelector("#bill-date-error").hidden = !invalidDates;
  root.querySelector('[data-action="clear-bill-dates"]').disabled = !from && !to;
  root.querySelector("#bill-none").hidden = invalidDates || rows.some(row => !row.hidden);
}

function tasksView(board) {
  const open = board.tasks.filter(item => item.state === "open");
  const history = board.tasks.filter(item => item.state !== "open");
  const notices = {pending: "Queued", sent: "Sent", skipped: "Skipped", failed: "Failed"};
  const rows = open.map(task => `<article class="staff-task"><div>
    <strong>${task.room ? `${tx("Room {room}", {room: task.room})} · ` : ""}${tx(task.meter_request === "opening" ? "Move-in readings" :
      task.meter_request === "cutoff" ? "Invoice cutoff readings" : taskTypes[task.kind])}</strong>
    <small>${task.assignee ? esc(task.assignee) + " · " : ""}<span class="${task.due_on < currentDay() ? "task-overdue" : ""}">${tx("Due {date}", {date: task.due_on})}</span></small>
    ${task.instructions ? `<p>${esc(task.instructions)}</p>` : ""}
    ${task.telegram?.assigned ? `<small>Telegram · ${tx(notices[task.telegram.assigned])}</small>` : ""}</div>
    <div class="actions">${task.kind === "meter" && task.room ? action("Record meter readings", "task-readings", {id: task.id, classes: "primary small"}) :
      action("Mark done", "task-complete", {id: task.id, classes: "primary small"})}
    ${owner() ? action("Cancel", "task-cancel", {id: task.id, classes: "small"}) : ""}</div></article>`);
  const historyTable = table(["Task", "Room", "Staff", "Due", "Status"], history.map(task => [
    tx(taskTypes[task.kind]), esc(task.room || "—"), esc(task.assignee || "—"), esc(task.due_on),
    tx(task.state === "done" ? "Done" : "Cancelled"),
  ]), "No completed or cancelled tasks.");
  return head("Staff tasks", owner() && board.telegram_ready ? "Telegram alerts are enabled." : "",
    owner() ? action("Add task", "task-create", {classes: "primary", icon: "plus"}) : "") +
    panel("Open tasks", rows.join("") || empty("No open tasks.")) +
    (history.length ? fields("Task history", historyTable) : "");
}

async function openTask() {
  const board = await api("/api/tasks");
  const rooms = [["", "Property-wide"], ...state.overview.rooms.map(room => [room.id, tr("Room {room}", {room: room.id})])];
  formDialog("Add staff task",
    row(select("Task", "kind", Object.entries(taskTypes), "clean"), select("Room", "room", rooms, "")) +
    row(input("Assign to", "assignee", "", `maxlength="80" placeholder="${tx("Staff name or @username")}"`),
      input("Due date", "due_on", currentDay(), dateFormat)) +
    `<label>${tx("Instructions")}<textarea name="instructions" maxlength="400"></textarea></label>` +
    (board.telegram_ready ? `<label class="inline"><input type="checkbox" name="notify" checked> ${tx("Notify staff in Telegram")}</label>` : ""),
    "Save task", async (form, values) => {
      values.notify = Boolean(byName(form, "notify")?.checked);
      await api("/api/tasks", values);
      await done("Task added.");
    });
}

async function closeTask(id, cancel) {
  if (!cancel) {
    await api(`/api/tasks/${id}/complete`, {});
    await done("Task marked done.");
    return;
  }
  formDialog("Cancel this task", `<p>${tx("It will be moved to task history.")}</p>`, "Cancel task", async () => {
    await api(`/api/tasks/${id}/cancel`, {});
    await done("Task cancelled.");
  });
}

function dialog(title, body, wide = false) {
  modal.classList.toggle("wide", wide);
  modal.innerHTML = `<div class="dialog-head"><h2 id="dialog-title">${tx(title)}</h2><button type="button" aria-label="${tx("Close")}" data-action="close">×</button></div><div class="dialog-body">${body}</div>`;
  if (!modal.open) modal.showModal();
  modal.scrollTop = 0;
  return modal.querySelector(".dialog-body");
}
function formDialog(title, body, button, save, wide = false) {
  const container = dialog(title, `<form>${body}<p class="form-error" role="alert"></p><div class="form-actions">
    ${action("Cancel", "close")}<button class="btn primary" type="submit">${tx(button)}</button></div></form>`, wide);
  const form = container.querySelector("form");
  form.addEventListener("submit", async event => {
    event.preventDefault();
    const submits = Array.from(form.querySelectorAll('[type="submit"]'));
    const next = event.submitter?.value === "next";
    const errorLine = form.querySelector(".form-error");
    errorLine.textContent = "";
    submits.forEach(submit => { submit.disabled = true; });
    try { await save(form, formValues(form), next); }
    catch (error) {
      errorLine.textContent = localizeIssue(error.message);
      if (form.classList.contains("meter-reading-form")) errorLine.scrollIntoView({block: "nearest"});
    }
    finally { submits.forEach(submit => { submit.disabled = false; }); }
  });
  return form;
}
function detail(rows) {
  return `<dl>${rows.map(([key, value]) => `<dt>${tx(key)}</dt><dd>${value}</dd>`).join("")}</dl>`;
}
function openMore() {
  const content = `<div class="menu-list">${["meters", ...adminPages].map(id => pageLink(id, state.page)).join("")}</div>`;
  const menu = dialog("More", content);
  menu.querySelectorAll("a").forEach(item => item.addEventListener("click", () => modal.close()));
}
function openFloors() {
  const rooms = state.overview.rooms;
  const form = formDialog("Assign floors",
    `<p>${tx("Select the 11 ground-floor rooms. The remaining 10 go on the first floor.")}</p>
    <div class="floor-checks">${rooms.map(room => `<label class="inline">
    <input type="checkbox" name="ground" value="${esc(room.id)}" ${room.floor === "ground" ? "checked" : ""}>${esc(room.id)}</label>`).join("")}</div>
    <p><strong data-counter></strong></p>`,
    "Save floor assignments", async form => {
      const ground = new FormData(form).getAll("ground");
      await put("/api/floors", {ground});
      await done("Floor assignments saved.");
    });
  const count = () => {
    form.querySelector("[data-counter]").textContent = tr("{count} / 11 selected", {count: new FormData(form).getAll("ground").length});
  };
  form.addEventListener("change", count);
  count();
}
async function openRoom(roomId) {
  const room = state.overview.rooms.find(item => item.id === roomId);
  if (!room) throw Error("Room not found.");
  if (owner() && room.lease) return openAgreement(room.lease);
  const registered = owner() && room.registered_tenant;
  const contact = registered ? await api(`/api/tenants/${registered}`) : null;
  const meters = state.overview.meters.filter(item => item.room === roomId);
  const baseRent = state.overview.floor_rents?.[room.floor];
  dialog(tr("Room {room}", {room: room.id}), detail([
    ["Floor", esc(label(room.floor || "unknown"))],
    ["Occupancy", chip(roomStatus(room))],
    ...occupantFields(room).map(([title, value]) => [title, esc(value)]),
    ...(contact ? [["Phone", esc(contact.phone || "—")]] : []),
    ...(registered && room.reported_deposit != null
      ? [["Reported deposit", money(room.reported_deposit, room.reported_currency)]] : []),
    ...(baseRent ? [["Base rent", tx("{amount} per month", {amount: `${baseRent.rate} ${baseRent.currency}`})]] : []),
  ]) + (contact ? `<p class="muted">${tx("Finish the agreement to confirm occupancy and start billing.")}</p>` : "") + `<div class="actions">
   ${owner() ? action(registered ? "Set up agreement" : "Register tenant", "register-room", {id: room.id, classes: "primary"}) : ""}
   ${registered ? action("Tenant details", "tenant", {id: room.registered_tenant}) : ""}
   ${owner() ? action("Room history", "room-history", {id: room.id}) : ""}
   ${meters.map(meter => action(meter.kind === "electricity" ? "Record electricity" : "Record water", "reading", {id: meter.id})).join("")}</div>`);
}
function dataUrl(file) {
  return new Promise((resolve, reject) => {
    if (!file || file.size > 6_000_000) { reject(Error("Choose a file up to 6 MB.")); return; }
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result);
    reader.onerror = () => reject(Error("The selected file could not be read."));
    reader.readAsDataURL(file);
  });
}
const photoFormats = ["image/jpeg", "image/png", "image/webp", "image/heic", "image/heif", "image/heic-sequence", "image/heif-sequence"];
async function pictureUrl(file, preserveDetails = false) {
  if (!file || file.size > 20_000_000) throw Error("Choose a photo up to 20 MB.");
  const genericType = !file.type || file.type === "application/octet-stream" || file.type === "image/jpg";
  if (!photoFormats.includes(file.type) && !(genericType && /\.(jpe?g|png|webp|heic|heif)$/i.test(file.name)))
    throw Error("Choose a JPEG, PNG, WebP, or HEIC photo.");
  let image;
  let objectUrl;
  try {
    try {
      image = await createImageBitmap(file);
    } catch {
      objectUrl = URL.createObjectURL(file);
      image = new Image();
      await new Promise((resolve, reject) => {
        image.onload = resolve;
        image.onerror = () => reject(Error("RoomRent could not open this photo. Take it again or upload a JPEG."));
        image.src = objectUrl;
      });
    }
    const width = image.naturalWidth || image.width;
    const height = image.naturalHeight || image.height;
    const scale = Math.min(1, 2150 / Math.max(width, height));
    if (preserveDetails && scale === 1 && file.size <= 3_000_000 &&
        ["image/jpeg", "image/png", "image/webp"].includes(file.type)) {
      return dataUrl(file);
    }
    const canvas = document.createElement("canvas");
    canvas.width = Math.max(1, Math.round(width * scale));
    canvas.height = Math.max(1, Math.round(height * scale));
    const context = canvas.getContext("2d", {alpha: false});
    context.fillStyle = "#ffffff";
    context.fillRect(0, 0, canvas.width, canvas.height);
    context.drawImage(image, 0, 0, canvas.width, canvas.height);
    return canvas.toDataURL("image/jpeg", 0.9);
  } finally {
    image?.close?.();
    if (objectUrl) URL.revokeObjectURL(objectUrl);
  }
}
function scanBox(title, key, note = "") {
  return `<div class="scan-zone" data-scan-box="${esc(key)}">
  <label>${tx(title)}<input type="file" accept="image/jpeg,image/png,image/webp" capture="environment" data-picture></label>
  <small aria-live="polite" data-scan-note>${tx(note)}</small>
  <img class="photo-preview" hidden alt="${tx("Selected photo")}" data-scan-image></div>`;
}
function meterPhotoBox(key = "display") {
  const picker = (title, camera = false) => `<label class="btn photo-picker">${tx(title)}
    <input type="file" ${camera ? 'accept="image/*" capture="environment"' : `accept="${photoFormats.join(",")},.heic,.heif"`} data-picture></label>`;
  const zoomControls = target => `
    <button type="button" class="btn small" data-${target}-zoom-out disabled>${tx("Zoom out")}</button>
    <button type="button" class="btn small" data-${target}-zoom-in>${tx("Zoom in")}</button>`;
  return `<div class="scan-zone meter-scan" data-scan-box="${esc(key)}">
    <div class="actions photo-actions">${picker("Take photo", true)}${picker("Upload photo")}
      <button type="button" class="btn small" data-enter-reading hidden>${tx("Enter manually")}</button>
      <button type="button" class="btn small" data-remove-picture hidden>${tx("Remove photo")}</button></div>
    <small class="meter-scan-note" aria-live="polite" data-scan-note>${tx("Photo optional. Keep the digit window in focus.")}</small>
    <button type="button" class="btn small" data-retry-scan hidden>${tx("Retry scan")}</button>
    <div data-meter-window hidden>
      <label class="inline"><input type="checkbox" data-black-digits> ${tx("Five black digits only")}</label>
      <div class="actions photo-actions">
        ${zoomControls("window")}
        <button type="button" class="btn small" data-undo-corner disabled>${tx("Undo corner")}</button>
        <button type="button" class="btn small" data-scan-closeup>${tx("Scan close-up")}</button>
      </div>
      <div class="meter-window-stage">
        <div class="meter-window-view"><canvas data-meter-canvas aria-label="${tx("Mark the four corners around the meter digits")}"></canvas></div>
        <div class="meter-scan-guide" data-meter-guide hidden aria-hidden="true"></div>
      </div>
    </div>
    <div class="meter-detection" data-meter-detection hidden>
      <div class="meter-preview-frame">
        <div class="meter-preview-heading">
          <strong>${tx("Digit window")}</strong>
          <button type="button" class="btn small" data-rotate-window>${tx("Rotate 180°")}</button>
        </div>
        <div class="actions photo-actions">${zoomControls("crop")}</div>
        <div class="meter-window-view meter-crop-view" tabindex="0" aria-label="${tx("Digit window")}">
          <img class="meter-window-preview" alt="${tx("Straightened meter digits")}" data-meter-crop>
        </div>
      </div>
      <div class="meter-result">
        <div class="meter-suggestion">
          <span data-meter-result-label>${tx("Detected reading")}</span>
          <strong data-meter-value></strong>
        </div>
        <div class="actions">
          <button type="button" class="btn primary" data-use-reading hidden>${tx("Use reading")}</button>
          <button type="button" class="btn" data-select-window>${tx("Redraw outline")}</button>
        </div>
      </div>
    </div>
    <div data-manual-reading></div>
    <img class="photo-preview" hidden alt="${tx("Selected photo")}" data-scan-image></div>`;
}
function capture(form, key, apply, clearSuggestion) {
  const box = form.querySelector(`[data-scan-box="${key}"]`);
  const sources = Array.from(box.querySelectorAll("[data-picture]"));
  const note = box.querySelector("[data-scan-note]");
  const preview = box.querySelector("[data-scan-image]");
  const meterPhoto = Boolean(box.querySelector("[data-meter-canvas]"));
  const remove = box.querySelector("[data-remove-picture]");
  const initialNote = note.textContent;
  let data = null;
  let selection = 0;
  let pending = false;
  const reset = () => {
    selection++;
    data = null;
    pending = false;
    preview.removeAttribute("src");
    preview.hidden = true;
    note.textContent = initialNote;
    if (remove) remove.hidden = true;
    clearSuggestion?.();
  };
  remove?.addEventListener("click", () => {
    for (const source of sources) source.value = "";
    reset();
  });
  for (const source of sources) source.addEventListener("change", async () => {
    const file = source.files[0];
    reset();
    if (!file) return;
    for (const other of sources) if (other !== source) other.value = "";
    const next = selection;
    pending = true;
    if (remove) remove.hidden = false;
    note.textContent = tr("Reading photo…");
    try {
      const photo = await pictureUrl(file, meterPhoto);
      if (next !== selection) return;
      data = photo;
      preview.src = photo;
      preview.hidden = false;
      if (remove) note.textContent = tr("Photo ready. You can save a confirmed reading now.");
      const result = apply ? await apply(photo, () => next === selection) : "Photo ready to save.";
      if (next === selection && result !== undefined) note.textContent = localizeIssue(result);
    } catch (error) {
      if (next === selection) note.textContent = localizeIssue(error.message);
    } finally {
      if (next === selection) pending = false;
    }
  });
  return (waitForScan = true) => {
    if (pending && waitForScan) throw Error("Wait for the photo scan to finish.");
    if (pending && !data) throw Error("Wait for the photo to be ready or remove it to save the reading.");
    return data;
  };
}
function tenantFields(person = {}) {
  const id = person.id;
  const banks = ["", "ABA", "ACLEDA", "Other"];
  if (person.bank && !banks.includes(person.bank)) banks.push(person.bank);
  return row(input("Full name", "name", person.name, 'required maxlength="120"'),
        input("Phone number", "phone", person.phone, `${!id || person.phone ? "required " : ""}${phoneFormat}`)) +
    input("Gender", "gender", person.gender, 'maxlength="40"') +
    fields("ID card and contact details",
    scanBox("Scan ID card", "identity", "Photograph the ID card and confirm the name and number.") +
    (person.identity_photo ? `<p><a href="/api/photos/${person.identity_photo}" target="_blank" rel="noopener">${tx("Open saved ID photo")}</a></p>` : "") +
    row(input("ID number", "identity_number", person.identity_number, 'maxlength="60"'),
        input("Telegram", "telegram", person.telegram, 'maxlength="100"')) +
    `<label class="inline"><input type="checkbox" name="keep_photo" ${id && !person.identity_photo ? "" : "checked"}> ${tx("Keep the selected ID photo in the private record")}</label>` +
    (person.identity_photo ? `<label class="inline"><input type="checkbox" name="remove_photo"> ${tx("Remove the saved photo")}</label>` : "")) +
    fields("Bank details for refunds", row(select("Bank", "bank", banks.map(bank => [bank, bank || "Select a bank"]), person.bank),
        input("Account holder", "bank_holder", person.bank_holder, 'maxlength="120"')) +
    input("Account number", "bank_account", person.bank_account, 'maxlength="60"'));
}

async function openTenant(id) {
  const person = id ? await api(`/api/tenants/${id}`) : {};
  const form = formDialog(id ? "Tenant record" : "Add contact only", tenantFields(person) +
    (person.agreements?.length ? `<hr class="divider"><h3>${tx("Rental agreements")}</h3>` + person.agreements.map(item =>
      action(`${tr("Room {room}", {room: item.room})} · ${label(item.state)}`, "agreement", {id: item.id, classes: "small"})).join(" ") : ""),
    "Save tenant", async (form, values) => {
      values.photo = identityPhoto();
      values.remove_photo = Boolean(byName(form, "remove_photo")?.checked);
      if (id) await put(`/api/tenants/${id}`, values);
      else await api("/api/tenants", values);
      await done("Tenant record saved.");
    });
  const identityPhoto = bindIdentity(form);
}

function bindIdentity(form) {
  const image = capture(form, "identity", async (photo, current) => {
    const result = await api("/api/scan/identity", {photo});
    if (!current()) return "";
    if (result.name && !byName(form, "name").value) byName(form, "name").value = result.name;
    if (result.identity_number && !byName(form, "identity_number").value) byName(form, "identity_number").value = result.identity_number;
    return result.message || (result.name || result.identity_number
      ? "Confirm the scanned name and ID number before saving." : "No ID fields could be read. Enter them from the card.");
  });
  return () => byName(form, "keep_photo").checked ? image() : null;
}

function openRegistration(roomId) {
  if (roomId) {
    const room = state.overview.rooms.find(item => item.id === roomId && item.state === "vacant");
    if (!room) throw Error("This room is no longer vacant. Refresh the room list.");
    return openHandover(null, true, room);
  }
  const rooms = state.overview.rooms.filter(room => room.state === "vacant" && !room.needs_setup);
  dialog("Choose room", rooms.length ? `<div class="actions">${rooms.map(room =>
    action(tr("Room {room}", {room: room.id}), "register-room", {id: room.id})).join("")}</div>` :
    empty("No vacant rooms."));
}

function registrationFields(tenants) {
  const choices = [["", "New tenant"], ...tenants.map(item =>
    [item.id, `${item.name}${item.phone ? ` · ${item.phone}` : ""}`])];
  return (tenants.length ? select("Tenant", "tenant", choices, "") : "") +
    `<div data-new-tenant>${tenantFields()}</div>`;
}

function bindRegistration(form) {
  const profile = form.querySelector("[data-new-tenant]");
  const tenant = byName(form, "tenant");
  const photo = bindIdentity(form);
  tenant?.addEventListener("change", () => {
    profile.hidden = Boolean(tenant.value);
    for (const field of profile.querySelectorAll("input,select")) field.disabled = profile.hidden;
  });
  return values => {
    if (values.tenant) return;
    values.new_tenant = {photo: photo()};
    for (const field of profile.querySelectorAll("[name]")) {
      values.new_tenant[field.name] = values[field.name];
      delete values[field.name];
    }
  };
}

function openReading(id, day = currentDay(), context = null) {
  const meters = state.overview.meters;
  const readingMeter = context?.meter || meters.find(meter => meter.id === id);
  const roomOptions = [["", "Choose room"], ...state.overview.rooms.map(room => [room.id, tr("Room {room}", {room: room.id})])];
  const form = formDialog("Record meter reading",
    row(select("Room", "room", roomOptions, readingMeter?.room, context ? "disabled" : "required"),
      select("Meter", "kind", utilityKeys.map(kind => [kind, label(kind)]), readingMeter?.kind || "electricity", context ? "disabled" : "")) +
    '<p class="muted" data-reading-occupant hidden></p>' +
    '<p class="muted" data-last-reading></p>' +
    row(input("Confirmed reading", "value", "", decimalFormat), input("Reading date", "on_date", day, context ? 'type="date" readonly' : dateFormat)) +
    meterPhotoBox() +
    fields("Scan meter QR sticker", scanBox("Scan meter QR sticker", "qr", "The sticker selects the room and meter.")),
    "Save reading", async (_, values, next) => {
      qrImage();
      const meter = selected();
      if (!meter) throw Error("Choose a room and meter.");
      meterImage(false); // Ensure any selected image is ready; do not upload it again.
      const saved = await api(context?.task ? `/api/tasks/${context.task}/readings` : "/api/readings", {
        meter: meter.id, value: values.value, on_date: context ? day : values.on_date,
      });
      await done(saved.complete ? "Both readings saved and task completed." : "Meter reading saved.");
      if (context?.monthly) return;
      if (context?.task) {
        if (!saved.complete) await openTaskReadings(context.task);
      } else if (context) {
        await openInvoice(context.id);
      } else if (next) {
        const other = meters.find(item => item.room === meter.room && item.id !== meter.id);
        const nextMeter = other && (!other.last_date || other.last_date < values.on_date) ? other.id : null;
        openReading(nextMeter, values.on_date);
      }
    });
  form.classList.add("meter-reading-form");
  if (!context) form.querySelector(".form-actions").insertAdjacentHTML("beforeend",
    `<button class="btn" type="submit" value="next">${tx("Save & add another")}</button>`);
  const selected = () => context?.meter || meters.find(meter => meter.room === byName(form, "room").value &&
    meter.kind === byName(form, "kind").value);
  const summarize = () => {
    const meter = selected();
    const room = context ? context.occupant : state.overview.rooms.find(room => room.id === byName(form, "room").value);
    const occupancy = form.querySelector("[data-reading-occupant]");
    occupancy.textContent = room?.start_on > byName(form, "on_date").value ? "" : occupantSummary(room);
    occupancy.hidden = !occupancy.textContent;
    const note = form.querySelector("[data-last-reading]");
    if (context) {
      note.textContent = context.opening == null ? "" : tr("Opening reading {value} {unit} on {date}", {
        value: context.opening, unit: unit(meter.kind), date: context.opened_on,
      });
    } else {
      note.textContent = meter && meter.last_value != null
        ? tr("Last reading {value} {unit} on {date}", {value: meter.last_value, unit: unit(meter.kind), date: meter.last_date})
        : tr("No previous reading saved.");
    }
  };
  byName(form, "room").addEventListener("change", summarize);
  byName(form, "kind").addEventListener("change", summarize);
  byName(form, "on_date").addEventListener("change", summarize);
  summarize();
  const qrImage = capture(form, "qr", async (photo, current) => {
    const hit = await api("/api/scan/qr", {photo});
    if (!current()) return "";
    if (context && hit.id !== context.meter.id) throw Error("This sticker is for a different meter.");
    byName(form, "room").value = hit.room;
    const kind = byName(form, "kind");
    if (kind.value !== hit.kind) {
      kind.value = hit.kind;
      kind.dispatchEvent(new Event("change"));
    } else summarize();
    return tr("Room {room} · {meter} selected.", {room: hit.room, meter: label(hit.kind)});
  });
  const meterImage = captureMeter(form);
}

function meterZoom(image, zoomIn, zoomOut, change) {
  const view = image.parentElement;
  const levels = [1, 2, 4, 6, 8];
  let index = 0;
  function move(step) {
    const x = (view.scrollLeft + view.clientWidth / 2) / Math.max(1, image.clientWidth);
    const y = (view.scrollTop + view.clientHeight / 2) / Math.max(1, image.clientHeight);
    index += step;
    image.style.width = `${levels[index] * 100}%`;
    view.scrollTo(x * image.clientWidth - view.clientWidth / 2, y * image.clientHeight - view.clientHeight / 2);
    zoomIn.disabled = index === levels.length - 1;
    zoomOut.disabled = index === 0;
    change?.(index > 0);
  }
  zoomIn.addEventListener("click", () => move(1));
  zoomOut.addEventListener("click", () => move(-1));
  return () => {
    index = 0;
    image.style.width = "";
    view.scrollTo(0, 0);
    zoomIn.disabled = false;
    zoomOut.disabled = true;
  };
}

function captureMeter(form, key = "display", field = "value") {
  const box = form.querySelector(`[data-scan-box="${key}"]`);
  const find = name => box.querySelector(`[data-${name}]`);
  const note = find("scan-note");
  const photo = find("scan-image");
  const editor = find("meter-window");
  const canvas = find("meter-canvas");
  const undo = find("undo-corner");
  const scanButton = find("scan-closeup");
  const retryScan = find("retry-scan");
  const guide = find("meter-guide");
  const blackDigits = find("black-digits");
  const meterKind = byName(form, "kind");
  const selectedKind = () => meterKind?.value ?? key;
  const resultLabel = find("meter-result-label");
  const detection = find("meter-detection");
  const crop = find("meter-crop");
  const value = find("meter-value");
  const useReading = find("use-reading");
  const enterReading = find("enter-reading");
  const enterReadingHome = enterReading.parentElement;
  const reading = byName(form, field);
  const readingLabel = reading.closest("label");
  const readingParent = readingLabel.parentElement;
  const readingNext = readingLabel.nextSibling;
  const instructions = [
    "Tap above the first digit.",
    "Tap above the last digit.",
    "Tap below the last digit.",
    "Tap below the first digit.",
  ];
  let zoomed = false;
  let points = [];
  let detectedCorners = null;
  let retryCorners = null;
  let scanning = false;
  let scanRequest = null;
  let photoReady = false;
  let photoReading = null;
  const resetWindowZoom = meterZoom(canvas, find("window-zoom-in"), find("window-zoom-out"), active => {
    zoomed = active;
    paint();
    updateSelection();
  });
  const resetCropZoom = meterZoom(crop, find("crop-zoom-in"), find("crop-zoom-out"));

  function clearPhotoReading() {
    if (photoReading !== null && reading.value === photoReading) reading.value = "";
    photoReading = null;
  }

  function fillReading(digits) {
    reading.value = digits;
    photoReading = digits;
  }

  function paint() {
    const context = canvas.getContext("2d");
    context.drawImage(photo, 0, 0, canvas.width, canvas.height);
    if (!points.length) return;
    const scale = canvas.width / canvas.clientWidth;
    const pixels = points.map(([x, y]) => [x * canvas.width, y * canvas.height]);
    context.beginPath();
    context.moveTo(...pixels[0]);
    for (const point of pixels.slice(1)) context.lineTo(...point);
    if (points.length === 4) {
      context.closePath();
      context.rect(0, 0, canvas.width, canvas.height);
      context.fillStyle = "#0a170f88";
      context.fill("evenodd");
      context.beginPath();
      context.moveTo(...pixels[0]);
      for (const point of pixels.slice(1)) context.lineTo(...point);
      context.closePath();
    }
    context.lineJoin = "round";
    context.strokeStyle = "#10291e";
    context.lineWidth = 6 * scale;
    context.stroke();
    context.strokeStyle = "#64ef8d";
    context.lineWidth = 3 * scale;
    context.stroke();
    for (const [x, y] of pixels) {
      context.fillStyle = "#64ef8d";
      context.beginPath();
      context.arc(x, y, 5 * scale, 0, 2 * Math.PI);
      context.fill();
    }
  }

  function clearResult() {
    resetCropZoom();
    detection.hidden = true;
    retryScan.hidden = true;
    crop.removeAttribute("src");
    detectedCorners = null;
    value.textContent = "";
  }

  function updateSelection() {
    guide.hidden = !zoomed || points.length > 0;
    undo.disabled = !points.length;
    scanButton.hidden = points.length > 0;
    scanButton.disabled = scanning;
    blackDigits.disabled = scanning;
    scanButton.textContent = tr(zoomed ? "Scan green box" : "Scan whole photo");
    if (!scanning) note.textContent = tr(guide.hidden ? instructions[points.length]
      : blackDigits.checked ? "Center the five black digits in the green box, then scan."
      : "Drag the photo to center the digits in the green box, then scan.");
  }

  function selectWindow() {
    points = [];
    zoomed = false;
    clearResult();
    resetWindowZoom();
    photo.hidden = true;
    editor.hidden = false;
    scanButton.after(enterReading);
    paint();
    updateSelection();
  }

  function cancelScan() {
    const previous = scanRequest;
    scanRequest = null;
    scanning = false;
    previous?.abort();
  }

  async function scanWindow(corners = null) {
    cancelScan();
    const request = new AbortController();
    scanRequest = request;
    const current = () => scanRequest === request && form.isConnected && modal.open;
    const timeout = setTimeout(() => request.abort(), 30000);
    scanning = true;
    clearPhotoReading();
    if (editor.hidden) enterReadingHome.append(enterReading);
    clearResult();
    updateSelection();
    const blackOnly = blackDigits.checked;
    note.textContent = tr(corners ? "Reading the digit window…"
      : "Finding the meter digits…");
    try {
      const payload = corners
        ? {photo: meterImage(false), corners, black_digits: blackOnly}
        : {photo: meterImage(false), find_window: true, meter_kind: selectedKind()};
      const result = await api("/api/scan/meter", payload, "POST", request.signal);
      if (!current()) return;
      if (!result.preview) {
        scanning = false;
        selectWindow();
        note.textContent = tr("Could not find the digit row. Take a closer photo or frame the digits.");
        return;
      }
      editor.hidden = true;
      photo.hidden = true;
      crop.src = result.preview;
      detectedCorners = result.corners;
      const digits = result.suggestions?.[0] || "";
      const found = Boolean(digits);
      const clear = found && result.confident === true;
      if (clear && !reading.value) fillReading(digits);
      const inForm = clear && digits === reading.value;
      value.textContent = digits || tr("Reading unavailable");
      resultLabel.textContent = tr(result.tentative ? "Possible reading" : "Detected reading");
      useReading.hidden = !found || inForm;
      detection.hidden = false;
      find("select-window").before(enterReading);
      const scanNote = inForm ? "Reading filled in. You can edit it before saving."
        : clear ? "Reading detected. Your entered value is still in the form."
        : found ? "Check the digits in the close-up before using this reading."
        : "Could not confirm the digits. Enter the reading manually or take a closer photo.";
      note.textContent = localizeIssue(result.message || scanNote);
      if (!clear) detection.scrollIntoView({block: "nearest"});
    } catch (error) {
      if (!current()) return;
      scanning = false;
      selectWindow();
      retryCorners = corners;
      retryScan.hidden = false;
      const message = request.signal.aborted || error instanceof TypeError
        ? "The photo scan did not finish. Retry or enter the reading manually."
        : error.message;
      note.textContent = localizeIssue(message);
    } finally {
      clearTimeout(timeout);
      if (scanRequest === request) {
        scanRequest = null;
        scanning = false;
      }
    }
  }

  canvas.addEventListener("click", event => {
    if (scanning || points.length === 4) return;
    const bounds = canvas.getBoundingClientRect();
    const x = (event.clientX - bounds.left) / bounds.width;
    const y = (event.clientY - bounds.top) / bounds.height;
    if (x < 0 || y < 0 || x > 1 || y > 1) return;
    points.push([x, y]);
    paint();
    if (points.length === 4) scanWindow(points);
    else updateSelection();
  });
  blackDigits.addEventListener("change", updateSelection);
  retryScan.addEventListener("click", () => scanWindow(retryCorners));
  undo.addEventListener("click", () => {
    cancelScan();
    points.pop();
    paint();
    updateSelection();
  });
  scanButton.addEventListener("click", () => {
    if (scanning || points.length) return;
    if (guide.hidden) {
      scanWindow([[0, 0], [1, 0], [1, 1], [0, 1]]);
      return;
    }
    const image = canvas.getBoundingClientRect();
    const frame = guide.getBoundingClientRect();
    const left = Math.max(0, (frame.left - image.left) / image.width);
    const top = Math.max(0, (frame.top - image.top) / image.height);
    const right = Math.min(1, (frame.right - image.left) / image.width);
    const bottom = Math.min(1, (frame.bottom - image.top) / image.height);
    if (right > left && bottom > top) scanWindow([[left, top], [right, top], [right, bottom], [left, bottom]]);
  });
  find("select-window").addEventListener("click", () => {
    cancelScan();
    selectWindow();
  });
  find("rotate-window").addEventListener("click", () => {
    if (scanning || !detectedCorners) return;
    scanWindow(detectedCorners.slice(2).concat(detectedCorners.slice(0, 2)));
  });
  reading.addEventListener("input", () => { photoReading = null; });
  enterReading.addEventListener("click", () => {
    if (editor.hidden && detection.hidden) selectWindow();
    find("manual-reading").append(readingLabel);
    reading.focus({preventScroll: true});
    reading.scrollIntoView({block: "nearest"});
  });
  useReading.addEventListener("click", () => {
    fillReading(value.textContent);
    note.textContent = tr("Reading copied. You can edit it before saving.");
  });

  function scanSelectedMeter() {
    blackDigits.checked = selectedKind() === "electricity";
    blackDigits.closest("label").hidden = !blackDigits.checked;
    return scanWindow();
  }

  const meterImage = capture(form, key, async (_, current) => {
    await photo.decode();
    if (!current() || !form.isConnected || !modal.open) return "";
    canvas.width = photo.naturalWidth;
    canvas.height = photo.naturalHeight;
    photoReady = true;
    enterReading.hidden = false;
    await scanSelectedMeter();
  }, () => {
    cancelScan();
    photoReady = false;
    enterReading.hidden = true;
    enterReadingHome.append(enterReading);
    readingParent.insertBefore(readingLabel, readingNext);
    points = [];
    editor.hidden = true;
    clearPhotoReading();
    clearResult();
  });
  meterKind?.addEventListener("change", () => {
    if (photoReady) scanSelectedMeter();
  });
  return meterImage;
}

async function openTaskReadings(id) {
  const task = await api(`/api/tasks/${id}/readings`);
  const tools = task.meters.map(meter => {
    if (meter.value !== null) return `<p>${esc(label(meter.kind))} · ${esc(meter.value)} ${unit(meter.kind)}</p>`;
    if (task.due_on > currentDay() || !meter.id) return "";
    return action(meter.kind === "water" ? "Record water" : "Record electricity", "task-reading", {id: `${id}:${meter.kind}`});
  });
  const complete = task.meters.every(meter => meter.value !== null);
  dialog(tr("Room {room}", {room: task.room}), detail([
    ["Reading date", esc(task.due_on)], ...occupantFields(task).map(([title, value]) => [title, esc(value)]),
  ]) +
    `<div class="actions">${tools.join("")}${complete ? action("Mark done", "task-complete", {id, classes: "primary"}) : ""}</div>` +
    (task.due_on > currentDay() ? empty("Record these readings on the scheduled date.") : ""));
}

async function openTaskReading(key) {
  const [task, kind] = key.split(":");
  const request = await api(`/api/tasks/${task}/readings`);
  const meter = request.meters.find(item => item.kind === kind);
  if (!meter?.id || meter.value !== null) return openTaskReadings(task);
  openReading(meter.id, request.due_on, {task, meter, occupant: request});
}

function openMonthlyReading(key) {
  const [lease, day, kind] = key.split(":");
  const row = state.monthlyReadings.rooms.find(item => String(item.lease) === lease && item.on_date === day);
  const meter = row?.meters.find(item => item.kind === kind);
  if (!meter?.id || meter.value !== null || day > currentDay()) return;
  openReading(meter.id, day, {monthly: true, task: row.task, meter: {...meter, room: row.room}, occupant: row});
}

async function openInvoiceReading(key) {
  const [invoiceId, kind] = key.split(":");
  const item = await api(`/api/invoices/${invoiceId}`);
  const reading = item.meter_readings?.[kind];
  if (item.status !== "draft" || !reading?.cutoff_meter_id) {
    await openInvoice(item.id);
    return;
  }
  const meter = {id: reading.cutoff_meter_id, room: item.room, kind};
  openReading(meter.id, item.period_end, {id: item.id, meter, opening: reading.opening, opened_on: item.period_start});
}

async function openMeter(id) {
  const record = await api(`/api/meters/${id}/history`);
  const meter = record.meter;
  const active = !meter.retired_on;
  const controls = active
    ? action("Record reading", "reading", {id, classes: "primary"}) +
      action("Meter sticker", "sticker", {id}) +
      (owner() ? action("Edit location", "location", {id}) + action("Replace meter", "replace-meter", {id}) : "")
    : "";
  dialog(`${tr("Room {room}", {room: meter.room})} · ${label(meter.kind)}`,
    detail([["Physical location", meter.location ? esc(meter.location) : tx("To confirm")], ["Unit", unit(meter.kind)],
      ...(active ? [] : [["Retired", esc(meter.retired_on)]])]) +
    `<div class="actions">${controls}</div><hr class="divider"><h3>${tx("Reading history")}</h3>` +
    table(["Date", "Reading", "Type", "Photo", ""], record.readings.map(read => [
      esc(read.on_date), `${esc(read.value)} ${unit(meter.kind)}`, esc(label(read.purpose)),
      read.photo ? `<a href="/api/photos/${read.photo}" target="_blank" rel="noopener">${tx("View")}</a>` : "—",
      owner() && read.purpose === "daily" ? action("Correct", "correct-reading", {id: `${id}:${read.id}`, classes: "small"}) : "",
    ]), "No readings have been saved."), true);
}
function openSticker(id) {
  const meter = state.overview.meters.find(row => row.id === id);
  if (!meter) throw Error("Meter not found.");
  dialog(tr("QR sticker · Room {room}", {room: meter.room}), `<p>${esc(label(meter.kind))} · ${meter.location ? esc(meter.location) : tx("Location to confirm")}</p>
    <img class="qr-sticker" src="/api/meters/${id}/sticker" alt="${tx("Meter QR sticker")}">
    <p><a class="btn primary" download="room-${esc(meter.room)}-${meter.kind}.png" href="/api/meters/${id}/sticker">${tx("Download sticker")}</a></p>`);
}
function openLocation(id) {
  const meter = state.overview.meters.find(row => row.id === id);
  formDialog("Set meter location", input("Physical location", "location", meter.location, 'required maxlength="100"'),
    "Save location", async (_, values) => {
      await put(`/api/meters/${id}`, values);
      await done("Meter location saved.");
      await openMeter(id);
    });
}
function openReplacement(id) {
  const meter = state.overview.meters.find(row => row.id === id);
  formDialog("Replace meter",
    input("Replacement date", "on_date", currentDay(), dateFormat) +
    row(input("Old meter closing value", "final", "", decimalFormat),
        input("New meter opening value", "initial", "", decimalFormat)) +
    input("New meter physical location", "location", meter.location, 'required maxlength="100"'),
    "Save replacement", async (_, values) => {
      const next = await api(`/api/meters/${id}/replace`, values);
      await done("Meter replaced. Download a new QR sticker.");
      await openMeter(next.id);
    });
}
async function openCorrectReading(key) {
  const [meterId, readingId] = key.split(":").map(Number);
  const {readings} = await api(`/api/meters/${meterId}/history`);
  const reading = readings.find(record => record.id === readingId);
  formDialog("Correct reading", input("Confirmed reading", "value", reading.value, decimalFormat) +
    input("Reason", "reason", "", 'required maxlength="300"'),
    "Save correction", async (_, values) => {
      await put(`/api/readings/${readingId}`, values);
      await done("Reading corrected.");
      await openMeter(meterId);
    });
}

function agreementTenant(record) {
  const person = record.tenant_profile;
  const bank = person.bank || person.bank_holder || person.bank_account ? fields("Bank details for refunds", detail([
    ["Bank", esc(person.bank || "—")], ["Account holder", esc(person.bank_holder || "—")],
    ["Account number", esc(person.bank_account || "—")],
  ])) : "";
  return `<h3>${tx("Tenant details")}</h3>${detail([
    ["Name", esc(person.name)], ["Gender", esc(person.gender || "—")],
    ["ID number", esc(person.identity_number || "—")], ["Phone number", esc(person.phone || "—")],
    ["Telegram", esc(person.telegram || "—")],
  ])}<div class="actions">
    ${action("Edit tenant", "tenant", {id: record.tenant, classes: "small"})}
    ${person.identity_photo ? `<a class="btn small" href="/api/photos/${esc(person.identity_photo)}" target="_blank" rel="noopener">${tx("View ID photo")}</a>` : ""}
  </div>${bank}`;
}

function agreementServices(services) {
  const count = utilityKeys.length + Object.values(services.fixed).filter(item => item.enabled).length;
  const meters = utilityKeys.map(kind => {
    const item = services.metered[kind];
    const usage = item.usage != null ? `${esc(item.usage)} ${unit(kind)}` : tx("Usage unavailable");
    const last = item.as_of
      ? tx("Last reading {value} {unit} on {date}", {value: item.last_reading, unit: unit(kind), date: item.as_of})
      : tx("No reading in this period");
    return `<div class="room-service"><h4>${esc(label(kind))}</h4><strong>${usage}</strong><small>${last}</small></div>`;
  });
  const fixed = Object.entries(services.fixed).map(([kind, item]) => {
    const amount = item.price ? tx("{amount} / month", {amount: `${item.price.rate} ${item.price.currency}`}) : tx("Price to set");
    return `<div class="room-service"><h4>${esc(label(kind))}</h4><strong>${item.enabled ? amount : tx("Excluded")}</strong></div>`;
  });
  return `<hr class="divider"><h3>${tx("Services ({count} of {total})", {count, total: charges.length})}</h3>
    <p class="muted">${tx("Billing period started {date}", {date: services.period_start})}</p>
    <div class="room-services">${meters.join("")}${fixed.join("")}</div>`;
}

async function openAgreement(id) {
  const record = await api(`/api/agreements/${id}`);
  const invoices = await api(`/api/invoices?include_move_in=true&room=${encodeURIComponent(record.room)}`);
  const depositIn = money(record.deposit, record.deposit_currency);
  const held = money(record.held, record.deposit_currency);
  const tools = [];
  if (record.state === "reserved") {
    tools.push(action("Move in", "move-in", {id, classes: "primary"}), action("Cancel reservation", "cancel-booking", {id}));
    tools.push(action("Request opening readings", "opening-request", {id}));
  }
  if (record.move_in_bill) {
    tools.push(action("Print move-in bill", "print-move-in", {id, classes: "primary", icon: "print"}),
      link("Move-in PDF", `/print/move-in/${id}?pdf=true`));
  }
  if (record.state === "active") tools.push(action("Move out", "move-out", {id}));
  if (record.state !== "cancelled") tools.push(action("Services & fees", "services", {id}));
  if (record.state === "closed" && record.move_in_bill?.remaining > 0 && !record.invoices.some(item => item.status === "draft")) {
    tools.push(action("Record unused rent refund", "refund-advance", {id}));
  }
  if (["closed", "cancelled"].includes(record.state) && record.held > 0) tools.push(action("Settle deposit", "settle", {id, classes: "primary"}));
  const settlements = record.settlements.map(item => [
    esc(label(item.kind)), money(item.amount, record.deposit_currency), esc(item.on_date),
    esc(item.reason || label(item.method)),
    item.kind === "refund" ? action("Print receipt", "print-refund", {id: item.id, classes: "small"}) + " " + link("Refund PDF", `/print/refund/${item.id}?pdf=true`, "small") : "—",
  ]);
  const readingTools = ["active", "reserved"].includes(record.state) ? state.overview.meters
    .filter(meter => meter.room === record.room)
    .map(meter => action(meter.kind === "electricity" ? "Record electricity" : "Record water", "reading", {id: meter.id})) : [];
  dialog(`${tr("Room {room}", {room: record.room})} · ${record.tenant_name}`, agreementTenant(record) +
    (record.services ? agreementServices(record.services) : "") +
    `<hr class="divider"><h3>${tx("Rental agreement")}</h3>` + detail([
    ["Status", chip(record.state)], ["Floor", esc(label(record.floor || "unknown"))],
    ["Move-in", esc(record.start_on || "—")], ["Move-out", esc(record.end_on || "—")],
    ...(record.opening_task ? [["Opening readings scheduled", esc(record.opening_task.due_on)]] : []),
    ...(record.billing_start_on && record.billing_start_on !== record.start_on
      ? [["Billing begins", esc(record.billing_start_on)]] : []),
    ["Monthly rent", record.rent == null ? "—" : money(record.rent, record.rent_currency)],
    ["Billing day", esc(record.billing_day || "—")], ["Deposit received", depositIn],
    ["Deposit remaining", held],
    ...(record.move_in_bill?.advance ? [
      ["Rent received at move-in", money(record.move_in_bill.advance, record.rent_currency)],
      ["Unused rent credit", money(record.move_in_bill.remaining, record.rent_currency)],
    ] : []),
    ...(record.move_in_bill?.refund ? [["Unused rent refunded", money(record.move_in_bill.refund, record.rent_currency)]] : []),
  ]) + `<div class="actions">${[...tools, ...readingTools].join("")}</div>` + agreementDocument(record) +
    (record.vacancy ? `<p class="notice">${tx("Vacancy usage {from} → {to}", record.vacancy)} ·
       ${utilityKeys.map(key => `${esc(record.vacancy.usage[key] ?? "—")} ${unit(key)}`).join(" · ")}</p>` : "") +
    `<hr class="divider"><h3>${tx("Room invoices")}</h3>` + roomInvoiceTable(invoices) +
    `<hr class="divider"><h3>${tx("Deposit history")}</h3>` +
    table(["Action", "Amount", "Date", "Details", ""], settlements, "No deposit settlements yet."), true);
}
function agreementDocument(record) {
  if (!record.document) return "";
  const path = `/api/agreements/${record.id}/document`;
  return `<hr class="divider"><h3>${tx("Signed agreement")}</h3>
    <p class="muted">${tx("Uploaded on {date}", {date: record.document.uploaded_on})}</p>
    <div class="actions"><a class="btn" href="${path}" target="_blank" rel="noopener">${tx("View agreement")}</a>
      ${link("Download agreement", `${path}?download=true`)}</div>`;
}
function roomInvoiceTable(invoices) {
  return table(["Invoice", "Tenant", "Period", "Status", ""], invoices.map(item => [
    esc(invoiceReference(item)), esc(item.tenant_name), `${esc(item.period_start)} → ${esc(item.period_end)}`,
    chip(invoiceStatus(item)), `<div class="actions">${invoiceButtons(item)}</div>`,
  ]), "No invoices yet.");
}

async function openRoomHistory(room) {
  const query = encodeURIComponent(room);
  const [agreements, invoices] = await Promise.all([api(`/api/agreements?room=${query}`),
    api(`/api/invoices?include_move_in=true&room=${query}`)]);
  dialog(tr("Room {room}", {room}), `<h3>${tx("Rental agreements")}</h3>` +
    table(["Tenant", "Status", "Move-in", "Move-out", ""], agreements.map(item => [esc(item.tenant_name), chip(item.state),
      esc(item.start_on || "—"), esc(item.end_on || "—"), action("Open", "agreement", {id: item.id, classes: "small"}),
    ]), "Rental agreements will appear here.") + `<h3>${tx("Room invoices")}</h3>` + roomInvoiceTable(invoices), true);
}

async function requestOpeningReadings(id) {
  const record = await api(`/api/agreements/${id}`);
  formDialog("Request opening readings", input("Move-in date", "on_date", record.opening_task?.due_on || currentDay(), dateFormat),
    "Send staff task", async (_, values) => {
      await api(`/api/agreements/${id}/opening-readings/request`, values);
      await done("Meter task added for staff.");
      await openAgreement(id);
    });
}

function floorRentsOn(settings, day) {
  return settings.floor_rent_sheets.find(sheet => sheet.effective_on <= day)?.rents || settings.default_floor_rents;
}

function bindFloorRentDate(settings) {
  const form = root.querySelector("#floor-rent-settings");
  const edited = new Set();
  form.addEventListener("input", ({target}) => {
    if (target.name !== "effective_on") edited.add(target.name.split("_")[0]);
  });
  byName(form, "effective_on").addEventListener("change", ({target}) => {
    if (!target.validity.valid) return;
    const rents = floorRentsOn(settings, target.value);
    for (const floor of rentalFloors.filter(floor => !edited.has(floor))) {
      byName(form, floor).value = rents[floor].rate;
      byName(form, `${floor}_currency`).value = rents[floor].currency;
    }
  });
}

function depositFields(room) {
  const value = room?.reported_deposit == null ? "" : amount(room.reported_deposit, room.reported_currency);
  const format = room?.reported_deposit == null ? 'inputmode="decimal"' : decimalFormat;
  return row(input("Deposit received", "deposit", value, format),
    select("Deposit currency", "deposit_currency", currencies, room?.reported_currency || "USD")) +
    input("Deposit received on", "deposit_on", room ? room.reported_deposit_on || "" : currentDay(), 'type="date"');
}

function requireDepositDate(form) {
  const deposit = byName(form, "deposit");
  const update = () => { byName(form, "deposit_on").required = Number(deposit.value) > 0; };
  deposit.addEventListener("input", update);
  update();
}

async function openHandover(id, movingIn, room = null) {
  const registered = room?.needs_setup ? room : null;
  const walkIn = room && !registered;
  const [agreement, settings, tenants] = await Promise.all([
    room ? {...room, room: room.id} : api(`/api/agreements/${id}`),
    movingIn ? api("/api/settings") : null,
    walkIn ? api("/api/tenants") : null,
  ]);
  const day = registered?.reported_move_in || (movingIn && agreement.opening_task?.due_on) || currentDay();
  const baseRent = movingIn ? floorRentsOn(settings, day)[agreement.floor] : null;
  const rent = movingIn ? row(input("Monthly rent", "rent", baseRent?.rate, decimalFormat),
    select("Rent currency", "rent_currency", currencies, baseRent?.currency || "USD")) +
    input("Billing day", "billing_day", "", `type="number" min="1" max="31" placeholder="${tx("Use property setting or move-in day")}"`) : "";
  const advance = fields("Rent paid at move-in",
    row(input("Rent received", "rent_received", "", 'inputmode="decimal"'),
      input("Date received", "rent_received_on", "", 'type="date"')) +
    row(select("Payment method", "rent_method", [["cash", "Cash"], ["bank", "Bank transfer"]], "cash"),
      input("Transfer reference", "rent_reference", "", 'maxlength="100"')) +
    `<p class="muted">${tx("Use the rent currency above. The amount is credited to later rent bills.")}</p>`);
  const task = `<label class="inline"><input type="checkbox" name="staff_handover" ${walkIn ? "" : "checked"}> ${tx("Add a staff task to hand over keys and check the room")}</label>`;
  const title = walkIn ? "Register tenant" : registered ? "Set up agreement" : movingIn ? "Move in" : "Move out";
  const form = formDialog(`${tr(title)} · ${tr("Room {room}", {room: agreement.room})}`,
    (walkIn ? registrationFields(tenants) : "") +
    (registered ? detail([["Tenant", esc(registered.registered_name)]]) : "") +
    input(movingIn ? "Move-in date" : "Move-out date", movingIn ? "start_on" : "end_on",
      day, `${dateFormat} max="${currentDay()}"`) + rent +
    (room ? depositFields(registered) : "") +
    (registered ? input("Billing begins", "billing_start_on", currentDay(), dateFormat) +
      `<p class="muted">${tx("Use readings from the billing start date. Leave them blank to use saved staff readings. Earlier months will not be billed.")}</p>` : "") +
    utilityKeys.map(kind => {
      const meter = tr(kind);
      return input(tr("Confirmed {meter} reading ({unit})", {meter, unit: unit(kind)}), kind, "", movingIn ? 'inputmode="decimal"' : decimalFormat) +
        meterPhotoBox(kind);
    }).join("") +
      (movingIn && !registered ? `<p class="muted">${tx("Leave a reading blank to use the staff reading saved for the move-in date.")}</p>` + advance + task : ""),
    walkIn ? "Register tenant" : movingIn ? "Complete move-in" : "Close agreement", async (form, values) => {
      values.readings = Object.fromEntries(utilityKeys.map(kind => {
        captures[kind](false);
        return [kind, {value: values[kind]}];
      }));
      if (movingIn) {
        values.staff_handover = !registered && byName(form, "staff_handover").checked;
        values.use_staff_readings = true;
      }
      if (walkIn) {
        collectTenant(values);
        if (!Number(values.deposit)) values.deposit_on = "";
        const result = await api(`/api/rooms/${room.id}/register`, values);
        id = result.id;
      } else if (registered) {
        const {registered_tenant: tenant, reported_move_in, reported_deposit, reported_currency, reported_deposit_on} = registered;
        values.registration = {tenant, reported_move_in, reported_deposit, reported_currency, reported_deposit_on};
        const result = await api(`/api/room-registrations/${registered.id}/activate`, values);
        id = result.id;
      } else {
        await api(`/api/agreements/${id}/move-${movingIn ? "in" : "out"}`, values);
      }
      await done(movingIn ? "Move-in bill is ready to print." : "Agreement closed. Review the final invoice and deposit.");
      await openAgreement(id);
    });
  const collectTenant = walkIn ? bindRegistration(form) : null;
  if (room) requireDepositDate(form);
  if (movingIn) {
    const rentField = byName(form, "rent");
    const currencyField = byName(form, "rent_currency");
    let rentEdited = false;
    rentField.addEventListener("input", () => { rentEdited = true; });
    currencyField.addEventListener("change", () => { rentEdited = true; });
    byName(form, "start_on").addEventListener("change", event => {
      if (rentEdited || !event.target.validity.valid) return;
      const suggested = floorRentsOn(settings, event.target.value)[agreement.floor];
      rentField.value = suggested?.rate || "";
      currencyField.value = suggested?.currency || "USD";
    });
  }
  const captures = Object.fromEntries(utilityKeys.map(kind => [kind, captureMeter(form, kind, kind)]));
}
async function openServices(id) {
  const path = `/api/agreements/${id}/services`;
  const details = await api(path);
  const types = ["wifi", "trash"];
  const options = [["standard", "Use property price"], ["fixed", "Custom monthly amount"], ["off", "Exclude from bill"]];
  const form = formDialog(`${tr("Services & fees")} · ${tr("Room {room}", {room: details.room})}`,
    input("Effective date", "effective_on", details.effective_on, `${dateFormat} min="${esc(details.earliest)}"`) +
    `<p class="muted">${tx("Changes apply to billing periods starting on or after this date.")}</p>` +
    types.map(kind => `<div class="service-fee">
      ${select(label(kind), `${kind}_mode`, options, details.rules[kind].mode)}
      <small data-default-fee="${kind}"></small>
      <div data-custom-fee="${kind}">
      ${row(input(tr("{service} monthly amount", {service: label(kind)}), `${kind}_rate`, details.rules[kind].rate, decimalFormat),
        select(tr("{service} currency", {service: label(kind)}), `${kind}_currency`, currencies, details.rules[kind].currency || "KHR"))}
      </div></div>`).join(""),
    "Save services & fees", async (_, values) => {
      const rules = Object.fromEntries(types.map(kind => [kind, {
        mode: values[`${kind}_mode`], rate: values[`${kind}_rate`], currency: values[`${kind}_currency`],
      }]));
      await put(path, {effective_on: values.effective_on, ...rules});
      await done("Services & fees saved.");
      await openAgreement(id);
    });
  const date = byName(form, "effective_on");
  let edited = false;
  const refresh = (values, reset) => {
    for (const kind of types) {
      const mode = byName(form, `${kind}_mode`);
      const rate = byName(form, `${kind}_rate`);
      const currency = byName(form, `${kind}_currency`);
      const standard = values.standard[kind];
      if (reset) {
        mode.value = values.rules[kind].mode;
        rate.value = values.rules[kind].rate || "";
        currency.value = values.rules[kind].currency || standard?.currency || "KHR";
      }
      const custom = mode.value === "fixed";
      form.querySelector(`[data-custom-fee="${kind}"]`).hidden = !custom;
      rate.disabled = currency.disabled = !custom;
      form.querySelector(`[data-default-fee="${kind}"]`).textContent = standard
        ? tr("Property price {amount} per month", {amount: `${standard.rate} ${standard.currency}`})
        : tr("Set the property price in Settings.");
    }
  };
  let data = details;
  form.addEventListener("input", event => { if (event.target !== date) edited = true; });
  form.addEventListener("change", async event => {
    if (event.target !== date) {
      edited = true;
      refresh(data, false);
      return;
    }
    const on = date.value;
    if (!date.checkValidity()) return;
    try {
      const current = await api(`${path}?effective_on=${on}`);
      if (date.value !== on) return;
      data = current;
      refresh(data, !edited);
    } catch (error) { message(error.message); }
  });
  refresh(data, true);
}
async function openAdvanceRefund(id) {
  const agreement = await api(`/api/agreements/${id}`);
  formDialog("Record unused rent refund",
    detail([["Amount returned", money(agreement.move_in_bill.remaining, agreement.rent_currency)]]) +
    row(select("Method", "method", [["cash", "Cash"], ["bank", "Bank transfer"]], "cash"),
      input("Transfer reference", "reference", "", 'maxlength="100"')),
    "Save refund", async (_, values) => {
      await api(`/api/agreements/${id}/refund-advance`, values);
      await done("Unused rent refund recorded.");
      await openAgreement(id);
    });
}
function openCancel(id) {
  formDialog("Cancel reservation", `<p>${tx("The room becomes vacant. Any deposit stays on this record for settlement.")}</p>`,
    "Cancel reservation", async () => {
      await api(`/api/agreements/${id}/cancel`, {});
      await done("Reservation cancelled.");
      await openAgreement(id);
    });
}
async function openSettlement(id) {
  const lease = await api(`/api/agreements/${id}`);
  const bank = [lease.bank.bank, lease.bank.bank_holder, lease.bank.bank_account].filter(Boolean);
  const choices = lease.invoices.filter(invoice => invoice.status === "issued");
  const form = formDialog("Settle deposit", detail([
    ["Deposit remaining", money(lease.held, lease.deposit_currency)],
    ["Bank details", bank.length ? esc(bank.join(" · ")) : tx("No bank details recorded")],
  ]) + row(select("Settlement type", "kind", [["refund", "Refund"], ["deduction", "Agreed deduction"]], "refund"),
    input(tr("Amount in {currency}", {currency: lease.deposit_currency}), "amount", amount(lease.held, lease.deposit_currency), decimalFormat)) +
    input("Date", "on_date", currentDay(), dateFormat) +
    '<div data-settlement="refund">' +
      row(select("Refund method", "method", [["cash", "Cash"], ["bank", "Bank transfer"]], "cash"),
        input("Transfer reference", "reference", "", 'maxlength="100"')) +
      `<p class="muted">${tx("Confirm the bank details with the tenant and save the refund after returning the money.")}</p></div>` +
    '<div data-settlement="deduction" hidden>' +
      input("Reason for deduction", "reason", "", 'maxlength="300"') +
      select("Apply to an unpaid invoice", "invoice", [["", "Record a separate deduction"],
        ...choices.map(invoice => [invoice.id, invoiceReference(invoice)])], "") + '</div>',
    "Save settlement", async (_, values) => {
      await api(`/api/agreements/${id}/settle`, values);
      await done("Deposit settlement saved.");
      await openAgreement(id);
    });
  const switchKind = () => {
    const kind = byName(form, "kind").value;
    for (const entry of form.querySelectorAll("[data-settlement]")) {
      entry.hidden = entry.dataset.settlement !== kind;
      for (const field of entry.querySelectorAll("input, select")) field.disabled = entry.hidden;
    }
  };
  byName(form, "kind").addEventListener("change", switchKind);
  switchKind();
}

async function openInvoice(id) {
  const item = await api(`/api/invoices/${id}`);
  const status = invoiceStatus(item);
  const lines = item.lines || [];
  const meterReadings = item.status === "draft" ? Object.entries(item.meter_readings || {}) : [];
  const pending = meterReadings.filter(([kind]) => !lines.some(line => line.kind === kind))
    .map(([kind, reading]) => ({kind, opening: reading.opening, closing: reading.closing}));
  const order = ["rent", ...charges];
  const lineRows = [...lines, ...pending].sort((a, b) => order.indexOf(a.kind) - order.indexOf(b.kind)).map(line => [
    esc(label(line.kind)), esc(line.opening ?? "—"), esc(line.closing ?? "—"),
    line.usage != null ? `${esc(line.usage)} ${unit(line.kind)}` : line.prorated ? tx("{days} days", {days: `${line.days}/${line.nominal_days}`}) : "—",
    line.rate == null ? "—" : `${esc(line.rate)} ${esc(line.currency)}`,
    line.amount == null ? "—" : money(line.amount, line.currency),
  ]);
  if (item.advance_credit) {
    lineRows.push([tx("Rent paid at move-in"), "—", "—", "—", "—",
      `−${money(item.advance_credit.amount, item.advance_credit.currency)}`]);
  }
  const actions = [];
  const readingActions = meterReadings.filter(([, reading]) => reading.cutoff_meter_id)
    .map(([kind]) => action(kind === "electricity" ? "Record electricity" : "Record water", "invoice-reading",
      {id: `${item.id}:${kind}`, icon: "meter"}));
  if (readingActions.length) readingActions.push(action("Request cutoff readings", "cutoff-request", {id}));
  if (item.status === "draft" && !item.issues?.length) {
    actions.push(action("Issue invoice", "issue", {id, classes: "primary"}));
  }
  if (item.status === "issued") {
    actions.push(action("Print invoice", "print-invoice", {id, icon: "print", classes: "primary"}));
    actions.push(link("Download PDF", `/print/invoice/${id}?pdf=true`));
    if (Object.values(item.balance).some(Boolean)) actions.push(action("Record payment", "payment", {id}));
  }
  const payments = (item.payments || []).map(item => [
    esc(item.on_date), money(item.amount, item.currency), esc(label(item.method)),
    esc(item.reversed_reason || item.reference || "—"),
    !item.reversed_reason && item.method !== "deposit" ? `<div class="actions">
      ${action("Print payment receipt", "print-payment", {id: item.id, classes: "small"})}
      ${link("Download PDF", `/print/payment/${item.id}?pdf=true`, "small")}
      ${action("Reverse", "reverse-payment", {id: `${id}:${item.id}`, classes: "small"})}</div>` : "",
  ]);
  dialog(`${invoiceReference(item)} · ${tr("Room {room}", {room: item.room})}`, detail([
    ["Tenant", esc(item.tenant_name)], ["Status", chip(status)],
    ["Move-in date", esc(item.start_on)],
    ["Period", `${esc(item.period_start)} → ${esc(item.period_end)}`],
    ...(item.issued_on ? [["Issued", esc(item.issued_on)], ["Due date", esc(item.due_on)]] : []),
    ...(item.void_reason ? [["Correction reason", esc(item.void_reason)]] : []),
  ]) + (item.issues?.length ? `<ul class="notice">${item.issues.map(issue => `<li>${esc(localizeIssue(issue))}</li>`).join("")}</ul>` : "") +
  (readingActions.length ? `<div class="actions invoice-meter-actions">${readingActions.join("")}</div>` : "") +
  table(["Charge", "Opening", "Closing", "Usage", "Unit rate", "Amount"], lineRows, "No charge lines are available.") +
  (item.totals && !item.issues?.length ? `<hr class="divider">${detail([["Invoice total", twoMoney(item.totals)], ["Remaining balance", twoMoney(item.balance)]])}` : "") +
  `<div class="actions">${actions.join("")}</div>` +
  (item.status === "issued" ? `<hr class="divider"><h3>${tx("Payment history")}</h3>` +
    table(["Date", "Amount", "Method", "Reference or reason", ""], payments, "No payments recorded.") +
    fields("Correct this bill", action("Void for correction", "void-invoice", {id, classes: "negative"})) : ""), true);
}
async function openPayment(id) {
  const item = await api(`/api/invoices/${id}`);
  const options = currencies.filter(([currency]) => item.balance[currency] > 0);
  if (!options.length) throw Error("This invoice is already paid.");
  const form = formDialog("Record payment",
    detail([["Outstanding", twoMoney(item.balance)]]) +
    row(select("Currency", "currency", options, options[0][0]),
      input("Payment amount", "amount", amount(item.balance[options[0][0]], options[0][0]), decimalFormat)) +
    input("Payment date", "on_date", currentDay(), dateFormat) +
    row(select("Method", "method", [["cash", "Cash"], ["bank", "Bank transfer"]], "cash"),
      input("Transfer reference", "reference", "", 'maxlength="100"')),
    "Save payment", async (_, values) => {
      await api(`/api/invoices/${id}/pay`, values);
      await done("Payment recorded.");
      await openInvoice(id);
    });
  byName(form, "currency").addEventListener("change", event => {
    byName(form, "amount").value = amount(item.balance[event.target.value], event.target.value);
  });
  byName(form, "method").addEventListener("change", event => {
    byName(form, "reference").required = event.target.value === "bank";
  });
}
function openCorrection(id, payment = false) {
  const [invoice, paymentId] = String(id).split(":").map(Number);
  const title = payment ? "Reverse payment" : "Void invoice for correction";
  formDialog(title,
    input("Reason", "reason", "", 'required maxlength="300"'), title, async (_, values) => {
      const result = await api(payment ? `/api/payments/${paymentId}/reverse` : `/api/invoices/${invoice}/void`, values);
      await done(payment ? "Payment reversed." : "Invoice voided. A replacement draft is ready.");
      await openInvoice(result.id || invoice);
    });
}
function printDocument(kind, id) {
  const preview = window.open(`/print/${kind}/${id}`, "_blank");
  if (!preview) { message("Allow a new tab for the print preview."); return; }
  preview.addEventListener("load", async () => {
    if (!preview.location.pathname.startsWith(`/print/${kind}/`)) return;
    await preview.document.fonts.ready;
    if (!preview.closed) preview.print();
  }, {once: true});
}
function excelView() {
  const status = [["", "All agreement statuses"], ...["vacant", "reserved", "active", "closed", "cancelled"].map(key => [key, label(key)])];
  const imported = state.excel;
  const issues = imported?.result.issues || [];
  const upload = `<form id="excel-import">
  <label>${tx("Tenant workbook")}<input type="file" name="file" accept=".xlsx" required></label>
  ${select("Import mode", "mode", [["agreements", "Import rental agreements"], ["contacts", "Import room assignments and tenant details only"]],
    imported?.contactsOnly ? "contacts" : "agreements")}
  <p class="muted">${tx("Import tenant details only when deposits or opening readings still need to be confirmed.")}</p>
  <button type="submit" class="btn primary">${tx("Preview workbook")}</button> ${link("Download template", "/api/excel?template=true")}
  <p class="form-error" role="alert"></p></form>`;
  const preview = imported ? `<hr class="divider"><h3>${tx("Import preview")}</h3>
    ${imported.contactsOnly ? `<p>${tx("This import links tenant records to rooms for agreement setup.")}</p>` : ""}
    ${issues.length ? `<ul class="notice">${issues.map(issue => `<li>${esc(localizeIssue(issue))}</li>`).join("")}</ul>` : ""}
    ${table(["Room", "Tenant", "Status", ...(imported.contactsOnly ? ["Reported deposit"] : [])],
      imported.result.preview.map(row => [esc(row.room), esc(row.name), row.agreement_locked ? tx("Agreement unchanged") : chip(row.status),
        ...(imported.contactsOnly ? [row.agreement_locked ? "—" : depositPreview(row)] : [])]), "No tenant rows. The workbook may contain floor assignments only.")}
    ${issues.length ? "" : `<div class="actions">${action("Apply import", "apply-excel", {classes: "primary"})}</div>`}` : "";
  const exportForm = `<form id="excel-export">
  ${select("Floor", "floor", [["", "All floors"], ["ground", "Ground floor"], ["upper", "First floor"]], "")}
  ${select("Status", "status", status, "")}
  ${input("Moved out on or after", "moved_after", "", 'type="date"')}
  <label class="inline"><input name="full" type="checkbox"> ${tx("Include full ID and bank details")}</label>
  <div><button class="btn primary" type="submit">${tx("Download Excel register")}</button></div>
  </form>`;
  return head("Excel records", "Import meter history and manage tenant spreadsheets.") +
    panel("Import meter history", meterImportView()) +
    `<div class="split even">${panel("Import tenant records", upload + preview, link("Excel import", "#tenant-import", "small"))}${panel("Export tenant records", exportForm)}</div>`;
}
function meterImportView() {
  const result = state.meterImport?.result;
  const upload = `<form id="meter-import"><label>${tx("Meter history workbook")}
    <input type="file" name="file" accept=".xlsx" required></label>
    <p class="muted">${tx("In Meter Readings, enter the room, reading date, and the numbers shown on both meters. Leave a reading blank if you only have one.")}</p>
    <div class="actions"><button type="submit" class="btn primary">${tx("Preview meter readings")}</button>
    ${link("Download meter history template", "/api/excel/meter-history")}</div>
    <p class="form-error" role="alert"></p></form>`;
  if (!result) return upload;
  const summary = `<p>${tx("{added} new readings · {existing} already recorded", {added: result.counts.new, existing: result.counts.existing})}
    ${result.counts.new + result.counts.existing > result.preview.length ? ` · ${tx("Preview shows the first 30")}` : ""}</p>`;
  const errors = result.issue_count
    ? `<p>${tx("{count} issues to resolve", {count: result.issue_count})}</p><ul class="notice">${result.issues.map(issue => `<li>${esc(localizeIssue(issue))}</li>`).join("")}</ul>` : "";
  const rows = result.preview.map(item => [
    esc(item.room), esc(item.reading_date), esc(label(item.meter)), esc(item.value),
    tx(item.status === "new" ? "New" : "Already recorded"),
  ]);
  const save = !result.issue_count && result.counts.new
    ? `<div class="actions">${action("Import meter readings", "apply-meter-import", {classes: "primary"})}</div>` : "";
  return upload + `<hr class="divider"><h3>${tx("Meter history preview")}</h3>` + summary + errors +
    table(["Room", "Date", "Meter", "Reading", "Status"], rows, "No readings to preview.") + save;
}
function settingsView(settings) {
  const qr = settings.payment_qr ? `<p><a href="/api/photos/${settings.payment_qr}" target="_blank" rel="noopener">${tx("View saved QR")}</a></p>` : "";
  const property = `<form id="property-settings">
    ${input("Property name", "business_name", settings.business_name, 'required maxlength="100"')}
    ${input("Address", "address", settings.address, 'maxlength="280"')}
    ${input("Property phone", "phone", settings.phone, phoneFormat)}
    ${row(input("Days to pay after issue", "due_days", settings.due_days, 'type="number" min="0" max="60"'),
    input("Shared billing day", "billing_day", settings.billing_day, `type="number" min="1" max="31" placeholder="${tx("Individual billing days")}"`))}
    ${select("Partial month", "proration", [["", "Choose a billing rule"], ["daily", "Prorate by days"], ["full", "Charge full monthly fees"]], settings.proration)}
    <label>${tx("Owner payment QR")}<input type="file" name="photo" accept="image/jpeg,image/png,image/webp"></label>
    ${input("QR bank and account holder", "payment_qr_label", settings.payment_qr_label, 'maxlength="100"')}
    ${qr}
    ${qr ? `<label class="inline"><input name="remove_qr" type="checkbox"> ${tx("Remove QR from future invoices")}</label>` : ""}
    <p class="form-error" role="alert"></p>
    <div><button type="submit" class="btn primary">${tx("Save property settings")}</button></div></form>`;
  const floorRents = floorRentsOn(settings, currentDay());
  const baseRent = `<h3>${tx("Base rent by floor")}</h3><form id="floor-rent-settings">
    ${input("Effective date", "effective_on", currentDay(), dateFormat)}
    ${rentalFloors.map(floor => row(input(tr("{floor} rent per month", {floor: label(floor)}), floor,
      floorRents[floor].rate, decimalFormat),
      select("Currency", `${floor}_currency`, currencies, floorRents[floor].currency))).join("")}
    <p class="muted">${tx("The move-in date selects the suggested rent. Each agreement uses its agreed rent.")}</p>
    <p class="form-error" role="alert"></p>
    <div><button type="submit" class="btn primary">${tx("Save base rents")}</button></div></form>` +
    (settings.floor_rent_sheets.length ? table(["From", "Ground floor", "First floor"],
      settings.floor_rent_sheets.map(sheet => [esc(sheet.effective_on), ...rentalFloors.map(floor =>
        esc(`${sheet.rents[floor].rate} ${sheet.rents[floor].currency}`))]), "") : "");
  const last = settings.rates.find(rate => rate.effective_on <= currentDay())?.rates || {};
  const prices = baseRent + `<hr class="divider"><form id="rates-settings">
    ${input("Effective date", "effective_on", currentDay(), dateFormat)}
    ${charges.map(key => row(input(utilityKeys.includes(key) ? tr("{service} per {unit}", {service: label(key), unit: unit(key)}) :
      tr("{service} per month", {service: label(key)}), key, last[key]?.rate || "", decimalFormat),
      select("Currency", `${key}_currency`, currencies, last[key]?.currency || "KHR"))).join("")}
    <p class="muted">${tx("The prices in effect at the opening of a billing period apply to that period.")}</p>
    <p class="form-error" role="alert"></p>
    <div><button type="submit" class="btn primary">${tx("Save price schedule")}</button></div></form>
    <hr class="divider"><h3>${tx("Price history")}</h3>
    ${table(["From", ...charges.map(label)], settings.rates.map(sheet => [
      esc(sheet.effective_on), ...charges.map(key => `${esc(sheet.rates[key].rate)} ${esc(sheet.rates[key].currency)}`),
    ]), "No prices have been confirmed.")}`;
  return head("Settings", "Set property details, payment terms, and utility prices.") +
    `<div class="split even">${panel("Property and payment terms", property)}${panel("Utility and fixed fees", prices)}</div>` +
    panel("Backups", `<p>${tx("The backup contains property records, photos and signed agreements. Keep it private.")}</p>`,
      link("Download backup", "/api/backup", "small"));
}

function accountView(accounts, telegram) {
  const {account_id, name, username, role} = state.session;
  const profile = detail([["Name", esc(name)], ["Username", esc(username)], ["Role", tx(accountRoles[role])]]) +
    `<div class="actions">${action("Change password", "change-password")}${action("Generate personal recovery code", "personal-code")}</div>`;
  const rows = accounts?.map(account => [
    esc(account.name), esc(account.username), tx(accountRoles[account.role]),
    tx(!account.active ? "Disabled" : account.password_set ? "Active" : "Setup pending"),
    account.id === account_id ? tx("Your account") : `<div class="actions">${account.active
      ? action("Issue recovery code", "account-code", {id: account.id, classes: "small"}) : ""}
      ${action(account.active ? "Disable" : "Enable", account.active ? "disable-account" : "enable-account",
        {id: account.id, classes: "small"})}
      ${action("Delete account", "delete-account", {id: `${account.id}:${account.username}`, classes: "small negative"})}</div>`,
  ]);
  const telegramNote = developer()
    ? (telegram.linked ? "Send /start in your private bot chat to create staff or owner accounts."
      : "Link Telegram to create accounts from your private bot chat.")
    : (telegram.linked ? "Telegram is linked. Tap Recover RoomRent password in your private bot chat if you forget your password."
      : "Link your Telegram so the bot can send you a code if you forget your password.");
  const telegramPanel = telegram.available ? panel(developer() ? "Telegram account setup" : "Telegram recovery",
    `<p>${tx(telegramNote)}</p>`,
    telegram.linked ? action("Unlink Telegram", "unlink-telegram") : action("Link Telegram", "link-telegram")) : "";
  return head(developer() ? "Manage accounts" : "My account") + (rows
    ? panel("RoomRent accounts", table(["Name", "Username", "Role", "Status", "Action"], rows, ""),
      action("Add account", "add-account", {classes: "primary small", icon: "plus"}))
    : "") + panel("Sign-in details", profile) + telegramPanel;
}

function showAccountCode(result, title, instructions) {
  const content = dialog(title, `<p>${tx(instructions)}</p>${input("Username", "username", result.username, "readonly")}
    ${input("Recovery or setup code", "code", result.code, 'readonly spellcheck="false"')}`);
  modal.addEventListener("close", () => {
    content.querySelector('[name="code"]').value = "";
    content.querySelector('[name="code"]').setAttribute("value", "");
  }, {once: true});
}

function addAccount() {
  formDialog("Add account",
    input("Name", "name", "", 'required maxlength="80" autocomplete="off"') +
    input("Username", "username", "", 'required minlength="3" maxlength="40" autocapitalize="none" spellcheck="false"') +
    select("Role", "role", [["staff", "Meter staff"], ["owner", "Owner"]], "staff") + currentPassword(),
    "Create account", async (_, values) => {
      const result = await api("/api/accounts", values);
      showAccountCode(result, "Setup code", "Share this code privately with the new account holder. It expires in 24 hours.");
      await render();
    });
}

function changePassword() {
  formDialog("Change password", currentPassword() + newPasswords(), "Save new password", async (_, values) => {
    await api("/api/account/password", values);
    const {username} = state.session;
    state.session = null;
    showLogin("sign-in", {username});
    message("Password saved. Sign in with your new password.");
  });
}

function issueRecoveryCode(id) {
  const personal = id == null;
  const path = personal ? "/api/account/recovery-code" : `/api/accounts/${id}/recovery-code`;
  const title = personal ? "Generate personal recovery code" : "Issue recovery code";
  formDialog(title, `<p>${tx("A new code replaces any unused code for this account.")}</p>` + currentPassword(),
    "Generate code", async (_, values) => {
      const result = await api(path, values);
      showAccountCode(result, "Recovery code", personal
        ? "Save this code somewhere private. You can use it once within one year."
        : "Share this code privately with the account holder. It expires in 30 minutes.");
    });
}

function linkTelegram() {
  formDialog("Link Telegram", currentPassword(), "Continue", async (_, values) => {
    const {link: telegramLink} = await api("/api/account/telegram/link", values);
    dialog("Link Telegram",
      `<p>${tx("Open this link in your own Telegram and tap Start. The link expires in 10 minutes.")}</p>
       <div class="actions"><a class="btn primary" target="_blank" rel="noopener noreferrer" href="${esc(telegramLink)}">${tx("Open Telegram")}</a>
       ${action("Check connection", "check-telegram")}</div><p class="form-error" role="status" data-telegram-status></p>`);
  });
}

async function checkTelegram() {
  const status = await api("/api/account/telegram");
  if (status.linked) await done("Telegram is linked.");
  else {
    const line = modal.querySelector("[data-telegram-status]");
    if (line) line.textContent = tr("Waiting for Telegram. Tap Start in the bot chat, then check again.");
  }
}

function unlinkTelegram() {
  formDialog("Unlink Telegram", currentPassword(), "Unlink Telegram", async (_, values) => {
    await api("/api/account/telegram/unlink", values);
    await done("Telegram is unlinked.");
  });
}

function setAccountActive(id, active) {
  const caption = active ? "Enable account" : "Disable account";
  const text = active ? "This account can sign in again after it has a password."
    : "This signs the account out on all devices and cancels any unused code.";
  formDialog(caption, `<p>${tx(text)}</p>` + currentPassword(), caption, async (_, values) => {
    await put(`/api/accounts/${id}/status`, {...values, active});
    await done(active ? "Account enabled." : "Account disabled.");
  });
}

function deleteAccount(key) {
  const [id, username] = key.split(":");
  const body = `<p>${tx("Permanently delete {username}? Their sessions and recovery codes will end. Property records stay in RoomRent.", {username})}</p>` +
    input("Confirm username", "username", "", 'required maxlength="40" autocomplete="off" autocapitalize="none" spellcheck="false"') +
    currentPassword();
  const form = formDialog("Delete account", body, "Delete account", async (_, values) => {
    await api(`/api/accounts/${id}`, values, "DELETE");
    await done("Account deleted.");
  });
  form.querySelector('[type="submit"]').classList.replace("primary", "negative");
}

const handlers = {
  "set-up-account": () => showLogin("setup", {username: formValues(root.querySelector("#login-form")).username}),
  "forgot-password": () => showLogin("recovery", {username: formValues(root.querySelector("#login-form")).username}),
  "back-to-login": () => showLogin("sign-in", {username: formValues(root.querySelector("#login-form")).username}),
  "add-account": addAccount,
  "change-password": changePassword,
  "personal-code": () => issueRecoveryCode(),
  "account-code": issueRecoveryCode,
  "link-telegram": linkTelegram,
  "check-telegram": checkTelegram,
  "unlink-telegram": unlinkTelegram,
  "disable-account": id => setAccountActive(id, false),
  "enable-account": id => setAccountActive(id, true),
  "delete-account": (_, key) => deleteAccount(key),
  logout: async () => {
    await api("/api/logout", {});
    Object.assign(state, {session: null, excel: null, meterImport: null, tenantImport: null,
      billSearch: "", billFilter: "", billFrom: "", billTo: "", roomSearch: "", roomFilter: "", accountingMonth: "", accounting: null});
    showLogin();
  },
  close: () => modal.close(),
  more: openMore,
  "add-expense": () => openExpense(),
  "print-payment": id => printDocument("payment", id),
  "edit-expense": openExpense,
  floors: openFloors,
  room: (id, key) => openRoom(key),
  "room-history": (_, room) => openRoomHistory(room),
  tenant: id => openTenant(id),
  "register-room": (_, room) => openRegistration(room),
  agreement: openAgreement,
  services: openServices,
  "move-in": id => openHandover(id, true),
  "opening-request": requestOpeningReadings,
  "move-out": id => openHandover(id, false),
  "cancel-booking": openCancel,
  settle: openSettlement,
  "refund-advance": openAdvanceRefund,
  meter: openMeter,
  reading: id => openReading(id),
  "monthly-reading": (_, key) => openMonthlyReading(key),
  sticker: openSticker,
  location: openLocation,
  "replace-meter": openReplacement,
  "correct-reading": (_, key) => openCorrectReading(key),
  invoice: openInvoice,
  "bill-report": openBillReport,
  "invoice-template": editInvoiceTemplate,
  "clear-bill-dates": () => {
    state.billFrom = root.querySelector("#bill-from").value = "";
    state.billTo = root.querySelector("#bill-to").value = "";
    filterBills();
  },
  "invoice-reading": (_, key) => openInvoiceReading(key),
  "cutoff-request": async id => {
    await api(`/api/invoices/${id}/request-readings`, {});
    message("Meter task added for staff.");
  },
  payment: openPayment,
  "print-invoice": id => printDocument("invoice", id),
  "print-refund": id => printDocument("refund", id),
  "print-move-in": id => printDocument("move-in", id),
  "task-create": openTask,
  "task-readings": openTaskReadings,
  "task-reading": (_, key) => openTaskReading(key),
  "task-complete": id => closeTask(id, false),
  "task-cancel": id => closeTask(id, true),
  "void-invoice": id => openCorrection(id),
  "reverse-payment": (_, key) => openCorrection(key, true),
  generate: async () => {
    const result = await api("/api/invoices/generate", {});
    await done(result.created ? tr("{count} draft invoices created.", {count: result.created}) : "All due drafts are up to date.");
  },
  issue: id => formDialog("Issue Khmer invoice",
    `<p>${tx("Check the billing period and charges before issuing this invoice.")}</p>`, "Issue invoice", async () => {
      await api(`/api/invoices/${id}/issue`, {});
      await done("Invoice issued.");
      await openInvoice(id);
    }),
  "apply-excel": async () => {
    const current = state.excel;
    if (!current) return;
    const result = await api("/api/excel", {file: current.file, apply: true, contacts_only: current.contactsOnly});
    state.excel = result.applied ? null : {...current, result};
    await done(result.applied ? "Workbook imported." : "Review the workbook issues before importing.");
  },
  "apply-tenant-workbook": async () => {
    const current = state.tenantImport;
    if (!current?.result.preview_token) return;
    const button = root.querySelector('[data-action="apply-tenant-workbook"]');
    button.disabled = true;
    try {
      const result = await api("/api/excel/tenant-contacts", {file: current.file, apply: true,
        preview_token: current.result.preview_token});
      state.tenantImport = result.applied ? null : {...current, result};
      await done(result.applied ? "Tenant workbook imported." : "Review the workbook issues before importing.");
    } finally {
      button.disabled = false;
    }
  },
  "apply-meter-import": async () => {
    const current = state.meterImport;
    if (!current) return;
    const result = await api("/api/excel/meter-history", {file: current.file, apply: true});
    state.meterImport = result.applied ? null : {file: current.file, result};
    await done(result.applied ? tr("{count} meter readings imported.", {count: result.counts.new}) : "Review the meter history conflicts.");
  },
};

document.addEventListener("click", async event => {
  const button = event.target.closest("[data-action]");
  if (!button) return;
  const handler = handlers[button.dataset.action];
  if (!handler) return;
  try {
    await handler(Number(button.dataset.id) || null, button.dataset.id);
  } catch (error) { message(error.message); }
});
root.addEventListener("click", event => {
  const link = event.target.closest("[data-month-report]");
  if (!link) return;
  // Read the live inputs because the screen totals may still be refreshing.
  const report = link.dataset.monthReport;
  const accounting = report === "profit-loss";
  const month = root.querySelector(accounting ? "#accounting-month" : "#reading-month");
  const rate = accounting ? root.querySelector("#profit-loss-rate") : null;
  if (!month.reportValidity() || (rate && !rate.reportValidity())) {
    event.preventDefault();
    return;
  }
  link.href = monthlyPrintUrl(report, month.value || currentDay().slice(0, 7), rate?.value);
});
root.addEventListener("change", event => {
  const field = event.target;
  if (field.form?.id === "tenant-workbook-import" && field.name === "file") {
    state.tenantImport = null;
    root.querySelector("#tenant-import-preview").replaceChildren();
    return;
  }
  if (field.id === "language-select") {
    setLanguage(field.value);
    if (state.session) {
      render().then(() => root.querySelector("#language-select")?.focus()).catch(error => message(error.message));
    } else {
      const form = root.querySelector("#login-form");
      showLogin(form.dataset.mode, {...formValues(form), invited: form.dataset.invited === "true"});
      root.querySelector("#language-select")?.focus();
    }
    return;
  }
  if (field.id === "bill-filter") {
    state.billFilter = field.value;
    filterBills();
    return;
  }
  if (field.id === "tenant-details") {
    state.tenantDetails = field.checked;
    render().then(() => root.querySelector("#tenant-details")?.focus()).catch(error => message(error.message));
    return;
  }
  if (field.id === "bill-from" || field.id === "bill-to") {
    state[field.id === "bill-from" ? "billFrom" : "billTo"] = field.value;
    filterBills();
    return;
  }
  if (field.id === "room-filter") {
    state.roomFilter = field.value;
    filterRoomCards();
    return;
  }
  if (field.id === "accounting-month") {
    if (field.value && !field.validity.valid) return;
    state.accountingMonth = field.value;
    render().catch(error => message(error.message));
    return;
  }
  if (field.id === "profit-loss-rate") {
    if (!field.validity.valid) return;
    state.khrPerUsd = field.value;
    render().catch(error => message(error.message));
    return;
  }
  if (field.id === "reading-month") {
    if (!field.validity.valid) return;
    state.readingMonth = field.value;
    render().catch(error => message(error.message));
    return;
  }
  if (field.dataset.change === "room-floor") state.floor = field.value;
  else if (field.dataset.change === "meter-floor") state.meterFloor = field.value;
  else return;
  render().catch(error => message(error.message));
});
root.addEventListener("input", event => {
  if (event.target.id === "room-search") {
    state.roomSearch = event.target.value;
    filterRoomCards();
    return;
  }
  if (event.target.id !== "bill-search") return;
  state.billSearch = event.target.value;
  filterBills();
});
root.addEventListener("submit", async event => {
  const form = event.target;
  if (!["property-settings", "floor-rent-settings", "rates-settings", "excel-import", "excel-export", "meter-import", "tenant-workbook-import"].includes(form.id)) return;
  event.preventDefault();
  const values = formValues(form);
  const errorLine = form.querySelector(".form-error");
  const submit = form.querySelector('[type="submit"]');
  submit.disabled = true;
  if (errorLine) errorLine.textContent = "";
  try {
    if (form.id === "property-settings") {
      values.photo = values.photo.size ? await dataUrl(values.photo) : null;
      values.remove_qr = byName(form, "remove_qr")?.checked === true;
      await put("/api/settings", values);
      await done("Property settings saved.");
    } else if (form.id === "floor-rent-settings") {
      const rents = Object.fromEntries(rentalFloors.map(floor =>
        [floor, {rate: values[floor], currency: values[`${floor}_currency`]}]));
      await put("/api/floor-rents", {effective_on: values.effective_on, ...rents});
      await done("Base rents saved.");
    } else if (form.id === "rates-settings") {
      const fields = Object.fromEntries(charges.map(key => [key, {rate: values[key], currency: values[`${key}_currency`]}]));
      await put("/api/rates", {effective_on: values.effective_on, ...fields});
      await done("Prices saved.");
    } else if (form.id === "excel-import") {
      const file = await dataUrl(values.file);
      const contactsOnly = values.mode === "contacts";
      const result = await api("/api/excel", {file, contacts_only: contactsOnly});
      state.excel = {file, result, contactsOnly};
      await render();
    } else if (form.id === "tenant-workbook-import") {
      const file = await dataUrl(values.file);
      const result = await api("/api/excel/tenant-contacts", {file});
      state.tenantImport = {file, result};
      await render();
    } else if (form.id === "meter-import") {
      const file = await dataUrl(values.file);
      const result = await api("/api/excel/meter-history", {file});
      state.meterImport = {file, result};
      await render();
    } else {
      values.full = values.full ? "true" : "false";
      window.location.assign(`/api/excel?${new URLSearchParams(values)}`);
    }
  } catch (error) {
    if (errorLine) errorLine.textContent = localizeIssue(error.message);
    else message(error.message);
  } finally { submit.disabled = false; }
});

document.querySelector(".loading").textContent = tr("Opening RoomRent…");
if (!openPasswordLink()) openSession().catch(() => showLogin());
