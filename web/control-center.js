const ccPanel = document.getElementById("control-center-panel");
const ccRefresh = document.getElementById("control-center-refresh");
const ccStatus = document.getElementById("control-center-status");
const ccList = document.getElementById("control-center-services");
const ccLogId = document.getElementById("control-center-log-id");
const ccLogLoad = document.getElementById("control-center-log-load");
const ccLogOut = document.getElementById("control-center-log-output");

async function loadControlCenterOverview() {
  if (!ccStatus || !ccList) return;
  ccStatus.textContent = "讀取中...";
  try {
    const res = await fetch("/api/control-center/overview");
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      ccStatus.textContent = `讀取失敗：${data.message || `HTTP ${res.status}`}`;
      return;
    }
    const gpu = data.resources?.gpu?.available
      ? `${data.resources.gpu.name} (${data.resources.gpu.vram_used_mib}/${data.resources.gpu.vram_total_mib} MiB)`
      : "GPU N/A";
    const dup = data.processes?.duplicate_writers ? "偵測到重複寫入者" : `寫入樹 ${data.processes?.writer_tree_count ?? 0}`;
    ccStatus.textContent = `狀態：${data.status}｜${dup}｜${gpu}`;
    ccList.replaceChildren();
    for (const svc of data.services || []) {
      const li = document.createElement("li");
      li.textContent = `${svc.name} (${svc.kind}${svc.port ? `:${svc.port}` : ""})`;
      ccList.appendChild(li);
    }
  } catch {
    ccStatus.textContent = "Control Center 暫時無法讀取（不影響正式產片）。";
  }
}

async function loadControlCenterLog() {
  if (!ccLogId || !ccLogOut) return;
  ccLogOut.textContent = "讀取日誌中...";
  try {
    const res = await fetch(`/api/control-center/logs?id=${encodeURIComponent(ccLogId.value)}`);
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      ccLogOut.textContent = `日誌讀取失敗：${data.message || `HTTP ${res.status}`}`;
      return;
    }
    ccLogOut.textContent = data.exists ? (data.lines || []).join("\n") : `(${data.log_id} 尚未產生日誌)`;
  } catch {
    ccLogOut.textContent = "無法讀取服務日誌。";
  }
}

if (ccRefresh && ccPanel) {
  ccRefresh.addEventListener("click", () => {
    void loadControlCenterOverview();
  });
  void loadControlCenterOverview();
}

if (ccLogLoad) {
  ccLogLoad.addEventListener("click", () => {
    void loadControlCenterLog();
  });
}
