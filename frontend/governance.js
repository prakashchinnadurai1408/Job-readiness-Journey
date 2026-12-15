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
  async function candidate(api, token, node) {
    const [prefs, reviews] = await Promise.all([
      api("/candidate/communication-preferences"),
      api("/candidate/score-reviews"),
    ]);
    node.innerHTML =
      card(
        "Messages and privacy",
        `<form id="communication"><p>Choose how you receive journey updates and job alerts. You can withdraw consent here.</p><label><input name="email" type="checkbox" ${prefs.email ? "checked" : ""}>Email</label><label><input name="whatsapp" type="checkbox" ${prefs.whatsapp ? "checked" : ""}>WhatsApp</label><p>Consent policy: ${e(prefs.policy_version)}</p><button>Save communication consent</button></form><button id="progress-pdf">Download progress report</button>`,
      ) +
      card(
        "Score review",
        `<p>After completing both interviews in the current cycle, request a human review of the evidence. Progression pauses until review is resolved.</p><form id="dispute"><label>Interview<select name="interview_id" required></select></label><label>Reason<textarea name="reason" minlength="10" maxlength="2000" required></textarea></label><button>Request review</button></form>${table(reviews)}`,
      ) +
      card(
        "Voluntary fairness monitoring",
        `<p>Optional demographic data is encrypted and used only in aggregated fairness monitoring, with small groups suppressed. It does not affect scoring.</p><form id="fairness"><label>Gender<select name="gender"><option value="prefer_not_to_say">Prefer not to say</option><option value="female">Female</option><option value="male">Male</option><option value="non_binary">Non binary</option></select></label><label>Region<input name="region" maxlength="100" required></label><label>College tier<select name="college_tier">${["tier_1", "tier_2", "tier_3", "other"].map((v) => `<option>${v}</option>`).join("")}</select></label><label><input name="consent" type="checkbox" required>I consent to this use of my demographic data.</label><button>Save voluntary profile</button></form><button id="withdraw-fairness">Withdraw fairness consent</button>`,
      ) +
      card(
        "Request erasure",
        `<p>An administrator reviews this request and resolves any pending processing. Minimal score and audit records are retained; recordings and private content are removed.</p><form id="erasure"><label>Reason<textarea name="reason" minlength="10" maxlength="2000" required></textarea></label><label><input type="checkbox" required>I understand this will revoke my account when completed.</label><button>Submit privacy request</button></form>`,
      );
    const feedback = await api("/candidate/journey/feedback");
    node.querySelector('[name="interview_id"]').innerHTML = feedback
      .map(
        (r) =>
          `<option value="${e(r.id)}">Interview ${e(r.seq)} · ${e(r.overall_score)}</option>`,
      )
      .join("");
    node.querySelector("#communication").onsubmit = run(async (ev) => {
      const f = new FormData(ev.target);
      await api("/candidate/communication-preferences", "PUT", {
        email: f.has("email"),
        whatsapp: f.has("whatsapp"),
        policy_version: prefs.policy_version,
      });
      notice("Communication preferences saved.");
    });
    node.querySelector("#dispute").onsubmit = run(async (ev) => {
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
      notice("Voluntary profile saved.");
    });
    node.querySelector("#withdraw-fairness").onclick = run(async () => {
      await api("/candidate/fairness-profile", "DELETE");
      notice(
        "Fairness consent withdrawn and voluntary demographic data removed.",
      );
    });
    node.querySelector("#erasure").onsubmit = run(async (ev) => {
      await api(
        "/candidate/privacy-requests",
        "POST",
        Object.fromEntries(new FormData(ev.target)),
      );
      notice("Privacy request submitted for review.");
    });
    node.querySelector("#progress-pdf").onclick = run(() =>
      download(
        "/candidate/journey/analytics.pdf",
        token,
        "readiness-progress.pdf",
      ),
    );
  }
  async function dashboard(api, token, node, staff = false) {
    node.innerHTML =
      card(
        "Cohort reports",
        `<form id="report-filters"><label>Batch ID<input name="batch_id"></label><label>Role ID<input name="role_id"></label><label>Branch<input name="branch"></label>${staff ? "" : '<label>Institution ID<input name="institution_id"></label>'}<button>Apply filters</button></form><div class="actions"><button id="export-pdf">Download PDF</button><button id="export-xlsx">Download Excel</button></div><div id="report-results"></div>`,
      ) +
      (staff === "tpo"
        ? card(
            "Weekly reports",
            '<button id="subscribe">Subscribe to weekly email reports</button><button id="unsubscribe">Unsubscribe</button>',
          )
        : "");
    if (staff === "mentor") {
      const button = document.createElement("button");
      button.textContent = "Review disputed scores";
      button.onclick = run(() => operations(api, token, node, true));
      node.append(button);
    }
    let query = "";
    const refresh = async () => {
      const d = await api("/governance/analytics" + query),
        result = node.querySelector("#report-results");
      result.innerHTML =
        table([d.summary]) +
        `<h3>Journey funnel</h3>${d.funnel.map((r) => `<p>${e(r.stage)} · ${e(r.count)}<meter min="0" max="${Math.max(d.summary.candidates, 1)}" value="${r.count}">${r.count}</meter></p>`).join("")}` +
        ["readiness", "skill_gaps", "learning", "jobs", "candidates"]
          .map((k) => `<h3>${e(k.replaceAll("_", " "))}</h3>${table(d[k])}`)
          .join("");
    };
    node.querySelector("#report-filters").onsubmit = run(async (ev) => {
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
    if (staff === "tpo")
      for (const [id, value] of [
        ["subscribe", true],
        ["unsubscribe", false],
      ])
        node.querySelector("#" + id).onclick = run(async () => {
          await api("/staff/report-subscription", "PUT", {
            weekly_reports: value,
          });
          notice("Weekly report preference saved.");
        });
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
  return { candidate, dashboard, operations, download };
})();
