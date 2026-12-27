(() => {
  const number = n => Number.isFinite(n) ? n.toLocaleString("en-GB", {maximumFractionDigits: 2}) : "—";
  const date = day => day ? new Date(day + "T12:00:00Z").toLocaleDateString("en-GB", {
    day: "numeric", month: "short", year: "2-digit", timeZone: "UTC"
  }) : "Undated";
  const scores = { combat: "Combat", offense: "Offensive", defense: "Defensive", support: "Support" };
  const metrics = {kills: "Kills", kpm: "Kills per minute", deaths: "Deaths", ...scores};
  const ratings = { hscore: "H-Score", clan_rank: "7DR rank", elo: "Infantry ELO", rank: "Global infantry rank" };
  const body = $("#profile-body");
  const card = (label, value) => `<div><dt>${label}</dt><dd>${value}</dd></div>`;
  const title = text => `<div class="progress-heading"><h3>${text}</h3></div>`;
  let sequence = 0, profile = null;

  function chart(key, rows, options) {
    const holder = document.getElementById(key);
    const select = holder.querySelector("select");
    const plot = holder.querySelector(".plot");
    select.innerHTML = Object.entries(options).map(([k, label]) => `<option value="${k}">${label}</option>`).join("");
    function draw() {
      const field = select.value;
      const points = rows.filter(row => row.day && Number.isFinite(row[field]));
      if (!points.length) {
        plot.innerHTML = emptyState("No dated values for this metric.");
        return;
      }
      const values = points.map(row => row[field]);
      const low = Math.min(...values), high = Math.max(...values);
      const spread = high - low;
      const x = i => points.length === 1 ? 300 : 12 + 576 * i / (points.length - 1);
      const isRank = field === "rank" || field === "clan_rank";
      const y = v => spread ? 15 + 122 * (isRank ? v - low : high - v) / spread : 76;
      const last = points.length - 1;
      const change = values[last] - values[0];
      const line = values.map((v, i) => `${x(i)},${y(v)}`).join(" ");
      const delta = isRank ? -change : change;
      plot.innerHTML = `<div class="plot-summary"><b>${number(values[last])}</b>
        <span>${last ? (delta > 0 ? "+" : "") + number(delta) + (isRank ? (Math.abs(delta) === 1 ? " place" : " places") : "") + " since " + date(points[0].day) : "First reading"}</span></div>
        <svg viewBox="0 0 600 152" preserveAspectRatio="none" role="img" aria-label="${options[field]} from ${number(values[0])} to ${number(values[last])}">
          <path d="M12 15H588 M12 76H588 M12 137H588" stroke="#424638" stroke-dasharray="4 6"/>
          <polygon points="12,150 ${line} 588,150" fill="currentColor" opacity=".08"/>
          <polyline points="${line}" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linejoin="round" vector-effect="non-scaling-stroke"/>
          <circle r="6" fill="currentColor" stroke="#151711" stroke-width="2"/>
        </svg>
        <input type="range" min="0" max="${last}" value="${last}" aria-label="Inspect ${options[field]}" ${last ? "" : "hidden"}>
        <div class="plot-range"><span>${date(points[0].day)}</span><span>${date(points[last].day)}</span></div><output></output>`;
      const slider = plot.querySelector("input");
      const point = plot.querySelector("circle");
      function inspect(i) {
        point.setAttribute("cx", x(i));
        point.setAttribute("cy", y(values[i]));
        const row = points[i];
        const text = [date(row.day), row.map, row.opponent, number(values[i]) + " " + options[field]].filter(Boolean).join(" · ");
        plot.querySelector("output").textContent = text;
        slider.setAttribute("aria-valuetext", text);
      }
      slider.oninput = () => inspect(Number(slider.value));
      const svg = plot.querySelector("svg");
      svg.onpointermove = svg.onpointerdown = event => {
        const box = svg.getBoundingClientRect();
        slider.value = Math.round(((event.clientX - box.left) / box.width * 600 - 12) / 576 * last);
        inspect(Number(slider.value));
      };
      inspect(last);
    }
    select.onchange = draw;
    draw();
  }

  function panel(id, heading, label) {
    return `<article id="${id}" class="progress-panel"><div class="progress-heading"><h3>${heading}</h3>
      <select aria-label="${label}"></select></div><div class="plot"></div></article>`;
  }

  function showGames() {
    const range = $("#profile-period").value;
    const games = profile.games.filter(g => !range || g.day?.startsWith(range));
    const sum = field => games.reduce((n, g) => n + (g[field] ?? 0), 0);
    const kills = sum("kills"), deaths = sum("deaths"), seconds = sum("seconds");
    const totals = Object.entries(scores).map(([key, label]) => {
      const count = games.filter(g => g[key] != null).length;
      return card(label, count ? number(sum(key)) + (count < games.length ? "*" : "") : "—");
    }).join("");
    const weapons = new Map();
    for (const game of games) {
      for (const [name, kills] of Object.entries(game.weapons || {})) weapons.set(name, (weapons.get(name) || 0) + kills);
    }
    const best = [...weapons].sort((a,b) => b[1]-a[1]).slice(0,5);
    $("#profile-games").innerHTML = `<dl class="profile-totals">
      ${card("Matches", number(games.length))}${card("Kills", number(kills))}${card("Deaths", number(deaths))}
      ${card("K/D", deaths ? number(kills/deaths) : "—")}${card("KPM", seconds ? number(kills*60/seconds) : "—")}
      ${card("Best game · kills", number(Math.max(...games.map(g => g.kills))))}${totals}</dl>
      <p class="profile-note">Imported matches only. * Partial total. A dash means unavailable.${games.some(g=>g.stale) ? " Includes older cached match data." : ""}</p>
      <div class="profile-pair">${panel("match-plot","Match form","Match metric")}
        <article class="progress-panel"><h3>Top weapons</h3>
        ${best.map(([name, count]) => `<div class="weapon-row"><span>${escapeHtml(name)}</span><b>${number(count)} kills</b>
        <meter min="0" max="${best[0][1]}" value="${count}"></meter></div>`).join("") || emptyState("No weapon data in these matches.")}</article></div>
      <details class="profile-log"><summary>Match history (${games.length})</summary><div class="table-wrap"><table>
      <thead><tr><th>Date</th><th>Map</th><th>Opponent</th><th>Kills</th><th>Deaths</th><th>KPM</th><th>Combat</th><th>Offensive</th><th>Defensive</th><th>Support</th></tr></thead>
      <tbody>${[...games].reverse().map(g => `<tr><td>${date(g.day)}</td><td>${escapeHtml(g.map)}</td><td>${escapeHtml(g.opponent)}</td>
      ${["kills","deaths","kpm",...Object.keys(scores)].map(k=>`<td>${number(g[k])}</td>`).join("")}</tr>`).join("")}</tbody></table></div></details>`;
    chart("match-plot", games, metrics);
  }

  function render(data) {
    profile = data;
    $("#profile-name").textContent = data.member?.display_name || "Select a member";
    if (!data.member) {
      body.innerHTML = emptyState("Choose your Discord name to view your matches, ratings and verified high scores.");
      return;
    }
    const latest = data.ratings.at(-1);
    data.games.forEach(g => { g.kpm = g.seconds ? g.kills * 60 / g.seconds : null; });
    const months = [...new Set(data.games.filter(g => g.day).map(g => g.day.slice(0,7)))].reverse();
    body.innerHTML = data.warnings.map(emptyState).join("") + (data.linked ? "" :
      `<p class="profile-note">No Basic Trained T17 link found. <a href="https://discord.com/channels/1097913605082579024/1586760356104114176" target="_blank" rel="noopener noreferrer">Check your link in Discord</a>.</p>`) +
      (data.games.length ? `<div class="progress-heading"><h3>War Diary</h3>
      <select id="profile-period" aria-label="War Diary period"><option value="">All time</option>${months.map(m =>
        `<option value="${m}">${new Date(m+"-01T12:00:00Z").toLocaleString("en-GB",{month:"long",year:"numeric",timeZone:"UTC"})}</option>`).join("")}</select></div>
      <div id="profile-games"></div>` : data.linked ? emptyState("No imported War Diary matches found for this player.") : "") +
      (latest ? `<div class="profile-pair">${panel("rating-plot","Rating history","Rating metric")}
      <article class="progress-panel"><h3>HLL Records</h3><p class="profile-note">Last saved ${date(latest.day)}</p>
      <dl class="profile-totals">${Object.entries(ratings).map(([key,label])=>card(label, number(latest[key]))).join("")}</dl></article></div>` :
      data.linked ? emptyState("No HLL Records snapshots saved for this player yet.") : "") +
      title("Verified high scores · All time") + `<div class="profile-bests">${data.scores.map(s =>
      `<div><small>${escapeHtml(s.group)}</small><b>${escapeHtml(s.value)}</b>${escapeHtml(s.stat)}</div>`).join("") || emptyState("No verified submissions yet.")}</div>`;
    if (data.games.length) {
      $("#profile-period").onchange = showGames;
      showGames();
    }
    if (latest) chart("rating-plot", data.ratings, ratings);
  }

  window.showPerformanceView = async view => {
    const token = ++sequence;
    if (view !== "my-performance") return;
    $("#profile-name").textContent = "My Performance";
    body.innerHTML = emptyState("Loading player record…");
    try {
      const data = await apiJson("/api/my-performance", {signal: AbortSignal.timeout(15000)});
      if (token === sequence) render(data);
    } catch (error) {
      if (token === sequence) body.innerHTML = emptyState(error.message);
    }
  };
  window.showPerformanceView(state.view);
})();
