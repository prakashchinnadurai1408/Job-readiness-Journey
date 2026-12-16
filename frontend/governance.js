"use strict";
/* exported Governance */
/* Shared candidate and staff controls; credentials are supplied in memory. */
const Governance = (() => {
  const e = (v) =>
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
  const card = (title, content) =>
    `<article class="card"><h2>${e(title)}</h2>${content}</article>`;
  const table = (rows) =>
    !rows.length
      ? "<p>No records yet.</p>"
      : `<div class="table-wrap"><table><thead><tr>${Object.keys(rows[0])
          .map((k) => `<th>${e(k)}</th>`)
          .join("")}</tr></thead><tbody>${rows
          .map(
            (r) =>
              `<tr>${Object.values(r)
                .map(
                  (v) =>
                    `<td>${e(typeof v === "object" ? JSON.stringify(v) : v)}</td>`,
                )
                .join("")}</tr>`,
          )
          .join("")}</tbody></table></div>`;
  const run = (fn) => async (event) => {
    event?.preventDefault();
    try {
      await fn(event);
    } catch (error) {
      document.getElementById("message").textContent = error.message;
    }
  };
  const notice = (text) => {
    document.getElementById("message").textContent = text;
  };
  async function download(path, token, filename) {
    const result = await fetch(path, {
      headers: { Authorization: `Bearer ${token}` },
    });
    if (!result.ok)
      throw new Error(
        "Download is unavailable. Check your access and filters.",
      );
    const url = URL.createObjectURL(await result.blob()),
      link = document.createElement("a");
    link.href = url;
    link.download = filename;
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 10000);
  }
  // Plain-language names for internal journey states and values.
  const LABELS = {
    REGISTERED: "Registered",
    PSYCHOMETRIC_DONE: "Strengths test done",
    ROLE_SELECTED: "Role chosen",
    JD_ASSESSMENT: "Role assessment",
    LEARNING_A: "Learning",
    INTERVIEW_READY: "Ready for interview",
    AI_INTERVIEW: "AI interview",
    LEARNING_B: "Interview practice",
    ROLE_FIT: "Job ready",
    JOB_MATCHING: "Job matching",
    MENTOR_FLAG: "Needs mentor",
    SCORE_REVIEW: "Score under review",
    INTERVIEW: "AI interview",
    JD: "Role assessment",
  };
  const label = (v) => {
    if (v === null || v === undefined || v === "") return "—";
    const text = String(v);
    if (LABELS[text]) return LABELS[text];
    const words = text.replaceAll("_", " ").toLowerCase();
    return words.charAt(0).toUpperCase() + words.slice(1);
  };
  const svg = (d) =>
    `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="${d}"/></svg>`;
  const ICONS = {
    learning: svg(
      "M2 5h7a3 3 0 0 1 3 3v13a2 2 0 0 0-2-2H2zM22 5h-7a3 3 0 0 0-3 3v13a2 2 0 0 1 2-2h8z",
    ),
    interviews: svg("M9 5a3 3 0 0 1 6 0v6a3 3 0 0 1-6 0zM5 10a7 7 0 0 0 14 0M12 17v5"),
    jobs: svg(
      "M4 7h16a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V9a2 2 0 0 1 2-2zM16 7V5a2 2 0 0 0-2-2h-4a2 2 0 0 0-2 2v2",
    ),
  };
  const fmt = (v, digits = 1) =>
    v === null || v === undefined ? "—" : Number(v).toFixed(digits);
  const grid = (headers, rows) =>
    !rows.length
      ? '<p class="muted">No data yet.</p>'
      : `<div class="table-wrap"><table><thead><tr>${headers.map((h) => `<th>${e(h)}</th>`).join("")}</tr></thead><tbody>${rows.map((r) => `<tr>${r.map((v) => `<td>${e(v)}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`;

  async function candidate(api, token, node) {
    const [prefs, reviews, feedback] = await Promise.all([
      api("/candidate/communication-preferences"),
      api("/candidate/score-reviews"),
      api("/candidate/journey/feedback"),
    ]);
    const tabs = [
      ["messages", "Messages"],
      ["review", "Score review"],
      ["fairness", "Fairness data"],
      ["erasure", "Delete my data"],
    ];
    node.innerHTML =
      `<div class="actions flush"><button id="progress-pdf">Download progress report</button></div>` +
      `<div class="tabs" role="tablist">${tabs.map(([id, name], i) => `<button class="tab" role="tab" id="tab-${id}" aria-controls="panel-${id}" aria-selected="${i === 0}">${name}</button>`).join("")}</div>` +
      `<article class="card" role="tabpanel" id="panel-messages" aria-labelledby="tab-messages"><h2>How we contact you</h2><p class="muted">Choose how you receive journey updates and job alerts. You can turn these off at any time.</p><form id="communication"><label class="switch"><input name="email" type="checkbox" ${prefs.email ? "checked" : ""}>Email</label><br><label class="switch"><input name="whatsapp" type="checkbox" ${prefs.whatsapp ? "checked" : ""}>WhatsApp</label><p class="muted">Consent policy version ${e(prefs.policy_version)}</p><button class="primary">Save</button></form></article>` +
      `<article class="card" role="tabpanel" id="panel-review" aria-labelledby="tab-review" hidden><h2>Ask for a score review</h2><p class="muted">If you think an interview score is wrong, a person can review the evidence. Your journey pauses until the review is finished.</p>${
        feedback.length
          ? `<form id="dispute"><label>Interview<select name="interview_id" required>${feedback.map((r) => `<option value="${e(r.id)}">Interview ${e(r.seq)} · score ${fmt(r.overall_score)}</option>`).join("")}</select></label><label>Why should it be reviewed?<textarea name="reason" minlength="10" maxlength="2000" required></textarea></label><button class="primary">Request review</button></form>`
          : '<p class="badge">You can ask for a review after your AI interviews are scored.</p>'
      }<h3 class="section-gap">Your review requests</h3>${grid(
        ["Requested", "Status", "Decision"],
        reviews.map((r) => [
          r.created_at ? new Date(r.created_at).toLocaleDateString() : "—",
          label(r.status),
          label(r.decision),
        ]),
      )}</article>` +
      `<article class="card" role="tabpanel" id="panel-fairness" aria-labelledby="tab-fairness" hidden><h2>Voluntary fairness data</h2><p class="muted">Optional. It is encrypted, used only in group totals to check our scoring is fair, and never affects your own scores.</p><form id="fairness"><div class="form-row"><label>Gender<select name="gender"><option value="prefer_not_to_say">Prefer not to say</option><option value="female">Female</option><option value="male">Male</option><option value="non_binary">Non-binary</option></select></label><label>Region<input name="region" maxlength="100" required placeholder="e.g. Tamil Nadu"></label><label>College tier<select name="college_tier">${["tier_1", "tier_2", "tier_3", "other"].map((v) => `<option value="${v}">${label(v)}</option>`).join("")}</select></label></div><label class="check"><input name="consent" type="checkbox" required>I agree to this use of my data.</label><div class="actions"><button class="primary">Save</button><button type="button" id="withdraw-fairness">Withdraw and delete this data</button></div></form></article>` +
      `<article class="card" role="tabpanel" id="panel-erasure" aria-labelledby="tab-erasure" hidden><h2>Delete my data</h2><div class="warning-box">This cannot be undone. When an administrator completes your request, your account is closed and your recordings and private content are removed. A minimal record of scores is kept for audit.</div><form id="erasure"><label>Reason<textarea name="reason" minlength="10" maxlength="2000" required></textarea></label><label class="check"><input type="checkbox" required>I understand my account will be closed.</label><button class="danger">Request deletion</button></form></article>`;
    node.querySelectorAll('[role="tab"]').forEach(
      (tab) =>
        (tab.onclick = () => {
          node.querySelectorAll('[role="tab"]').forEach((t) => {
            const isActive = t === tab;
            t.setAttribute("aria-selected", String(isActive));
            node.querySelector("#" + t.getAttribute("aria-controls")).hidden =
              !isActive;
          });
        }),
    );
    node.querySelector("#communication").onsubmit = run(async (ev) => {
      const f = new FormData(ev.target);
      await api("/candidate/communication-preferences", "PUT", {
        email: f.has("email"),
        whatsapp: f.has("whatsapp"),
        policy_version: prefs.policy_version,
      });
      notice("Your contact preferences are saved.");
    });
    const dispute = node.querySelector("#dispute");
    if (dispute)
      dispute.onsubmit = run(async (ev) => {
        await api(
          "/candidate/score-reviews",
          "POST",
          Object.fromEntries(new FormData(ev.target)),
        );
        await candidate(api, token, node);
        notice("Your review request is saved.");
      });
    node.querySelector("#fairness").onsubmit = run(async (ev) => {
      const f = new FormData(ev.target);
      await api("/candidate/fairness-profile", "PUT", {
        gender: f.get("gender"),
        region: f.get("region"),
        college_tier: f.get("college_tier"),
        consent: f.has("consent"),
      });
      notice("Your fairness data is saved.");
    });
    node.querySelector("#withdraw-fairness").onclick = run(async () => {
      await api("/candidate/fairness-profile", "DELETE");
      notice("Consent withdrawn and your fairness data deleted.");
    });
    node.querySelector("#erasure").onsubmit = run(async (ev) => {
      await api(
        "/candidate/privacy-requests",
        "POST",
        Object.fromEntries(new FormData(ev.target)),
      );
      notice("Your deletion request is sent to an administrator.");
    });
    node.querySelector("#progress-pdf").onclick = run(() =>
      download(
        "/candidate/journey/analytics.pdf",
        token,
        "readiness-progress.pdf",
      ),
    );
  }

  const options = (rows, key, name) => [
    ...new Map(
      rows.filter((r) => r[key]).map((r) => [r[key], r[name] || r[key]]),
    ),
  ];
  async function dashboard(api, token, node, staff = false) {
    node.innerHTML =
      `<article class="card"><form id="report-filters" class="toolbar"><div class="form-row grow"><label>Batch<select name="batch_id"><option value="">All batches</option></select></label><label>Role<select name="role_id"><option value="">All roles</option></select></label><label>Branch<select name="branch"><option value="">All branches</option></select></label>${staff ? "" : '<label>Institution ID<input name="institution_id"></label>'}</div><div class="actions flush"><button class="primary">Apply</button><button type="button" id="export-pdf">PDF</button><button type="button" id="export-xlsx">Excel</button></div></form></article><div id="report-results"></div>` +
      (staff === "tpo"
        ? '<article class="card"><h2>Weekly email report</h2><label class="switch"><input type="checkbox" id="weekly-reports">Send me the readiness report every week</label></article>'
        : "");
    if (staff === "mentor") {
      const button = document.createElement("button");
      button.textContent = "Review disputed scores";
      button.onclick = run(() => operations(api, token, node, true));
      node.append(button);
    }
    let query = "";
    let hasOptions = false;
    const filters = node.querySelector("#report-filters");
    const fillOptions = (students) => {
      for (const [field, key, name] of [
        ["batch_id", "batch_id", "batch"],
        ["role_id", "role_id", "role"],
        ["branch", "branch", "branch"],
      ])
        filters[field].innerHTML += options(students, key, name)
          .map(([value, text]) => `<option value="${e(value)}">${e(text)}</option>`)
          .join("");
      hasOptions = true;
    };
    const drawStudents = (students, term) => {
      const shown = students.filter((r) =>
        `${r.candidate_name} ${r.batch} ${r.branch} ${r.role}`
          .toLowerCase()
          .includes(term.toLowerCase()),
      );
      node.querySelector("#student-rows").innerHTML = grid(
        ["Student", "Batch", "Branch", "Target role", "Stage", "Readiness", "Band", "Role assessment", "Interview"],
        shown.map((r) => [
          r.candidate_name || "—",
          r.batch || "—",
          r.branch || "—",
          r.role || "Not chosen",
          label(r.state),
          fmt(r.ri),
          r.band || "—",
          fmt(r.jd),
          fmt(r.interview),
        ]),
      );
    };
    const refresh = async () => {
      const d = await api("/governance/analytics" + query),
        result = node.querySelector("#report-results"),
        sum = d.summary,
        total = Math.max(sum.candidates, 1);
      if (!hasOptions) fillOptions(d.candidates);
      const stat = (name, value, hint = "") =>
        `<article class="card"><p class="stat-label">${e(name)}</p><div class="metric">${value}</div>${hint ? `<p class="muted">${e(hint)}</p>` : ""}</article>`;
      result.innerHTML =
        `<div class="grid stats">${stat("Students", e(sum.candidates))}${stat("Job ready", e(sum.job_ready), `${Math.round((100 * sum.job_ready) / total)}% of students`)}${stat("Average readiness", `${fmt(sum.average_ri)}<small> / 100</small>`)}${stat("Days to job ready", sum.median_days_to_fit === null ? '<span class="muted">—</span>' : e(sum.median_days_to_fit), "Median")}${stat("At risk", e(sum.at_risk), "Needs mentor or under review")}</div>` +
        `<article class="card"><h2>Journey funnel</h2>${d.funnel
          .map((r) => {
            const pct = Math.round((100 * r.count) / total);
            return `<div class="bar-row"><span>${e(label(r.stage))}</span><div class="bar" role="img" aria-label="${e(label(r.stage))}: ${r.count} students"><span style="width:${pct}%"></span></div><span class="bar-value">${e(r.count)} · ${pct}%</span></div>`;
          })
          .join("")}</article>` +
        `<div class="grid"><article class="card"><h2>Readiness bands</h2>${grid(
          ["Band", "Students"],
          d.readiness.map((r) => [r.band, r.count]),
        )}</article><article class="card"><h2>Skill gaps</h2>${grid(
          ["Skill", "Average score", "Students measured"],
          d.skill_gaps.map((r) => [r.skill, fmt(r.score), r.measured_candidates]),
        )}</article><article class="card"><h2>Learning</h2>${grid(
          ["Track", "Plans", "Hours done", "Score gain"],
          d.learning.map((r) => [r.track, r.plans, fmt(r.completed_hours), fmt(r.score_gain)]),
        )}</article><article class="card"><h2>Job alerts</h2>${grid(
          ["Channel", "Sent", "Opened", "Clicked", "Applied"],
          d.jobs.map((r) => [label(r.channel), r.sent, r.opened, r.clicked, r.applied]),
        )}</article></div>` +
        `<article class="card"><div class="toolbar"><h2>Students</h2><label class="search">Search<input id="student-search" type="search" placeholder="Name, batch, branch or role"></label></div><div id="student-rows"></div></article>`;
      drawStudents(d.candidates, "");
      node.querySelector("#student-search").oninput = (ev) =>
        drawStudents(d.candidates, ev.target.value);
    };
    filters.onsubmit = run(async (ev) => {
      const params = new URLSearchParams();
      for (const [key, value] of new FormData(ev.target))
        if (value.trim()) params.set(key, value.trim());
      query = params.size ? "?" + params : "";
      await refresh();
    });
    for (const kind of ["pdf", "xlsx"])
      node.querySelector("#export-" + kind).onclick = run(() =>
        download(
          `/governance/exports/${kind}${query}`,
          token,
          "readiness-cohort." + kind,
        ),
      );
    if (staff === "tpo") {
      const toggle = node.querySelector("#weekly-reports");
      api("/staff/report-subscription")
        .then((r) => (toggle.checked = r.weekly_reports))
        .catch(() => {});
      toggle.onchange = run(async () => {
        await api("/staff/report-subscription", "PUT", {
          weekly_reports: toggle.checked,
        });
        notice(
          toggle.checked
            ? "You will get the readiness report by email every week."
            : "Weekly email report turned off.",
        );
      });
    }
    await refresh();
  }
  async function operations(api, token, node, mentor = false) {
    node.innerHTML = card(
      "Governance operations",
      '<label>View<select id="operation"><option value="reviews">Score reviews</option><option value="deliveries">Delivery reconciliation</option><option value="transcriptions">Transcription reconciliation</option><option value="privacy-requests">Privacy requests</option><option value="bias-audit">Fairness monitoring</option><option value="retention-policy">Retention policy</option><option value="embedding-policy">Semantic ranking integration</option></select></label><div id="operation-body"></div>',
    );
    if (mentor)
      node.querySelectorAll("#operation option").forEach((option) => {
        if (option.value !== "reviews") option.remove();
      });
    const refresh = async () => {
      const kind = node.querySelector("#operation").value,
        body = node.querySelector("#operation-body"),
        data = await api("/governance/" + kind);
      if (kind.endsWith("policy")) {
        body.innerHTML = `<form id="policy-form"><p>Edit the configuration below. Credentials belong in deployment secrets.</p><textarea name="json" rows="12" required>${e(JSON.stringify(data, null, 2))}</textarea><button>Save policy</button></form>`;
        body.querySelector("form").onsubmit = run(async (ev) => {
          await api(
            "/governance/" + kind,
            "PUT",
            JSON.parse(new FormData(ev.target).get("json")),
          );
          notice("Policy saved.");
        });
        return;
      }
      if (kind === "transcriptions") {
        body.innerHTML =
          table(data) +
          data
            .map(
              (row, i) =>
                `<form data-transcription="${i}"><h3>${e(row.id)}</h3><label>Confirmed status<select name="status"><option value="cancelled">Cancel processing</option><option value="transcribed">Transcript confirmed</option></select></label><label>Confirmed transcript<textarea name="transcript" maxlength="50000"></textarea></label><label>Reason<textarea name="reason" minlength="10" maxlength="2000" required></textarea></label><button>Record reconciliation</button></form>`,
            )
            .join("");
        body.querySelectorAll("[data-transcription]").forEach(
          (form) =>
            (form.onsubmit = run(async (event) => {
              const value = Object.fromEntries(new FormData(event.target));
              value.transcript = value.transcript || null;
              await api(
                `/governance/transcriptions/${data[form.dataset.transcription].id}/resolve`,
                "POST",
                value,
              );
              await refresh();
              notice("Transcription reconciled.");
            })),
        );
        return;
      }
      if (kind === "bias-audit") {
        body.innerHTML =
          table(data.groups) +
          `<p>${e(data.suppressed_groups)} small groups suppressed. ${e(data.interpretation)}</p>`;
        return;
      }
      body.innerHTML =
        table(data) +
        data
          .map(
            (r, i) =>
              `<details><summary>${e(r.id)} · ${e(r.status)}</summary>${kind === "reviews" ? `<button data-evidence="${i}">Show original rubric evidence</button><pre id="evidence-${i}"></pre>` : ""}<form data-resolve="${i}">${kind === "reviews" ? '<label>Decision<select name="decision"><option value="rejected">Reject dispute</option><option value="approved">Approve score correction</option></select></label><label>Corrected dimensions (JSON, required for approval)<textarea name="dimensions" placeholder="Enter the five reviewed rubric scores as JSON"></textarea></label>' : kind === "deliveries" ? '<label>Confirmed status<select name="status"><option value="cancelled">Cancelled</option><option value="sent">Sent</option></select></label><label>Provider receipt<input name="provider_reference"></label>' : '<p>Executing erasure revokes access and removes private content. Resolve all pending work first.</p><label><input type="checkbox" required>I reviewed this privacy request.</label>'}${kind !== "privacy-requests" ? '<label>Reason<textarea name="reason" minlength="10" maxlength="2000" required></textarea></label>' : ""}<button>${kind === "privacy-requests" ? "Execute erasure" : "Record decision"}</button></form></details>`,
          )
          .join("");
      body.querySelectorAll("[data-evidence]").forEach(
        (b) =>
          (b.onclick = run(async () => {
            body.querySelector("#evidence-" + b.dataset.evidence).textContent =
              JSON.stringify(
                await api(
                  `/governance/reviews/${data[b.dataset.evidence].id}/evidence`,
                ),
                null,
                2,
              );
          })),
      );
      body.querySelectorAll("[data-resolve]").forEach(
        (form) =>
          (form.onsubmit = run(async (ev) => {
            const r = data[form.dataset.resolve],
              f = Object.fromEntries(new FormData(ev.target));
            if (kind === "reviews")
              f.dimensions =
                f.decision === "approved" ? JSON.parse(f.dimensions) : null;
            if (kind === "deliveries")
              f.provider_reference = f.provider_reference || null;
            await api(
              `/governance/${kind}/${r.id}/${kind === "privacy-requests" ? "execute" : "resolve"}`,
              "POST",
              kind === "privacy-requests" ? undefined : f,
            );
            await refresh();
            notice("Operation completed.");
          })),
      );
    };
    node.querySelector("#operation").onchange = run(refresh);
    await refresh();
  }
  return { candidate, dashboard, operations, download, label, ICONS };
})();
