"use strict";
// Session credentials stay in memory and are never placed in URLs or local storage.
let token = "",
  page = "home",
  data = null,
  timer = null,
  currentSession = null,
  role = "candidate";
const $ = (id) => document.getElementById(id);
const esc = (v) =>
  String(v ?? "").replace(
    /[&<>"']/g,
    (c) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[
        c
      ],
  );
const message = (v, error = false) => {
  $("message").textContent = v;
  $("message").className = error ? "error" : "";
};
async function api(path, method = "GET", body) {
  const r = await fetch(path, {
    method,
    headers: {
      Authorization: `Bearer ${token}`,
      ...(body ? { "Content-Type": "application/json" } : {}),
    },
    body: body ? JSON.stringify(body) : undefined,
  });
  let value;
  try {
    value = await r.json();
  } catch {
    value = { detail: `Request failed (${r.status})` };
  }
  if (!r.ok)
    throw new Error(
      typeof value.detail === "string"
        ? value.detail
        : `Request failed (${r.status})`,
    );
  return value;
}
async function action(fn) {
  try {
    await fn();
  } catch (e) {
    message(e.message, true);
  }
}
const card = (title, body) =>
  `<article class="card"><h2>${esc(title)}</h2>${body}</article>`;
async function waitForEvent(id) {
  message("Your submission is saved. Processing your next step…");
  for (let i = 0; i < 30; i++) {
    const r = await api(`/candidate/journey/events/${id}`);
    if (r.status === "succeeded") {
      message(
        "Your submission has been processed. Follow-up steps may take a moment.",
      );
      return;
    }
    if (["failed", "reconciliation"].includes(r.status)) {
      throw new Error(
        "Your submission needs administrator attention. It remains saved; please contact your institution.",
      );
    }
    await new Promise((r) => setTimeout(r, 2000));
  }
  message(
    "Your submission is saved and still processing. Use Refresh progress to check again.",
  );
}
async function load() {
  Recording.cleanup();
  clearInterval(timer);
  currentSession = null;
  if (role !== "candidate") {
    await Governance.dashboard(api, token, $("content"), role);
    $("page-title").textContent = "Institution readiness";
    return;
  }
  data = await api("/candidate/journey");
  $("page-title").textContent = {
    home: "Your next step",
    learning: "Your learning plan",
    interviews: "AI interviews",
    jobs: "Your matched jobs",
    preferences: "Job preferences",
    privacy: "Consent and reviews",
  }[page];
  await {
    home: renderHome,
    learning: renderLearning,
    interviews: renderInterviews,
    jobs: renderJobs,
    preferences: renderPreferences,
    privacy: () => Governance.candidate(api, token, $("content")),
  }[page]();
}
function table(headers, rows) {
  return `<div class="table-wrap"><table><thead><tr>${headers.map((v) => `<th>${esc(v)}</th>`).join("")}</tr></thead><tbody>${rows.map((row) => `<tr>${row.map((v) => `<td>${esc(v)}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`;
}
function renderHome() {
  const j = data.journey,
    s = data.readiness[0],
    p = data.psychometric;
  $("content").innerHTML =
    `<div class="grid">${card("Readiness index", `<div class="metric">${s ? Number(s.ri).toFixed(1) : "—"}<small>/100</small></div><p>${esc(s?.band || "Start your baseline assessment")}</p>`)}${card("Distance to job ready", `<div class="metric">${s ? Number(s.gap_points).toFixed(1) : "—"} <small>points</small></div><p>${s ? `${Number(s.gap_hours).toFixed(1)} learning hours · about ${s.eta_days} days` : "Your estimate appears after your first assessment."}</p>`)}${card("Target role", `<h3>${esc(j.target_role_name || "Discover your fit")}</h3><span class="badge">${esc(j.state.replaceAll("_", " "))}</span>`)}</div><div class="steps">${["REGISTERED", "PSYCHOMETRIC_DONE", "JD_ASSESSMENT", "LEARNING_A", "AI_INTERVIEW", "LEARNING_B", "ROLE_FIT"].map((v) => `<span class="step ${v === j.state ? "active" : ""}">${esc(v.replaceAll("_", " "))}</span>`).join("")}</div>`;
  $("content").innerHTML +=
    '<div class="actions"><button id="summary-pdf">Download readiness summary</button>' +
    (["ROLE_FIT", "JOB_MATCHING"].includes(j.state)
      ? '<button id="certificate-pdf">Download certificate</button>'
      : "") +
    "</div>";
  if (data.review_pending)
    $("content").innerHTML += card(
      "Human review in progress",
      "<p>Your current scores are being reviewed. Further progression and certification pause until the review is resolved.</p>",
    );
  for (const stage of ["JD", "INTERVIEW"]) {
    const rows = data.attempts.filter(
      (r) => r.stage === stage && r.avg_score !== null,
    );
    if (rows.length)
      $("content").innerHTML += card(
        `${stage === "JD" ? "JD assessment" : "Interview"} score trend`,
        rows
          .map(
            (r) =>
              `<p>Cycle ${esc(r.cycle_no)} · ${Number(r.avg_score).toFixed(1)} / 100<meter min="0" max="100" value="${Number(r.avg_score)}">${Number(r.avg_score)}</meter></p>`,
          )
          .join(""),
      );
  }
  if (s?.narrative)
    $("content").innerHTML += card(
      "Recommended approach",
      `<p>${esc(s.narrative)}</p>`,
    );
  if (j.state === "REGISTERED")
    $("content").innerHTML += card(
      "Discover your strengths",
      '<p>Complete a 45-minute, resumable psychometric assessment covering traits, aptitude, interests and work style.</p><button class="primary" id="start-psych">Start or resume assessment</button>',
    );
  if (p)
    $("content").innerHTML += card(
      "Your role recommendations",
      `<div class="grid">${p.recommendations.map((r) => `<div><h3>${esc(r.role_name)} · ${Number(r.fit_pct).toFixed(1)}%</h3><p>${esc(r.why)}</p><p>${esc(r.strengths.join(" · "))}</p>${j.state === "PSYCHOMETRIC_DONE" ? `<button data-role="${esc(r.role_id)}">Choose this role</button>` : ""}</div>`).join("")}</div>`,
    );
  const external = data.external_stages || [];
  if (j.state === "JD_ASSESSMENT" && external.includes("jd"))
    $("content").innerHTML += card(
      "Your JD assessments",
      "<p>Your two JD assessments are in your PluginLive account. Open <strong>Assessments</strong> in the student portal to take them; your result appears here once they are scored.</p>",
    );
  else if (j.state === "JD_ASSESSMENT")
    $("content").innerHTML += card(
      "Your JD assessments",
      data.definitions
        .map(
          (r) =>
            `<p>${esc(r.title)}</p><button data-assessment="${esc(r.id)}">Start or resume assessment ${r.seq}</button>`,
        )
        .join(""),
    );
  if (j.state === "MENTOR_FLAG")
    $("content").innerHTML += card(
      "Mentor support",
      "<p>Your institution will review your repeated attempts and help plan your next cycle. Your progress is saved.</p>",
    );
  if (p)
    $("content").innerHTML += card(
      "Your baseline profile",
      table(
        ["Measure", "Score"],
        ["traits", "aptitude", "interests"].flatMap((group) =>
          Object.entries(p[group] || {}).map(([name, value]) => [
            name,
            Number(value).toFixed(1),
          ]),
        ),
      ),
    );
  if (data.skill_scores?.length)
    $("content").innerHTML += card(
      "Your JD skill breakdown",
      data.skill_scores
        .map(
          (r) =>
            `<p>${esc(r.name)} · ${r.score.toFixed(1)} / 100</p><progress max="100" value="${r.score}"></progress>`,
        )
        .join(""),
    );
  const nextPage = ["LEARNING_A", "LEARNING_B"].includes(j.state)
    ? "learning"
    : j.state === "AI_INTERVIEW"
      ? "interviews"
      : ["ROLE_FIT", "JOB_MATCHING"].includes(j.state)
        ? "jobs"
        : null;
  if (nextPage)
    $("content").innerHTML += card(
      "Your next step",
      `<button class="primary" id="continue-next">Continue to ${nextPage}</button>`,
    );
  if (data.attempts.length)
    $("content").innerHTML += card(
      "Your score history",
      table(
        ["Stage", "Attempt", "Average", "Decision"],
        data.attempts.map((r) => [
          r.stage,
          r.cycle_no,
          r.avg_score ?? "In progress",
          r.decision ?? "Pending",
        ]),
      ),
    );
  if (data.notifications.length)
    $("content").innerHTML += card(
      "Updates",
      data.notifications.map((r) => `<p>${esc(r.message)}</p>`).join(""),
    );
  $("continue-next")?.addEventListener("click", () =>
    action(async () => {
      page = nextPage;
      await load();
    }),
  );
  $("summary-pdf").onclick = () => action(() => downloadPdf(false));
  $("certificate-pdf")?.addEventListener("click", () =>
    action(() => downloadPdf(true)),
  );
  $("start-psych")?.addEventListener("click", () =>
    action(() => startAssessment({ kind: "PSYCHOMETRIC" })),
  );
  document.querySelectorAll("[data-role]").forEach(
    (b) =>
      (b.onclick = () =>
        action(async () => {
          const r = await api("/candidate/journey/role", "POST", {
            role_id: b.dataset.role,
          });
          await waitForEvent(r.event_id);
          await load();
        })),
  );
  document.querySelectorAll("[data-assessment]").forEach(
    (b) =>
      (b.onclick = () =>
        action(() =>
          startAssessment({
            kind: "JD",
            definition_id: b.dataset.assessment,
          }),
        )),
  );
}
async function startAssessment(value) {
  currentSession = await api("/candidate/journey/assessments", "POST", value);
  const s = currentSession;
  $("page-title").textContent =
    s.kind === "PSYCHOMETRIC"
      ? "Your baseline assessment"
      : s.kind === "QUIZ"
        ? "Learning check"
        : "JD assessment";
  $("content").innerHTML =
    `<div class="timer" id="assessment-timer"></div><form id="answers-form">${s.questions.map((q, i) => `<fieldset><legend>${i + 1}. ${esc(q.prompt)}</legend>${q.options.map((o, n) => `<label><input type="radio" name="${esc(q.id)}" value="${n}" ${s.answers[q.id] === n ? "checked" : ""} required>${esc(o)}</label>`).join("")}</fieldset>`).join("")}<div class="actions"><button type="button" id="save-answers">Save progress</button><button class="primary">Submit assessment</button></div><p class="muted">Answers save as you go. The timer continues when you leave this page.</p>${s.kind === "PSYCHOMETRIC" ? '<p class="muted">Work-activity interest items: this page includes information from the <a href="https://www.onetcenter.org/IP.html" target="_blank" rel="noopener noreferrer">O*NET Career Exploration Tools</a> by the U.S. Department of Labor, Employment and Training Administration (USDOL/ETA). Used under the <a href="https://creativecommons.org/licenses/by-nd/4.0/" target="_blank" rel="noopener noreferrer">CC BY-ND 4.0</a> license. O*NET&reg; is a trademark of USDOL/ETA.</p>' : ""}</form>`;
  const values = () => ({
    answers: Object.fromEntries(
      [...new FormData($("answers-form"))].map(([k, v]) => [k, Number(v)]),
    ),
  });
  let saving = Promise.resolve();
  const save = () => {
    const body = values();
    saving = saving
      .catch(() => {})
      .then(() =>
        api(`/candidate/journey/assessments/${s.id}/answers`, "PUT", body),
      );
    return saving;
  };
  $("answers-form").onchange = () =>
    action(async () => {
      await save();
      message("Progress saved.");
    });
  $("save-answers").onclick = () =>
    action(async () => {
      await save();
      message("Progress saved.");
    });
  $("answers-form").onsubmit = (e) => {
    e.preventDefault();
    action(async () => {
      await saving;
      const result = await api(
        `/candidate/journey/assessments/${s.id}/submit`,
        "POST",
        values(),
      );
      clearInterval(timer);
      await waitForEvent(result.event_id);
      page = "home";
      await load();
    });
  };
  const tick = () => {
    const seconds = Math.max(
      0,
      Math.floor((new Date(s.expires_at) - Date.now()) / 1000),
    );
    $("assessment-timer").textContent =
      `Time remaining: ${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;
    if (!seconds) {
      clearInterval(timer);
      document
        .querySelectorAll("#answers-form input,#answers-form button")
        .forEach((v) => (v.disabled = true));
      message(
        "The assessment timer has expired. Contact your administrator if you need assistance.",
        true,
      );
    }
  };
  tick();
  timer = setInterval(tick, 1000);
}
function renderLearning() {
  const p = data.learning;
  if (!p) {
    $("content").innerHTML = card(
      "Learning plan",
      "<p>Your plan will appear when your scores identify a learning gap.</p>",
    );
    return;
  }
  $("content").innerHTML = card(
    `Track ${p.track} · ${Number(p.target_hours).toFixed(1)} hours`,
    `<p>Due ${esc(p.due_date || "To be scheduled")} · ${esc(p.status)}</p>${p.items.map((item) => `<article class="card"><span class="badge">Week ${item.week_no || 1}</span><h3>${esc(item.title)}</h3><p>${esc(item.skill_name)} · ${item.hours} hours</p><progress max="100" value="${item.progress_pct}"></progress><p>${item.progress_pct}% complete</p>${item.lms ? `<button class="primary" data-launch="${item.id}">Start learning</button><p class="muted">Opens in LMS V1, already signed in. Your progress updates here automatically.</p>` : `${item.content_url && /^https:\/\//i.test(item.content_url) ? `<a class="button" href="${esc(item.content_url)}" target="_blank" rel="noopener noreferrer">Open learning module</a>` : ""}${p.status !== "COMPLETED" ? `<label>Progress (%)<input type="number" min="${item.progress_pct}" max="100" value="${item.progress_pct}" id="progress-${item.id}"></label><button data-progress="${item.id}">Save progress</button>` : ""}`}</article>`).join("")}${p.status === "COMPLETED" ? "<p>Your next attempt unlocks after the learning requirement and cooldown are met.</p>" : p.lms ? "<p>Your learning check is the module quizzes in LMS V1: an average of 80% or more on the modules you attempt.</p>" : '<button class="primary" id="quiz">Take learning check</button>'}`,
  );
  document.querySelectorAll("[data-progress]").forEach(
    (b) =>
      (b.onclick = () =>
        action(async () => {
          await api(
            `/candidate/journey/learning/${b.dataset.progress}/progress`,
            "PUT",
            { progress_pct: Number($(`progress-${b.dataset.progress}`).value) },
          );
          await load();
        })),
  );
  document.querySelectorAll("[data-launch]").forEach(
    (b) =>
      (b.onclick = () =>
        action(async () => {
          const { url } = await api(
            `/candidate/journey/learning/${b.dataset.launch}/launch`,
            "POST",
          );
          window.location.assign(url);
        })),
  );
  $("quiz")?.addEventListener("click", () =>
    action(() => startAssessment({ kind: "QUIZ", plan_id: p.plan_id })),
  );
}
async function renderInterviews() {
  const [scripts, feedback] = await Promise.all([
    api("/candidate/journey/interviews"),
    api("/candidate/journey/feedback"),
  ]);
  const externalInterview = (data?.external_stages || []).includes("interview");
  $("content").innerHTML =
    card(
      "Role-specific interviews",
      externalInterview
        ? "<p>Your two AI interviews are in your PluginLive account. Open <strong>Assessments</strong> in the student portal to take them; your feedback appears here once they are scored.</p>"
        : "<p>Answer each question in text. Your responses are scored against role knowledge, problem solving, communication, STAR structure and presence, with evidence from your answers.</p>",
    ) +
    scripts
      .filter((r) => !r.closed)
      .map((r, n) =>
        card(
          `Interview ${r.seq}`,
          `<button data-interview="${n}">Open interview</button>`,
        ),
      )
      .join("") +
    feedback
      .map((r) =>
        card(
          `Interview ${r.seq} feedback · ${Number(r.effective_score ?? r.overall_score).toFixed(1)}`,
          (r.human_dimensions
            ? `<p>Human reviewed score. Original AI score: ${Number(r.overall_score).toFixed(1)}.</p>${table(["Reviewed dimension", "Score"], Object.entries(r.human_dimensions))}<h3>Original rubric evidence</h3>`
            : "") +
            r.dimensions
              .map(
                (d) =>
                  `<p><strong>${esc(d.dimension)} · ${d.score}</strong><br>${esc(d.evidence)}</p>`,
              )
              .join(""),
        ),
      )
      .join("");
  const active = scripts.filter((r) => !r.closed);
  document.querySelectorAll("[data-interview]").forEach(
    (b) =>
      (b.onclick = async () => {
        const r = active[Number(b.dataset.interview)];
        $("content").innerHTML = card(
          `Interview ${r.seq}`,
          `<form id="interview-form">${r.questions.map((q, i) => `<label>${i + 1}. ${esc(q.question)}<textarea name="answer-${i}" required maxlength="5000"></textarea></label>`).join("")}<label><input name="consent" type="checkbox" required>I consent to storing and processing these answers for my readiness assessment.</label><button class="primary">Submit interview</button></form>`,
        );
        const recorder = document.createElement("div");
        $("content").append(recorder);
        await Recording.mount(api, token, recorder, r);
        $("interview-form").onsubmit = (e) => {
          e.preventDefault();
          action(async () => {
            const form = new FormData(e.target);
            const result = await api("/candidate/journey/interviews", "POST", {
              stage_attempt_id: r.stage_attempt_id,
              seq: r.seq,
              answers: r.questions.map((_, i) => form.get(`answer-${i}`)),
              consent: form.has("consent"),
            });
            await waitForEvent(result.event_id);
            await load();
          });
        };
      }),
  );
}
async function renderJobs() {
  const r = await api("/candidate/deliveries?limit=100");
  $("content").innerHTML = r.items.length
    ? r.items
        .map((d) =>
          card(
            `${d.title} · ${d.company}`,
            `<span class="badge">Match ${Number(d.score).toFixed(1)}%</span><p>${esc(d.location || "Location not specified")}</p><p>${esc(d.reason)}</p><p class="muted">Skill gaps: ${esc((d.gaps || []).join(", ") || "None identified")}</p><div class="actions"><a class="button primary" href="${esc(d.url)}" target="_blank" rel="noopener noreferrer" data-click="${d.id}">View job</a><button data-apply="${d.id}" ${d.applied ? "disabled" : ""}>${d.applied ? "Applied" : "Mark as applied"}</button></div>`,
          ),
        )
        .join("")
    : card(
        "Your jobs",
        "<p>Matched jobs appear after your role-fit gate is cleared and new listings are available.</p>",
      );
  document.querySelectorAll("[data-click]").forEach(
    (b) =>
      (b.onclick = () =>
        action(async () => {
          await api(`/candidate/deliveries/${b.dataset.click}/opened`, "POST");
          await api(`/candidate/deliveries/${b.dataset.click}/clicked`, "POST");
        })),
  );
  document.querySelectorAll("[data-apply]").forEach(
    (b) =>
      (b.onclick = () =>
        action(async () => {
          await api(`/candidate/deliveries/${b.dataset.apply}/applied`, "POST");
          await load();
        })),
  );
  document.querySelectorAll("[data-apply]").forEach((button) => {
    const delivery = r.items.find((item) => item.id === button.dataset.apply);
    for (const relevant of [true, false]) {
      const feedback = document.createElement("button");
      feedback.textContent = relevant ? "Relevant to me" : "Not relevant";
      feedback.onclick = () =>
        action(async () => {
          await api(`/candidate/job-feedback/${delivery.job_id}`, "PUT", {
            relevant,
          });
          message("Feedback saved for your next job refresh.");
        });
      button.parentElement.append(feedback);
    }
  });
}
async function renderPreferences() {
  const p = await api("/candidate/preferences");
  $("content").innerHTML = card(
    "Your job preferences",
    `<form id="preferences-form"><label>Experience (months)<input name="experience_months" type="number" min="0" max="1200" value="${esc(p.experience_months ?? "")}"></label><label>Preferred locations (one per line)<textarea name="preferred_locations">${esc(p.preferred_locations.join("\n"))}</textarea></label><label>Employment types (select all that apply)<select name="employment_types" multiple>${["full_time", "part_time", "contract", "internship"].map((v) => `<option value="${v}" ${p.employment_types.includes(v) ? "selected" : ""}>${esc(v.replaceAll("_", " "))}</option>`).join("")}</select></label><label>Minimum salary<input name="minimum_salary" type="number" min="0" step="0.01" value="${esc(p.minimum_salary ?? "")}"></label><label>Currency (e.g. INR)<input name="currency" maxlength="3" value="${esc(p.currency ?? "")}"></label><button class="primary">Save preferences</button></form>`,
  );
  $("preferences-form").onsubmit = (e) => {
    e.preventDefault();
    action(async () => {
      const f = new FormData(e.target);
      await api("/candidate/preferences", "PUT", {
        experience_months:
          f.get("experience_months") === ""
            ? null
            : Number(f.get("experience_months")),
        preferred_locations: f
          .get("preferred_locations")
          .split("\n")
          .map((s) => s.trim())
          .filter(Boolean),
        employment_types: f.getAll("employment_types"),
        minimum_salary: f.get("minimum_salary") || null,
        currency: f.get("currency")?.toUpperCase() || null,
      });
      message(
        "Your preferences are saved. They will be used for the next job refresh.",
      );
    });
  };
}
$("login-form").onsubmit = (e) => {
  e.preventDefault();
  action(async () => {
    const f = new FormData(e.target);
    const r = await api("/session/login", "POST", {
      email: f.get("email"),
      password: f.get("password"),
    });
    token = r.access_token;
    role = r.role;
    document.querySelectorAll("[data-page]").forEach((b) => {
      b.hidden = role !== "candidate" && b.dataset.page !== "home";
    });
    e.target.reset();
    $("login").hidden = true;
    $("workspace").hidden = false;
    $("navigation").hidden = false;
    await load();
  });
};
document.querySelectorAll("[data-page]").forEach(
  (b) =>
    (b.onclick = () =>
      action(async () => {
        page = b.dataset.page;
        await load();
      })),
);
$("refresh").onclick = () => action(load);
$("logout").onclick = () =>
  action(async () => {
    try {
      await api("/session/logout", "POST");
    } finally {
      token = "";
      Recording.cleanup();
      clearInterval(timer);
      data = null;
      $("content").replaceChildren();
      $("workspace").hidden = true;
      $("navigation").hidden = true;
      $("login").hidden = false;
      message("Signed out.");
    }
  });
window.addEventListener("pagehide", () => {
  token = "";
});

async function downloadPdf(certificate) {
  const r = await fetch(
    "/candidate/journey/report.pdf" + (certificate ? "?certificate=true" : ""),
    { headers: { Authorization: "Bearer " + token } },
  );
  if (!r.ok) throw new Error("The report is not available yet.");
  const url = URL.createObjectURL(await r.blob());
  const a = document.createElement("a");
  a.href = url;
  a.download = certificate
    ? "readiness-certificate.pdf"
    : "readiness-summary.pdf";
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
