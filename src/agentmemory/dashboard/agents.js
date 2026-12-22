const clientLabels = {codex:"Codex", claude:"Claude Code", cursor:"Cursor", vscode:"VS Code"};
const registrations = {
  matched:["Same memory", "The local launch settings match this worktree and database.", "healthy"],
  missing:["No local entry", "No AgentMemory entry was found here. Global settings were not checked."],
  disabled:["Disabled", "Review the disabled entry in your client before running setup.", "warning"],
  database:["Different database", "This entry targets another store. Review it before switching.", "warning"],
  worktree:["Different worktree", "The recorded launch directory differs. Linked worktrees may still share memory.", "warning"],
  legacy:["Legacy launcher", "Run setup with the original installation to enable isolated Python startup.", "warning"],
  outdated:["Older uvx version", "Preview the upgrade, then remove --dry-run to apply it.", "warning"],
  custom:["Custom settings", "The command, interpreter or options could not be verified. Review them locally."],
  invalid:["Cannot verify", "The file is invalid, inaccessible, too large or redirected. Inspect it locally.", "warning"]
};

function quickStart() {
  const panel = element("section", "", "onboarding");
  panel.setAttribute("aria-label","Quick start");
  const heading = element("h2","Quick start");
  const skip = element("button","Skip");
  skip.onclick = () => {
    remember("started","yes");
    panel.remove();
    $("#guide").focus();
  };
  const row = element("div","","sectionTitle");
  row.append(heading,skip);
  if (demoFinding) {
    heading.textContent = "Redis is staged again";
    const actions = element("div","","actions");
    actions.append(jump("discovery","Review Git history","primary"),jump("Decisions","View decision"));
    panel.append(row,element("p",demoFinding),
      element("p","This is the staged check from demo startup. Open Timeline in Git Intelligence to inspect the revert. Press Ctrl+C in the terminal to discard this project.","meta"),actions);
    return panel;
  }
  const progress = element("p","Checking local setup…","meta");
  progress.setAttribute("role","status");
  const list = element("ol");
  for (const step of [
    "Check your project and database in Agents.",
    "Select Discover this project, then Scan project.",
    "Reload your client after setup."
  ]) list.append(element("li",step));
  const go = jump("agents","View agents","primary");
  go.onclick = () => { remember("started","yes"); navigate("agents"); };
  const actions = element("div","","actions");
  actions.append(go,jump("discovery","Discover this project"));
  const saved = groups.Decisions.length > 0;
  list.append(element("li", saved ? "First active decision saved. Check its title from a new session." :
    "Save a decision. Look it up in a new session."));
  const decisions = jump("Decisions",saved ? "View decisions" : "Start a decision");
  const demo = copyAnalysis("Copy demo command",() => "agentmemory demo --dashboard",actions);
  actions.append(decisions,demo);
  api("agents").then(info => {
    if (!info.worktree) {
      progress.textContent = "Named project. Git scans and project MCP setup require a Git worktree.";
      actions.replaceChildren(decisions,demo);
      list.replaceChildren(element("li","Check the project name and database file."),
        element("li","Save a decision and look it up from the CLI with the same --project."));
      return;
    }
    const registered = info.clients.some(client => client.state === "matched");
    const completed = Number(saved) + Number(registered);
    const note = registered ? "Registration matches. Verify it in your client." :
      "You can use the CLI without a registered agent.";
    progress.textContent = completed + " of 2 ready (decision and registration). " + note;
  }).catch(() => { progress.textContent = "Open Agents to check your project configuration."; });
  panel.append(row,progress,list,element("p","Try the Redis example in a separate terminal. It uses temporary data.","meta"),actions);
  return panel;
}

$("#guide").onclick = () => {
  openPanel("Quick start");
  const panel = quickStart();
  panel.querySelector(".sectionTitle").remove();
  detail.append(panel);
};

function copyAction(label, text) {
  const button = element("button",label);
  button.prepend(icon("copy"));
  button.onclick = async () => {
    try {
      await navigator.clipboard.writeText(text);
      notify("Copied to clipboard");
    } catch {
      openPanel(label);
      const area = element("textarea");
      area.readOnly = true;
      area.value = text;
      area.setAttribute("aria-label",label);
      detail.append(area);
      area.select();
    }
  };
  return button;
}

function scopeSummary(info) {
  const box = element("section","","scopeSummary");
  const fields = element("dl");
  for (const [key,value] of [
    [info.worktree ? "Git project" : "Named project",info.project],
    ["Worktree",info.worktree || "No Git integration"],
    [info.default ? "Default database" : "Custom database",info.database]
  ]) fields.append(element("dt",key),element("dd",value));
  box.append(fields,element("p",info.worktree ?
    "Linked worktrees share memory in this database. An independent clone starts a separate history." :
    "Only this project name in this database shares these records. MCP uses Git projects. Start the dashboard in a Git worktree without --project to check agents."));
  box.append(element("p","Your client handles sign-in. Switching model accounts does not switch local memory. Anyone with access to the same local profile, project and database may see these records.", "meta"));
  return box;
}

function agentRow(item) {
  const row = element("section","","agentRow");
  const [label,note,style] = registrations[item.state];
  const text = element("div");
  const title = element("h3",clientLabels[item.client]);
  title.append(element("span",label,"status " + (style || "")));
  text.append(title,element("p",note,"meta"));
  row.append(text,copyAction(item.state === "outdated" ? "Copy preview" : "Copy setup",item.command));
  return row;
}

async function showAgents() {
  const current = generation;
  surface.textContent = "Checking this project's local settings…";
  try {
    const info = await api("agents");
    if (current !== generation) return;
    const top = element("div","","sectionTitle");
    top.append(element("h2","Memory scope"),jump("agents","Refresh"));
    surface.replaceChildren(top,scopeSummary(info));
    if (!info.worktree) return;
    surface.append(element("h2","Worktree registrations"),
      element("p","Only project files are checked. A matching entry cannot verify sign-in, client approval, runtime overrides or a live connection.", "meta"));
    for (const item of info.clients) surface.append(agentRow(item));
    surface.append(element("p","Run copied commands in " + info.shell +
      ". Setup preserves conflicting entries. Review existing settings before making changes.", "meta"));
    const actions = element("div","","actions");
    const test = element("button","Check local MCP","primary");
    const result = element("p","","meta");
    result.setAttribute("role","status");
    test.onclick = async () => {
      test.disabled = true;
      result.textContent = "Starting the installed server and checking its tools…";
      try {
        const check = await api("agents/check",{});
        result.textContent = check.detail;
        result.className = check.ok ? "healthy" : "warning";
      } catch (error) { result.textContent = error.message; }
      finally { test.disabled = false; }
    };
    actions.append(test,copyAction("Copy search prompt",
      "Use only AgentMemory memory_search with query 'project setup'. Report whether it succeeded and the number of matches. Do not write any records or return their contents."));
    surface.append(element("h2","Verify access"),
      element("p","The local check tests the installed server. To verify your client, reload it and paste the search prompt. An empty result is valid.", "meta"),actions,result);
  } catch (error) {
    if (current === generation) surface.textContent = "Cannot check agents. " + error.message;
  }
}
