/* HLL Records uses local, daily snapshots, independent of the War Diary match totals. */
(() => {
  const columns = [
    ["name", "Player"], ["clan_rank", "7DR rank"], ["hscore", "H-Score"], ["hscore_gain", "H-Score ±"], ["tier", "Tier"],
    ["elo", "Kill ELO"], ["elo_gain", "ELO ±"], ["delta14", "14d ±"], ["rank", "Global rank"],
    ["rank_gain", "Places ±"], ["impact", "Win impact"], ["status", "Infantry status"], ["last_seen", "Last seen"]
  ];
  const sort = { key: "hscore", asc: false };
  let board, lastCheck = 0, loading = false, historyKey = "", series = [], selected = "clan";
  const number = n => n == null ? "—" : n.toLocaleString("en-GB", { maximumFractionDigits: 2 });
  const average = list => list.length ? list.reduce((total, x) => total + x, 0) / list.length : null;
  const dateText = value => value ? new Date(value).toLocaleDateString("en-GB", {
    day: "numeric", month: "short", year: "numeric", timeZone: "Europe/London"
  }) : "—";
  const change = n => n == null ? "—" : `<span class="${n > 0 ? "rating-up" : n < 0 ? "rating-down" : ""}">${n > 0 ? "+" : ""}${number(n)}</span>`;
  const stat = (label, value) => `<div><span>${escapeHtml(label)}</span><strong>${value}</strong></div>`;
  const playerLink = row => `<button class="rating-player" type="button" data-rating-player="${escapeHtml(row.player)}">${escapeHtml(row.name)}</button>`;

  function renderGlobal() {
    const scores = board.rows.map(r => r.hscore).filter(x => x != null).sort((a, b) => b - a);
    const elo = board.rows.map(r => r.elo).filter(x => x != null);
    const improved = board.rows.filter(r => r.hscore_gain > 0).length;
    const measured = board.rows.filter(r => r.hscore_gain != null).length;
    const top = scores.slice(0, 50);
    $("#ratings-summary").innerHTML = [
      stat("H-Score coverage", `${scores.length} / ${board.rows.length}`),
      stat("Mean H-Score", number(average(scores))),
      stat("Top 50 mean H-Score", top.length === 50 ? number(average(top)) : "—"),
      stat("Mean Kill ELO", number(average(elo))),
      stat("Global top 1,000", number(board.rows.filter(r => r.rank != null && r.rank <= 1000).length)),
      stat("H-Score improved", measured ? `${improved} / ${measured}` : "—"),
      stat("Mean H-Score change", change(average(board.rows.map(r => r.hscore_gain).filter(x => x != null))))
    ].join("");
    $("#ratings-period").textContent = board.baseline ? `${dateText(board.baseline)} – ${dateText(board.day)}` : "Awaiting a second daily reading";
    $("#ratings-awards").innerHTML = [["hscore_gain", "H-Score"], ["elo_gain", "Kill ELO"], ["rank_gain", "Places gained"]].map(([key, label]) => {
      const leaders = board.rows.filter(row => row[key] > 0).sort((a,b) => b[key] - a[key] || a.name.localeCompare(b.name)).slice(0, 5);
      return `<article class="leader-card"><h3>${label}</h3>${leaders.length ? `<ol>${leaders.map(row =>
        `<li>${playerLink(row)}<strong>${change(row[key])}</strong></li>`).join("")}</ol>` : '<p class="muted-copy">No gains recorded yet.</p>'}</article>`;
    }).join("");
    renderTable();
  }

  function renderTable() {
    if (!board) return;
    const query = $("#ratings-search").value.trim().toLowerCase();
    const status = $("#ratings-status-filter").value;
    const rows = board.rows.filter(row => (!status || row.status === status) && row.name.toLowerCase().includes(query));
    rows.sort((a, b) => {
      const key = sort.key === "tier" ? "tier_order" : sort.key;
      const x = a[key] === "" ? null : a[key], y = b[key] === "" ? null : b[key];
      if (x == null && y != null) return 1;
      if (y == null && x != null) return -1;
      const difference = x == null ? 0 : typeof x === "number" ? x - y : x.localeCompare(y, "en", { numeric: true });
      return (sort.asc ? difference : -difference) || a.name.localeCompare(b.name);
    });
    $("#ratings-count").textContent = `${rows.length} of ${board.rows.length} players`;
    const header = columns.map(([key, label]) => {
      const active = sort.key === key;
      return `<th scope="col" aria-sort="${active ? sort.asc ? "ascending" : "descending" : "none"}"><button class="leaderboard-sort" type="button" data-ratings-sort="${key}">${label} ${active ? sort.asc ? "↑" : "↓" : "↕"}</button></th>`;
    }).join("");
    const body = rows.map(row => `<tr>${columns.map(([key]) => {
      let cell;
      if (key === "name") cell = playerLink(row);
      else if (key.endsWith("_gain") || key === "delta14") cell = change(row[key]);
      else if (key === "last_seen") cell = dateText(row[key]);
      else if (key === "tier" || key === "status") cell = escapeHtml(row[key] || "—");
      else cell = number(row[key]);
      return `<td>${cell}</td>`;
    }).join("")}</tr>`).join("");
    $("#ratings-table").innerHTML = rows.length ? `<div class="table-wrap"><table><thead><tr>${header}</tr></thead><tbody>${body}</tbody></table></div>` : emptyState("No players match these filters.");
  }

  function drawChart(points, key) {
    const values = points.map(row => row[key]);
    let lo = Math.min(...values), hi = Math.max(...values);
    if (lo === hi) { lo -= 1; hi += 1; }
    const first = Date.parse(points[0].day), span = Date.parse(points.at(-1).day) - first;
    const x = point => 76 + 794 * (Date.parse(point.day) - first) / span;
    const y = point => 22 + 178 * (key === "rank" ? point[key] - lo : hi - point[key]) / (hi - lo);
    const ticks = [0, .5, 1].map(t => {
      const val = key === "rank" ? lo + t * (hi - lo) : hi - t * (hi - lo);
      return `<line x1="76" x2="870" y1="${22+178*t}" y2="${22+178*t}"/><text x="66" y="${26+178*t}" text-anchor="end">${number(val)}</text>`;
    }).join("");
    const path = points.map(p => `${x(p)},${y(p)}`).join(" ");
    $("#rating-plot").innerHTML = `<div class="plot-readout"><span>Daily readings</span><output id="rating-value" for="rating-cursor"></output></div>
      <svg viewBox="0 0 900 240" aria-hidden="true">${ticks}
        <polyline points="${path}" fill="none" stroke="var(--olive)" stroke-width="3" stroke-linejoin="round"/>
        <line id="rating-guide" y1="17" y2="205"/><circle id="rating-point" r="6" fill="var(--orange)"/>
        <text x="76" y="229">${dateText(points[0].day)}</text><text x="870" y="229" text-anchor="end">${dateText(points.at(-1).day)}</text></svg>
      <input type="range" id="rating-cursor" min="0" max="${points.length - 1}" value="${points.length - 1}" aria-label="Inspect a daily rating">`;
    const cursor = $("#rating-cursor");
    function inspect(i) {
      const p = points[i];
      cursor.value = i;
      $("#rating-value").textContent = `${dateText(p.day)} · ${number(p[key])}`;
      cursor.setAttribute("aria-valuetext", $("#rating-value").textContent);
      for (const attr of ["x1", "x2"]) $("#rating-guide").setAttribute(attr, x(p));
      $("#rating-point").setAttribute("cx", x(p));
      $("#rating-point").setAttribute("cy", y(p));
    }
    cursor.oninput = () => inspect(Number(cursor.value));
    const chart = $("#rating-plot svg");
    chart.onpointermove = event => {
      const box = chart.getBoundingClientRect();
      const at = (event.clientX - box.left) * 900 / box.width;
      inspect(points.reduce((closest,p,i) => Math.abs(x(p)-at) < Math.abs(x(points[closest])-at) ? i : closest, 0));
    };
    inspect(points.length - 1);
  }

  function renderHistory() {
    const key = $("#progress-metric").value, range = $("#progress-range").value;
    const current = new Intl.DateTimeFormat("sv-SE", { timeZone: "Europe/London" }).format(new Date()).slice(0,7);
    const prev = new Date(Date.parse(current + "-01") - 86400000).toISOString().slice(0,7);
    const prefix = { all: "", month: current, previous: prev, year: current.slice(0,4) }[range];
    const points = series.filter(p => p.day.startsWith(prefix) && p[key] != null);
    const result = $("#progress-results");
    if (!points.length) {
      result.innerHTML = emptyState("No readings for this metric and period. Try another metric or select All history.");
      return;
    }
    const first = points[0], last = points.at(-1);
    const firstDay = range === "year" ? prefix + "-01-01" : prefix + "-01";
    const before = prefix && series.find(p => p.day === new Date(Date.parse(firstDay) - 86400000).toISOString().slice(0,10) && p[key] != null);
    const base = before || first;
    const diff = base === last ? null : (last[key] - base[key]) * (key === "rank" ? -1 : 1);
    const best = (key === "rank" ? Math.min : Math.max)(...points.map(p => p[key]));
    const readings = points.slice().reverse().map(p => `<tr><td>${dateText(p.day)}</td><td>${number(p.hscore)}</td><td>${number(p.elo)}</td><td>${number(p.rank)}</td><td>${number(p.impact)}</td></tr>`).join("");
    result.innerHTML = `<div class="rating-summary">${stat("Start · " + dateText(base.day),number(base[key]))}${stat("Latest · " + dateText(last.day),number(last[key]))}${stat(key === "rank" ? "Places gained" : "Change",change(diff))}${stat("Period best",number(best))}</div>
      <div id="rating-plot">${points.length === 1 ? emptyState("One reading saved. The trend line will appear after the next daily reading.") : ""}</div>
      <details class="rating-readings"><summary>Daily readings (${points.length})</summary><div class="table-wrap"><table><thead><tr><th>Date</th><th>H-Score</th><th>Kill ELO</th><th>Global rank</th><th>Win impact</th></tr></thead><tbody>${readings}</tbody></table></div></details>`;
    if (points.length > 1) drawChart(points, key);
  }

  async function loadHistory() {
    const key = selected + board.captured;
    if (key === historyKey) return;
    historyKey = key;
    $("#progress-results").innerHTML = emptyState("Loading daily readings…");
    try {
      const data = await apiJson("/api/hll-ratings?player=" + encodeURIComponent(selected), { signal: AbortSignal.timeout(12000) });
      if (key !== historyKey) return;
      series = data.history;
      renderHistory();
    } catch (err) {
      if (key !== historyKey) return;
      historyKey = "";
      $("#progress-results").innerHTML = emptyState(err.message);
    }
  }

  async function showRatingsView(view) {
    if (!["global-ratings","player-progression"].includes(view) || loading) return;
    if (Date.now() - lastCheck > 55000) {
      loading = true;
      try {
        const data = await apiJson("/api/hll-ratings", { signal: AbortSignal.timeout(12000) });
        const changed = !board || board.captured !== data.captured || board.active_since !== data.active_since;
        board = data;
        lastCheck = Date.now();
        const info = data.day ? "Last saved " + dateText(data.day) + "." : "Waiting for the first successful HLL Records snapshot.";
        const scope = data.active_since ? `Showing players seen by HLL Records since ${dateText(data.active_since)} (last two months).` : "";
        const empty = data.day && !data.rows.length ? "No players qualify yet." : "";
        $("#ratings-status").textContent = $("#progress-status").textContent = [data.warning, info, scope, empty].filter(Boolean).join(" ");
        $("#ratings-body").hidden = $("#progress-body").hidden = !data.rows.length;
        if (changed && data.rows.length) {
          renderGlobal();
          $("#progress-player").replaceChildren(new Option("7DR average","clan"), ...data.rows.map(row => new Option(row.name, row.player)));
          if (!data.rows.some(row => row.player === selected)) selected = "clan";
          $("#progress-player").value = selected;
        }
      } catch (err) {
        $("#ratings-status").textContent = $("#progress-status").textContent = err.message;
      } finally {
        loading = false;
      }
    }
    if (state.view === "player-progression" && board?.rows.length) await loadHistory();
  }

  $("#ratings-search").oninput = renderTable;
  $("#ratings-status-filter").onchange = renderTable;
  $("#global-ratings").addEventListener("click", event => {
    const header = event.target.closest("[data-ratings-sort]");
    if (header) {
      const key = header.dataset.ratingsSort;
      sort.asc = sort.key === key ? !sort.asc : ["name", "rank", "clan_rank", "tier", "status"].includes(key);
      sort.key = key;
      renderTable();
      $(`[data-ratings-sort="${key}"]`).focus({ preventScroll: true });
    }
    const player = event.target.closest("[data-rating-player]");
    if (player) {
      selected = player.dataset.ratingPlayer;
      $("#progress-player").value = selected;
      showView("player-progression");
      $("#player-progression").scrollIntoView({block: "start"});
    }
  });
  $("#progress-player").onchange = () => { selected = $("#progress-player").value; loadHistory(); };
  $("#progress-metric").onchange = $("#progress-range").onchange = renderHistory;
  window.showRatingsView = showRatingsView;
  showRatingsView(state.view);
})();
