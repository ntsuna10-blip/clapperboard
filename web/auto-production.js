const apForm = document.getElementById("auto-prod-form");
const apRefresh = document.getElementById("auto-prod-refresh");
const apStatus = document.getElementById("auto-prod-status");
const apList = document.getElementById("auto-prod-jobs");
const apPreview = document.getElementById("auto-prod-preview");
let apPollTimer = null;
let apHasRunning = false;

function clearAutoProdPoll() {
  if (apPollTimer) {
    clearTimeout(apPollTimer);
    apPollTimer = null;
  }
}

async function loadAutoProdJobs() {
  if (!apStatus || !apList) return;
  apStatus.textContent = "讀取任務中...";
  try {
    const res = await fetch("/api/auto-production/jobs");
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      apStatus.textContent = `讀取失敗：${data.message || `HTTP ${res.status}`}`;
      return;
    }
    const jobs = data.jobs || [];
    apStatus.textContent = `共 ${jobs.length} 筆自動化產片任務（開發代理 Token：0）`;
    apList.replaceChildren();
    let hasRunning = false;
    for (const job of jobs) {
      if (job.status === "RUNNING") hasRunning = true;
      const li = document.createElement("li");
      const err = job.failure_code ? `｜錯誤：${job.failure_code} (${job.minimal_fix || ""})` : "";
      li.textContent = `${job.title} [${job.execution_mode || "automated"} | ${job.status} / ${job.stage}]｜費用 \$${Number(job.cost_usd || 0).toFixed(2)}${err} `;
      for (const act of ["run", "pause", "resume", "retry"]) {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "quiet";
        btn.textContent = act;
        btn.addEventListener("click", async () => {
          const resp = await fetch(`/api/auto-production/jobs/${job.job_id}/${act}`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: "{}",
          });
          if (!resp.ok) {
            const errBody = await resp.json().catch(() => ({}));
            apStatus.textContent = `操作 ${act} 失敗：${errBody.message || `HTTP ${resp.status}`}`;
            return;
          }
          void loadAutoProdJobs();
        });
        li.appendChild(btn);
      }
      if (job.output_mp4) {
        if (apPreview) {
          const prevBtn = document.createElement("button");
          prevBtn.type = "button";
          prevBtn.className = "quiet";
          prevBtn.textContent = "預覽";
          prevBtn.addEventListener("click", () => {
            apPreview.src = `/api/auto-production/jobs/${job.job_id}/media?preview=1`;
            apPreview.hidden = false;
            void apPreview.play().catch(() => {});
          });
          li.appendChild(prevBtn);
        }
        const a = document.createElement("a");
        a.href = `/api/auto-production/jobs/${job.job_id}/media`;
        a.textContent = " 下載 MP4";
        li.appendChild(a);
      }
      apList.appendChild(li);
    }
    apHasRunning = hasRunning;
    clearAutoProdPoll();
    if (apHasRunning && !document.hidden) {
      apPollTimer = setTimeout(() => {
        void loadAutoProdJobs();
      }, 5000);
    }
  } catch {
    apStatus.textContent = "無法讀取自動化產片任務。";
  }
}

document.addEventListener("visibilitychange", () => {
  if (document.hidden) {
    clearAutoProdPoll();
  } else if (apHasRunning) {
    void loadAutoProdJobs();
  }
});

window.addEventListener("beforeunload", clearAutoProdPoll);

if (apRefresh) {
  apRefresh.addEventListener("click", () => {
    void loadAutoProdJobs();
  });
  void loadAutoProdJobs();
}

if (apForm) {
  apForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    const title = document.getElementById("auto-prod-title")?.value?.trim() || "";
    const topic = document.getElementById("auto-prod-topic")?.value?.trim() || "";
    const wid = document.getElementById("auto-prod-wid")?.value?.trim() || "";
    const mode = document.getElementById("auto-prod-mode")?.value || "automated";
    const wfid = document.getElementById("auto-prod-wfid")?.value?.trim() || "";
    const bodyObj = wid
      ? { source_work_id: wid }
      : { title, topic, execution_mode: mode, ...(wfid ? { workflow_id: wfid } : {}) };
    const resp = await fetch("/api/auto-production/jobs", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(bodyObj),
    });
    if (!resp.ok) {
      const errBody = await resp.json().catch(() => ({}));
      if (apStatus) apStatus.textContent = `建立任務失敗：${errBody.message || `HTTP ${resp.status}`}`;
      return;
    }
    void loadAutoProdJobs();
  });
}
