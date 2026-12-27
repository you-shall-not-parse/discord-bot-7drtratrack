const VIEWS = new Set(["my-performance", "overview", "personnel", "server-status", "upcoming", "war-diary", "highlights", "statistics", "all-time-leaderboard", "leaderboard-2027", "global-ratings", "player-progression", "directory", "building-inspectors", "scorecards", "knowledge-base"]);
function resolveView(view) {
  if (view === "my-progress") return "my-performance";
  return VIEWS.has(view) ? view : "overview";
}
const requestedView = location.hash.slice(1) || new URLSearchParams(location.search).get("view");
const state = { data: null, view: resolveView(requestedView), eventLayout: "list" };
const warBoards = [
  { prefix: "war-kills", field: "kills_leaderboard", sort: { key: "kills", direction: "desc" } },
  { prefix: "war-2027", field: "leaderboard_2027", sort: { key: "kills", direction: "desc" } }
];
const WAR_LEADERBOARD_COLUMNS = [
  ["rank", "Rank"], ["name", "Player"], ["kills", "Kills"], ["deaths", "Deaths"],
  ["kd", "K/D"], ["kills_per_minute", "KPM"], ["vehicles_destroyed", "Vehicles destroyed"], ["combat", "Combat"],
  ["offense", "Offensive"], ["defense", "Defensive"], ["support", "Support"], ["matches", "Matches"]
];
let gameRequestOptions = null;
let knowledgeArticles = [];
const $ = selector => document.querySelector(selector);

const escapeHtml = value => String(value ?? "").replace(/[&<>'"]/g, character => ({
  "&": "&amp;", "<": "&lt;", ">": "&gt;", "'": "&#39;", '"': "&quot;"
}[character]));

function safeExternalUrl(value) {
  try {
    const url = new URL(String(value || ""));
    return url.protocol === "https:" ? url.href : "";
  } catch {
    return "";
  }
}

function safeDiscordMediaUrl(value) {
  const safeUrl = safeExternalUrl(value);
  if (!safeUrl) return "";
  const hostname = new URL(safeUrl).hostname.toLowerCase();
  return hostname === "cdn.discordapp.com" || hostname === "media.discordapp.net" || hostname.endsWith(".discordapp.net")
    ? safeUrl
    : "";
}

function externalLink(url, label, className = "detail-button") {
  const safeUrl = safeExternalUrl(url);
  return safeUrl
    ? `<a class="${className}" href="${escapeHtml(safeUrl)}" target="_blank" rel="noopener noreferrer">${escapeHtml(label)}</a>`
    : "";
}

function statsDate(value, statsUrl) {
  const label = escapeHtml(value || "—");
  const safeUrl = safeExternalUrl(statsUrl);
  return safeUrl
    ? `<a class="match-date" href="${escapeHtml(safeUrl)}" target="_blank" rel="noopener noreferrer" title="Open match stats">${label}</a>`
    : `<span class="match-date">${label}</span>`;
}

function applyMapBackgrounds() {
  document.querySelectorAll("[data-map-image]").forEach(card => {
    try {
      const url = new URL(card.dataset.mapImage, location.origin);
      if (url.origin === location.origin && url.pathname.startsWith("/assets/maps/")) {
        card.style.backgroundImage = `url("${url.href.replace(/["\\]/g, "")}")`;
      }
    } catch {
      // Keep the card's fallback gradient when an image URL is invalid.
    }
  });
}

function formatDate(value, options = {}) {
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "Date TBC" : date.toLocaleString("en-GB", {
    weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", ...options
  });
}

function formatDuration(value) {
  const seconds = Number(value);
  if (!Number.isFinite(seconds) || seconds <= 0) return "—";
  const hours = Math.floor(seconds / 3600);
  const minutes = Math.floor((seconds % 3600) / 60);
  return hours ? `${hours}h ${String(minutes).padStart(2, "0")}m` : `${minutes}m`;
}

function emptyState(message) {
  return `<div class="inline-empty">${escapeHtml(message)}</div>`;
}

async function loadDashboard() {
  const initialLoad = state.data === null;
  $("#loading").hidden = !initialLoad;
  $("#error").hidden = true;
  if (initialLoad) showView(state.view, false);
  try {
    const response = await fetch("/api/dashboard", {
      headers: { Accept: "application/json" },
      signal: AbortSignal.timeout(20_000)
    });
    if (response.status === 401) {
      location.assign(`/login?next=${encodeURIComponent(location.pathname + location.search + location.hash)}`);
      return;
    }
    if (!response.ok) throw new Error(response.status === 503 ? "The bot is still connecting to Discord." : `Service returned ${response.status}.`);
    state.data = await response.json();
    render();
    $("#sync-status").dataset.state = "online";
    $("#sync-status").textContent = "Live from Discord";
    $("#last-updated").textContent = `LAST SYNC ${new Date(state.data.generated_at).toLocaleString("en-GB")}`;
  } catch (error) {
    $("#loading").hidden = true;
    $("#error").hidden = !initialLoad;
    $("#error-message").textContent = error.name === "TimeoutError"
      ? "The live report took too long to respond. Please try again."
      : error.message;
    $("#sync-status").dataset.state = initialLoad ? "offline" : "stale";
    $("#sync-status").textContent = initialLoad ? "Connection interrupted" : "Showing last field report";
  }
}

function render() {
  $("#loading").hidden = true;
  const traineeTotal = state.data.trainee_tracks.reduce((sum, track) => sum + track.summary.total, 0);
  $("#rollcall-count").textContent = state.data.rollcalls.length;
  $("#trainee-count").textContent = traineeTotal;
  $("#personnel-count").textContent = traineeTotal;
  $("#event-count").textContent = state.data.events.length;
  $("#match-event-count").textContent = state.data.events.length;
  $("#highlight-count").textContent = (state.data.highlights || []).length;
  renderOverview();
  renderServerStatus();
  renderRollcalls();
  renderTrainees();
  renderEvents();
  renderWarDiary();
  warBoards.forEach(renderWarDiaryLeaderboard);
  renderHighlights();
  renderLeaderboards();
  applyMapBackgrounds();
  showView(state.view, false);
}

async function apiJson(url, options = {}) {
  const response = await fetch(url, { ...options, headers: { Accept: "application/json", ...(options.headers || {}) } });
  if (response.status === 401) {
    location.assign(`/login?next=${encodeURIComponent(location.pathname + location.search + location.hash)}`);
    throw new Error("Authentication required.");
  }
  const payload = await response.json();
  if (!response.ok) throw new Error(payload.error || `Request returned ${response.status}.`);
  return payload;
}

async function loadSupportingFeatures() {
  await Promise.allSettled([loadGameRequestOptions(), loadBuildingReportHistory(), loadKnowledgeBase()]);
}

async function loadGameRequestOptions() {
  if (!gameRequestOptions) {
    try { gameRequestOptions = await apiJson("/api/game-request-options", { signal: AbortSignal.timeout(25_000) }); renderGameRequestFields(); }
    catch (error) { $("#game-request-status").textContent = error.message; }
  }
}

async function loadKnowledgeBase() {
  if (!knowledgeArticles.length) {
    try {
      knowledgeArticles = (await apiJson("/api/knowledge-base")).articles || [];
      renderKnowledgeBase("");
    } catch (error) { $("#knowledge-status").textContent = error.message; }
  }
}

function renderGameRequestFields() {
  if (!gameRequestOptions) return;
  const kind = $("#game-request-kind").value;
  const servers = kind === "map" ? gameRequestOptions.map_servers : gameRequestOptions.admin_cam_servers;
  const serverSelect = $("#game-request-server");
  const selected = serverSelect.value;
  serverSelect.innerHTML = Object.entries(servers).map(([value, label]) => `<option value="${escapeHtml(value)}">${escapeHtml(label)}</option>`).join("");
  if (servers[selected]) serverSelect.value = selected;
  $("#map-request-fields").hidden = kind !== "map";
  $("#admin-cam-request-fields").hidden = kind !== "admin_cam";
  $("#game-request-map").required = kind === "map";
  $("#game-request-submit").disabled = false;
  renderMapOptions();
  if (!gameRequestOptions.member_resolved) $("#game-request-status").textContent = "Use 'I am' at the top of the page to select yourself.";
}

function renderMapOptions() {
  if (!gameRequestOptions || $("#game-request-kind").value !== "map") return;
  const maps = gameRequestOptions.maps[$("#game-request-server").value] || [];
  $("#game-request-map").innerHTML = maps.map(map => `<option value="${escapeHtml(map.rcon_name)}">${escapeHtml(map.label)}</option>`).join("");
  $("#game-request-submit").disabled = maps.length === 0;
  if (!maps.length) {
    $("#game-request-map").innerHTML = '<option value="">Map catalogue unavailable</option>';
    $("#game-request-status").textContent = "The map catalogue is unavailable. Try again shortly.";
  }
  renderMidpointOptions();
}

function renderMidpointOptions() {
  const maps = gameRequestOptions?.maps[$("#game-request-server").value] || [];
  const map = maps.find(item => item.rcon_name === $("#game-request-map").value);
  const midpoints = map?.midpoints || [];
  $("#midpoint-request-fields").hidden = !midpoints.length;
  $("#game-request-midpoint").innerHTML = '<option value="">Any midpoint (normal map change)</option>' + midpoints.map(name => `<option value="${escapeHtml(name)}">${escapeHtml(name)}</option>`).join("");
}

async function loadBuildingReportHistory() {
  try {
    const reports = (await apiJson("/api/building-inspector-reports")).reports || [];
    $("#building-report-history").innerHTML = reports.length ? `<div class="report-history-grid">${reports.map(report => `<article class="report-history-card">
      <span class="card-kicker">${escapeHtml(report.reference)}</span><h4>${escapeHtml(report.status)}</h4>
      <div class="report-meta"><span>${escapeHtml(report.category)}</span><span>${escapeHtml(report.severity)}</span><span>${escapeHtml(new Date(report.created_at).toLocaleDateString("en-GB"))}</span></div>
      <p><strong>${escapeHtml(report.location)}</strong>\n${escapeHtml(report.description)}</p>
    </article>`).join("")}</div>` : emptyState("You have not submitted any building reports yet.");
  } catch (error) { $("#building-report-history").innerHTML = emptyState(error.message); }
}

function renderKnowledgeBase(query) {
  const wanted = query.trim().toLowerCase();
  const articles = knowledgeArticles.filter(article => !wanted || `${article.title} ${article.category} ${(article.keywords || []).join(" ")} ${article.summary} ${article.content}`.toLowerCase().includes(wanted));
  $("#knowledge-status").textContent = `${articles.length} article${articles.length === 1 ? "" : "s"}${wanted ? ` matching “${query.trim()}”` : " available"}.`;
  $("#knowledge-grid").innerHTML = articles.map(article => `<article class="knowledge-card"><span class="card-kicker">${escapeHtml(article.category)}</span><h3>${escapeHtml(article.title)}</h3><p>${escapeHtml(article.summary)}</p><details><summary>Read guide</summary><p>${escapeHtml(article.content)}</p></details></article>`).join("") || emptyState("No knowledge-base articles matched your search.");
}

function renderOverview() {
  const nextEvent = state.data.events[0];
  const eventCard = nextEvent ? `
    <article class="feature-card">
      <span class="card-kicker">NEXT EVENT</span><h3>${escapeHtml(nextEvent.name)}</h3>
      <p>${escapeHtml(formatDate(nextEvent.start_time))}${nextEvent.location ? ` · ${escapeHtml(nextEvent.location)}` : ""}</p>
      ${externalLink(nextEvent.url, "Open in Discord")}
    </article>` : `<article class="feature-card"><span class="card-kicker">NEXT EVENT</span><h3>Nothing scheduled</h3><p>No upcoming Discord events are currently listed.</p></article>`;

  const lastResult = state.data.war_diary.recent[0];
  const resultCard = lastResult ? `
    <article class="feature-card latest-result-card"${lastResult.map_image ? ` data-map-image="${escapeHtml(lastResult.map_image)}"` : ""}>
      <span class="card-kicker">LATEST WAR-DIARY RESULT</span><h3>7DR ${escapeHtml(lastResult.score)} ${escapeHtml(lastResult.opponent)}</h3>
      <p>${statsDate(lastResult.date || "Date unavailable", lastResult.stats_url)} · ${escapeHtml(lastResult.map)}</p>
      <span class="result ${escapeHtml(lastResult.outcome)}">${escapeHtml(lastResult.outcome)}</span>
    </article>` : `<article class="feature-card"><span class="card-kicker">LATEST WAR-DIARY RESULT</span><h3>No result recorded</h3><p>The latest submitted match will appear here.</p></article>`;

  const holders = state.data.botr.holders;
  const ratCard = `<article class="feature-card rat-card"><span class="card-kicker">RAT OF THE WEEK</span><h3>${holders.length ? holders.map(escapeHtml).join(" · ") : "Awaiting a winner"}</h3><p>${holders.length ? "Current holder of the Rat Of The Week Discord role." : "No current member has the configured role."}</p></article>`;
  $("#overview-grid").innerHTML = eventCard + resultCard + ratCard;

  const links = [
    ["history", "Historical stats", "Browse previous HLL server matches"],
    ["stats", "7DR live stats", "View the live HLL scoreboard"],
    ["kofi", "Support us on Ko-fi", "Help support the 7th Armoured Division"],
    ["merch", "7DR merch", "Visit the clan merchandise store"],
    ["twitch", "7DR Twitch", "Watch clan live streams"]
  ];
  $("#quick-links").innerHTML = links.map(([key, title, description]) => {
    const url = safeExternalUrl(state.data.external_links[key]);
    return url ? `<a class="external-card" href="${escapeHtml(url)}" target="_blank" rel="noopener noreferrer">
      <span class="card-kicker">EXTERNAL LINK</span><strong>${escapeHtml(title)}</strong><small>${escapeHtml(description)}</small><b aria-hidden="true">↗</b></a>`
      : `<div class="external-card disabled"><span class="card-kicker">LINK TBC</span><strong>${escapeHtml(title)}</strong><small>${escapeHtml(description)}</small></div>`;
  }).join("");
}

function renderServerStatus() {
  const cards = state.data.server_status.map(server => {
    if (server.source === "discord_webhook") {
      const imageUrl = safeDiscordMediaUrl(server.image_url);
      const fields = (server.fields || []).map(field => `
        <div class="webhook-field ${field.inline ? "inline" : ""}"><small>${escapeHtml(field.name)}</small><strong>${escapeHtml(field.value)}</strong></div>`).join("");
      return `<article class="webhook-status-card"${imageUrl ? ` data-server-image="${escapeHtml(imageUrl)}"` : ""}>
        <div class="webhook-card-shade"></div><div class="webhook-card-content">
          <span class="card-kicker">DISCORD WEBHOOK · LIVE STATUS</span><h3>${escapeHtml(server.name)}</h3>
          ${server.content ? `<p class="webhook-copy">${escapeHtml(server.content)}</p>` : ""}
          ${server.description ? `<p class="webhook-copy">${escapeHtml(server.description)}</p>` : ""}
          ${fields ? `<div class="webhook-fields">${fields}</div>` : ""}
          ${server.footer ? `<small class="webhook-footer">${escapeHtml(server.footer)}</small>` : ""}
        </div></article>`;
    }
    return `<article class="feature-card server-card">
      <div class="feature-card-top"><span class="card-kicker">SERVER STATUS</span><span class="badge ${server.available ? "online" : "warn"}">${server.available ? "Online" : "Unavailable"}</span></div>
      <h3>${escapeHtml(server.name)}</h3><p>${server.available ? escapeHtml(server.map) : "Live data could not be reached."}</p>
      <div class="mini-stats"><span><strong>${server.players ?? "—"}</strong> players</span><span><strong>${formatDuration(server.time_remaining_seconds)}</strong> remaining</span></div>
    </article>`;
  }).join("");
  $("#server-grid").innerHTML = cards || emptyState("No server-status webhook or HLL backend is currently available.");
  document.querySelectorAll("[data-server-image]").forEach(card => {
    const imageUrl = safeDiscordMediaUrl(card.dataset.serverImage);
    if (imageUrl) card.style.backgroundImage = `url("${imageUrl.replace(/["\\]/g, "")}")`;
  });
}

function renderRollcalls() {
  $("#rollcall-grid").innerHTML = state.data.rollcalls.map((rollcall, index) => `
    <article class="ops-card" data-index="0${index + 1}">
      <div class="card-top"><div><span class="card-kicker">${escapeHtml(rollcall.week)}</span><h3>${escapeHtml(rollcall.title)}</h3></div><span class="badge ${rollcall.locked ? "" : "warn"}">${rollcall.locked ? "Locked" : "Open"}</span></div>
      <div class="stats"><div class="stat"><strong>${rollcall.summary.total}</strong><small>Expected</small></div><div class="stat"><strong>${rollcall.summary.attending}</strong><small>Attending</small></div><div class="stat"><strong>${rollcall.summary.missing}</strong><small>Missing</small></div></div>
      <div class="progress"><span style="width:${rollcall.summary.rate}%"></span></div>
      <div class="card-footer"><span>${rollcall.summary.rate}% response · ${rollcall.departed_count} archived</span><a class="detail-button" href="/rollcalls/${encodeURIComponent(rollcall.key)}">Full report</a></div>
    </article>`).join("") || emptyState("No roll calls are configured.");
}

function renderTrainees() {
  $("#trainee-grid").innerHTML = state.data.trainee_tracks.map((track, index) => {
    const rate = track.summary.total ? Math.round(track.summary.current / track.summary.total * 100) : 100;
    return `<article class="ops-card" data-index="0${index + 1}">
      <div class="card-top"><div><span class="card-kicker">${track.behind_after_days}-DAY TRAINING WINDOW</span><h3>${escapeHtml(track.title)}</h3></div><span class="badge ${track.summary.behind ? "warn" : ""}">${track.summary.behind ? `${track.summary.behind} overdue` : "On track"}</span></div>
      <div class="stats"><div class="stat"><strong>${track.summary.total}</strong><small>Trainees</small></div><div class="stat"><strong>${track.summary.current}</strong><small>Current</small></div><div class="stat"><strong>${track.summary.behind}</strong><small>Behind</small></div></div>
      <div class="progress"><span style="width:${rate}%"></span></div>
      <div class="card-footer"><span>${track.check_labels.map(escapeHtml).join(" · ")}</span><a class="detail-button" href="/trainees/${encodeURIComponent(track.key)}">Open tracker</a></div>
    </article>`;
  }).join("") || emptyState("No trainee tracks are configured.");
}

function renderEvents() {
  const events = state.data.events || [];
  $("#event-grid").innerHTML = events.map(event => `
    <article class="event-card">
      <time datetime="${escapeHtml(event.start_time)}"><strong>${escapeHtml(new Date(event.start_time).toLocaleDateString("en-GB", { day: "2-digit" }))}</strong><span>${escapeHtml(new Date(event.start_time).toLocaleDateString("en-GB", { month: "short" }))}</span></time>
      <div><span class="card-kicker">${event.status === "active" ? "LIVE NOW" : escapeHtml(formatDate(event.start_time))}</span><h3>${escapeHtml(event.name)}</h3><p>${event.location ? escapeHtml(event.location) : "Location TBC"}${event.interested ? ` · ${event.interested} interested` : ""}</p></div>
      ${externalLink(event.url, "Discord")}
    </article>`).join("") || emptyState("No upcoming Discord events are scheduled.");
  $("#event-calendar").innerHTML = renderEventCalendar(events);
  applyEventLayout();
}

function localDateKey(date) {
  return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, "0")}-${String(date.getDate()).padStart(2, "0")}`;
}

function renderEventCalendar(events) {
  if (!events.length) return emptyState("No upcoming Discord events are scheduled.");
  const months = new Map();
  events.forEach(event => {
    const date = new Date(event.start_time);
    if (Number.isNaN(date.getTime())) return;
    const monthKey = `${date.getFullYear()}-${date.getMonth()}`;
    if (!months.has(monthKey)) months.set(monthKey, { year: date.getFullYear(), month: date.getMonth(), events: [] });
    months.get(monthKey).events.push({ ...event, date });
  });
  const weekdays = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
  const todayKey = localDateKey(new Date());
  return [...months.values()].map(group => {
    const byDay = new Map();
    group.events.forEach(event => {
      const key = localDateKey(event.date);
      if (!byDay.has(key)) byDay.set(key, []);
      byDay.get(key).push(event);
    });
    const firstDay = new Date(group.year, group.month, 1);
    const leadingBlanks = (firstDay.getDay() + 6) % 7;
    const daysInMonth = new Date(group.year, group.month + 1, 0).getDate();
    const cells = Array.from({ length: leadingBlanks }, () => '<div class="calendar-day outside" aria-hidden="true"></div>');
    for (let day = 1; day <= daysInMonth; day += 1) {
      const date = new Date(group.year, group.month, day);
      const key = localDateKey(date);
      const dayEvents = byDay.get(key) || [];
      const eventLinks = dayEvents.map(event => {
        const url = safeExternalUrl(event.url);
        const label = `<time>${escapeHtml(event.date.toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" }))}</time><span>${escapeHtml(event.name)}</span>`;
        return url
          ? `<a class="calendar-event${event.status === "active" ? " active" : ""}" href="${escapeHtml(url)}" target="_blank" rel="noopener noreferrer" title="${escapeHtml(event.name)}">${label}</a>`
          : `<div class="calendar-event${event.status === "active" ? " active" : ""}" title="${escapeHtml(event.name)}">${label}</div>`;
      }).join("");
      cells.push(`<div class="calendar-day${key === todayKey ? " today" : ""}${dayEvents.length ? " has-events" : ""}"><span class="calendar-day-number">${day}</span><div class="calendar-day-events">${eventLinks}</div></div>`);
    }
    const trailingBlanks = (7 - ((leadingBlanks + daysInMonth) % 7)) % 7;
    for (let blank = 0; blank < trailingBlanks; blank += 1) cells.push('<div class="calendar-day outside" aria-hidden="true"></div>');
    return `<section class="calendar-month"><h3>${escapeHtml(firstDay.toLocaleDateString("en-GB", { month: "long", year: "numeric" }))}</h3><div class="calendar-grid"><div class="calendar-weekdays">${weekdays.map(day => `<span>${day}</span>`).join("")}</div>${cells.join("")}</div></section>`;
  }).join("") || emptyState("No upcoming Discord events have valid dates.");
}

function applyEventLayout() {
  const calendar = state.eventLayout === "calendar";
  $("#event-grid").hidden = calendar;
  $("#event-calendar").hidden = !calendar;
  $("#event-view-toggle").textContent = calendar ? "Switch to list view" : "Switch to calendar view";
  $("#event-view-toggle").setAttribute("aria-pressed", String(calendar));
}

function opponentTable(rows) {
  if (!rows.length) return emptyState("No recorded results yet.");
  const body = rows.map(row => `<tr><td>${escapeHtml(row.name)}</td><td>${row.played}</td><td>${row.wins}</td><td>${row.losses}</td></tr>`).join("");
  const headers = ["Opponent", "P", "W", "L"];
  return `<div class="table-wrap"><table><thead><tr>${headers.map(header => `<th>${header}</th>`).join("")}</tr></thead><tbody>${body}</tbody></table></div>`;
}

function mapTable(rows) {
  if (!rows.length) return emptyState("No recorded results yet.");
  const sideLabels = { axis: "Axis", allies: "Allies", unknown: "Unknown" };
  const body = rows.map(row => `<tr><td>${escapeHtml(row.name)}</td><td>${sideLabels[row.side] || "Unknown"}</td><td><strong>${row.wins}&ndash;${row.losses}</strong></td><td>${row.played}</td><td>${row.draws}</td><td>${Number(row.win_rate).toLocaleString("en-GB", { maximumFractionDigits: 1 })}%</td></tr>`).join("");
  const headers = ["Map", "Side", "W–L", "P", "D", "Win %"];
  return `<div class="table-wrap"><table><thead><tr>${headers.map(header => `<th>${header}</th>`).join("")}</tr></thead><tbody>${body}</tbody></table></div>`;
}

function resultCards(rows) {
  if (!rows.length) return emptyState("No recorded results yet.");
  return `<div class="match-result-grid">${rows.map(row => `
    <article class="match-result-card"${row.map_image ? ` data-map-image="${escapeHtml(row.map_image)}"` : ""}>
      <div class="match-result-content">
        <div class="match-result-top">${statsDate(row.date, row.stats_url)}<span class="result ${escapeHtml(row.outcome)}">${escapeHtml(row.outcome)}</span></div>
        <h4><span>7DR</span> ${escapeHtml(row.score)} ${escapeHtml(row.opponent)}</h4>
        <small>${escapeHtml(row.map)}${row.midpoint ? ` · ${escapeHtml(row.midpoint)}` : ""} · ${row.side === "allies" ? "7DR played Allies" : row.side === "axis" ? "7DR played Axis" : "Side unknown"}</small>
      </div>
    </article>`).join("")}</div>`;
}

function renderWarDiary() {
  const diary = state.data.war_diary;
  $("#war-record").textContent = `${diary.summary.wins}W · ${diary.summary.losses}L`;
  $("#war-summary").innerHTML = `
    <div class="stat"><strong>${diary.summary.played}</strong><small>Played</small></div>
    <div class="stat"><strong>${diary.summary.wins}</strong><small>Wins</small></div>
    <div class="stat"><strong>${diary.summary.losses}</strong><small>Losses</small></div>`;
  $("#recent-results").innerHTML = resultCards(diary.recent);
  $("#opponent-records").innerHTML = opponentTable(diary.opponents);
  $("#map-records").innerHTML = mapTable(diary.map_sides || []);
}

function renderWeapons(container, board) {
  const weapons = board.top_weapons || [];
  container.hidden = !board.rows.length;
  const kills = board.rows.reduce((sum, row) => sum + row.kills, 0);
  const recorded = board.weapon_kills || 0;
  const number = value => value.toLocaleString("en-GB");
  container.innerHTML = `
    <div class="subsection-heading"><h3>Top weapons</h3><span>${number(recorded)} of ${number(kills)} kills attributed</span></div>
    ${weapons.length ? `<div class="weapon-grid">${weapons.map((weapon, index) => `
      <article class="leader-card">
        <span class="card-kicker">#${index + 1} &middot; ${number(weapon.kills)} kills</span>
        <h3>${escapeHtml(weapon.name)}</h3>
        <ol>${weapon.leaders.map(player => `<li><span title="${escapeHtml(player.name)}">${escapeHtml(player.name)}</span><strong>${number(player.kills)}</strong></li>`).join("")}</ol>
      </article>`).join("")}</div>` : '<p class="muted-copy">No weapon kills recorded yet.</p>'}`;
}

function renderWarDiaryLeaderboard({ prefix, field, sort: warLeaderboardSort }) {
  const board = state.data.war_diary[field] || { rows: [], recorded: 0, imported: 0 };
  renderWeapons($(`#${prefix}-weapons`), board);
  $(`#${prefix}-coverage`).textContent = `${board.imported}/${board.recorded} matches imported`;
  const gaps = [
    [board.missing_links, "missing links"], [board.unsupported_links, "unsupported links"],
    [board.duplicate_links, "duplicate links"], [board.failed, "failed imports"],
    [board.pending, "awaiting import"], [board.stale, "using older stats"]
  ].filter(([count]) => count).map(([count, label]) => `${count} ${label}`);
  const partial = board.rows.some(row => Object.values(row.score_matches || {}).some(count => count > 0 && count < row.matches));
  $(`#${prefix}-status`).textContent = `Ranked by kills. KPM is kills per minute played. Scores are cumulative.${partial ? " * Partial total." : ""} A dash means unavailable.${gaps.length ? ` Coverage: ${gaps.join(" · ")}.` : ""}`;
  const rows = [...board.rows].sort((left, right) => {
    const a = left[warLeaderboardSort.key], b = right[warLeaderboardSort.key];
    // Missing values stay at the bottom in either direction.
    if (a == null && b != null) return 1;
    if (a != null && b == null) return -1;
    const compared = a == null ? 0 : warLeaderboardSort.key === "name"
      ? a.localeCompare(b, "en", { sensitivity: "base", numeric: true }) : a - b;
    return (warLeaderboardSort.direction === "asc" ? compared : -compared)
      || left.rank - right.rank || left.name.localeCompare(right.name);
  });
  const headers = WAR_LEADERBOARD_COLUMNS.map(([key, label]) => {
    const active = key === warLeaderboardSort.key;
    const direction = active ? warLeaderboardSort.direction : ["rank", "name"].includes(key) ? "desc" : "asc";
    const next = direction === "asc" ? "descending" : "ascending";
    const arrow = active ? direction === "asc" ? "↑" : "↓" : "↕";
    return `<th scope="col" aria-sort="${active ? direction === "asc" ? "ascending" : "descending" : "none"}"><button type="button" class="leaderboard-sort" data-war-sort="${key}" aria-label="Sort by ${label}, ${next}">${label} <span aria-hidden="true">${arrow}</span></button></th>`;
  }).join("");
  const body = rows.map(row => {
    const cells = WAR_LEADERBOARD_COLUMNS.map(([key]) => {
      const value = row[key];
      if (key === "name") return `<td>${escapeHtml(value)}</td>`;
      if (value == null) return "<td>&mdash;</td>";
      const count = row.score_matches?.[key];
      const formatted = key === "kills_per_minute" ? value.toFixed(2) : value.toLocaleString("en-GB");
      return count != null && count < row.matches
        ? `<td title="Recorded in ${count} of ${row.matches} matches">${formatted}*</td>`
        : `<td>${formatted}</td>`;
    });
    return `<tr>${cells.join("")}</tr>`;
  }).join("");
  $(`#${prefix}-leaderboard`).innerHTML = rows.length ? `<div class="table-wrap"><table><thead><tr>${headers}</tr></thead><tbody>${body}</tbody></table></div>` : emptyState(field === "leaderboard_2027" && !board.recorded ? "The 2027 leaderboard starts with the first War Diary match played in 2027." : "No 7DR player stats imported yet. Match-specific stats links are required in the War Diary.");
}

warBoards.forEach(config => {
  const { prefix, sort: warLeaderboardSort } = config;
  $(`#${prefix}-leaderboard`).addEventListener("click", event => {
    const button = event.target.closest("button[data-war-sort]");
    if (!button) return;
    const key = button.dataset.warSort;
    if (!WAR_LEADERBOARD_COLUMNS.some(([column]) => column === key)) return;
    warLeaderboardSort.direction = key === warLeaderboardSort.key
      ? warLeaderboardSort.direction === "asc" ? "desc" : "asc"
      : ["rank", "name"].includes(key) ? "asc" : "desc";
    warLeaderboardSort.key = key;
    renderWarDiaryLeaderboard(config);
    $(`#${prefix}-leaderboard`).querySelector(`[data-war-sort="${key}"]`).focus({ preventScroll: true });
  });
});

function renderHighlights() {
  const posts = state.data.highlights || [];
  $("#highlight-grid").innerHTML = posts.map(post => {
    const author = escapeHtml(post.author || "7DR member");
    const media = (post.media || []).map(item => {
      const url = safeDiscordMediaUrl(item.url);
      if (!url) return "";
      if (item.kind === "video") {
        const quickTime = String(item.content_type || "").toLowerCase().includes("quicktime") || /\.mov(?:$|\?)/i.test(url);
        if (quickTime) return `<div class="video-fallback"><span>QuickTime .MOV video</span><small>This format may not play in your browser.</small><a href="${escapeHtml(url)}" target="_blank" rel="noopener noreferrer">Open original video</a></div>`;
        return `<div class="highlight-video"><video controls preload="metadata" playsinline aria-label="Video shared by ${author}">
          <source src="${escapeHtml(url)}"${item.content_type ? ` type="${escapeHtml(item.content_type)}"` : ""}>
          Your browser cannot play this video.
        </video><a href="${escapeHtml(url)}" target="_blank" rel="noopener noreferrer">Open video directly</a></div>`;
      }
      return `<img src="${escapeHtml(url)}" alt="${escapeHtml(item.filename || `Image shared by ${post.author || "7DR member"}`)}" loading="lazy" decoding="async">`;
    }).join("");
    if (!media) return "";
    const avatar = safeDiscordMediaUrl(post.author_avatar);
    return `<article class="highlight-card">
      <div class="highlight-media ${(post.media || []).length > 1 ? "multiple" : ""}">${media}</div>
      <div class="highlight-copy">
        <div class="highlight-author">${avatar ? `<img src="${escapeHtml(avatar)}" alt="" loading="lazy">` : ""}<strong>${author}</strong><time datetime="${escapeHtml(post.created_at)}">${escapeHtml(formatDate(post.created_at))}</time></div>
        ${post.caption ? `<p>${escapeHtml(post.caption)}</p>` : ""}
        ${externalLink(post.url, "Open in Discord")}
      </div>
    </article>`;
  }).join("") || emptyState("No image or video highlights have been posted yet.");
}

function renderLeaderboards() {
  $("#leaderboard-groups").innerHTML = state.data.leaderboards.map(group => `
    <section class="leaderboard-group">
      <div class="subsection-heading"><h3>${escapeHtml(group.title)}</h3><span>${group.records.length} categories</span></div>
      <div class="leaderboard-grid">${group.records.map(record => `
        <article class="leader-card"><span class="card-kicker">VERIFIED RECORD</span><h3>${escapeHtml(record.stat)}</h3><ol>${record.leaders.map(leader => `<li><span>${escapeHtml(leader.name)}</span><strong>${escapeHtml(leader.value)}</strong></li>`).join("")}</ol></article>`).join("") || emptyState("No verified records have been submitted yet.")}</div>
    </section>`).join("");
}

const compactNav = matchMedia("(max-width: 1080px)");
function setNav(open, moveFocus = false) {
  const overlay = compactNav.matches && open;
  document.body.classList.toggle("nav-open", open);
  $("#nav-toggle").setAttribute("aria-expanded", String(open));
  $("#hub-nav").inert = !open;
  $("#nav-shade").hidden = !overlay;
  document.querySelectorAll("main, .topbar-actions, .brand, footer").forEach(el => { el.inert = overlay; });
  if (moveFocus) (overlay ? $(".hub-tabs .active") : $("#nav-toggle")).focus();
}
setNav(!compactNav.matches);
compactNav.onchange = () => setNav(!compactNav.matches);
$("#nav-toggle").onclick = () => {
  $("#member-picker").open = false;
  setNav($("#hub-nav").inert, true);
};
$("#nav-shade").onclick = () => setNav(false, true);
document.addEventListener("keydown", event => {
  if (event.key !== "Escape") return;
  if ($("#member-picker").open) $("#member-picker").open = false;
  else if (!$("#hub-nav").inert) setNav(false, true);
});
$("#open-performance").onclick = () => {
  $("#member-picker").open = false;
  showView("my-performance");
};
$("#profile-select").onclick = () => {
  $("#member-picker").open = true;
  $("#member-query").focus();
};

function showView(view, updateHash = true) {
  state.view = resolveView(view);
  document.querySelectorAll(".dashboard-view").forEach(section => { section.hidden = section.id !== state.view; });
  document.querySelectorAll(".tab").forEach(tab => tab.classList.toggle("active", tab.dataset.view === state.view));
  if (updateHash) history.replaceState(null, "", `#${state.view}`);
  $(".hero").hidden = state.view !== "overview";
  document.querySelectorAll(".hub-tabs .tab").forEach(tab => {
    if (tab.dataset.view === state.view) tab.setAttribute("aria-current", "page");
    else tab.removeAttribute("aria-current");
  });
  if (updateHash) window.scrollTo(0, 0);
  window.showRatingsView?.(state.view);
  if (updateHash) window.showPerformanceView?.(state.view);
}

window.addEventListener("hashchange", () => showView(location.hash.slice(1)));

document.addEventListener("click", event => {
  const tab = event.target.closest(".tab");
  if (tab) {
    showView(tab.dataset.view);
    if (compactNav.matches) setNav(false, true);
    if (state.view === "server-status") loadGameRequestOptions();
    if (state.view === "knowledge-base") loadKnowledgeBase();
    if (state.view === "building-inspectors") loadBuildingReportHistory();
  }
});

$("#event-view-toggle").addEventListener("click", () => {
  state.eventLayout = state.eventLayout === "calendar" ? "list" : "calendar";
  applyEventLayout();
});

$("#hllv-search-form").addEventListener("submit", async event => {
  event.preventDefault();
  const query = $("#hllv-query").value.trim();
  $("#hllv-search-status").textContent = "Searching…";
  $("#hllv-results").innerHTML = "";
  try {
    const response = await fetch(`/api/hllv-search?q=${encodeURIComponent(query)}`, {
      headers: { Accept: "application/json" }, signal: AbortSignal.timeout(10_000)
    });
    if (response.status === 401) {
      location.assign("/login?next=%2F%23directory");
      return;
    }
    const payload = await response.json();
    if (!response.ok) throw new Error(payload.error || `Search returned ${response.status}.`);
    $("#hllv-search-status").textContent = `${payload.results.length} result${payload.results.length === 1 ? "" : "s"} for “${payload.query}”.`;
    $("#hllv-results").innerHTML = payload.results.length ? `<div class="directory-results">${payload.results.map(result => `
      <article><span>${escapeHtml(result.discord_name)}</span><strong>${escapeHtml(result.hllv_name)}</strong></article>`).join("")}</div>` : emptyState("No current member matched that search.");
  } catch (error) {
    $("#hllv-search-status").textContent = error.name === "TimeoutError" ? "The search timed out. Try again." : error.message;
  }
});

$("#game-request-kind").addEventListener("change", renderGameRequestFields);
$("#game-request-server").addEventListener("change", renderMapOptions);
$("#game-request-map").addEventListener("change", renderMidpointOptions);
$("#game-request-form").addEventListener("submit", async event => {
  event.preventDefault();
  const kind = $("#game-request-kind").value;
  const submit = $("#game-request-submit");
  const status = $("#game-request-status");
  submit.disabled = true;
  status.textContent = "Sending request…";
  try {
    const payload = await apiJson("/api/game-requests", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        kind,
        server_name: $("#game-request-server").value,
        rcon_name: $("#game-request-map").value,
        midpoint: $("#game-request-midpoint").value,
        duration_hours: Number($("#game-request-duration").value)
      }),
      signal: AbortSignal.timeout(30_000)
    });
    status.textContent = payload.message;
    status.className = "muted-copy form-status success";
  } catch (error) {
    status.textContent = error.name === "TimeoutError" ? "The request timed out. Please try again." : error.message;
    status.className = "muted-copy form-status error";
  } finally { submit.disabled = false; }
});

$("#knowledge-search-form").addEventListener("submit", event => {
  event.preventDefault();
  renderKnowledgeBase($("#knowledge-query").value);
});
$("#knowledge-query").addEventListener("input", event => renderKnowledgeBase(event.target.value));

let buildingReportPreviewUrl = "";
$("#building-report-image").addEventListener("change", event => {
  if (buildingReportPreviewUrl) URL.revokeObjectURL(buildingReportPreviewUrl);
  const file = event.target.files[0];
  const preview = $("#building-report-preview");
  if (!file) {
    buildingReportPreviewUrl = "";
    preview.hidden = true;
    return;
  }
  buildingReportPreviewUrl = URL.createObjectURL(file);
  preview.querySelector("img").src = buildingReportPreviewUrl;
  preview.hidden = false;
});

$("#building-report-form").addEventListener("submit", async event => {
  event.preventDefault();
  const form = event.currentTarget;
  const submit = $("#building-report-submit");
  const status = $("#building-report-status");
  const image = $("#building-report-image").files[0];
  if (image && image.size > 8 * 1024 * 1024) {
    status.textContent = "The selected image is larger than 8 MB.";
    status.className = "muted-copy form-status error";
    return;
  }
  submit.disabled = true;
  status.textContent = "Sending report to the inspection team…";
  status.className = "muted-copy form-status";
  try {
    const response = await fetch("/api/building-inspector-reports", {
      method: "POST",
      body: new FormData(form),
      headers: { Accept: "application/json" },
      signal: AbortSignal.timeout(30_000)
    });
    if (response.status === 401) {
      location.assign("/login?next=%2F%23building-inspectors");
      return;
    }
    const payload = await response.json();
    if (!response.ok) throw new Error(payload.error || `Submission returned ${response.status}.`);
    form.reset();
    if (buildingReportPreviewUrl) URL.revokeObjectURL(buildingReportPreviewUrl);
    buildingReportPreviewUrl = "";
    $("#building-report-preview").hidden = true;
    status.textContent = payload.message || "Report sent to the building inspectors.";
    status.className = "muted-copy form-status success";
    await loadBuildingReportHistory();
  } catch (error) {
    status.textContent = error.name === "TimeoutError" ? "The report took too long to send. Please try again." : error.message;
    status.className = "muted-copy form-status error";
  } finally {
    submit.disabled = false;
  }
});

function showSelectedMember(member) {
  $("#member-current").textContent = member ? `I am ${member.display_name}` : "I am…";
}

apiJson("/api/session-member").then(payload => showSelectedMember(payload.member)).catch(error => {
  $("#member-search-status").textContent = error.message;
});

let memberSearchTimer;
let memberSearchVersion = 0;
$("#member-query").addEventListener("input", event => {
  clearTimeout(memberSearchTimer);
  const query = event.target.value.trim();
  const version = ++memberSearchVersion;
  $("#member-results").replaceChildren();
  $("#member-search-status").textContent = query.length < 2 ? "Enter at least two characters." : "Searching…";
  if (query.length < 2) return;
  memberSearchTimer = setTimeout(async () => {
    try {
      const payload = await apiJson(`/api/member-search?q=${encodeURIComponent(query)}`, { signal: AbortSignal.timeout(10_000) });
      if (version !== memberSearchVersion) return;
      $("#member-search-status").textContent = payload.members.length ? "Choose your Discord account." : "No members found.";
      $("#member-results").innerHTML = payload.members.map(member =>
        `<button type="button" data-member-id="${escapeHtml(member.id)}">${escapeHtml(member.display_name)}<small>@${escapeHtml(member.username)} · ${escapeHtml(member.id)}</small></button>`
      ).join("");
    } catch (error) {
      if (version === memberSearchVersion) $("#member-search-status").textContent = error.message;
    }
  }, 350);
});

$("#member-results").addEventListener("click", async event => {
  const button = event.target.closest("[data-member-id]");
  if (!button) return;
  const buttons = [...$("#member-results").querySelectorAll("button")];
  buttons.forEach(item => { item.disabled = true; });
  try {
    const payload = await apiJson("/api/session-member", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Requested-With": "HLLFrontline" },
      body: JSON.stringify({ member_id: button.dataset.memberId })
    });
    showSelectedMember(payload.member);
    if (state.view !== "server-status") showView("my-performance");
    $("#member-picker").open = false;
    $("#member-search-status").textContent = "Selection saved for this login.";
    if (gameRequestOptions) gameRequestOptions.member_resolved = true;
    $("#game-request-status").textContent = `Requests will be for ${payload.member.display_name}.`;
  } catch (error) {
    $("#member-search-status").textContent = error.message;
  } finally { buttons.forEach(item => { item.disabled = false; }); }
});

$("#retry").addEventListener("click", loadDashboard);
loadSupportingFeatures();
loadDashboard();
setInterval(loadDashboard, 60_000);

// Kept separate from live dashboard rendering so refreshes preserve entered stats.
function calculateSpotter(stats) {
  const count = key => Math.max(0, Math.floor(Number(stats[key]) || 0));
  const kills = count("kills"), deaths = count("deaths");
  const kd = deaths ? kills / deaths : kills ? Infinity : 0;
  const points = {
    "Kills": Math.min(kills, 30),
    "Officer kills": Math.min(count("officers"), 10),
    "Commander kills": Math.min(count("commanders"), 3) * 2,
    "Average life": Math.min(10, Math.max(0, Math.floor((count("minutes") * 60 + count("seconds") - 180) / 30))),
    "Best kill streak": Math.floor(count("streak") / 5) * 2,
    "OPs destroyed": count("ops") * 2,
    "Structures destroyed": count("destroyed") * 2,
    "Garrisons destroyed": count("garrisons") * 3,
    "Structures built": count("built") * 2,
    "K/D bonus": kills >= 15 ? Math.min(10, Math.max(0, Math.floor((kd - 1.3) * 10 + 1e-9))) : 0
  };
  return { points, total: Object.values(points).reduce((sum, n) => sum + n, 0), kd, kdMet: kd >= 1.2 };
}

function initialiseScorecards() {
  const form = $("#scorecard-form");
  if (!form) return;
  const criteria = [
    "Have the flare unlocked and use it.",
    "Get behind the enemy as soon as possible.",
    "Mark the map for your sniper and team.",
    "Communicate regularly and concisely with command.",
    "Actively guide your sniper on your plan.",
    "Maintain OP placement and monitor it regularly.",
    "Demonstrate garrison placement."
  ];
  $("#scorecard-checklist").innerHTML = criteria.map((text, i) => `<label class="scorecard-check"><input type="checkbox" id="scorecard-criterion-${i}">${text}</label>`).join("");
  const fields = [
    ["kills", "Kills", "1 each · max 30 points"], ["deaths", "Deaths", "Used to calculate K/D"],
    ["officers", "Officer kills", "1 each · max 10 points"], ["commanders", "Commander kills", "2 each · max 3 kills"],
    ["minutes", "Average life — minutes", "Bonus starts above 3 minutes"], ["seconds", "Average life — seconds", "0–59 seconds"],
    ["streak", "Best kill streak", "2 points per complete 5 kills"], ["ops", "OPs destroyed", "2 points each"],
    ["destroyed", "Other structures destroyed", "2 each · exclude OPs / garrisons"], ["garrisons", "Garrisons destroyed", "3 points each"],
    ["built", "Structures built", "2 points each"]
  ];
  $("#scorecard-matches").innerHTML = [1, 2].map(n => `<fieldset id="scorecard-match-${n}"><legend>Submission ${n}</legend><label for="sc-${n}-match">Match / map / date</label><input id="sc-${n}-match" maxlength="120" placeholder="Match reference"><div class="scorecard-fields">${fields.map(([key, label, hint]) => `<div><label for="sc-${n}-${key}">${label}</label><input id="sc-${n}-${key}" data-stat="${key}" type="number" min="0" ${key === "seconds" ? 'max="59"' : 'max="1000000"'} step="1" inputmode="numeric" required value="0"><small>${hint}</small></div>`).join("")}</div><div id="sc-${n}-total" class="scorecard-total"></div><dl id="sc-${n}-breakdown" class="scorecard-breakdown"></dl></fieldset>`).join("");

  function update() {
    const double = $("#scorecard-mode").value === "double";
    const second = $("#scorecard-match-2");
    second.hidden = !double;
    second.disabled = !double;
    const target = double ? 60 : 80;
    const phase1 = criteria.every((_, i) => $(`#scorecard-criterion-${i}`).checked)
      && $("#scorecard-signoff").checked && $("#scorecard-trainer").value.trim().length > 0;
    const valid = form.checkValidity();
    const results = [];
    for (let n = 1; n <= (double ? 2 : 1); n++) {
      const stats = Object.fromEntries([...$(`#scorecard-match-${n}`).querySelectorAll("[data-stat]")].map(input => [input.dataset.stat, input.value]));
      const result = calculateSpotter(stats);
      results.push(result);
      const kd = Number.isFinite(result.kd) ? result.kd.toFixed(2) : "∞ (no deaths)";
      $(`#sc-${n}-total`).textContent = `${result.total} points / ${target} required · K/D ${kd} · ${result.kdMet ? "K/D met" : "K/D below 1.2"}`;
      $(`#sc-${n}-breakdown`).innerHTML = Object.entries(result.points).map(([label, value]) => `<div><dt>${label}</dt><dd>${value}</dd></div>`).join("");
    }
    const scoresMet = valid && results.every(result => result.total >= target && result.kdMet);
    const message = !valid ? "Check your inputs — use whole, non-negative numbers and 0–59 for seconds."
      : scoresMet && phase1 ? "Requirements met — ready for reviewer verification."
      : scoresMet ? "Phase 2 requirements met — Phase 1 trainer sign-off still needed."
      : "Requirements not yet met — check each score and the 1.2 minimum K/D.";
    $("#scorecard-result").textContent = message;
    $("#scorecard-result").classList.toggle("qualified", scoresMet && phase1);
    $("#scorecard-summary").value = [
      `SPOTTER SCORECARD — ${$("#scorecard-player").value.trim() || "Unnamed player"}`,
      `Route: ${double ? "2 × 60" : "1 × 80"} points; K/D ≥ 1.2 per match`,
      `Phase 1: ${phase1 ? "signed off" : "incomplete"}; Trainer: ${$("#scorecard-trainer").value.trim() || "not recorded"}`,
      ...results.flatMap((r, i) => [`Submission ${i + 1}: ${$(`#sc-${i + 1}-match`).value.trim() || "no match reference"} — ${r.total} points; K/D ${Number.isFinite(r.kd) ? r.kd.toFixed(2) : "∞ (no deaths)"}`, ...Object.entries(r.points).map(([key, value]) => `  ${key}: ${value}`)]),
      message, "Calculation aid — screenshots and trainer/reviewer verification required."
    ].join("\n");
    $("#scorecard-copy-status").textContent = "";
  }
  form.addEventListener("submit", event => event.preventDefault());
  form.addEventListener("input", update);
  form.addEventListener("change", update);
  form.addEventListener("reset", () => setTimeout(update, 0));
  $("#scorecard-copy").addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText($("#scorecard-summary").value);
      $("#scorecard-copy-status").textContent = "Summary copied. Send it with your screenshots to your reviewer.";
    } catch {
      $("#scorecard-summary").focus();
      $("#scorecard-summary").select();
      $("#scorecard-copy-status").textContent = "Select and copy the summary below.";
    }
  });
  update();
}
initialiseScorecards();
