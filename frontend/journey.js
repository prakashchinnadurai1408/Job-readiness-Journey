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
  const box = $($("workspace").hidden ? "login-message" : "message");
  box.textContent = v;
  box.className = error ? "error" : "";
};
const { label, ICONS } = Governance;
let userName = "";
// Student-facing journey steps; each groups the internal states it covers.
const STEPS = [
  ["Strengths test", ["REGISTERED"]],
  ["Choose role", ["PSYCHOMETRIC_DONE", "ROLE_SELECTED"]],
  ["Role assessment", ["JD_ASSESSMENT"]],
  ["Learning", ["LEARNING_A"]],
  ["AI interview", ["INTERVIEW_READY", "AI_INTERVIEW"]],
  ["Interview practice", ["LEARNING_B"]],
  ["Job ready", ["ROLE_FIT", "JOB_MATCHING"]],
];
const emptyState = (icon, title, text, button = "") =>
  `<article class="card empty-state"><div class="icon">${ICONS[icon]}</div><h2>${esc(title)}</h2><p>${esc(text)}</p>${button}</article>`;
const gotoButton = (target, text, primary = true) =>
  `<button class="${primary ? "primary" : ""}" data-goto="${target}">${esc(text)}</button>`;
function bindGoto() {
  document.querySelectorAll("[data-goto]").forEach(
    (b) =>
      (b.onclick = () =>
        action(async () => {
          page = b.dataset.goto;
          await load();
        })),
  );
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
    "Your submission is saved and still processing. Open Overview again in a minute to see the result.",
  );
}
async function load() {
  Recording.cleanup();
  clearInterval(timer);
  currentSession = null;
  document.querySelectorAll("[data-page]").forEach((b) => {
    if (b.dataset.page === page) b.setAttribute("aria-current", "page");
    else b.removeAttribute("aria-current");
  });
  closeMenu();
  if (role !== "candidate") {
    $("page-title").textContent = "Institution readiness";
    $("user-name").textContent = userName;
    await Governance.dashboard(api, token, $("content"), role);
    return;
  }
  data = await api("/candidate/journey");
  $("user-name").textContent = data.profile?.name || userName;
  $("page-title").textContent = {
    home: "Overview",
    learning: "Learning plan",
    interviews: "AI interviews",
    jobs: "Matched jobs",
    preferences: "Job preferences",
    privacy: "Privacy and reviews",
  }[page];
  await {
    home: renderHome,
    learning: renderLearning,
    interviews: renderInterviews,
    jobs: renderJobs,
    preferences: renderPreferences,
    privacy: () => Governance.candidate(api, token, $("content")),
  }[page]();
  bindGoto();
}
function table(headers, rows) {
  if (!rows.length) return '<p class="muted">Nothing here yet.</p>';
  return `<div class="table-wrap"><table><thead><tr>${headers.map((v) => `<th>${esc(v)}</th>`).join("")}</tr></thead><tbody>${rows.map((row) => `<tr>${row.map((v) => `<td>${esc(v)}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`;
}
function nextStepCard(j, external) {
  const state = j.state;
  const step = (title, text, button = "") =>
    `<article class="card next-step"><p class="eyebrow">Your next step</p><h2>${esc(title)}</h2><p>${text}</p>${button}</article>`;
  if (data.review_pending)
    return step(
      "Your scores are being reviewed",
      "A person is checking your interview scores. Your next steps and certificate unlock when the review is finished.",
    );
  if (state === "REGISTERED")
    return step(
      "Take your strengths test",
      "A 45-minute test of your traits, aptitude, interests and work style. You can pause and come back; your answers are saved as you go.",
      '<button class="primary" id="start-psych">Start strengths test</button>',
    );
  if (state === "PSYCHOMETRIC_DONE")
    return step(
      "Choose your target role",
      "Your strengths test is done. Pick one of the roles recommended for you below.",
    );
  if (state === "ROLE_SELECTED")
    return step(
      "Your role assessment is being prepared",
      "This usually takes a minute. Open Overview again shortly.",
    );
  if (state === "JD_ASSESSMENT" && external.includes("jd"))
    return step(
      "Take your role assessments",
      "Your two role assessments are in your PluginLive student account. Open <strong>Assessments</strong> there to take them. Your result appears here once they are scored.",
    );
  if (state === "JD_ASSESSMENT")
    return step(
      "Take your role assessments",
      "Each assessment checks the skills your target role needs.",
      `<div class="actions">${data.definitions.map((r) => `<button class="primary" data-assessment="${esc(r.id)}">Start ${esc(r.title || `assessment ${r.seq}`)}</button>`).join("")}</div>`,
    );
  if (["LEARNING_A", "LEARNING_B"].includes(state))
    return step(
      "Continue your learning plan",
      "Your plan covers the skills your assessment showed you need to build.",
      gotoButton("learning", "Open learning plan"),
    );
  if (["INTERVIEW_READY", "AI_INTERVIEW"].includes(state))
    return step(
      "Take your AI interviews",
      "Two short interviews for your target role, with feedback on each answer.",
      gotoButton("interviews", "Open interviews"),
    );
  if (["ROLE_FIT", "JOB_MATCHING"].includes(state))
    return step(
      "You are job ready",
      "Download your certificate and see the jobs matched to you.",
      `<div class="actions">${gotoButton("jobs", "See matched jobs")}<button id="certificate-pdf">Download certificate</button></div>`,
    );
  if (state === "MENTOR_FLAG")
    return step(
      "Your mentor will help with the next round",
      "Your institution will review your attempts and help plan your next try. Your progress is saved.",
    );
  return "";
}
function tracker(state) {
  let current = STEPS.findIndex(([, states]) => states.includes(state));
  if (current < 0)
    current = data.attempts.some((r) => r.stage === "INTERVIEW") ? 4 : 2;
  const finished = state === "JOB_MATCHING";
  return `<article class="card"><h2>Your journey</h2><ol class="tracker">${STEPS.map(([name], i) => {
    const done = i < current || (finished && i === current);
    const cls = done ? "done" : i === current ? "current" : "";
    return `<li class="${cls}"${i === current && !done ? ' aria-current="step"' : ""}><span class="dot">${done ? "&#10003;" : i + 1}</span>${esc(name)}</li>`;
  }).join("")}</ol></article>`;
}
function renderHome() {
  const j = data.journey,
    s = data.readiness[0],
    p = data.psychometric;
  const external = data.external_stages || [];
  const stat = (title, value, hint) =>
    `<article class="card"><p class="stat-label">${esc(title)}</p>${value}<p class="muted">${hint}</p></article>`;
  let html =
    nextStepCard(j, external) +
    `<div class="grid">${stat(
      "Readiness index",
      s
        ? `<div class="metric">${Number(s.ri).toFixed(1)}<small> / 100</small></div>`
        : '<div class="metric empty">Not started yet</div>',
      s ? esc(s.band) : "Shown after your first assessment.",
    )}${stat(
      "Distance to job ready",
      s
        ? `<div class="metric">${Number(s.gap_points).toFixed(1)}<small> points</small></div>`
        : '<div class="metric empty">Not started yet</div>',
      s
        ? `${Number(s.gap_hours).toFixed(1)} learning hours · about ${esc(s.eta_days)} days`
        : "Your estimate appears after your first assessment.",
    )}${stat(
      "Target role",
      `<div class="metric${j.target_role_name ? "" : " empty"}">${esc(j.target_role_name || "Not chosen yet")}</div>`,
      j.target_role_name
        ? `<span class="badge">${esc(label(j.state))}</span>`
        : "You choose it after your strengths test.",
    )}</div>` +
    tracker(j.state);
  if (s)
    html +=
      '<div class="actions flush"><button id="summary-pdf">Download readiness summary</button></div>';
  if (p)
    html += card(
      "Roles recommended for you",
      `<div class="grid">${p.recommendations.map((r) => `<div class="card"><h3>${esc(r.role_name)}</h3><span class="badge success">${Number(r.fit_pct).toFixed(1)}% fit</span><p>${esc(r.why)}</p><p class="muted">${esc(r.strengths.join(" · "))}</p>${j.state === "PSYCHOMETRIC_DONE" ? `<button class="primary" data-role="${esc(r.role_id)}">Choose this role</button>` : ""}</div>`).join("")}</div>`,
    );
  for (const stage of ["JD", "INTERVIEW"]) {
    const rows = data.attempts.filter(
      (r) => r.stage === stage && r.avg_score !== null,
    );
    if (rows.length)
      html += card(
        `${stage === "JD" ? "Role assessment" : "Interview"} score trend`,
        rows
          .map(
            (r) =>
              `<p>Attempt ${esc(r.cycle_no)} · ${Number(r.avg_score).toFixed(1)} / 100<meter min="0" max="100" value="${Number(r.avg_score)}">${Number(r.avg_score)}</meter></p>`,
          )
          .join(""),
      );
  }
  if (s?.narrative)
    html += card("Recommended approach", `<p>${esc(s.narrative)}</p>`);
  if (data.skill_scores?.length)
    html += card(
      "Your skill breakdown",
      data.skill_scores
        .map(
          (r) =>
            `<p>${esc(r.name)} · ${r.score.toFixed(1)} / 100</p><progress max="100" value="${r.score}"></progress>`,
        )
        .join(""),
    );
  if (p)
    html += card(
      "Your strengths profile",
      table(
        ["Measure", "Score"],
        ["traits", "aptitude", "interests"].flatMap((group) =>
          Object.entries(p[group] || {}).map(([name, value]) => [
            label(name),
            Number(value).toFixed(1),
          ]),
        ),
      ),
    );
  if (data.attempts.length)
    html += card(
      "Your score history",
      table(
        ["Stage", "Attempt", "Average", "Result"],
        data.attempts.map((r) => [
          r.stage === "JD" ? "Role assessment" : label(r.stage),
          r.cycle_no,
          r.avg_score === null ? "In progress" : Number(r.avg_score).toFixed(1),
          r.decision ? label(r.decision) : "Pending",
        ]),
      ),
    );
  if (data.notifications.length)
    html += card(
      "Updates",
      data.notifications.map((r) => `<p>${esc(r.message)}</p>`).join(""),
    );
  $("content").innerHTML = html;
  $("summary-pdf")?.addEventListener("click", () =>
    action(() => downloadPdf(false)),
  );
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
      ? "Strengths test"
      : s.kind === "QUIZ"
        ? "Learning check"
        : "Role assessment";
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
    $("content").innerHTML = emptyState(
      "learning",
      "Your learning plan isn't ready yet",
      "It is built after your role assessment, around the skills you need to work on. Finish the steps on your Overview first.",
      gotoButton("home", "Go to Overview"),
    );
    return;
  }
  $("content").innerHTML = card(
    `Track ${p.track} · ${Number(p.target_hours).toFixed(1)} hours`,
    `<p class="muted">Due ${esc(p.due_date || "to be scheduled")} · <span class="badge${p.status === "COMPLETED" ? " success" : ""}">${esc(label(p.status))}</span></p><div class="grid">${p.items.map((item) => `<article class="card"><span class="badge">Week ${item.week_no || 1}</span><h3>${esc(item.title)}</h3><p>${esc(item.skill_name)} · ${item.hours} hours</p><progress max="100" value="${item.progress_pct}"></progress><p>${item.progress_pct}% complete</p>${item.lms ? `<button class="primary" data-launch="${item.id}">Start learning</button><p class="muted">Opens in LMS V1, already signed in. Your progress updates here automatically.</p>` : `${item.content_url && /^https:\/\//i.test(item.content_url) ? `<a class="button" href="${esc(item.content_url)}" target="_blank" rel="noopener noreferrer">Open learning module</a>` : ""}${p.status !== "COMPLETED" ? `<label>Progress (%)<input type="number" min="${item.progress_pct}" max="100" value="${item.progress_pct}" id="progress-${item.id}"></label><button data-progress="${item.id}">Save progress</button>` : ""}`}</article>`).join("")}</div>${p.status === "COMPLETED" ? "<p>Your next attempt unlocks after the learning requirement and cooldown are met.</p>" : p.lms ? "<p>Your learning check is the module quizzes in LMS V1: an average of 80% or more on the modules you attempt.</p>" : '<button class="primary" id="quiz">Take learning check</button>'}`,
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
  const interviewStates = ["INTERVIEW_READY", "AI_INTERVIEW", "LEARNING_B", "ROLE_FIT", "JOB_MATCHING", "MENTOR_FLAG"];
  if (!scripts.length && !feedback.length && !interviewStates.includes(data.journey.state)) {
    $("content").innerHTML = emptyState(
      "interviews",
      "Your AI interviews aren't open yet",
      "They unlock after your learning plan is complete. You'll take two short interviews for your target role and get feedback on every answer.",
      gotoButton("home", "Go to Overview"),
    );
    return;
  }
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
          `<button class="primary" data-interview="${n}">Open interview</button>`,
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
    : emptyState(
        "jobs",
        "No matched jobs yet",
        "Jobs that fit your target role and preferences appear here once you are job ready. Setting your job preferences now helps us match you better.",
        gotoButton("preferences", "Set job preferences"),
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
const CURRENCIES = ["INR", "USD", "EUR", "GBP", "AED", "SGD"];
async function renderPreferences() {
  const p = await api("/candidate/preferences");
  const months = p.experience_months ?? null;
  const locations = [...p.preferred_locations];
  const currencies = CURRENCIES.includes(p.currency || "INR")
    ? CURRENCIES
    : [p.currency, ...CURRENCIES];
  $("content").innerHTML = card(
    "What kind of job are you looking for?",
    `<form id="preferences-form"><p class="stat-label">Work experience</p><div class="form-row"><label>Years<input name="years" type="number" min="0" max="100" value="${months === null ? "" : Math.floor(months / 12)}"></label><label>Months<input name="months" type="number" min="0" max="11" value="${months === null ? "" : months % 12}"></label></div><label>Preferred locations<span class="hint">Type a city and press Enter.</span><input id="location-input" maxlength="100" placeholder="e.g. Chennai"></label><div class="chips location-chips" id="location-chips"></div><fieldset><legend>Employment type</legend><div class="chips">${["full_time", "part_time", "contract", "internship"].map((v) => `<label class="chip"><input type="checkbox" name="employment_types" value="${v}" ${p.employment_types.includes(v) ? "checked" : ""}>${esc(label(v))}</label>`).join("")}</div></fieldset><div class="form-row"><label>Minimum salary per year<input name="minimum_salary" type="number" min="0" step="1000" value="${esc(p.minimum_salary ?? "")}"></label><label>Currency<select name="currency">${currencies.map((c) => `<option ${c === (p.currency || "INR") ? "selected" : ""}>${esc(c)}</option>`).join("")}</select></label></div><button class="primary">Save preferences</button></form>`,
  );
  const drawLocations = () => {
    $("location-chips").innerHTML = locations
      .map(
        (v, i) =>
          `<span class="chip">${esc(v)}<button type="button" data-remove="${i}" aria-label="Remove ${esc(v)}">&times;</button></span>`,
      )
      .join("");
    $("location-chips")
      .querySelectorAll("[data-remove]")
      .forEach(
        (b) =>
          (b.onclick = () => {
            locations.splice(Number(b.dataset.remove), 1);
            drawLocations();
          }),
      );
  };
  drawLocations();
  $("location-input").onkeydown = (e) => {
    if (e.key !== "Enter") return;
    e.preventDefault();
    const v = e.target.value.trim();
    if (v && !locations.some((l) => l.toLowerCase() === v.toLowerCase()))
      locations.push(v);
    e.target.value = "";
    drawLocations();
  };
  $("preferences-form").onsubmit = (e) => {
    e.preventDefault();
    action(async () => {
      const f = new FormData(e.target);
      const typed = $("location-input").value.trim();
      if (typed && !locations.includes(typed)) locations.push(typed);
      const hasExperience = f.get("years") !== "" || f.get("months") !== "";
      await api("/candidate/preferences", "PUT", {
        experience_months: hasExperience
          ? Number(f.get("years") || 0) * 12 + Number(f.get("months") || 0)
          : null,
        preferred_locations: locations,
        employment_types: f.getAll("employment_types"),
        minimum_salary: f.get("minimum_salary") || null,
        currency: f.get("currency") || null,
      });
      message(
        "Your preferences are saved. They will be used for the next job refresh.",
      );
      await renderPreferences();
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
    userName = f.get("email");
    page = "home";
    document.querySelectorAll("[data-page]").forEach((b) => {
      b.hidden = role !== "candidate" && b.dataset.page !== "home";
    });
    e.target.reset();
    $("login-message").textContent = "";
    $("login").hidden = true;
    $("workspace").hidden = false;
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
function closeMenu() {
  $("workspace").classList.remove("menu-open");
  $("scrim").hidden = true;
  $("menu-toggle").setAttribute("aria-expanded", "false");
}
$("menu-toggle").onclick = () => {
  $("workspace").classList.add("menu-open");
  $("scrim").hidden = false;
  $("menu-toggle").setAttribute("aria-expanded", "true");
};
$("scrim").onclick = closeMenu;
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") closeMenu();
});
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
