const toggleBtn = document.getElementById("toggleBtn");
const statusBadge = document.getElementById("statusBadge");
const stepText = document.getElementById("stepText");
const topicRow = document.getElementById("topicRow");
const nextRunRow = document.getElementById("nextRunRow");
const errorBox = document.getElementById("errorBox");
const historySection = document.getElementById("historySection");
const historyList = document.getElementById("historyList");

let isEnabled = false;
let isBusy = false;

function escapeHtml(str) {
  return String(str || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function formatDate(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString();
}

function renderStatus(data) {
  isEnabled = Boolean(data.enabled);
  const status = data.status || (isEnabled ? "waiting" : "stopped");

  toggleBtn.disabled = isBusy;
  if (isEnabled) {
    toggleBtn.textContent = isBusy ? "Stopping..." : "Stop Automation";
    toggleBtn.className = "action-btn stop";
  } else {
    toggleBtn.textContent = isBusy ? "Starting..." : "Start Automation";
    toggleBtn.className = "action-btn start";
  }

  const labelMap = {
    stopped: "Stopped",
    running: "Running",
    waiting: "Active",
    error: "Error",
  };
  statusBadge.textContent = labelMap[status] || status;
  statusBadge.className = `badge ${labelMap[status] ? status : "stopped"}`;

  stepText.textContent = data.current_step || (isEnabled ? "Active" : "Stopped");

  if (data.current_topic || data.current_title) {
    topicRow.textContent = data.current_title
      ? `Current: ${data.current_title}${data.current_topic && data.current_topic !== data.current_title ? ` (${data.current_topic})` : ""}`
      : `Topic: ${data.current_topic}`;
    topicRow.classList.remove("hidden");
  } else {
    topicRow.classList.add("hidden");
  }

  if (isEnabled && data.next_run_at) {
    nextRunRow.textContent = `Next run: ${formatDate(data.next_run_at)}`;
    nextRunRow.classList.remove("hidden");
  } else {
    nextRunRow.classList.add("hidden");
  }

  if (data.last_error) {
    errorBox.textContent = data.last_error;
    errorBox.classList.remove("hidden");
  } else {
    errorBox.classList.add("hidden");
  }

  const history = Array.isArray(data.history) ? data.history : [];
  if (history.length > 0) {
    historySection.classList.remove("hidden");
    historyList.innerHTML = history
      .slice(0, 10)
      .map((item) => {
        const links = [];
        if (item.video_url) {
          links.push(`<a href="${escapeHtml(item.video_url)}" target="_blank" rel="noopener">Video</a>`);
        }
        if (item.youtube_url) {
          links.push(`<a href="${escapeHtml(item.youtube_url)}" target="_blank" rel="noopener">YouTube</a>`);
        }
        if (item.facebook_url) {
          links.push(`<a href="${escapeHtml(item.facebook_url)}" target="_blank" rel="noopener">Facebook</a>`);
        }
        const statusLabel = String(item.status || "").replace("_", " ");
        return `
          <div class="history-item">
            <div class="history-item-top">
              <span class="history-item-title">${escapeHtml(item.title || item.topic)}</span>
              <span class="history-item-status ${escapeHtml(item.status)}">${escapeHtml(statusLabel)}</span>
            </div>
            <div class="history-item-topic">${escapeHtml(item.topic || "")}</div>
            ${links.length ? `<div class="history-links">${links.join("")}</div>` : ""}
            ${item.error ? `<div class="history-error">${escapeHtml(item.error)}</div>` : ""}
          </div>
        `;
      })
      .join("");
  } else {
    historySection.classList.add("hidden");
  }
}

async function fetchStatus() {
  try {
    const resp = await fetch("/api/automation/status");
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    const data = await resp.json();
    renderStatus(data);
  } catch (err) {
    statusBadge.textContent = "Offline";
    statusBadge.className = "badge error";
    stepText.textContent = "Could not reach server.";
    toggleBtn.disabled = true;
  }
}

toggleBtn.addEventListener("click", async () => {
  if (isBusy) return;
  isBusy = true;
  toggleBtn.disabled = true;
  const endpoint = isEnabled ? "/api/automation/stop" : "/api/automation/start";
  toggleBtn.textContent = isEnabled ? "Stopping..." : "Starting...";
  try {
    const resp = await fetch(endpoint, { method: "POST" });
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    const data = await resp.json();
    isBusy = false;
    renderStatus(data);
  } catch (err) {
    isBusy = false;
    errorBox.textContent = String(err.message || err);
    errorBox.classList.remove("hidden");
    await fetchStatus();
  }
});

fetchStatus();
setInterval(fetchStatus, 2500);
