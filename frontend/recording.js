"use strict";
/* exported Recording */
const Recording = (() => {
  let stop = () => {};
  function cleanup() {
    stop();
    stop = () => {};
  }
  async function mount(api, token, node, interview) {
    cleanup();
    node.className = "card";
    node.innerHTML =
      '<h2>Optional interview recording</h2><p>Record audio or video with your consent. Recordings are encrypted and retained under your institution’s policy. Review a transcript before using it in your written answers. Maximum 25 MiB or 5 minutes.</p><label><input id="record-consent" type="checkbox">I consent to recording, storage and transcription by the configured provider.</label><label>Recording mode<select id="record-mode"><option value="audio">Audio</option><option value="video">Video and audio</option></select></label><div class="actions"><button id="record-start">Start recording</button><button id="record-stop" disabled>Stop and save</button><button id="read-questions">Read questions aloud</button><button id="record-refresh">Refresh recordings</button></div><p id="record-status" role="status"></p><div id="recordings"></div>';
    const status = (text) => {
      node.querySelector("#record-status").textContent = text;
    };
    const safe = (fn) => async () => {
      try {
        await fn();
      } catch (error) {
        status(error.message);
      }
    };
    let recorder = null,
      stream = null,
      timeout = null,
      parts = [],
      bytes = 0,
      urls = [],
      discard = false;
    stop = () => {
      discard = true;
      if (recorder?.state === "recording") recorder.stop();
      stream?.getTracks().forEach((t) => t.stop());
      clearTimeout(timeout);
      urls.forEach((u) => URL.revokeObjectURL(u));
      window.speechSynthesis?.cancel();
    };
    const refresh = async () => {
      const rows = await api("/candidate/media"),
        container = node.querySelector("#recordings");
      urls.forEach((u) => URL.revokeObjectURL(u));
      urls = [];
      container.replaceChildren();
      for (const row of rows.filter(
        (r) =>
          r.stage_attempt_id === interview.stage_attempt_id &&
          r.seq === interview.seq,
      )) {
        const item = document.createElement("article"),
          p = document.createElement("p");
        p.textContent = `${row.status} · ${Math.round(row.size / 1024)} KiB · expires ${row.expires_at}`;
        item.append(p);
        if (!["uploading", "expired", "erase_pending"].includes(row.status)) {
          const play = document.createElement("button");
          play.textContent = "Load playback";
          play.onclick = safe(async () => {
            const result = await fetch(`/candidate/media/${row.id}/content`, {
              headers: { Authorization: `Bearer ${token}` },
            });
            if (!result.ok) throw new Error("Playback unavailable");
            const url = URL.createObjectURL(await result.blob());
            urls.push(url);
            const player = document.createElement(
              row.mime.startsWith("video") ? "video" : "audio",
            );
            player.controls = true;
            player.src = url;
            item.append(player);
            play.disabled = true;
          });
          item.append(play);
        }
        if (row.status === "stored") {
          const transcribe = document.createElement("button");
          transcribe.textContent = "Request transcription";
          transcribe.onclick = safe(async () => {
            await api(`/candidate/media/${row.id}/transcribe`, "POST");
            await refresh();
            status("Transcription queued. Refresh to check progress.");
          });
          item.append(transcribe);
        }
        if (row.transcript) {
          const text = document.createElement("textarea");
          text.readOnly = true;
          text.value = row.transcript;
          text.setAttribute(
            "aria-label",
            "Recording transcript to review and copy",
          );
          item.append(text);
        }
        container.append(item);
      }
    };
    node.querySelector("#read-questions").onclick = safe(async () => {
      if (!window.speechSynthesis)
        throw new Error("Speech playback is unavailable in this browser.");
      window.speechSynthesis.cancel();
      window.speechSynthesis.speak(
        new SpeechSynthesisUtterance(
          interview.questions
            .map((q, i) => `${i + 1}. ${q.question}`)
            .join(". "),
        ),
      );
    });
    node.querySelector("#record-start").onclick = safe(async () => {
      if (!node.querySelector("#record-consent").checked)
        throw new Error("Recording consent is required.");
      if (!navigator.mediaDevices || !window.MediaRecorder)
        throw new Error(
          "Recording requires a supported browser and secure HTTPS connection.",
        );
      const video = node.querySelector("#record-mode").value === "video",
        mime = video ? "video/webm" : "audio/webm";
      if (!MediaRecorder.isTypeSupported(mime))
        throw new Error(
          "WebM recording is unavailable in this browser. You can use written answers.",
        );
      const preferences = await api("/candidate/communication-preferences");
      const row = await api("/candidate/media", "POST", {
        stage_attempt_id: interview.stage_attempt_id,
        seq: interview.seq,
        mime,
        consent: true,
        policy_version: preferences.policy_version,
      });
      stream = await navigator.mediaDevices.getUserMedia({
        audio: true,
        video,
      });
      try {
        recorder = new MediaRecorder(stream, {
          mimeType: mime,
          videoBitsPerSecond: 200000,
          audioBitsPerSecond: 32000,
        });
      } catch (error) {
        stream.getTracks().forEach((t) => t.stop());
        throw error;
      }
      parts = [];
      bytes = 0;
      discard = false;
      recorder.ondataavailable = (event) => {
        if (event.data.size) {
          parts.push(event.data);
          bytes += event.data.size;
        }
        if (bytes > 25 * 1024 * 1024) {
          discard = true;
          recorder.stop();
          status("Recording exceeds 25 MiB. Please record a shorter response.");
        }
      };
      recorder.onstop = () => {
        stream.getTracks().forEach((t) => t.stop());
        clearTimeout(timeout);
        node.querySelector("#record-start").disabled = false;
        node.querySelector("#record-stop").disabled = true;
        if (discard) return;
        safe(async () => {
          status("Encrypting and saving your recording…");
          const blob = new Blob(parts, { type: mime });
          for (
            let offset = 0, index = 0;
            offset < blob.size;
            offset += 196608, index++
          ) {
            const result = await fetch(
              `/candidate/media/${row.id}/chunks/${index}`,
              {
                method: "PUT",
                headers: {
                  Authorization: `Bearer ${token}`,
                  "Content-Type": "application/octet-stream",
                },
                body: blob.slice(offset, offset + 196608),
              },
            );
            if (!result.ok)
              throw new Error(
                "Recording upload failed. Keep this page open and contact your institution.",
              );
          }
          await api(`/candidate/media/${row.id}/complete`, "POST");
          parts = [];
          status("Recording saved. Review playback or request a transcript.");
          await refresh();
        })();
      };
      recorder.start(1000);
      node.querySelector("#record-start").disabled = true;
      node.querySelector("#record-stop").disabled = false;
      timeout = setTimeout(() => {
        if (recorder.state === "recording") recorder.stop();
      }, 300000);
      status("Recording. Use Stop and save when finished.");
    });
    node.querySelector("#record-stop").onclick = () => {
      if (recorder?.state === "recording") recorder.stop();
    };
    node.querySelector("#record-refresh").onclick = safe(refresh);
    await refresh();
  }
  window.addEventListener("pagehide", cleanup);
  return { mount, cleanup };
})();
