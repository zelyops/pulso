const REFRESH_MS = 30_000;
const list = document.getElementById("monitors");
const errorBox = document.getElementById("error");
const upgradeBox = document.getElementById("upgrade");
const STATUS_LABEL = { up: "Up", down: "Down", unknown: "Pending" };
let user = null;
const openIncidents = new Set(); // monitors whose incident history is expanded (kept across refreshes)

function showUpgrade(message) {
  document.getElementById("upgrade-text").textContent = message;
  upgradeBox.classList.add("show");
}

// Every API error goes through here: 401 sends you to login, 402 shows the upgrade banner
function handleError(err) {
  if (err.status === 401) return (window.location.href = "/login");
  if (err.status === 402) return showUpgrade(err.message);
  errorBox.textContent = err.message;
}

function renderUser() {
  document.getElementById("email").textContent = user.email;
  const plan = document.getElementById("plan");
  plan.textContent = user.plan;
  plan.classList.toggle("pro", user.plan === "pro");
  document.getElementById("status-link").href = `/s/${user.status_slug}`;
}

function renderStats(monitors) {
  const active = monitors.filter((m) => m.is_active);
  const withUptime = active.filter((m) => m.uptime_24h != null);
  const avg = withUptime.length
    ? (withUptime.reduce((sum, m) => sum + m.uptime_24h, 0) / withUptime.length).toFixed(1) + "%"
    : "–";
  const down = active.filter((m) => m.status === "down").length;

  document.getElementById("stat-total").textContent = monitors.length;
  document.getElementById("stat-up").textContent = active.filter((m) => m.status === "up").length;
  const downEl = document.getElementById("stat-down");
  downEl.textContent = down;
  downEl.classList.toggle("down", down > 0);
  document.getElementById("stat-uptime").textContent = avg;
  document.getElementById("usage").textContent = `${monitors.length} / ${user.max_monitors} monitors on your plan`;
}

function formatInterval(seconds) {
  return seconds >= 3600 ? `${seconds / 3600} h` : `${seconds / 60} min`;
}

function renderMonitors(monitors) {
  renderStats(monitors);
  if (monitors.length === 0) {
    list.innerHTML = `<tr><td colspan="7" class="empty">No monitors yet. Add your first website above.</td></tr>`;
    return;
  }
  list.innerHTML = monitors.map((m) => `
    <tr class="${m.is_active ? "" : "paused"}">
      <td><span class="pill ${m.status}">${m.is_active ? STATUS_LABEL[m.status] : "Paused"}</span></td>
      <td>
        <div class="name">${esc(m.name)}</div><div class="url">${esc(m.url)}</div>
        ${m.last_error ? `<div class="cause">${esc(m.last_error)}</div>` : ""}
        ${m.hint ? `<div class="hint">${esc(m.hint)}</div>` : ""}
      </td>
      <td class="num hide-sm">${formatInterval(m.interval_seconds)}</td>
      <td class="num">${m.uptime_24h != null ? m.uptime_24h + "%" : "–"}</td>
      <td class="num hide-sm">${m.last_latency_ms != null ? m.last_latency_ms + " ms" : "–"}</td>
      <td class="num hide-sm muted">${timeAgo(m.last_checked_at)}</td>
      <td class="actions">
        <button class="link" data-action="incidents" data-id="${m.id}" type="button"
          aria-expanded="${openIncidents.has(m.id)}">Details</button>
        <button class="link" data-action="toggle" data-id="${m.id}" data-active="${m.is_active}" type="button">
          ${m.is_active ? "Pause" : "Resume"}</button>
        <button class="link danger" data-action="delete" data-id="${m.id}" type="button"
          aria-label="Delete ${esc(m.name)}">Delete</button>
      </td>
    </tr>
    ${openIncidents.has(m.id) ? `<tr class="incidents-row"><td colspan="7" id="incidents-${m.id}">
      <p class="muted">Loading…</p></td></tr>` : ""}`).join("");
  openIncidents.forEach(loadIncidents);
}

function formatDuration(seconds) {
  if (seconds < 60) return `${seconds} s`;
  if (seconds < 3600) return `${Math.round(seconds / 60)} min`;
  const h = Math.floor(seconds / 3600);
  return `${h} h ${Math.round((seconds % 3600) / 60)} min`;
}

function renderIncident(i) {
  const end = i.resolved_at ? new Date(i.resolved_at) : new Date();
  const duration = formatDuration(Math.floor((end - new Date(i.started_at)) / 1000));
  let summary = "";
  if (i.ai_summary) {
    summary = `<div class="ai-summary"><span class="ai-badge">AI-generated</span>${esc(i.ai_summary)}</div>`;
  } else if (i.resolved_at && user.plan !== "pro") {
    summary = `<div class="ai-summary locked">AI incident summaries are available on the Pro plan.</div>`;
  }
  return `
    <li class="incident">
      <div class="incident-head">
        <span class="pill ${i.resolved_at ? "up" : "down"}">${i.resolved_at ? "Resolved" : "Ongoing"}</span>
        <span class="mono">${new Date(i.started_at).toLocaleString()}</span>
        <span class="muted mono">${duration}</span>
      </div>
      <div class="cause">${esc(i.cause || "Unknown cause")}</div>
      ${i.hint ? `<div class="hint">${esc(i.hint)}</div>` : ""}
      ${summary}
    </li>`;
}

const fmt = (value, unit = "", digits = 0) => (value == null ? "–" : `${Number(value).toFixed(digits)}${unit}`);

function renderAnalytics(a) {
  const tiles = [
    [`Uptime ${a.days}d`, fmt(a.uptime_pct, "%", 2)],
    ["p95 latency", fmt(a.p95_latency_ms, " ms")],
    ["Incidents", a.incidents],
    ["MTTR", a.mttr_seconds == null ? "–" : formatDuration(Math.round(a.mttr_seconds))],
    [`Days below ${a.sla_target_pct}%`, a.sla_breach_days],
  ];
  const bars = a.daily.map((d) => {
    const state = d.uptime_pct == null ? "none" : d.uptime_pct >= a.sla_target_pct ? "ok" : "bad";
    const label = d.uptime_pct == null
      ? `${d.day}: no data`
      : `${d.day}: ${d.uptime_pct}% uptime, p95 ${fmt(d.p95_latency_ms, " ms")}, ${d.checks} checks`;
    return `<span class="bar ${state}" title="${esc(label)}"></span>`;
  }).join("");
  return `
    <div class="analytics">
      <div class="mini-stats">${tiles.map(([label, value]) =>
        `<div><div class="value">${value}</div><div class="label">${label}</div></div>`).join("")}</div>
      <div class="bars" aria-label="Daily uptime, last ${a.days} days (UTC)">${bars}</div>
      <div class="bars-legend muted"><span>${a.daily[0].day}</span><span>Daily uptime (UTC) · hover a bar</span><span>Today</span></div>
    </div>`;
}

function renderAnomalies(anomalies) {
  if (!anomalies.length) return "";
  const items = anomalies.map((a) => `
    <li><span class="mono">${new Date(a.detected_at).toLocaleString()}</span>
      <span class="mono anomaly-value">${a.latency_ms} ms</span>
      <span class="muted">usual ~${a.baseline_ms} ms · z = ${a.z_score}</span></li>`).join("");
  return `<h3 class="panel-title">Latency anomalies</h3>
    <p class="muted panel-note">Responses much slower than this site's recent normal, while it was still up.</p>
    <ul class="anomalies">${items}</ul>`;
}

async function loadIncidents(id) {
  try {
    const [analytics, incidents, anomalies] = await Promise.all([
      api(`/monitors/${id}/analytics`),
      api(`/monitors/${id}/incidents`),
      api(`/monitors/${id}/anomalies`),
    ]);
    const cell = document.getElementById(`incidents-${id}`);
    if (!cell) return; // the panel was closed while loading
    cell.innerHTML = renderAnalytics(analytics) + renderAnomalies(anomalies) + (incidents.length
      ? `<h3 class="panel-title">Incidents</h3><ul class="incidents">${incidents.map(renderIncident).join("")}</ul>`
      : `<p class="muted">No incidents. This monitor has not gone down yet.</p>`);
  } catch (err) {
    handleError(err);
  }
}

async function load() {
  try {
    user = user ?? (await api("/auth/me"));
    renderUser();
    renderMonitors(await api("/monitors"));
  } catch (err) {
    handleError(err);
  }
}

document.getElementById("add-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  errorBox.textContent = "";
  const button = document.getElementById("add");
  button.disabled = true;
  try {
    await api("/monitors", {
      method: "POST",
      body: {
        name: document.getElementById("name").value.trim(),
        url: document.getElementById("url").value.trim(),
        interval_seconds: Number(document.getElementById("interval").value),
      },
    });
    event.target.reset();
    upgradeBox.classList.remove("show");
    await load();
  } catch (err) {
    handleError(err);
  } finally {
    button.disabled = false;
  }
});

// One listener for every button in the table (event delegation)
list.addEventListener("click", async (event) => {
  const button = event.target.closest("button[data-action]");
  if (!button) return;
  const id = Number(button.dataset.id);
  if (button.dataset.action === "incidents") {
    openIncidents.has(id) ? openIncidents.delete(id) : openIncidents.add(id);
    return load();
  }
  try {
    if (button.dataset.action === "delete") {
      if (!confirm("Delete this monitor and its history?")) return;
      openIncidents.delete(id);
      await api(`/monitors/${id}`, { method: "DELETE" });
    } else {
      await api(`/monitors/${id}`, { method: "PATCH", body: { is_active: button.dataset.active !== "true" } });
    }
    await load();
  } catch (err) {
    handleError(err);
  }
});

document.getElementById("logout").addEventListener("click", async () => {
  await api("/auth/logout", { method: "POST" }).catch(() => {});
  window.location.href = "/login";
});

load();
setInterval(load, REFRESH_MS);
