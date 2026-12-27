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
    const resp = await fetch("/api/automation/status", { cache: "no-store" });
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
    const resp = await fetch(endpoint, { method: "POST", cache: "no-store" });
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

// ---------------- API Settings ----------------
const settingsToggle = document.getElementById("settingsToggle");
const settingsPanel = document.getElementById("settingsPanel");
const settingsForm = document.getElementById("settingsForm");
const saveSettingsBtn = document.getElementById("saveSettingsBtn");
const settingsMsg = document.getElementById("settingsMsg");

let settingsState = null;

function setSecretField(inputId, hasValue, masked) {
  const input = document.getElementById(inputId);
  input.value = "";
  input.placeholder = hasValue
    ? `Saved (${masked || "set"}) - leave blank to keep`
    : "Not set - paste value here";
}

function renderSettings(s) {
  settingsState = s;
  document.getElementById("openrouterModel").value = s.openrouter.model || "";
  setSecretField("openrouterApiKey", Boolean(s.openrouter.has_key), s.openrouter.api_key_masked);

  document.getElementById("cfAccountId").value = s.image_generation.account_id || "";
  document.getElementById("cfModel").value = s.image_generation.model;
  setSecretField("cfApiToken", Boolean(s.image_generation.has_api_token), s.image_generation.api_token_masked);

  document.getElementById("fbAppId").value = s.facebook.app_id || "";
  document.getElementById("fbPageId").value = s.facebook.page_id || "";
  setSecretField("fbAppSecret", Boolean(s.facebook.has_app_secret), s.facebook.app_secret_masked);
  setSecretField("fbPageToken", Boolean(s.facebook.has_token), s.facebook.page_access_token_masked);

  setSecretField("ytClientId", Boolean(s.youtube.client_id_masked), s.youtube.client_id_masked);
  setSecretField("ytClientSecret", Boolean(s.youtube.client_secret_masked), s.youtube.client_secret_masked);
  setSecretField("ytRefreshToken", Boolean(s.youtube.refresh_token_masked), s.youtube.refresh_token_masked);
}

function showSettingsMsg(text, kind) {
  settingsMsg.textContent = text;
  settingsMsg.className = `settings-msg ${kind || ""}`;
}

async function loadSettings() {
  try {
    const resp = await fetch("/api/settings", { cache: "no-store" });
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    renderSettings(await resp.json());
  } catch (err) {
    showSettingsMsg(`Could not load settings: ${err.message || err}`, "error");
    settingsMsg.classList.remove("hidden");
  }
}

function secretValue(inputId, hadValue) {
  const value = document.getElementById(inputId).value.trim();
  if (value) return value;
  return hadValue ? "__KEEP__" : "";
}

function buildSettingsPayload() {
  const s = settingsState;
  return {
    openrouter: {
      api_key: secretValue("openrouterApiKey", Boolean(s.openrouter.has_key)),
      model: document.getElementById("openrouterModel").value.trim() || "openrouter/free",
      low_credit_threshold_usd: s.openrouter.low_credit_threshold_usd ?? 1.0,
      low_rate_limit_threshold: s.openrouter.low_rate_limit_threshold ?? 5,
    },
    facebook: {
      app_id: document.getElementById("fbAppId").value.trim(),
      app_secret: secretValue("fbAppSecret", Boolean(s.facebook.has_app_secret)),
      page_id: document.getElementById("fbPageId").value.trim(),
      page_access_token: secretValue("fbPageToken", Boolean(s.facebook.has_token)),
      default_privacy: s.facebook.default_privacy || "EVERYONE",
    },
    youtube: {
      client_id: secretValue("ytClientId", Boolean(s.youtube.client_id_masked)),
      client_secret: secretValue("ytClientSecret", Boolean(s.youtube.client_secret_masked)),
      refresh_token: secretValue("ytRefreshToken", Boolean(s.youtube.refresh_token_masked)),
      default_privacy: s.youtube.default_privacy || "public",
      category_id: s.youtube.category_id || "27",
    },
    image_generation: {
      account_id: document.getElementById("cfAccountId").value.trim(),
      api_token: secretValue("cfApiToken", Boolean(s.image_generation.has_api_token)),
      model: document.getElementById("cfModel").value,
    },
  };
}

settingsToggle.addEventListener("click", async () => {
  const open = settingsPanel.classList.toggle("hidden") === false;
  settingsToggle.setAttribute("aria-expanded", String(open));
  settingsToggle.textContent = open ? "Hide API Settings" : "API Settings";
  if (open && !settingsState) {
    await loadSettings();
  }
});

settingsForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (!settingsState) {
    await loadSettings();
    if (!settingsState) return;
  }
  saveSettingsBtn.disabled = true;
  showSettingsMsg("Saving...", "");
  settingsMsg.classList.remove("hidden");
  try {
    const resp = await fetch("/api/settings", {
      method: "PUT",
      cache: "no-store",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(buildSettingsPayload()),
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      const detail = typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail || data);
      throw new Error(detail || `HTTP ${resp.status}`);
    }
    renderSettings(data);
    showSettingsMsg("Saved.", "ok");
  } catch (err) {
    showSettingsMsg(`Could not save: ${err.message || err}`, "error");
  } finally {
    saveSettingsBtn.disabled = false;
  }
});
