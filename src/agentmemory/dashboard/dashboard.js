const dialog = $("#modal");
const detail = $("#detail");
const records = $("#records");
const form = $("#edit");
const surface = $("#surface");
const views = ["Decisions", "Sessions", "Conflicts", "Errors", "Archive"];
const pageSize = 10;
const [token, filters] = location.hash.slice(1).split("?");
const params = new URLSearchParams(filters);
let view = params.get("view") || "Overview";
let page = Math.max(0, parseInt(params.get("page")) || 0);
let groups = {};
let demoFinding;
let preferences;
let revision = 0;
let generation = 0;
let loading = false;
let toastTimer;

function notify(message) {
  clearTimeout(toastTimer);
  $("#toast").textContent = message;
  $("#toast").hidden = false;
  toastTimer = setTimeout(() => $("#toast").hidden = true, 3200);
}

async function api(route, fields) {
  const options = {headers: {"X-AgentMemory": token}};
  if (fields) {
    options.method = "POST";
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(fields);
  }
  const response = await fetch("/api/" + route, {...options, redirect:"error"});
  const data = await response.json();
  if (!response.ok) throw new Error(data);
  return data;
}


async function load() {
  if (loading) return;
  loading = true;
  for (const button of document.querySelectorAll("nav [data-view]")) button.disabled = true;
  generation++;
  $("#guide").disabled = $("#refresh").disabled = $("#create").disabled = true;
  $("#global").disabled = $("#quick").disabled = $("#projectPicker").disabled = true;
  $("#notice").textContent = "";
  $("#extra").hidden = $("#archiveReview").hidden = true;
  $("#listing").hidden = true;
  surface.hidden = false;
  surface.textContent = "Loading local memory…";
  groups = {};
  try {
    const data = await api("memory");
    if (!preferences) {
      $("#search").value = data.settings.include_query ? params.get("q") || "" : "";
      $("#sort").value = ["new","old","priority","title"].includes(params.get("sort")) ? params.get("sort") : data.settings.sort;
    }
    $("#crumb").textContent = data.project;
    demoFinding = data.demo;
    preferences = data.settings;
    $("#project").textContent = data.project;
    const decisions = data.decisions.map(item => ({
      ...item, search: [item.title,item.body,item.key,item.value,item.commit,...item.files].join(" ").toLowerCase()
    }));
    groups.Decisions = decisions.filter(item => !item.archived);
    const suggestions = groups.Decisions.filter(item => item.archiveAge);
    $("#archiveReview").textContent = "Archive suggestions (" + suggestions.length + ")";
    $("#archiveReview").onclick = () => reviewArchive(suggestions);
    $("#archiveReview").disabled = false;
    groups.Archive = decisions.filter(item => item.archived);
    groups.Conflicts = groups.Decisions.filter(item => item.conflict);
    groups.Errors = data.errors.map(item => ({
      ...item, title: item.error, body: item.solution, search: (item.error + " " + item.solution).toLowerCase()
    }));
    groups.Sessions = data.sessions.map(session => {
      const notes = session.checkpoints[0].notes;
      return {...session, title: notes.objective, body: notes.remaining.join(", ") || "No remaining steps",
        search: JSON.stringify(session).toLowerCase()};
    });

    $("#guide").disabled = $("#create").disabled = false;
    for (const button of document.querySelectorAll("nav [data-view]")) button.disabled = false;
    $("#global").disabled = $("#quick").disabled = $("#projectPicker").disabled = false;
    render();
  } catch (error) {
    surface.textContent = "Memory unavailable. " + error.message + " Retry with Refresh.";
  } finally {
    loading = false;
    $("#refresh").disabled = false;
  }
}
