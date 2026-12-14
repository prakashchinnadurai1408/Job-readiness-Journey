"use strict";
let token = "",
  catalogue = {},
  candidates = [],
  institutions = [],
  batches = [];
const $ = (id) => document.getElementById(id),
  esc = (v) =>
    String(v ?? "").replace(
      /[&<>"']/g,
      (c) =>
        ({
          "&": "&amp;",
          "<": "&lt;",
          ">": "&gt;",
          '"': "&quot;",
          "'": "&#39;",
        })[c],
    );
function message(v, error = false) {
  $("message").textContent = v;
  $("message").className = error ? "error" : "";
}
async function api(path, method = "GET", body) {
  const r = await fetch(path, {
    method,
    headers: {
      Authorization: `Bearer ${token}`,
      ...(body ? { "Content-Type": "application/json" } : {}),
    },
    body: body ? JSON.stringify(body) : undefined,
  });
  const v = await r.json();
  if (!r.ok)
    throw new Error(
      typeof v.detail === "string" ? v.detail : `Request failed (${r.status})`,
    );
  return v;
}
async function action(fn) {
  try {
    await fn();
  } catch (e) {
    message(e.message, true);
  }
}
function select(name, rows, optional = false) {
  return `<label>${esc(name.replaceAll("_", " "))}<select name="${name}" ${optional ? "" : "required"}>${optional ? '<option value="">Global / not applicable</option>' : ""}${rows.map((r) => `<option value="${esc(r.id)}">${esc(r.name || r.title || r.email || r.id)}</option>`).join("")}</select></label>`;
}
function field(name, type = "text", value = "", required = true) {
  return `<label>${esc(name.replaceAll("_", " "))}${type === "textarea" ? `<textarea name="${name}" ${required ? "required" : ""}>${esc(value)}</textarea>` : `<input name="${name}" type="${type}" value="${esc(value)}" ${required ? "required" : ""} ${type === "number" ? 'step="any"' : ""}>`}</label>`;
}
function choices(name, values, current = null) {
  const html = select(
    name,
    values.map((v) => ({ id: v, name: v })),
  );
  return current === null
    ? html
    : html.replace(
        `value="${esc(current)}"`,
        `value="${esc(current)}" selected`,
      );
}
function table(rows) {
  if (!rows.length) return "<p>No records yet.</p>";
  const keys = Object.keys(rows[0]).filter(
    (k) =>
      !["password_hash", "answer", "options", "script", "items"].includes(k),
  );
  return `<div class="table-wrap"><table><thead><tr>${keys.map((k) => `<th>${esc(k)}</th>`).join("")}</tr></thead><tbody>${rows.map((r) => `<tr>${keys.map((k) => `<td>${esc(r[k] === null ? "—" : typeof r[k] === "number" ? Number(r[k].toFixed(2)) : typeof r[k] === "object" ? JSON.stringify(r[k]) : r[k])}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`;
}
async function refresh() {
  [catalogue, candidates, institutions, batches] = await Promise.all([
    api("/admin/journey/catalogue"),
    api("/api/v1/candidates?limit=200"),
    api("/api/v1/institutions?limit=200"),
    api("/api/v1/batches?limit=200"),
  ]);
  await render();
}
async function render() {
  const resource = $("resource").value,
    roles = catalogue.roles || [],
    skills = catalogue.skills || [];
  let fields = "",
    path = "",
    method = "POST",
    list = [];
  if (resource === "dashboard") {
    const [funnel, readiness, gaps] = await Promise.all(
      ["funnel", "readiness", "skill-gaps"].map((v) =>
        api("/api/v1/analytics/" + v),
      ),
    );
    $("content").innerHTML =
      `<section class="card"><h2>Journey funnel</h2>${table(funnel)}</section><section class="card"><h2>Readiness distribution</h2>${table(readiness)}</section><section class="card"><h2>Skill gaps</h2>${table(gaps)}</section>`;
    return;
  }
  if (resource === "institutions") {
    fields = field("name");
    path = "/api/v1/institutions";
    list = institutions;
  }
  if (resource === "batches") {
    fields =
      field("name") +
      select("institution_id", institutions) +
      field("branch", "text", "", false) +
      field("graduation_year", "number", "", false);
    path = "/api/v1/batches";
    list = batches;
  }
  if (resource === "candidates") {
    fields =
      field("name") +
      field("email", "email") +
      select("batch_id", batches) +
      field("phone", "text", "", false) +
      field("education", "text", "", false) +
      field("location", "text", "", false);
    path = "/api/v1/candidates";
    list = candidates;
  }
  if (resource === "roles") {
    fields = field("name") + field("family", "text", "", false);
    path = "/api/v1/roles";
    list = roles;
  }
  if (resource === "skills") {
    fields = field("name") + field("category", "text", "", false);
    path = "/api/v1/skills";
    list = skills;
  }
  if (resource === "role-skills") {
    fields =
      select("role_id", roles) +
      select("skill_id", skills) +
      field("weight", "number", "1");
    path = "/api/v1/roles/{role_id}/skills";
  }
  if (resource === "profiles") {
    fields =
      select("role_id", roles) +
      field("jd_text", "textarea", "", false) +
      field(
        "trait_weights",
        "textarea",
        '{"traits.analytical":1,"aptitude.logical":1}',
      ) +
      field("rubric_skills", "textarea", "{}");
    path = "/admin/journey/roles/{role_id}/profile";
    method = "PUT";
    list = catalogue.profiles;
  }
  if (resource === "definitions") {
    fields =
      select("role_id", roles) +
      choices("seq", ["1", "2"]) +
      field("title") +
      field("duration_min", "number", "45") +
      field("question_bank_id");
    path = "/admin/journey/jd-definitions";
    method = "PUT";
    list = catalogue.definitions;
  }
  if (resource === "questions") {
    fields =
      choices("kind", ["JD", "PSYCHOMETRIC", "QUIZ"]) +
      field("bank_id") +
      select("skill_id", skills, true) +
      field("dimension", "text", "", false) +
      field("prompt", "textarea") +
      field("options", "textarea", "First option\nSecond option") +
      field("answer", "textarea", "0") +
      field("weight", "number", "1");
    path = "/admin/journey/questions";
    list = catalogue.questions;
  }
  if (resource === "modules") {
    fields =
      select("role_id", roles) +
      select("skill_id", skills) +
      field("title") +
      field("hours", "number", "6") +
      field("level", "text", "Foundation") +
      field("content_url", "url") +
      choices("track", ["A", "B", "BOTH"]);
    path = "/admin/journey/modules";
    list = catalogue.modules;
  }
  if (resource === "accounts") {
    fields =
      field("email", "email") +
      field("password", "password") +
      choices("role", ["candidate", "tpo", "mentor"]) +
      select("candidate_id", candidates, true) +
      select("institution_id", institutions, true);
    path = "/admin/journey/accounts";
  }
  if (resource === "thresholds") {
    const cfg = await api("/admin/journey/thresholds");
    fields =
      select("role_id", roles, true) +
      Object.entries(cfg)
        .map(([k, v]) => field(k, "number", v))
        .join("");
    path = "/admin/journey/thresholds";
    method = "PUT";
  }
  if (resource === "llm") {
    let c;
    try {
      c = await api("/admin/journey/llm-config");
    } catch {
      c = { enabled: false, primary: { model: "" }, fallback: null };
    }
    fields =
      choices("enabled", ["false", "true"], String(c.enabled)) +
      field("primary_model", "text", c.primary?.model || "") +
      choices(
        "fallback_enabled",
        ["false", "true"],
        String(Boolean(c.fallback)),
      ) +
      choices(
        "fallback_provider",
        ["gemini", "claude"],
        c.fallback?.provider || "gemini",
      ) +
      field("fallback_model", "text", c.fallback?.model || "", false);
    path = "/admin/journey/llm-config";
    method = "PUT";
  }
  if (resource === "mentors") {
    const flags = await api("/admin/journey/mentor-flags");
    fields = field("flag_id") + field("reason", "textarea");
    path = "/admin/journey/mentor-flags/{flag_id}/release";
    list = flags;
  }
  $("content").innerHTML =
    `<section class="card"><h2>${esc(resource.replaceAll("-", " "))}</h2>${resource === "questions" ? '<p class="muted">Use bank “psychometric” for baseline; JD bank IDs match assessment definitions; learning check banks use “quiz:ROLE_ID:A” or “quiz:ROLE_ID:B”. Enter options one per line. Answer is a zero-based option index; psychometric answers map option indices to scores, e.g. {"0":20,"1":80}. Psychometric dimensions use traits.*, aptitude.*, interests.* or work_style.*.</p>' : ""}${resource === "profiles" ? '<p class="muted">Trait weights map grouped trait names to positive weights. Interview learning mapping maps rubric dimensions to skill UUID lists.</p>' : ""}<form id="edit-form">${fields}<button class="primary">Save</button></form></section><section class="card"><h2>Current records</h2>${table(list || [])}</section>`;
  if (resource === "thresholds")
    document.querySelector('[name="role_id"]').onchange = (e) =>
      action(async () => {
        const cfg = await api(
          "/admin/journey/thresholds" +
            (e.target.value
              ? "?role_id=" + encodeURIComponent(e.target.value)
              : ""),
        );
        for (const [key, value] of Object.entries(cfg))
          document.querySelector(`[name="${key}"]`).value = value;
      });
  $("edit-form").onsubmit = (e) => {
    e.preventDefault();
    action(async () => {
      const f = new FormData(e.target),
        body = Object.fromEntries(f);
      for (const k of [
        "seq",
        "duration_min",
        "hours",
        "weight",
        "graduation_year",
      ])
        if (k in body) body[k] = body[k] === "" ? null : Number(body[k]);
      for (const k of ["candidate_id", "institution_id", "skill_id"])
        if (body[k] === "") body[k] = null;
      if (resource === "questions") {
        body.options = body.options.split("\n").map((s) => s.trim());
        body.answer = JSON.parse(body.answer);
        body.dimension = body.dimension || null;
      }
      if (resource === "profiles") {
        body.trait_weights = JSON.parse(body.trait_weights);
        body.rubric_skills = JSON.parse(body.rubric_skills);
      }
      let target = path
        .replaceAll("{role_id}", body.role_id)
        .replaceAll("{flag_id}", body.flag_id);
      if (resource === "profiles") delete body.role_id;
      if (resource === "mentors") delete body.flag_id;
      if (resource === "thresholds") {
        const role = body.role_id;
        delete body.role_id;
        Object.keys(body).forEach((k) => (body[k] = Number(body[k])));
        target += role ? "?role_id=" + encodeURIComponent(role) : "";
      }
      let payload = body;
      if (resource === "llm") {
        payload = {
          enabled: body.enabled === "true",
          primary: {
            provider: "gemini",
            model: body.primary_model,
            credential_ref: "GEMINI_API_KEY",
          },
          fallback:
            body.fallback_enabled === "true"
              ? {
                  provider: body.fallback_provider,
                  model: body.fallback_model,
                  credential_ref:
                    body.fallback_provider === "gemini"
                      ? "GEMINI_API_KEY"
                      : "ANTHROPIC_API_KEY",
                }
              : null,
        };
      }
      const result = await api(target, method, payload);
      if (resource === "candidates")
        await api("/api/v1/journeys", "POST", { candidate_id: result.id });
      e.target.reset();
      await refresh();
      message("Saved successfully.");
    });
  };
}
$("access-form").onsubmit = (e) => {
  e.preventDefault();
  action(async () => {
    token = $("admin-token").value;
    $("admin-token").value = "";
    await refresh();
    $("workspace").hidden = false;
    message("Connected.");
  });
};
$("resource").onchange = () => action(render);
$("refresh").onclick = () => action(refresh);
$("clear").onclick = () => {
  token = "";
  $("workspace").hidden = true;
  $("content").replaceChildren();
  $("admin-token").value = "";
  message("Administrator access cleared.");
};
window.addEventListener("pagehide", () => {
  token = "";
});
