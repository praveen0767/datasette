"use strict";

const byId = (id) => document.getElementById(id);
const base = new URL(document.body.dataset.base, location.origin);
const methods = ["Popularity", "Item neighbors"];
const number = new Intl.NumberFormat("en-US");
const required = {
  model: ["source", "schema_version", "dataset_type", "selected_method", "user_count", "item_count", "events", "training_through", "clock_type", "selection_window"],
  recommendations: ["user_id", "rank", "item_id", "reason_code", "strongest_contributing_item_id", "supporting_count"],
  user_profiles: ["user_id", "past_ratings", "positives"],
  item_labels: ["item_id", "title"],
  popular_items: ["rank", "item_id", "reason_code", "supporting_count"],
  replay_windows: ["window_id", "validation_start", "test_start", "test_end", "selected_method", "status", "reason"],
  replay_scores: ["window_id", "period", "method", "eligible_users", "hit_users", "reason"],
};
const sql = {
  model: "select source, schema_version, selected_method, dataset_type, user_count, item_count, events, cast(training_through as text) as training_through, clock_type, selection_window from model limit 1",
  first: "select cast(user_id as text) as id from user_profiles order by user_id limit 1",
  windows: "select window_id, cast(validation_start as text) as validation_start, cast(test_start as text) as test_start, cast(test_end as text) as test_end, selected_method, status, reason from replay_windows order by window_id",
  scores: "select window_id, period, method, eligible_users, hit_users, reason from replay_scores order by window_id, period, method",
  profile: "select past_ratings, positives from user_profiles where user_id = :user",
  personal: `select r.rank, cast(r.item_id as text) as item_id, i.title, r.reason_code, r.supporting_count,
    cast(r.strongest_contributing_item_id as text) as contributor_id, c.title as contributor_title
    from recommendations r left join item_labels i on i.item_id = r.item_id
    left join item_labels c on c.item_id = r.strongest_contributing_item_id
    where r.user_id = :user order by r.rank limit 10`,
  popular: `select r.rank, cast(r.item_id as text) as item_id, i.title, r.reason_code, r.supporting_count
    from popular_items r left join item_labels i on i.item_id = r.item_id order by r.rank limit 10`,
};

let databases = [];
let current;
let snapshotRequest;
let userRequest;

function element(tag, content, className) {
  const node = document.createElement(tag);
  if (content !== undefined) node.textContent = content;
  if (className) node.className = className;
  return node;
}
function showStatus(message, build = false) {
  byId("app-status").textContent = message;
  byId("app-status").hidden = !message;
  byId("rebuild").hidden = !build;
}
async function json(url, signal) {
  const response = await fetch(url, {signal, headers: {Accept: "application/json"}});
  if (!response.ok) throw new Error("Datasette returned HTTP " + response.status);
  return response.json();
}
function queryUrl(db, statement, params = {}) {
  const url = new URL(db.path + ".json", location.origin);
  url.search = new URLSearchParams({sql: statement, _shape: "objects", ...params});
  return url;
}
async function query(db, statement, signal, params) {
  const data = await json(queryUrl(db, statement, params), signal);
  if (!Array.isArray(data.rows)) throw new Error("Datasette did not return rows");
  return data;
}
function tableLink(db, table, params = {}) {
  const url = new URL(db.path + "/" + table, location.origin);
  // 0.65.6 cannot expand these implicit foreign-key targets in its HTML table view.
  const rawIds = table === "recommendations" || table === "popular_items";
  url.search = new URLSearchParams(rawIds ? {...params, _labels: "off"} : params);
  return url.href;
}
function clock(value, type) {
  if (value === null) return "End of data";
  if (type === "sequence_steps") return "Step " + value;
  if (type === "unix_seconds") {
    const date = new Date(Number(value) * 1000);
    if (Number.isFinite(date.getTime())) return date.toISOString().replace("T", " ").replace(".000Z", " UTC");
    return value + " Unix seconds";
  }
  return value;
}
function setText(id, value) {
  byId(id).textContent = value;
}
function clearUser(message) {
  userRequest?.abort();
  for (const id of ["profile", "recommendation-table", "rows-link", "evidence", "trace", "user-json", "selected-json"]) {
    byId(id).hidden = true;
  }
  for (const id of ["rows-empty", "evidence-empty", "trace-empty"]) byId(id).hidden = false;
  setText("rows-empty", "Load a user to view ranked items.");
  setText("result-heading", "Recommendations");
  byId("recommendation-rows").replaceChildren();
  setText("lookup-status", message);
}
function itemLabel(id, title) {
  return title || "Item " + id;
}
function contributor(row) {
  if (row.contributor_id == null) return "None";
  return itemLabel(row.contributor_id, row.contributor_title) +
    (row.contributor_title ? " (item " + row.contributor_id + ")" : "");
}
function sourceLabel(row, cold) {
  if (cold) return "Cold-start popularity";
  if (row.reason_code === "zero_similarity") return "Popularity fallback";
  if (row.reason_code === "popularity") return "Global popularity";
  return "Personalized scoring";
}
function selectRecommendation(row, user, cold) {
  for (const button of byId("recommendation-rows").querySelectorAll(".item-name")) {
    const selected = button.value === String(row.rank);
    button.setAttribute("aria-pressed", String(selected));
    button.closest("tr").classList.toggle("selected-row", selected);
  }
  const shared = row.reason_code === "strongest_contributor";
  setText("ev-rank", "Rank " + String(row.rank).padStart(2, "0"));
  setText("ev-item", itemLabel(row.item_id, row.title));
  setText("ev-item-id", "Item ID " + row.item_id);
  setText("ev-user", user);
  setText("ev-contributor", contributor(row));
  setText("support-label", shared ? "Users who liked both" : "Positive-user count");
  setText("ev-support", number.format(row.supporting_count));
  setText("ev-method", shared ? current.model.selected_method : sourceLabel(row, cold));
  setText("ev-cutoff", clock(current.model.training_through, current.model.clock_type));
  const rowPath = cold ? "popular_items/" + row.rank : "recommendations/" + user + "," + row.rank;
  const href = tableLink(current.db, rowPath + ".json", {_shape: "object"});
  for (const id of ["ev-link", "selected-json"]) byId(id).href = href;
  byId("selected-json").hidden = false;
  byId("evidence-empty").hidden = true;
  byId("evidence").hidden = false;
}
function recommendationRow(row, user, cold) {
  const tr = element("tr");
  const select = () => selectRecommendation(row, user, cold);
  const rank = element("td");
  rank.append(element("span", String(row.rank).padStart(2, "0"), "rank"));
  const item = element("td");
  const button = element("button", itemLabel(row.item_id, row.title), "item-name");
  button.type = "button";
  button.value = String(row.rank);
  button.setAttribute("aria-controls", "evidence");
  button.addEventListener("click", () => {
    select();
    if (window.matchMedia("(max-width: 55rem)").matches) byId("evidence-heading").focus();
  });
  item.append(button, element("small", "Item ID " + row.item_id, "subtext"));
  const support = element("td", number.format(row.supporting_count), "support");
  const reason = element("td");
  const details = element("details");
  const shared = row.reason_code === "strongest_contributor";
  const summary = element("summary", shared ? "Liked " + itemLabel(row.contributor_id, row.contributor_title) : sourceLabel(row, cold));
  let explanation;
  if (shared) {
    explanation = "Recommended because this user previously liked " + contributor(row) + ", and " +
      number.format(row.supporting_count) + (row.supporting_count === 1 ? " historical user also liked both items." : " historical users also liked both items.");
  } else {
    const why = cold ? "Cold-start fallback: ranked by positive-user count." :
      row.reason_code === "zero_similarity" ? "No previously liked item contributed a positive similarity. Ranked by positive-user count." :
      "Ranked by positive-user count.";
    explanation = why + " " + number.format(row.supporting_count) +
      (row.supporting_count === 1 ? " historical user rated this item 4 or 5." : " historical users rated this item 4 or 5.");
  }
  summary.addEventListener("click", select);
  details.append(summary, element("p", explanation));
  reason.append(details, element("code", row.reason_code, "reason-code"));
  tr.append(rank, item, support, reason);
  return tr;
}
function renderTrace(user, profile, rows, queryTimes, started) {
  const {db, model} = current;
  setText("trace-user", user);
  setText("trace-snapshot", db.name);
  setText("trace-model", model.selected_method);
  setText("trace-candidates", number.format(model.item_count));
  setText("trace-seen", number.format(profile?.past_ratings ?? 0));
  setText("cutoff", clock(model.training_through, model.clock_type));
  const sources = new Set(rows.map(row => sourceLabel(row, !profile)));
  setText("trace-source", Array.from(sources).join(" + ") || "Empty result");
  const measured = queryTimes.every(value => Number.isFinite(value) && value >= 0);
  setText("trace-query", measured ? queryTimes.reduce((sum, value) => sum + value, 0).toFixed(1) + " ms" : "not recorded");
  setText("trace-response", (performance.now() - started).toFixed(1) + " ms");
  byId("trace-empty").hidden = true;
  byId("trace").hidden = false;
}
async function lookup(raw) {
  clearUser("Loading user…");
  const input = raw.trim();
  let user;
  try {
    if (!/^[+-]?\d+$/.test(input)) throw new Error();
    const integer = BigInt(input);
    if (integer < -(2n ** 63n) || integer >= 2n ** 63n) throw new Error();
    user = String(integer);
  } catch {
    byId("lookup-status").textContent = input ? "Enter a signed 64-bit integer user ID." : "Enter a user ID.";
    byId("user-id").setAttribute("aria-invalid", "true");
    return;
  }
  byId("user-id").removeAttribute("aria-invalid");
  const db = current.db;
  userRequest = new AbortController();
  const {signal} = userRequest;
  const started = performance.now();
  try {
    const history = await query(db, sql.profile, signal, {user});
    if (signal.aborted) return;
    const profile = history.rows[0];
    const result = await query(db, profile ? sql.personal : sql.popular, signal, profile ? {user} : {});
    if (signal.aborted) return;
    const {rows} = result;
    setText("result-heading", "User " + user);
    setText("past", number.format(profile?.past_ratings ?? 0));
    setText("positive", number.format(profile?.positives ?? 0));
    byId("profile").hidden = false;
    const status = profile ? (rows.length ? "Loaded " + rows.length + " recommendations." :
      "No unseen recommendations are available for this user.") :
      "This user has no history. Showing the global popularity list.";
    setText("lookup-status", status);
    byId("recommendation-rows").replaceChildren(...rows.map(row => recommendationRow(row, user, !profile)));
    byId("recommendation-table").hidden = !rows.length;
    byId("rows-empty").hidden = Boolean(rows.length);
    if (!rows.length) setText("rows-empty", profile ? "No eligible unseen items in this snapshot." : "No items have a positive rating.");
    byId("rows-link").href = tableLink(db, profile ? "recommendations" : "popular_items", profile ? {user_id: user, _sort: "rank"} : {_sort: "rank"});
    byId("rows-link").hidden = false;
    byId("user-json").href = queryUrl(db, sql.profile, {user});
    byId("user-json").hidden = false;
    if (rows.length) selectRecommendation(rows[0], user, !profile);
    renderTrace(user, profile, rows, [history.query_ms, result.query_ms], started);
  } catch (error) {
    if (!signal.aborted) clearUser("Lookup failed. " + error.message + ". Use Load user to retry.");
  }
}
function available(score) {
  return score && score.hit_users != null && score.eligible_users > 0;
}
function counts(score) {
  return available(score) ? score.hit_users + "/" + score.eligible_users : "Unavailable";
}
function scoreFor(windowId, period, method) {
  return current.scores.find(s => s.window_id === windowId && s.period === period && s.method === method);
}
function paired(w, period) {
  return methods.map(method => scoreFor(w.window_id, period, method));
}
function testDifference(w) {
  const scores = paired(w, "test");
  if (!w.selected_method || !scores.every(available)) return null;
  const [chosen, other] = w.selected_method === methods[0] ? scores : scores.slice().reverse();
  return 100 * (chosen.hit_users / chosen.eligible_users - other.hit_users / other.eligible_users);
}
function differenceLabel(delta) {
  if (delta === null) return ["Unavailable", ""];
  if (delta === 0) return ["Tie · 0.0 pp", ""];
  return [(delta > 0 ? "+" : "−") + Math.abs(delta).toFixed(1) + " pp", delta > 0 ? "gain" : "loss"];
}
function validationTie(w) {
  const [p, n] = paired(w, "validation");
  return available(p) && available(n) && p.hit_users === n.hit_users;
}
function selectWindow(w) {
  for (const button of byId("window-rows").querySelectorAll("button")) {
    const selected = button.value === String(w.window_id);
    button.setAttribute("aria-pressed", String(selected));
    button.closest("tr").classList.toggle("selected-row", selected);
  }
  byId("window-heading").textContent = "Window " + w.window_id + " results";
  const choice = w.selected_method ? w.selected_method + (validationTie(w) ? " won the validation tie." : " won on validation.") : "Validation choice unavailable.";
  const delta = testDifference(w);
  let outcome = "";
  if (delta === 0) outcome = " The later test was a tie.";
  else if (delta !== null) {
    const leader = delta > 0 ? w.selected_method : methods.find(method => method !== w.selected_method);
    outcome = " " + leader + " finished ahead by " + Math.abs(delta).toFixed(1) + " percentage points on the later test.";
  }
  setText("window-status", choice + outcome + (w.status === "ok" ? "" : " Window " + w.status + (w.reason ? " (" + w.reason.replaceAll("_", " ") + ")." : ".")));
  byId("window-link").href = tableLink(current.db, "replay_windows", {window_id: w.window_id});
  const panels = ["validation", "test"].map(period => {
    const panel = element("div", undefined, "period");
    panel.append(element("h3", period === "validation" ? "Validation hits" : "Later test hits"));
    for (const method of methods) panel.append(scoreLine(scoreFor(w.window_id, period, method), method));
    return panel;
  });
  byId("periods").replaceChildren(...panels);
  byId("window-detail").hidden = false;
}
function scoreLine(score, method) {
  const line = element("div", undefined, "score-line " + (method === "Popularity" ? "pop" : "neighbors"));
  const label = element("div");
  let value = counts(score);
  if (available(score)) value += " (" + (100 * score.hit_users / score.eligible_users).toFixed(1) + "%)";
  else if (score) value += " · " + score.eligible_users + " eligible";
  label.append(element("span", method), element("strong", value));
  line.append(label);
  if (available(score)) {
    const bar = element("progress");
    bar.max = score.eligible_users;
    bar.value = score.hit_users;
    bar.setAttribute("aria-label", method + " hit rate");
    line.append(bar);
  }
  return line;
}
function renderReplay() {
  const chart = byId("window-chart");
  chart.replaceChildren();
  const labels = Array.from(document.querySelectorAll(".replay-table th"), th => th.textContent.replace(/\(/, " ("));
  const rows = current.windows.map(w => {
    const tr = element("tr");
    const button = element("button", "Window " + w.window_id, "window-button");
    button.type = "button";
    button.value = String(w.window_id);
    button.addEventListener("click", () => selectWindow(w));
    const format = value => clock(value, current.model.clock_type);
    const interval = (start, end) => format(start) + " – " + format(end);
    const [delta, tone] = differenceLabel(testDifference(w));
    const scores = paired(w, "test");
    const chosen = scoreFor(w.window_id, "test", w.selected_method);
    const values = [button, "Before " + format(w.validation_start), interval(w.validation_start, w.test_start),
      interval(w.test_start, w.test_end), w.selected_method || "Unavailable", ...scores.map(counts),
      counts(chosen), element("span", delta, "delta " + tone)];
    values.forEach((value, index) => {
      const td = element("td");
      td.dataset.label = labels[index];
      td.append(value);
      if (index === 4 && validationTie(w)) td.append(element("small", "Validation tie", "subtext"));
      if (index === 0 && w.status !== "ok") td.append(element("small", w.status, "subtext"));
      tr.append(td);
    });
    const group = element("div", undefined, "chart-group");
    group.append(element("h3", "Window " + w.window_id));
    methods.forEach((method, index) => group.append(scoreLine(scores[index], method)));
    chart.append(group);
    return tr;
  });
  if (!rows.length) chart.append(element("p", "No replay scores available.", "placeholder"));
  byId("window-rows").replaceChildren(...rows);
  byId("scores-link").href = tableLink(current.db, "replay_scores", {_sort: "window_id"});
  byId("window-detail").hidden = true;
  const incomplete = current.windows.length < 3;
  byId("replay-note").hidden = !incomplete;
  byId("replay-note").textContent = incomplete ? (rows.length ? "This snapshot contains a partial replay." : "No replay windows were published.") : "";
  const selected = current.windows.find(w => w.window_id === current.model.selection_window) || current.windows.at(-1);
  if (selected) selectWindow(selected);
}
async function selectSnapshot(db) {
  snapshotRequest?.abort();
  clearUser("");
  current = undefined;
  snapshotRequest = new AbortController();
  const {signal} = snapshotRequest;
  byId("workspace").hidden = true;
  byId("context").hidden = true;
  byId("db-link").hidden = true;
  byId("user-id").value = "";
  showStatus("Opening " + db.name + "…");
  try {
    const [models, users, windows, scores] = await Promise.all(
      [sql.model, sql.first, sql.windows, sql.scores].map(statement => query(db, statement, signal).then(data => data.rows))
    );
    if (signal.aborted) return;
    const model = models[0];
    if (!model || model.schema_version !== 2) {
      showStatus("This snapshot requires a compatible replay engine build.", true);
      return;
    }
    current = {db, model, windows, scores, exampleUser: users[0]?.id};
    byId("context").hidden = false;
    setText("header-method", model.selected_method);
    setText("snapshot-version", db.hash.slice(0, 12));
    byId("snapshot-version").title = db.hash;
    setText("active-users", number.format(model.user_count));
    setText("candidate-items", number.format(model.item_count));
    byId("example-user").disabled = !users.length;
    for (const [id, table] of Object.entries({"inspect-recs": "recommendations", "inspect-scores": "replay_scores", "inspect-model": "model", "inspect-labels": "item_labels"})) {
      byId(id).href = tableLink(db, table);
    }
    byId("dataset-name").textContent = model.source;
    byId("serving-method").textContent = model.selected_method;
    byId("rating-count").textContent = number.format(model.events);
    byId("cutoff").textContent = clock(model.training_through, model.clock_type);
    byId("db-link").href = db.path;
    byId("db-link").hidden = false;
    renderReplay();
    byId("workspace").hidden = false;
    showStatus("");
    if (users.length) {
      byId("user-id").value = users[0].id;
      await lookup(users[0].id);
    } else clearUser("No user profiles in this snapshot. Enter an ID to inspect global popularity.");
  } catch (error) {
    if (!signal.aborted) showStatus("Could not open " + db.name + ". " + error.message + ". Reload to retry.", true);
  }
}
async function discover() {
  try {
    // Datasette's public index supplies URL paths and hashes for immutable databases.
    const index = await json(new URL(".json", base));
    const sources = Object.values(index).filter(db => db.hash);
    const schemas = await Promise.allSettled(sources.map(async db => {
      const metadata = await json(new URL(db.path + ".json", location.origin));
      const tables = new Map(metadata.tables.map(t => [t.name, t.columns]));
      const compatible = Object.entries(required).every(([name, fields]) => fields.every(f => tables.get(name)?.includes(f)));
      return compatible ? {name: db.name, path: metadata.path, hash: db.hash} : null;
    }));
    databases = schemas.flatMap(entry => entry.status === "fulfilled" && entry.value ? [entry.value] : []);
    if (!databases.length) {
      const failed = schemas.find(entry => entry.status === "rejected");
      showStatus(failed ? "Could not read the mounted snapshot schema. " + failed.reason.message + ". Reload to retry." : "No compatible immutable recommendation snapshot is mounted.", true);
      return;
    }
    byId("picker").hidden = false;
    const select = byId("snapshot");
    select.replaceChildren(...databases.map(db => new Option(db.name, db.name)));
    select.hidden = databases.length === 1;
    byId("single-name").textContent = databases[0].name;
    byId("single-name").hidden = databases.length !== 1;
    await selectSnapshot(databases[0]);
  } catch (error) {
    showStatus("Could not discover snapshots. " + error.message + ". Reload to retry.", true);
  }
}
const tabs = [byId("rec-tab"), byId("replay-tab")];
function activate(tab) {
  for (const button of tabs) {
    const selected = button === tab;
    button.setAttribute("aria-selected", String(selected));
    button.tabIndex = selected ? 0 : -1;
    byId(button.getAttribute("aria-controls")).hidden = !selected;
  }
}
for (const tab of tabs) {
  tab.addEventListener("click", () => activate(tab));
  tab.addEventListener("keydown", event => {
    if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
    event.preventDefault();
    const target = event.key === "Home" ? tabs[0] : event.key === "End" ? tabs[1] : tabs.find(t => t !== tab);
    activate(target);
    target.focus();
  });
}
byId("snapshot").addEventListener("change", event => selectSnapshot(databases.find(db => db.name === event.target.value)));
byId("user-form").addEventListener("submit", event => {
  event.preventDefault();
  if (current) lookup(byId("user-id").value);
});
byId("user-id").addEventListener("input", () => {
  byId("user-id").removeAttribute("aria-invalid");
  clearUser("Use Load user to look up this ID.");
});
byId("example-user").addEventListener("click", () => {
  if (current?.exampleUser == null) return;
  byId("user-id").value = current.exampleUser;
  lookup(current.exampleUser);
});
discover();
