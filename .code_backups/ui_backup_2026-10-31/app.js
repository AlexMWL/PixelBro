/* ==========================================================================
   J.A.R.V.I.S. // FRONTEND CONTROLLER, LIVE MULTI-DEVICE SYNC & SECURITY GATE
   ========================================================================== */

let currentSettings = null;
let catalogData = null;
let wsConn = null;
let sessionCtx = {
  is_host: false,
  authenticated: false,
  can_access_admin: false,
  can_show_code: false,
  can_shutdown: false,
  is_mobile_ua: false,
  device_id: null,
  device_name: "",
  profile_id: "usr-host",
  active_profile: null,
};
let userProfilesList = [];
let chatThreadsList = [];
let activeChatId = localStorage.getItem("jarvis_active_chat_id") || "chat-main";
let cachedRemoteDevices = [];
let hostPreviewingRemote = false;
const renderedMessageIds = new Set();
let highestRenderedMessageId = 0;
let lastSyncSignature = "";
let unreadNewMessagesCount = 0;
let currentServerBootId = null;
let isReloadingForRestart = false;

let hostCodeState = {
  formatted_code: "--- ---",
  expires_in_sec: 60,
  interval_sec: 60,
};

let securityGateState = {
  failed_attempts: 0,
  max_initial_attempts: 10,
  attempts_remaining: 10,
  is_locked: false,
  cooldown_remaining_sec: 0,
  current_cooldown_duration_sec: 0,
  cooldown_tier: 0,
  next_cooldown_tier: 1,
  next_cooldown_duration_sec: 30,
  next_cooldown_label: "30 seconds",
  warning_message: "Security Gate Armed: 10 attempts remaining before Tier 1 Cooldown (30s).",
};

document.addEventListener("DOMContentLoaded", async () => {
  initTabs();
  initNavRailControls();
  initHudDeckControls();
  initQuickChips();
  initShutdownControls();
  initPairingForm();
  initUserProfileControls();
  initChatScrollTracking();
  initChatThreadControls();

  await detectDeviceAndApplyMode();
  window.addEventListener("resize", applyResponsiveModeClass);

  const updateVisualViewport = () => {
    // Keep window scroll strictly at (0, 0)
    if (window.scrollY !== 0 || window.scrollX !== 0) {
      window.scrollTo(0, 0);
    }
    if (document.body && document.body.scrollTop !== 0) {
      document.body.scrollTop = 0;
    }
    if (document.documentElement && document.documentElement.scrollTop !== 0) {
      document.documentElement.scrollTop = 0;
    }

    if (window.visualViewport) {
      const vv = window.visualViewport;
      const vh = Math.round(vv.height);
      document.documentElement.style.setProperty("--visual-viewport-height", `${vh}px`);

      // Automatically toggle keyboard-open based on viewport shrinkage
      const fullHeight = window.innerHeight || window.screen.height || 800;
      const isKeyboard = vh < fullHeight - 80;
      document.body.classList.toggle("keyboard-open", isKeyboard);
    }
  };

  if (window.visualViewport) {
    window.visualViewport.addEventListener("resize", updateVisualViewport);
    window.visualViewport.addEventListener("scroll", updateVisualViewport);
    updateVisualViewport();
  }

  // Prevent window scroll drift on iOS Safari
  window.addEventListener(
    "scroll",
    () => {
      if (window.scrollY !== 0 || window.scrollX !== 0) {
        window.scrollTo(0, 0);
      }
    },
    { passive: false }
  );

  // Prevent elastic rubber-banding on non-scrollable UI chrome
  document.addEventListener(
    "touchmove",
    (e) => {
      const scrollable = e.target.closest(
        ".chat-stream, .tab-view, .mobile-chat-drawer-body, .audit-log-box, .code-snippet-box, .hardware-notes-box, textarea, select"
      );
      if (!scrollable) {
        e.preventDefault();
      }
    },
    { passive: false }
  );

  const promptInputEl = document.getElementById("prompt-input");
  if (promptInputEl) {
    promptInputEl.addEventListener("focus", () => {
      document.body.classList.add("keyboard-open");
      window.scrollTo(0, 0);
      document.body.scrollTop = 0;
      document.documentElement.scrollTop = 0;
      setTimeout(() => {
        window.scrollTo(0, 0);
        updateVisualViewport();
        scrollToChatBottom(true);
      }, 50);
      setTimeout(() => {
        window.scrollTo(0, 0);
        updateVisualViewport();
      }, 250);
    });
    promptInputEl.addEventListener("blur", () => {
      setTimeout(() => {
        window.scrollTo(0, 0);
        updateVisualViewport();
      }, 100);
    });
  }

  if (sessionCtx.authenticated) {
    connectWebSocket();
    await bootstrapAuthenticatedApp();
  }

  document.getElementById("chat-form").addEventListener("submit", onChatSubmit);
  document.getElementById("task-form").addEventListener("submit", onAddTask);
  document.getElementById("memory-form").addEventListener("submit", onAddMemory);
  document.getElementById("btn-refresh-briefing").addEventListener("click", onGenerateBriefing);

  const btnSanityFull = document.getElementById("btn-run-sanity-full");
  if (btnSanityFull) btnSanityFull.addEventListener("click", () => runSanityCheck(null));

  const btnSaveModels = document.getElementById("btn-save-models");
  if (btnSaveModels) btnSaveModels.addEventListener("click", saveModelSlotsFromUI);

  const btnSaveGen = document.getElementById("btn-save-general-settings");
  if (btnSaveGen) btnSaveGen.addEventListener("click", saveGeneralSettingsFromUI);

  const btnPull = document.getElementById("btn-pull-model");
  if (btnPull) {
    btnPull.addEventListener("click", () => {
      const val = document.getElementById("pull-model-input").value.trim();
      if (val) pullOllamaModel(val);
    });
  }

  const btnRotateCode = document.getElementById("btn-rotate-code-now");
  if (btnRotateCode) {
    btnRotateCode.addEventListener("click", async () => {
      const r = await apiFetch("/api/v1/host/verification-code/rotate", { method: "POST" });
      if (r.ok) {
        const info = await r.json();
        updateHostVerificationWidget(info);
      }
    });
  }

  const btnResetGate = document.getElementById("btn-reset-security-gate");
  if (btnResetGate) {
    btnResetGate.addEventListener("click", async () => {
      const r = await apiFetch("/api/v1/host/security-gate/reset", { method: "POST" });
      if (r.ok) {
        const data = await r.json();
        if (data.security_gate) updateSecurityGateUI(data.security_gate);
        if (data.audit_logs) renderSecurityAuditLogs(data.audit_logs);
      }
    });
  }

  const btnClearTrace = document.getElementById("btn-clear-trace");
  if (btnClearTrace) {
    btnClearTrace.addEventListener("click", () => {
      document.getElementById("live-trace-log").innerHTML = "";
    });
  }

  // 1-second local countdown tick for Host Verification Code & Security Gate Cooldown
  setInterval(() => {
    tickHostVerificationCodeTimer();
    tickSecurityGateCooldown();
  }, 1000);
  // 2.5-second live multi-device delta sync (guarantees live updates & auto-reload across all devices even on cellular/port-forwarding!)
  setInterval(async () => {
    if (sessionCtx.authenticated) {
      loadTelemetry();
    } else {
      // Also poll session-context on unpaired devices so Security Gate cooldown & server restarts force-refresh them too
      try {
        const r = await apiFetch("/api/v1/session-context");
        if (r.ok) {
          const data = await r.json();
          if (data.security_gate) updateSecurityGateUI(data.security_gate);
        }
      } catch (e) {}
    }
  }, 2500);
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible" && sessionCtx.authenticated) {
      loadTelemetry();
    }
  });
});

function checkAndHandleServerBootId(bootId) {
  if (!bootId || isReloadingForRestart) return;
  if (!currentServerBootId) {
    currentServerBootId = bootId;
    return;
  }
  if (currentServerBootId !== bootId) {
    triggerServerRestartReload();
  }
}

function triggerServerRestartReload() {
  if (isReloadingForRestart) return;
  isReloadingForRestart = true;
  // Wait briefly if called during shutdown so the restarted server process is listening, then hard reload
  const attemptReload = async (tries = 0) => {
    try {
      const r = await fetch("/api/v1/session-context", { cache: "no-store" });
      if (r.ok || tries >= 8) {
        window.location.reload();
        return;
      }
    } catch (e) {
      if (tries >= 8) {
        window.location.reload();
        return;
      }
    }
    setTimeout(() => attemptReload(tries + 1), 400);
  };
  attemptReload(0);
}

async function apiFetch(url, options = {}) {
  const headers = Object.assign({}, options.headers || {});
  const savedTok = localStorage.getItem("jarvis_device_token");
  if (savedTok) {
    headers["X-Jarvis-Device-Token"] = savedTok;
  }
  const savedSeal = localStorage.getItem("jarvis_gate_seal");
  if (savedSeal) {
    headers["X-Jarvis-Gate-Seal"] = savedSeal;
  }
  const res = await fetch(
    url,
    Object.assign({ cache: "no-store" }, options, { headers, credentials: "same-origin" })
  );
  const headerBootId = res.headers.get("X-Jarvis-Boot-Id");
  if (headerBootId) {
    checkAndHandleServerBootId(headerBootId);
  }
  return res;
}

async function bootstrapAuthenticatedApp() {
  await loadChatThreads(true);
  const tasks = [
    loadUserProfiles(),
    loadMessages(),
    loadTasks(),
    loadMemories(),
    loadTelemetry(),
  ];
  if (sessionCtx.is_host || sessionCtx.can_access_admin) {
    tasks.push(loadSettingsAndCatalog(), loadSanityLogs());
  }
  if (sessionCtx.is_host || sessionCtx.can_show_code) {
    tasks.push(loadHostVerificationCodeAndDevices());
  }
  await Promise.all(tasks);
}

/* ==================== DEVICE DETECTION & PAIRING GATE ==================== */
async function detectDeviceAndApplyMode() {
  try {
    const r = await apiFetch("/api/v1/session-context");
    sessionCtx = await r.json();
    if (sessionCtx.gate_seal) {
      localStorage.setItem("jarvis_gate_seal", sessionCtx.gate_seal);
    }
    if (sessionCtx.security_gate) {
      updateSecurityGateUI(sessionCtx.security_gate);
    }
  } catch (e) {
    sessionCtx = { is_host: false, authenticated: false, can_access_admin: false };
  }

  // Detect iPadOS / touch mobile devices that report Macintosh User-Agent in Safari
  const isTouchDevice =
    (navigator.maxTouchPoints && navigator.maxTouchPoints > 1) ||
    /iPhone|iPad|iPod|Android|Mobile/i.test(navigator.userAgent);

  if (isTouchDevice && sessionCtx.is_host) {
    sessionCtx.is_host = false;
    sessionCtx.is_mobile_ua = true;
  }

  // Show or hide the 6-digit Verification Code Pairing Gate
  const pairModal = document.getElementById("pairing-gate-modal");
  if (!sessionCtx.authenticated) {
    if (pairModal) {
      pairModal.classList.add("open");
      const nameIn = document.getElementById("pair-device-name");
      if (nameIn && !nameIn.value) {
        nameIn.value = sessionCtx.device_name || "My Remote Device";
      }
    }
    return;
  } else if (pairModal) {
    pairModal.classList.remove("open");
  }

  if (sessionCtx.host_verification) {
    updateHostVerificationWidget(sessionCtx.host_verification);
  }

  const previewBtn = document.getElementById("btn-toggle-remote-preview");
  if (sessionCtx.is_host && previewBtn && !previewBtn.dataset.bound) {
    previewBtn.dataset.bound = "1";
    previewBtn.style.display = "inline-block";
    previewBtn.addEventListener("click", () => {
      hostPreviewingRemote = !hostPreviewingRemote;
      previewBtn.textContent = hostPreviewingRemote
        ? "🖥️ EXIT REMOTE PREVIEW"
        : "📱 PREVIEW REMOTE UI";
      applyResponsiveModeClass();
    });
  }

  applyPermissionsAndDOMVisibility();
  applyResponsiveModeClass();
  syncActiveProfileSelect();
}

function applyPermissionsAndDOMVisibility() {
  const isHost = Boolean(sessionCtx.is_host);
  const canAdmin = Boolean(sessionCtx.is_host || sessionCtx.can_access_admin);
  const canShowCode = Boolean(sessionCtx.is_host || sessionCtx.can_show_code);

  // Strict Host-Only elements (Shutdown buttons, Remote Devices & Permissions tab)
  document.querySelectorAll(".strict-host-only").forEach((el) => {
    el.style.display = isHost ? "" : "none";
  });

  // Elements visible on Host OR any remote device granted `Show Verification Code` permission
  document.querySelectorAll(".show-code-or-host-el").forEach((el) => {
    if (el.id === "header-code-pill") {
      el.style.display = canShowCode ? "inline-flex" : "none";
    } else {
      el.style.display = canShowCode ? "" : "none";
    }
  });

  // Admin-or-Host elements (Models & Sanity tab, Core Settings tab)
  document.querySelectorAll(".admin-or-host-el").forEach((el) => {
    el.style.display = canAdmin ? "" : "none";
  });

  // Remote Companion Bar Admin Tabs (shown on remote/mobile devices if Host granted `allow_admin`)
  document.querySelectorAll(".remote-admin-tab").forEach((el) => {
    el.style.display = canAdmin ? "" : "none";
  });
}

function applyResponsiveModeClass() {
  const isSmallScreen = window.innerWidth <= 960;
  const useRemoteMode = !sessionCtx.is_host || isSmallScreen || hostPreviewingRemote;

  document.body.classList.toggle("remote-mode", useRemoteMode);

  const badge = document.getElementById("device-mode-badge");
  if (badge) {
    if (!sessionCtx.authenticated) {
      badge.textContent = "🔐 UNPAIRED REMOTE";
    } else if (!sessionCtx.is_host) {
      badge.textContent = sessionCtx.can_access_admin
        ? `🛡️ REMOTE ADMIN (${sessionCtx.device_name})`
        : `📱 REMOTE (${sessionCtx.device_name})`;
    } else if (hostPreviewingRemote || isSmallScreen) {
      badge.textContent = "📱 MOBILE / REMOTE PREVIEW";
    } else {
      badge.textContent = "🖥️ HOST BRAIN (M1 PRO)";
    }
  }

  const canAdmin = Boolean(sessionCtx.is_host || sessionCtx.can_access_admin);
  const activeTab = document.querySelector(".tab-view.active-tab");
  if (activeTab) {
    if (activeTab.id === "tab-devices" && !sessionCtx.is_host) {
      switchTab("tab-command");
    } else if ((activeTab.id === "tab-models" || activeTab.id === "tab-settings") && !canAdmin) {
      switchTab("tab-command");
    }
  }
}

function formatMmSs(totalSec) {
  const s = Math.max(0, Math.round(totalSec || 0));
  const mins = Math.floor(s / 60);
  const rem = s % 60;
  return `${String(mins).padStart(2, "0")}:${String(rem).padStart(2, "0")}`;
}

function updateSecurityGateUI(gate) {
  if (!gate) return;
  securityGateState = Object.assign({}, securityGateState, gate);
  renderSecurityGateDOM();
}

function renderSecurityGateDOM() {
  const g = securityGateState;
  const isLocked = Boolean(g.is_locked && g.cooldown_remaining_sec > 0);
  const failed = Number(g.failed_attempts || 0);
  const rem = Number(g.attempts_remaining || 0);
  const nextTier = Number(g.next_cooldown_tier || 1);
  const nextLabel = g.next_cooldown_label || "30 seconds";

  // 1. Update Security Gate Modal Warning Banner
  const warnBox = document.getElementById("pair-attempts-warning");
  const warnText = document.getElementById("pair-attempts-text");
  const gateBadge = document.getElementById("pair-gate-badge");

  if (warnBox) {
    if (isLocked) {
      warnBox.style.background = "rgba(255,23,55,0.16)";
      warnBox.style.borderColor = "var(--red-bright)";
      warnBox.style.color = "#ff99a8";
      warnBox.innerHTML = `🚨 <strong>SECURITY GATE LOCKED (TIER ${g.cooldown_tier} COOLDOWN):</strong> Failed attempts: <b>${failed}</b>. Cooldown enforced globally across all networks/IPs.`;
    } else if (failed >= 10) {
      warnBox.style.background = "rgba(255,23,55,0.18)";
      warnBox.style.borderColor = "var(--red-bright)";
      warnBox.style.color = "#ffb3bf";
      warnBox.innerHTML = `🚨 <strong>FINAL ATTEMPT WARNING (${rem} ATTEMPT LEFT):</strong> You have already reached ${failed} failed attempts. <b>1 more failed attempt</b> will immediately start <b>Tier ${nextTier} Cooldown (${escapeHtml(nextLabel)})</b>!`;
    } else if (failed > 0) {
      const isUrgent = rem <= 3;
      warnBox.style.background = isUrgent ? "rgba(255,23,55,0.15)" : "rgba(255,159,28,0.14)";
      warnBox.style.borderColor = isUrgent ? "var(--red-bright)" : "var(--amber-pin)";
      warnBox.style.color = isUrgent ? "#ff99a8" : "var(--amber-pin)";
      warnBox.innerHTML = `⚠️ <strong>ATTEMPTS WARNING:</strong> <b>${rem} attempt${rem === 1 ? "" : "s"} remaining</b> before Tier 1 Cooldown (30s) locks the Security Gate (${failed}/10 failed attempts).`;
    } else {
      warnBox.style.background = "rgba(255,159,28,0.1)";
      warnBox.style.borderColor = "var(--amber-pin)";
      warnBox.style.color = "var(--amber-pin)";
      warnBox.innerHTML = `🛡️ <strong>SECURITY GATE ARMED:</strong> <b>10 attempts remaining</b> before Tier 1 Cooldown (30s). After 10 failed attempts, each subsequent failed attempt escalates cooldown up to 5 minutes.`;
    }
  } else if (warnText) {
    warnText.textContent = g.warning_message || "";
  }

  if (gateBadge) {
    if (isLocked) {
      gateBadge.textContent = `🔒 LOCKED (${formatMmSs(g.cooldown_remaining_sec)})`;
      gateBadge.style.color = "var(--red-bright)";
      gateBadge.style.borderColor = "var(--red-bright)";
    } else {
      gateBadge.textContent = `${rem} ATTEMPT${rem === 1 ? "" : "S"} LEFT`;
      gateBadge.style.color = failed >= 7 ? "var(--red-bright)" : "var(--amber-pin)";
      gateBadge.style.borderColor = failed >= 7 ? "var(--red-bright)" : "var(--amber-pin)";
    }
  }

  // 2. Update Cooldown Lockout Panel & Countdown Timer
  const cdBox = document.getElementById("pair-cooldown-box");
  const cdTitle = document.getElementById("pair-cooldown-tier-title");
  const cdTimer = document.getElementById("pair-cooldown-timer");
  const cdBar = document.getElementById("pair-cooldown-bar");
  const cdNote = document.getElementById("pair-next-tier-note");

  const codeIn = document.getElementById("pair-code-input");
  const nameIn = document.getElementById("pair-device-name");
  const submitBtn = document.getElementById("btn-submit-pair");

  if (cdBox) {
    cdBox.style.display = isLocked ? "block" : "none";
  }
  if (isLocked) {
    if (cdTitle) {
      cdTitle.textContent = `🔒 SECURITY GATE LOCKED // TIER ${g.cooldown_tier} COOLDOWN ACTIVE`;
    }
    if (cdTimer) {
      cdTimer.textContent = formatMmSs(g.cooldown_remaining_sec);
    }
    if (cdBar) {
      const totalDur = Math.max(1, Number(g.current_cooldown_duration_sec || 30));
      const pct = Math.max(0, Math.min(100, (g.cooldown_remaining_sec / totalDur) * 100));
      cdBar.style.width = `${pct}%`;
    }
    if (cdNote) {
      cdNote.innerHTML = `Network/IP switching bypass protection active (${failed} failed attempts). After this cooldown expires, you have <b>1 attempt</b> before <b>Tier ${nextTier} Cooldown (${escapeHtml(nextLabel)})</b> starts.`;
    }
    if (codeIn) codeIn.disabled = true;
    if (nameIn) nameIn.disabled = true;
    if (submitBtn) {
      submitBtn.disabled = true;
      submitBtn.textContent = `🔒 COOLDOWN ACTIVE (${formatMmSs(g.cooldown_remaining_sec)})`;
    }
  } else {
    if (codeIn) codeIn.disabled = false;
    if (nameIn) nameIn.disabled = false;
    if (submitBtn && !submitBtn.dataset.submitting) {
      submitBtn.disabled = false;
      submitBtn.textContent = "🔓 VERIFY & PAIR DEVICE";
    }
  }

  // 3. Update Host Monitor Badge in Tab 4
  const hostBadge = document.getElementById("host-gate-status-badge");
  if (hostBadge) {
    if (isLocked) {
      hostBadge.textContent = `🔒 LOCKED // TIER ${g.cooldown_tier} (${formatMmSs(g.cooldown_remaining_sec)})`;
      hostBadge.style.color = "var(--red-bright)";
      hostBadge.style.borderColor = "var(--red-bright)";
    } else if (failed > 0) {
      hostBadge.textContent = `⚠️ ${failed} FAILED // ${rem} ATTEMPT${rem === 1 ? "" : "S"} LEFT`;
      hostBadge.style.color = "var(--amber-pin)";
      hostBadge.style.borderColor = "var(--amber-pin)";
    } else {
      hostBadge.textContent = "🛡️ GATE ARMED // 10 ATTEMPTS LEFT";
      hostBadge.style.color = "var(--emerald-ok)";
      hostBadge.style.borderColor = "var(--emerald-ok)";
    }
  }
}

async function tickSecurityGateCooldown() {
  if (!securityGateState.is_locked && securityGateState.cooldown_remaining_sec <= 0) {
    return;
  }
  securityGateState.cooldown_remaining_sec = Math.max(
    0,
    Number(securityGateState.cooldown_remaining_sec || 0) - 1
  );
  if (securityGateState.cooldown_remaining_sec <= 0) {
    securityGateState.is_locked = false;
    securityGateState.attempts_remaining =
      securityGateState.failed_attempts >= 10
        ? 1
        : Math.max(1, 10 - securityGateState.failed_attempts);
    const errBox = document.getElementById("pair-error-msg");
    if (errBox) errBox.style.display = "none";
    // Sync authoritative state from server
    try {
      const r = await apiFetch("/api/v1/session-context");
      if (r.ok) {
        const ctxData = await r.json();
        if (ctxData.security_gate) {
          updateSecurityGateUI(ctxData.security_gate);
          return;
        }
      }
    } catch (e) {}
  }
  renderSecurityGateDOM();
}

function renderSecurityAuditLogs(logs) {
  const box = document.getElementById("security-audit-log-list");
  if (!box) return;
  if (!Array.isArray(logs) || logs.length === 0) {
    box.innerHTML = `<div style="color:var(--text-muted);">No security gate failures or intrusion events recorded.</div>`;
    return;
  }
  box.innerHTML = logs
    .map((l) => {
      const ts = l.created_at ? new Date(l.created_at * 1000).toLocaleTimeString() : "";
      const isAlert =
        (l.event_type || "").includes("COOLDOWN") ||
        (l.event_type || "").includes("BLOCKED") ||
        (l.event_type || "").includes("FAILED");
      const color = isAlert ? "var(--red-bright)" : "var(--emerald-ok)";
      return `<div style="padding:4px 0; border-bottom:1px solid #190d12;">
        <span style="color:var(--text-muted);">[${escapeHtml(ts)}]</span>
        <strong style="color:${color};">${escapeHtml(l.event_type)}</strong>
        <span style="color:var(--amber-pin);">(${escapeHtml(l.client_ip || "unknown")})</span>:
        <span style="color:var(--text-secondary);">${escapeHtml(l.detail)}</span>
      </div>`;
    })
    .join("");
}

async function loadSecurityGateMonitor() {
  if (!(sessionCtx.is_host || sessionCtx.can_access_admin)) return;
  try {
    const r = await apiFetch("/api/v1/host/security-gate");
    if (r.ok) {
      const data = await r.json();
      if (data.security_gate) updateSecurityGateUI(data.security_gate);
      if (data.audit_logs) renderSecurityAuditLogs(data.audit_logs);
    }
  } catch (e) {}
}

function initPairingForm() {
  const form = document.getElementById("pairing-form");
  if (!form) return;
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (securityGateState.is_locked && securityGateState.cooldown_remaining_sec > 0) {
      renderSecurityGateDOM();
      return;
    }
    const code = document.getElementById("pair-code-input").value.trim();
    const device_name = document.getElementById("pair-device-name").value.trim();
    const errBox = document.getElementById("pair-error-msg");
    const btn = document.getElementById("btn-submit-pair");

    errBox.style.display = "none";
    btn.dataset.submitting = "1";
    btn.disabled = true;
    btn.textContent = "VERIFYING CODE...";

    try {
      const r = await apiFetch("/api/v1/auth/pair", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ code, device_name }),
      });
      const data = await r.json();
      if (data.gate_seal) {
        localStorage.setItem("jarvis_gate_seal", data.gate_seal);
      }
      if (data.security_gate) {
        updateSecurityGateUI(data.security_gate);
      }
      if (!r.ok) {
        errBox.textContent = data.detail || "Invalid verification code.";
        errBox.style.display = "block";
        document.getElementById("pair-code-input").value = "";
        return;
      }
      if (data.device_token) {
        localStorage.setItem("jarvis_device_token", data.device_token);
      }
      document.getElementById("pair-code-input").value = "";
      await detectDeviceAndApplyMode();
      connectWebSocket();
      await bootstrapAuthenticatedApp();
    } catch (err) {
      errBox.textContent = `Connection error: ${err.message}`;
      errBox.style.display = "block";
    } finally {
      delete btn.dataset.submitting;
      renderSecurityGateDOM();
    }
  });
}

/* ==================== HOST ROLLING CODE & REMOTE DEVICES MANAGER ==================== */
function updateHostVerificationWidget(info) {
  if (!info) return;
  hostCodeState = {
    formatted_code: info.formatted_code || info.code || "--- ---",
    expires_in_sec: info.expires_in_sec || 60,
    interval_sec: info.interval_sec || 60,
  };
  renderHostCodeDOM();
}

function renderHostCodeDOM() {
  if (!(sessionCtx.is_host || sessionCtx.can_show_code)) return;
  const pct = Math.max(
    0,
    Math.min(100, (hostCodeState.expires_in_sec / Math.max(1, hostCodeState.interval_sec)) * 100)
  );

  const headDigits = document.getElementById("header-code-digits");
  const headCount = document.getElementById("header-code-countdown");
  if (headDigits) headDigits.textContent = hostCodeState.formatted_code;
  if (headCount) headCount.textContent = `(${hostCodeState.expires_in_sec}s)`;

  const sideDigits = document.getElementById("sidebar-code-digits");
  const sideCount = document.getElementById("sidebar-code-countdown");
  const sideBar = document.getElementById("sidebar-code-bar");
  if (sideDigits) sideDigits.textContent = hostCodeState.formatted_code;
  if (sideCount) sideCount.textContent = `${hostCodeState.expires_in_sec}s`;
  if (sideBar) sideBar.style.width = `${pct}%`;

  const tabDigits = document.getElementById("tab-code-digits");
  const tabCount = document.getElementById("tab-code-countdown");
  const tabBar = document.getElementById("tab-code-bar");
  if (tabDigits) tabDigits.textContent = hostCodeState.formatted_code;
  if (tabCount) tabCount.textContent = `${hostCodeState.expires_in_sec}s`;
  if (tabBar) tabBar.style.width = `${pct}%`;
}

async function tickHostVerificationCodeTimer() {
  if (!(sessionCtx.is_host || sessionCtx.can_show_code)) return;
  hostCodeState.expires_in_sec -= 1;
  if (hostCodeState.expires_in_sec <= 0) {
    hostCodeState.expires_in_sec = hostCodeState.interval_sec || 60;
    try {
      const r = await apiFetch("/api/v1/host/verification-code");
      if (r.ok) {
        const data = await r.json();
        updateHostVerificationWidget(data);
        return;
      }
    } catch (e) {}
  }
  renderHostCodeDOM();
}

async function loadHostVerificationCodeAndDevices() {
  if (!(sessionCtx.is_host || sessionCtx.can_show_code)) return;
  try {
    const codeRes = await apiFetch("/api/v1/host/verification-code");
    if (codeRes.ok) {
      const codeData = await codeRes.json();
      updateHostVerificationWidget(codeData);
      const lanInput = document.getElementById("dev-lan-url");
      const pubInput = document.getElementById("dev-public-url");
      const lanSpan = document.getElementById("dev-lan-ip-span");
      if (lanInput) lanInput.value = codeData.lan_url || "";
      if (pubInput) pubInput.value = codeData.public_url || "";
      if (lanSpan) lanSpan.textContent = codeData.lan_ip || "10.0.0.175";
    }
    if (sessionCtx.is_host) {
      const devRes = await apiFetch("/api/v1/devices");
      if (devRes.ok) {
        const devData = await devRes.json();
        if (Array.isArray(devData.profiles) && devData.profiles.length > 0) {
          userProfilesList = devData.profiles;
          renderUserProfilesUI(userProfilesList);
        }
        cachedRemoteDevices = devData.devices || [];
        renderPairedDevicesList(cachedRemoteDevices);
      }
      await loadSecurityGateMonitor();
    }
  } catch (e) {}
}

function renderPairedDevicesList(devices) {
  cachedRemoteDevices = devices || [];
  const container = document.getElementById("paired-devices-list");
  const badge = document.getElementById("paired-devices-count");
  if (badge) badge.textContent = `${devices.length} PAIRED`;
  if (!container) return;

  if (devices.length === 0) {
    container.innerHTML = `<div style="font-family:var(--font-mono); font-size:11px; color:var(--text-muted); padding:14px; background:#07070b; border:1px dashed #2b131b; border-radius:var(--radius-md);">
      No remote devices paired yet. Open your LAN or Public IP URL on your phone, tablet, or laptop and enter the 6-digit Host Verification Code shown on the left.
    </div>`;
    return;
  }

  const nowSec = Date.now() / 1000;
  container.innerHTML = devices
    .map((d) => {
      const ageSec = Math.max(0, Math.round(nowSec - (d.last_seen_at || 0)));
      const isOnline = ageSec < 30;
      const lastSeenStr = isOnline
        ? "● ACTIVE NOW"
        : ageSec < 3600
        ? `Last seen ${Math.round(ageSec / 60)}m ago`
        : `Last seen ${new Date(d.last_seen_at * 1000).toLocaleString()}`;
      const isAdmin = Boolean(d.allow_admin);
      const isShowCode = Boolean(d.allow_show_code);
      const matchedProf = (userProfilesList || []).find(
        (p) => p.profile_id === (d.profile_id || "usr-host")
      );
      const profDisplay = matchedProf
        ? `${matchedProf.display_name} ("${matchedProf.honorific}")`
        : d.profile_name
        ? `${d.profile_name}${d.profile_honorific ? ` ("${d.profile_honorific}")` : ""}`
        : d.device_name;

      return `
        <div class="device-card ${isAdmin ? "admin-enabled" : ""}">
          <div class="device-card-info">
            <div style="display:flex; align-items:center; gap:8px; margin-bottom:4px; flex-wrap:wrap;">
              <strong style="font-size:13px; color:var(--text-primary);">${escapeHtml(d.device_name)}</strong>
              <span class="chip-badge" style="color:${isOnline ? "var(--emerald-ok)" : "var(--amber-pin)"};">
                ${escapeHtml(lastSeenStr)}
              </span>
            </div>
            <div style="font-family:var(--font-mono); font-size:10px; color:var(--text-secondary); word-break:break-all;">
              Last IP: <code>${escapeHtml(d.last_ip || "Dynamic")}</code> • Cookie: <span style="color:var(--emerald-ok);">Rolling 365d Active</span> • ID: ${escapeHtml(d.device_id)}
            </div>
          </div>

          <div class="device-card-actions">
            <div style="display:flex; align-items:center; gap:5px; font-family:var(--font-mono); font-size:11px; color:var(--amber-pin); background:rgba(255,159,28,0.08); border:1px solid rgba(255,159,28,0.35); border-radius:var(--radius-pill); padding:4px 10px;">
              <span>👤 User: <strong>${escapeHtml(profDisplay)}</strong></span>
            </div>
            <label style="display:flex; align-items:center; gap:6px; font-family:var(--font-mono); font-size:11px; color:${isShowCode ? "var(--amber-pin)" : "var(--text-secondary)"}; cursor:pointer;">
              <input
                type="checkbox"
                ${isShowCode ? "checked" : ""}
                onchange="toggleRemoteDeviceShowCode('${d.device_id}', this.checked)"
              />
              <span>🔑 Show Verification Code</span>
            </label>
            <label style="display:flex; align-items:center; gap:6px; font-family:var(--font-mono); font-size:11px; color:${isAdmin ? "var(--emerald-ok)" : "var(--text-secondary)"}; cursor:pointer;">
              <input
                type="checkbox"
                ${isAdmin ? "checked" : ""}
                onchange="toggleRemoteDeviceAdmin('${d.device_id}', this.checked)"
              />
              <span>🛡️ Grant Admin Settings</span>
            </label>
            <button
              type="button"
              class="btn-outline"
              style="padding:4px 10px; font-size:10px; border-color:var(--red-bright); color:#ff8093; border-radius:var(--radius-pill);"
              onclick="revokeRemoteDeviceById('${d.device_id}')"
            >
              ✕ REVOKE
            </button>
          </div>
        </div>`;
    })
    .join("");
}

window.assignRemoteDeviceProfile = async function (deviceId, profileId) {
  const r = await apiFetch(`/api/v1/devices/${deviceId}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ profile_id: profileId }),
  });
  if (r.ok) {
    await loadHostVerificationCodeAndDevices();
    await loadUserProfiles();
    appendLiveTrace("DEVICE_PROFILE_ASSIGNED", `Assigned device ${deviceId} to user profile ${profileId}`);
  }
};

window.toggleRemoteDeviceShowCode = async function (deviceId, allowShowCode) {
  const r = await apiFetch(`/api/v1/devices/${deviceId}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ allow_show_code: allowShowCode }),
  });
  if (r.ok) {
    await loadHostVerificationCodeAndDevices();
    appendLiveTrace(
      "DEVICE_PERMISSION_UPDATED",
      `Set Show Verification Code = ${allowShowCode ? "ENABLED" : "DISABLED"} for device ${deviceId}`
    );
  }
};

window.toggleRemoteDeviceAdmin = async function (deviceId, allowAdmin) {
  const r = await apiFetch(`/api/v1/devices/${deviceId}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ allow_admin: allowAdmin }),
  });
  if (r.ok) {
    await loadHostVerificationCodeAndDevices();
    appendLiveTrace(
      "DEVICE_PERMISSION_UPDATED",
      `Set Admin Settings = ${allowAdmin ? "ENABLED" : "DISABLED"} for device ${deviceId}`
    );
  }
};

window.revokeRemoteDeviceById = async function (deviceId) {
  const r = await apiFetch(`/api/v1/devices/${deviceId}`, { method: "DELETE" });
  if (r.ok) {
    await loadHostVerificationCodeAndDevices();
    appendLiveTrace("DEVICE_REVOKED", `Revoked persistent cookie for remote device ${deviceId}`);
  }
};

function initTabs() {
  document.querySelectorAll(".nav-btn").forEach((btn) => {
    btn.addEventListener("click", () => switchTab(btn.dataset.tab));
  });
  document.querySelectorAll(".remote-tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => switchTab(btn.dataset.remoteTab));
  });
}

function switchTab(tabId) {
  const canAdmin = Boolean(sessionCtx.is_host || sessionCtx.can_access_admin);
  if (tabId === "tab-devices" && !sessionCtx.is_host) {
    tabId = "tab-command";
  }
  if ((tabId === "tab-models" || tabId === "tab-settings") && !canAdmin) {
    tabId = "tab-command";
  }
  document.querySelectorAll(".nav-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.tab === tabId);
  });
  document.querySelectorAll(".remote-tab-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.remoteTab === tabId);
  });
  document.querySelectorAll(".tab-view").forEach((v) => {
    v.classList.toggle("active-tab", v.id === tabId);
  });
}

function initQuickChips() {
  document.querySelectorAll(".chip-btn").forEach((chip) => {
    chip.addEventListener("click", () => {
      const input = document.getElementById("prompt-input");
      input.value = chip.dataset.prompt;
      input.focus();
    });
  });
}

/* ==================== CYBERNETIC RAIL & HUD CONTROLS ==================== */
function initNavRailControls() {
  const mainRail = document.getElementById("main-nav-rail");
  const btnMobileToggle = document.getElementById("btn-mobile-rail-toggle");

  if (btnMobileToggle && mainRail) {
    btnMobileToggle.addEventListener("click", (e) => {
      e.stopPropagation();
      mainRail.classList.toggle("mobile-open");
    });

    document.addEventListener("click", (e) => {
      if (
        mainRail.classList.contains("mobile-open") &&
        !mainRail.contains(e.target) &&
        !btnMobileToggle.contains(e.target)
      ) {
        mainRail.classList.remove("mobile-open");
      }
    });
  }
}

function initHudDeckControls() {
  const hudDeck = document.getElementById("hud-deck");
  const btnToggleHud = document.getElementById("btn-toggle-hud");
  const btnHeaderHud = document.getElementById("btn-header-hud");
  const btnCloseHud = document.getElementById("btn-close-hud");
  const btnClearTrace = document.getElementById("btn-clear-trace");

  const toggleHud = () => {
    if (hudDeck) {
      hudDeck.classList.toggle("open");
    }
  };

  const closeHud = () => {
    if (hudDeck) {
      hudDeck.classList.remove("open");
    }
  };

  if (btnToggleHud) btnToggleHud.addEventListener("click", toggleHud);
  if (btnHeaderHud) btnHeaderHud.addEventListener("click", toggleHud);
  if (btnCloseHud) btnCloseHud.addEventListener("click", closeHud);

  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && hudDeck && hudDeck.classList.contains("open")) {
      closeHud();
    }
  });

  if (btnClearTrace) {
    btnClearTrace.addEventListener("click", () => {
      const traceLog = document.getElementById("live-trace-log");
      if (traceLog) traceLog.innerHTML = "";
    });
  }
}

/* ==================== HOST-ONLY RESTART & SHUTDOWN CONTROLS ==================== */
function initShutdownControls() {
  const modal = document.getElementById("shutdown-modal");
  const btnSide = document.getElementById("btn-sidebar-shutdown");
  const btnHead = document.getElementById("btn-header-shutdown");
  const btnCancel = document.getElementById("btn-cancel-shutdown");
  const btnConfirm = document.getElementById("btn-confirm-shutdown");

  const btnRestartSide = document.getElementById("btn-sidebar-restart");
  const btnRestartHead = document.getElementById("btn-header-restart");

  const triggerHostServerRestart = async () => {
    if (!sessionCtx.is_host) return;
    if (btnRestartSide) {
      btnRestartSide.disabled = true;
      btnRestartSide.textContent = "🔄 RESTARTING SERVER...";
    }
    if (btnRestartHead) {
      btnRestartHead.disabled = true;
      btnRestartHead.textContent = "🔄 RESTARTING...";
    }
    try {
      const r = await apiFetch("/api/v1/system/restart", { method: "POST" });
      if (!r.ok) {
        const data = await r.json().catch(() => ({}));
        alert(data.detail || "Restart denied.");
        if (btnRestartSide) {
          btnRestartSide.disabled = false;
          btnRestartSide.textContent = "🔄 RESTART SERVER";
        }
        if (btnRestartHead) {
          btnRestartHead.disabled = false;
          btnRestartHead.textContent = "🔄 RESTART";
        }
        return;
      }
    } catch (e) {
      // Server process may terminate before response finishes flushing
    }
    triggerServerRestartReload();
  };

  if (btnRestartSide) btnRestartSide.addEventListener("click", triggerHostServerRestart);
  if (btnRestartHead) btnRestartHead.addEventListener("click", triggerHostServerRestart);

  const openModal = () => {
    if (!sessionCtx.is_host || !modal) return;
    modal.classList.add("open");
  };

  if (btnSide) btnSide.addEventListener("click", openModal);
  if (btnHead) btnHead.addEventListener("click", openModal);
  if (btnCancel && modal) {
    btnCancel.addEventListener("click", () => modal.classList.remove("open"));
  }
  if (btnConfirm) {
    btnConfirm.addEventListener("click", async () => {
      btnConfirm.disabled = true;
      btnConfirm.textContent = "UNLOADING UNIFIED MEMORY...";
      try {
        const r = await apiFetch("/api/v1/system/shutdown", { method: "POST" });
        const data = await r.json();
        if (!r.ok) {
          alert(data.detail || "Shutdown denied.");
          btnConfirm.disabled = false;
          btnConfirm.textContent = "⏻ UNLOAD MEMORY & SHUT DOWN";
          return;
        }
        renderShutdownScreen(data.message);
      } catch (err) {
        renderShutdownScreen("J.A.R.V.I.S. server has powered off and released all Unified Memory.");
      }
    });
  }
}

function renderShutdownScreen(msg) {
  document.body.innerHTML = `
    <div style="height:100dvh; display:flex; align-items:center; justify-content:center; padding:24px; text-align:center;">
      <div style="max-width:480px; background:#101018; border:2px solid var(--red-core); border-radius:var(--radius-xl); padding:28px; box-shadow:0 0 40px rgba(255,23,55,0.3);">
        <div style="font-family:var(--font-mono); font-size:20px; font-weight:800; color:var(--red-bright); letter-spacing:2px; margin-bottom:10px;">
          ⏻ J.A.R.V.I.S. OFFLINE
        </div>
        <p style="font-size:14px; color:var(--text-secondary); line-height:1.6; margin-bottom:14px;">
          ${escapeHtml(msg)}
        </p>
        <div style="font-family:var(--font-mono); font-size:11px; color:var(--amber-pin); background:#07070b; padding:12px; border-radius:var(--radius-md); border:1px solid #2b131b;">
          To restart J.A.R.V.I.S. on your MacBook Pro, run:<br/>
          <code>./start_jarvis.sh</code>
        </div>
      </div>
    </div>`;
}

/* ==================== LIVE WEBSOCKET SYNCHRONIZATION BUS ==================== */
function connectWebSocket() {
  if (!sessionCtx.authenticated) return;
  if (wsConn && (wsConn.readyState === WebSocket.OPEN || wsConn.readyState === WebSocket.CONNECTING)) {
    return;
  }
  const proto = location.protocol === "https:" ? "wss:" : "ws:";
  const savedTok = localStorage.getItem("jarvis_device_token") || "";
  const qs = savedTok ? `?token=${encodeURIComponent(savedTok)}` : "";
  wsConn = new WebSocket(`${proto}//${location.host}/ws${qs}`);

  wsConn.onmessage = async (evt) => {
    try {
      const msg = JSON.parse(evt.data);
      if (msg.type === "server_boot") {
        if (msg.data && msg.data.server_boot_id) {
          checkAndHandleServerBootId(msg.data.server_boot_id);
        }
      } else if (msg.type === "force_reload") {
        triggerServerRestartReload();
      } else if (msg.type === "telemetry") {
        if (msg.data && msg.data.server_boot_id) {
          checkAndHandleServerBootId(msg.data.server_boot_id);
        }
        renderTelemetry(msg.data);
      } else if (msg.type === "security_gate_updated") {
        updateSecurityGateUI(msg.data);
        if (sessionCtx.is_host) {
          await loadSecurityGateMonitor();
        }
      } else if (msg.type === "verification_code_rotated") {
        if (sessionCtx.is_host || sessionCtx.can_show_code) {
          updateHostVerificationWidget(msg.data);
        }
      } else if (msg.type === "swap_step") {
        appendLiveTrace(msg.data.step, msg.data.detail, msg.data.status);
      } else if (msg.type === "chat_stream") {
        handleChatStreamEvent(msg.data);
      } else if (msg.type === "chat_message") {
        // Live update Host Display & all connected clients when ANY device sends a prompt or receives a reply in the active chat!
        if (sessionCtx.authenticated && msg.data) {
          const msgChatId =
            msg.data.chat_id ||
            (msg.data.metadata && msg.data.metadata.chat_id) ||
            "chat-main";
          if (msgChatId === activeChatId) {
            appendMessageCard(msg.data);
          } else {
            loadChatThreads();
          }
        }
      } else if (msg.type === "messages_cleared") {
        const clearedChatId = (msg.data && msg.data.chat_id) || "chat-main";
        if (clearedChatId === activeChatId) {
          renderedMessageIds.clear();
          await loadMessages();
        }
      } else if (msg.type === "chats_updated") {
        // The server sends each client its own permission-filtered list. The selected chat is NEVER
        // switched here unless it was deleted or this profile genuinely lost access to it.
        const data = msg.data || {};
        if (Array.isArray(data.chats)) {
          chatThreadsList = data.chats;
        }
        if (data.deleted_chat_id && data.deleted_chat_id === activeChatId) {
          activeChatId = "chat-main";
          localStorage.setItem("jarvis_active_chat_id", activeChatId);
          highestRenderedMessageId = 0;
          await loadMessages();
        } else if (
          Array.isArray(data.chats) &&
          !chatThreadsList.some((c) => c.chat_id === activeChatId)
        ) {
          // Not in the pushed list: confirm against the authoritative HTTP endpoint (403 -> main chat)
          await loadMessages();
        }
        renderChatThreadsBar();
      } else if (msg.type === "tasks_updated") {
        if (sessionCtx.authenticated) renderTasksList(msg.data || []);
      } else if (msg.type === "memories_updated") {
        if (sessionCtx.authenticated) renderMemoriesList(msg.data || []);
      } else if (msg.type === "settings_updated") {
        currentSettings = msg.data;
        updateTopICHeaderModels();
      } else if (msg.type === "devices_updated") {
        if (sessionCtx.is_host && msg.data && msg.data.devices) {
          renderPairedDevicesList(msg.data.devices);
          if (msg.data.device) {
            appendLiveTrace("REMOTE_DEVICE_PAIRED", `Paired '${msg.data.device.device_name}' (${msg.data.device.last_ip})`);
          }
        }
      } else if (msg.type === "device_permissions_changed") {
        if (sessionCtx.is_host && msg.data && msg.data.devices) {
          renderPairedDevicesList(msg.data.devices);
        }
        // If this event applies to OUR remote device, live-update our Admin Settings, Show Code & Profile access immediately!
        if (!sessionCtx.is_host && msg.data && msg.data.device_id === sessionCtx.device_id) {
          sessionCtx.can_access_admin = Boolean(msg.data.allow_admin);
          sessionCtx.can_show_code = Boolean(msg.data.allow_show_code);
          if (msg.data.profile_id) {
            sessionCtx.profile_id = msg.data.profile_id;
          }
          if (msg.data.active_profile) {
            sessionCtx.active_profile = msg.data.active_profile;
          }
          sessionCtx.device_name = msg.data.device_name || sessionCtx.device_name;
          applyPermissionsAndDOMVisibility();
          applyResponsiveModeClass();
          syncActiveProfileSelect();
          if (sessionCtx.can_show_code) {
            await loadHostVerificationCodeAndDevices();
          }
          if (sessionCtx.can_access_admin) {
            await loadSettingsAndCatalog();
            await loadSanityLogs();
          }
        }
      } else if (msg.type === "profiles_updated") {
        if (msg.data && Array.isArray(msg.data.profiles)) {
          userProfilesList = msg.data.profiles;
          renderUserProfilesUI(userProfilesList);
          if (sessionCtx.is_host && cachedRemoteDevices.length > 0) {
            renderPairedDevicesList(cachedRemoteDevices);
          }
        } else {
          await loadUserProfiles();
        }
        if (msg.data && msg.data.updated_profile) {
          appendLiveTrace(
            "USER_PROFILE_EVOLVED",
            `Updated dossier & response profile for '${msg.data.updated_profile.display_name}' (${msg.data.updated_profile.honorific})`
          );
        }
      } else if (msg.type === "device_revoked") {
        if (sessionCtx.is_host && msg.data && msg.data.devices) {
          renderPairedDevicesList(msg.data.devices);
        }
        if (!sessionCtx.is_host && msg.data && msg.data.device_id === sessionCtx.device_id) {
          localStorage.removeItem("jarvis_device_token");
          sessionCtx.authenticated = false;
          await detectDeviceAndApplyMode();
        }
      } else if (msg.type === "sanity_report") {
        renderSanityReport(msg.data);
      } else if (msg.type === "system_shutdown") {
        renderShutdownScreen(msg.data.message);
      }
    } catch (e) {
      console.error("WS parse error:", e);
    }
  };

  wsConn.onclose = () => {
    setTimeout(connectWebSocket, 1800);
  };
}

function appendLiveTrace(step, detail, status = "ok") {
  const log = document.getElementById("live-trace-log");
  if (!log) return;
  const el = document.createElement("div");
  const color = status === "error" ? "var(--red-bright)" : "var(--amber-pin)";
  const timeStr = new Date().toLocaleTimeString();
  el.style.borderLeft = `2px solid ${color}`;
  el.style.paddingLeft = "6px";
  el.style.background = "#09090e";
  el.style.padding = "5px 7px";
  el.style.borderRadius = "3px";
  el.innerHTML = `<div style="color:${color}; font-weight:700;">[${timeStr}] ${escapeHtml(step)}</div>
                  <div style="color:var(--text-secondary); margin-top:2px;">${escapeHtml(detail)}</div>`;
  log.prepend(el);
}

async function loadTelemetry() {
  try {
    const r = await apiFetch(
      `/api/v1/telemetry?since_msg_id=${highestRenderedMessageId}&chat_id=${encodeURIComponent(activeChatId)}`
    );
    if (r.status === 401) {
      sessionCtx.authenticated = false;
      await detectDeviceAndApplyMode();
      return;
    }
    const data = await r.json();
    renderTelemetry(data);
  } catch (e) {}
}

function renderTelemetry(data) {
  if (!data || !data.unified_memory) return;
  const um = data.unified_memory;

  if (data.host_verification && (sessionCtx.is_host || sessionCtx.can_show_code)) {
    updateHostVerificationWidget(data.host_verification);
  }

  // Live delta message sync across all connected devices (Host, iPhone, iPad, remote browsers)
  if (Array.isArray(data.new_messages) && data.new_messages.length > 0) {
    data.new_messages.forEach((m) => {
      const mChatId = m.chat_id || (m.metadata && m.metadata.chat_id) || "chat-main";
      if (mChatId === activeChatId) {
        appendMessageCard(m);
      }
    });
  }

  // Live task, memory, user profile & chat thread sync across all connected devices
  if (data.sync_signature && data.sync_signature !== lastSyncSignature) {
    lastSyncSignature = data.sync_signature;
    loadTasks();
    loadMemories();
    loadUserProfiles();
    loadChatThreads();
  }

  // Live permission sync if Host toggled Admin Settings or Show Verification Code for this remote device
  if (
    data.session &&
    !sessionCtx.is_host &&
    (Boolean(data.session.can_access_admin) !== Boolean(sessionCtx.can_access_admin) ||
      Boolean(data.session.can_show_code) !== Boolean(sessionCtx.can_show_code))
  ) {
    sessionCtx.can_access_admin = Boolean(data.session.can_access_admin);
    sessionCtx.can_show_code = Boolean(data.session.can_show_code);
    applyPermissionsAndDOMVisibility();
    applyResponsiveModeClass();
    if (sessionCtx.can_show_code) {
      loadHostVerificationCodeAndDevices();
    }
    if (sessionCtx.can_access_admin) {
      loadSettingsAndCatalog();
      loadSanityLogs();
    }
  }

  // Show/hide live neural bus activity banner in chat stream across all devices while Jarvis is working
  updateLiveActivityBanner(data.bus_state, data.last_swap_event);

  const pctEl = document.getElementById("mem-pct-label");
  if (pctEl) pctEl.textContent = `${um.percent}%`;
  const fillEl = document.getElementById("mem-bar-fill");
  if (fillEl) fillEl.style.width = `${Math.min(100, um.percent)}%`;
  const usedEl = document.getElementById("mem-used-val");
  if (usedEl) usedEl.textContent = `${um.used_gb} GB`;
  const freeEl = document.getElementById("mem-free-val");
  if (freeEl) freeEl.textContent = `${um.available_gb} GB`;
  const cpuEl = document.getElementById("cpu-load-val");
  if (cpuEl) cpuEl.textContent = `${data.cpu_percent || 0}%`;

  const busLabel = document.getElementById("bus-state-label");
  const busPill = document.getElementById("bus-status-pill");
  const rawState = String(data.bus_state || "MAIN_READY").toUpperCase();
  const isBusyState =
    rawState !== "IDLE" &&
    rawState !== "MAIN_READY" &&
    !rawState.endsWith("_READY");

  let simpleStatusText = "ONLINE";
  if (isBusyState) {
    if (rawState.includes("DIFFUSION")) {
      simpleStatusText = "RENDERING";
    } else if (rawState.includes("CODING")) {
      simpleStatusText = "CODING";
    } else if (rawState.includes("REASONING")) {
      simpleStatusText = "REASONING";
    } else if (
      rawState.includes("SWAP") ||
      rawState.includes("UNLOAD") ||
      rawState.includes("RELOAD") ||
      rawState.includes("LOAD")
    ) {
      simpleStatusText = "SWAPPING";
    } else {
      simpleStatusText = "THINKING";
    }
  }

  if (busLabel) {
    busLabel.textContent = simpleStatusText;
  }
  if (busPill) {
    busPill.classList.toggle("is-busy", isBusyState);
    busPill.title = data.last_swap_event
      ? `${rawState} // ${data.last_swap_event}`
      : `J.A.R.V.I.S. Status: ${simpleStatusText}`;
  }
  document.body.classList.toggle("jarvis-busy", isBusyState);

  ["main", "coding", "diffusion", "reasoning"].forEach((slot) => {
    const node = document.getElementById(`ic-node-${slot}`);
    const st = document.getElementById(`ic-status-${slot}`);
    if (!node || !st) return;
    const isActive = data.active_slot === slot || (data.active_slot === "none" && slot === "main");
    node.classList.toggle("active-ic", isActive);
    st.textContent = data.active_slot === slot ? "ACTIVE ON BUS" : slot === "main" ? "READY" : "STANDBY";
  });

  const resList = document.getElementById("resident-models-list");
  const resBadge = document.getElementById("resident-count-badge");
  const models = data.resident_models || [];
  if (resBadge) resBadge.textContent = `${models.length} LOADED`;
  if (resList) {
    if (models.length === 0) {
      resList.innerHTML = `<div style="color:var(--text-muted);">0 models holding Unified Memory. Standing by for on-demand load.</div>`;
    } else {
      resList.innerHTML = models
        .map(
          (m) => `
        <div style="display:flex; justify-content:space-between; align-items:center; padding:7px 10px; background:#09090f; border:1px solid var(--red-dim); border-radius:var(--radius-sm); margin-bottom:6px; box-shadow:var(--shiny-specular);">
          <div>
            <div style="color:var(--text-primary); font-weight:700;">${escapeHtml(m.name)}</div>
            <div style="font-size:9px; color:var(--amber-pin);">Runtime: ${escapeHtml(m.runtime)}</div>
          </div>
          <span class="chip-badge">${m.memory_gb ? m.memory_gb + " GB" : "RESIDENT"}</span>
        </div>`
        )
        .join("");
    }
  }

  if (data.ios_endpoint) {
    const urlBadge = document.getElementById("ios-url-badge");
    if (urlBadge) urlBadge.textContent = `Remote URL: http://${data.lan_ip}:8000`;
    const restIn = document.getElementById("ios-rest-endpoint");
    const wsIn = document.getElementById("ios-ws-endpoint");
    const swiftPre = document.getElementById("swift-snippet");
    if (restIn) restIn.value = data.ios_endpoint;
    if (wsIn) wsIn.value = data.ws_endpoint;
    if (swiftPre && !swiftPre.dataset.populated) {
      swiftPre.dataset.populated = "1";
      swiftPre.textContent = `// Swift iOS Client -> J.A.R.V.I.S. M1 Pro Server (Cookie + Token Auth)
import Foundation

struct JarvisClient {
    static let baseURL = "http://${data.lan_ip}:8000"
    static var deviceToken: String? // Saved in Keychain after 1-time /api/v1/auth/pair

    static func sendPrompt(_ prompt: String, route: String = "auto") async throws -> [String: Any] {
        var req = URLRequest(url: URL(string: "\\(baseURL)/api/v1/chat")!)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        if let tok = deviceToken {
            req.setValue(tok, forHTTPHeaderField: "X-Jarvis-Device-Token")
        }
        req.httpBody = try JSONSerialization.data(withJSONObject: [
            "prompt": prompt,
            "route_override": route
        ])
        let (data, _) = try await URLSession.shared.data(for: req)
        return (try JSONSerialization.jsonObject(with: data) as? [String: Any]) ?? [:]
    }
}`;
    }
  }
}

/* ==================== CHAT & LIVE MULTI-DEVICE STREAM ==================== */
function isChatStreamNearBottom(thresholdPx = 95) {
  const stream = document.getElementById("chat-stream");
  if (!stream) return true;
  const distanceFromBottom =
    stream.scrollHeight - stream.scrollTop - stream.clientHeight;
  return distanceFromBottom <= thresholdPx;
}

function hideNewMessageScrollIndicator() {
  unreadNewMessagesCount = 0;
  const btn = document.getElementById("new-message-scroll-btn");
  if (btn) btn.style.display = "none";
}

function showNewMessageScrollIndicator() {
  unreadNewMessagesCount += 1;
  const btn = document.getElementById("new-message-scroll-btn");
  const label = document.getElementById("new-message-scroll-label");
  if (label) {
    label.textContent =
      unreadNewMessagesCount > 1
        ? `${unreadNewMessagesCount} NEW MESSAGES`
        : "NEW MESSAGE";
  }
  if (btn) {
    btn.style.display = "inline-flex";
  }
}

function scrollToChatBottom(smooth = true) {
  const stream = document.getElementById("chat-stream");
  if (!stream) return;
  hideNewMessageScrollIndicator();
  if (smooth && typeof stream.scrollTo === "function") {
    stream.scrollTo({ top: stream.scrollHeight, behavior: "smooth" });
  } else {
    stream.scrollTop = stream.scrollHeight;
  }
}

function initChatScrollTracking() {
  const stream = document.getElementById("chat-stream");
  const btn = document.getElementById("new-message-scroll-btn");
  if (stream) {
    stream.addEventListener(
      "scroll",
      () => {
        if (isChatStreamNearBottom(85)) {
          hideNewMessageScrollIndicator();
        }
      },
      { passive: true }
    );
  }
  if (btn) {
    btn.addEventListener("click", () => {
      scrollToChatBottom(true);
    });
  }
}

function initChatThreadControls() {
  const rail = document.getElementById("chat-left-rail");
  const slideBtn = document.getElementById("btn-slide-chat-rail");
  const slideArrow = document.getElementById("chat-rail-slide-arrow");
  const savedExpanded = localStorage.getItem("jarvis_chat_rail_expanded") === "1";
  if (rail && savedExpanded) {
    rail.classList.add("expanded");
    if (slideArrow) slideArrow.textContent = "«";
  }

  if (slideBtn && rail) {
    slideBtn.addEventListener("click", () => {
      const isExpanded = rail.classList.toggle("expanded");
      localStorage.setItem("jarvis_chat_rail_expanded", isExpanded ? "1" : "0");
      if (slideArrow) {
        slideArrow.textContent = isExpanded ? "«" : "»";
      }
    });
  }

  const optsToggleBtn = document.getElementById("btn-chat-options-toggle");
  const optsPopover = document.getElementById("chat-options-popover");
  if (optsToggleBtn && optsPopover) {
    optsToggleBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      const isVisible = optsPopover.style.display !== "none";
      optsPopover.style.display = isVisible ? "none" : "flex";
      optsToggleBtn.setAttribute("aria-expanded", isVisible ? "false" : "true");
    });
    document.addEventListener("click", (e) => {
      if (
        optsPopover.style.display !== "none" &&
        !optsPopover.contains(e.target) &&
        !optsToggleBtn.contains(e.target)
      ) {
        optsPopover.style.display = "none";
        optsToggleBtn.setAttribute("aria-expanded", "false");
      }
    });
  }

  const btnNew = document.getElementById("btn-new-chat");
  if (btnNew) {
    btnNew.addEventListener("click", () => {
      if (optsPopover) optsPopover.style.display = "none";
      createNewChatThread(false);
    });
  }

  const btnNewLocked = document.getElementById("btn-new-locked-chat");
  if (btnNewLocked) {
    btnNewLocked.addEventListener("click", () => {
      if (optsPopover) optsPopover.style.display = "none";
      createNewChatThread(true, false);
    });
  }

  const btnNewPrivate = document.getElementById("btn-new-private-chat");
  if (btnNewPrivate) {
    btnNewPrivate.addEventListener("click", () => {
      if (optsPopover) optsPopover.style.display = "none";
      createNewChatThread(true, true);
    });
  }

  const btnGear = document.getElementById("btn-chat-settings-gear");
  if (btnGear) {
    btnGear.addEventListener("click", openIndividualChatSettingsModal);
  }

  const btnCloseModal = document.getElementById("btn-close-chat-settings");
  if (btnCloseModal) {
    btnCloseModal.addEventListener("click", () => {
      const m = document.getElementById("chat-settings-modal");
      if (m) m.classList.remove("open");
    });
  }

  const pickerGrid = document.getElementById("chat-icon-picker-grid");
  const iconInput = document.getElementById("chat-settings-icon-input");
  if (pickerGrid && iconInput) {
    pickerGrid.querySelectorAll(".chat-icon-choice").forEach((btn) => {
      btn.addEventListener("click", () => {
        const chosen = btn.getAttribute("data-icon") || "💬";
        iconInput.value = chosen;
        pickerGrid
          .querySelectorAll(".chat-icon-choice")
          .forEach((b) =>
            b.classList.toggle("selected", b.getAttribute("data-icon") === chosen)
          );
      });
    });
  }

  const settingsForm = document.getElementById("chat-settings-form");
  if (settingsForm) {
    settingsForm.addEventListener("submit", saveIndividualChatSettings);
  }

  const btnClearChat = document.getElementById("btn-clear-chat-messages");
  if (btnClearChat) {
    btnClearChat.addEventListener("click", clearActiveChatMessagesFromModal);
  }

  const btnDeleteModal = document.getElementById("btn-delete-chat-modal");
  if (btnDeleteModal) {
    btnDeleteModal.addEventListener("click", async () => {
      await deleteActiveChat();
      const m = document.getElementById("chat-settings-modal");
      if (m) m.classList.remove("open");
    });
  }

  /* Mobile Chat Drawer & Quick Action Triggers */
  const mobileChatBtn = document.getElementById("btn-mobile-chat-drawer");
  const remoteChatsTab = document.getElementById("btn-remote-chats-tab");
  const closeChatDrawerBtn = document.getElementById("btn-close-chat-drawer");
  const chatBackdrop = document.getElementById("chat-rail-backdrop");

  const openMobileChatDrawer = () => {
    if (rail) rail.classList.add("mobile-open");
    if (chatBackdrop) chatBackdrop.classList.add("open");
  };
  const closeMobileChatDrawer = () => {
    if (rail) rail.classList.remove("mobile-open");
    if (chatBackdrop) chatBackdrop.classList.remove("open");
  };

  if (mobileChatBtn) mobileChatBtn.addEventListener("click", openMobileChatDrawer);
  if (remoteChatsTab) {
    remoteChatsTab.addEventListener("click", () => {
      switchTab("tab-command");
      openMobileChatDrawer();
    });
  }
  if (closeChatDrawerBtn) closeChatDrawerBtn.addEventListener("click", closeMobileChatDrawer);
  if (chatBackdrop) chatBackdrop.addEventListener("click", closeMobileChatDrawer);

  const mobNewChatTrigger = document.getElementById("btn-mobile-new-chat-trigger");
  if (mobNewChatTrigger && optsPopover) {
    mobNewChatTrigger.addEventListener("click", (e) => {
      e.stopPropagation();
      openMobileChatDrawer();
      optsPopover.style.display = "flex";
    });
  }

  const mobSettingsTrigger = document.getElementById("btn-mobile-chat-settings-trigger");
  if (mobSettingsTrigger) {
    mobSettingsTrigger.addEventListener("click", openIndividualChatSettingsModal);
  }
}

async function loadChatThreads(isInitialBoot = false) {
  try {
    const r = await apiFetch("/api/v1/chats");
    if (!r.ok) return;
    const data = await r.json();
    if (!Array.isArray(data.chats)) return;
    chatThreadsList = data.chats;
    if (isInitialBoot && chatThreadsList.length > 0) {
      const found = chatThreadsList.some((c) => c.chat_id === activeChatId);
      if (!found) {
        activeChatId = "chat-main";
        localStorage.setItem("jarvis_active_chat_id", activeChatId);
      }
    }
    renderChatThreadsBar();
  } catch (e) {}
}

function renderChatThreadsBar() {
  const listEl = document.getElementById("chat-threads-list");
  if (!listEl) return;

  const myProfId = sessionCtx.profile_id || "usr-host";
  listEl.innerHTML = chatThreadsList
    .map((c) => {
      const isActive = c.chat_id === activeChatId;
      const isLocked = Boolean(c.is_locked);
      const isEphemeral = Boolean(c.is_ephemeral);
      const isMyLock = c.owner_profile_id === myProfId;
      const iconChar = (c.icon && c.icon.trim()) || (isEphemeral ? "🕶️" : isLocked ? "🔒" : "💬");
      const miniBadgeHtml = isEphemeral
        ? `<span class="chat-tab-mini-lock" title="Private & Ephemeral (RAM Only — Not stored in persistent memory)">🕶️</span>`
        : isLocked
        ? `<span class="chat-tab-mini-lock" title="Locked to ${escapeHtml(c.owner_name || "Profile")}">🔒</span>`
        : "";
      const fullLabel =
        isLocked && sessionCtx.is_host && !isMyLock
          ? `${c.title || "Chat"} (${c.owner_name || "User"})`
          : c.title || "Chat";
      const tooltipText = isEphemeral
        ? `${escapeHtml(fullLabel)} — Private / RAM Only (No persistent memory)`
        : `${escapeHtml(fullLabel)}${isLocked ? ` — Locked to ${escapeHtml(c.owner_name || "Profile")}` : ""}`;
      return `
        <button
          type="button"
          class="chat-rail-tab ${isActive ? "active" : ""} ${isEphemeral ? "is-ephemeral" : isLocked ? "is-locked" : ""}"
          onclick="switchActiveChat('${escapeHtml(c.chat_id)}')"
          title="${tooltipText}"
        >
          <span class="chat-tab-icon-wrap">
            <span>${escapeHtml(iconChar)}</span>
            ${miniBadgeHtml}
          </span>
          <span class="chat-tab-full-name">${escapeHtml(fullLabel)}</span>
        </button>`;
    })
    .join("");

  const activeThread = chatThreadsList.find((c) => c.chat_id === activeChatId);
  const mobTitle = document.getElementById("mobile-chat-active-title");
  const mobIcon = document.getElementById("mobile-chat-active-icon");
  if (mobTitle && activeThread) {
    mobTitle.textContent = activeThread.title || "Main Neural Channel";
    if (mobIcon) {
      mobIcon.textContent =
        (activeThread.icon && activeThread.icon.trim()) ||
        (activeThread.is_ephemeral ? "🕶️" : activeThread.is_locked ? "🔒" : "💬");
    }
  }
}

window.switchActiveChat = async function (chatId) {
  if (!chatId || chatId === activeChatId) return;
  activeChatId = chatId;
  localStorage.setItem("jarvis_active_chat_id", activeChatId);
  highestRenderedMessageId = 0;

  const chatRail = document.getElementById("chat-left-rail");
  const chatBackdrop = document.getElementById("chat-rail-backdrop");
  if (chatRail) chatRail.classList.remove("mobile-open");
  if (chatBackdrop) chatBackdrop.classList.remove("open");

  renderChatThreadsBar();
  await loadMessages();
};

async function createNewChatThread(isLocked = false, isEphemeral = false) {
  const myProfile =
    (Array.isArray(userProfilesList) &&
      userProfilesList.find((p) => p.profile_id === (sessionCtx.profile_id || "usr-host"))) ||
    sessionCtx.active_profile;
  const prefName = resolvePreferredUserName(myProfile, "My");
  let defaultTitle = "New Chat";
  let defaultIcon = "💬";
  if (isEphemeral) {
    defaultTitle = `${prefName}'s Private Chat`;
    defaultIcon = "🕶️";
  } else if (isLocked) {
    defaultTitle = `${prefName}'s Locked Chat`;
    defaultIcon = "🔒";
  }

  const r = await apiFetch("/api/v1/chats", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      title: defaultTitle,
      is_locked: Boolean(isLocked || isEphemeral),
      is_ephemeral: Boolean(isEphemeral),
      icon: defaultIcon,
    }),
  });
  if (!r.ok) return;
  const data = await r.json();
  if (Array.isArray(data.chats)) {
    chatThreadsList = data.chats;
  }
  if (data.chat && data.chat.chat_id) {
    activeChatId = data.chat.chat_id;
    localStorage.setItem("jarvis_active_chat_id", activeChatId);
    highestRenderedMessageId = 0;
    const chatRail = document.getElementById("chat-left-rail");
    const chatBackdrop = document.getElementById("chat-rail-backdrop");
    if (chatRail) chatRail.classList.remove("mobile-open");
    if (chatBackdrop) chatBackdrop.classList.remove("open");
    renderChatThreadsBar();
    await loadMessages();
    const promptIn = document.getElementById("prompt-input");
    if (promptIn) promptIn.focus();
  }
}

function openIndividualChatSettingsModal() {
  const activeThread = chatThreadsList.find((c) => c.chat_id === activeChatId);
  if (!activeThread) return;

  const isMainChat = activeThread.chat_id === "chat-main";
  const modal = document.getElementById("chat-settings-modal");
  const titleIn = document.getElementById("chat-settings-title-input");
  const iconIn = document.getElementById("chat-settings-icon-input");
  const lockRow = document.getElementById("chat-settings-lock-row");
  const lockCheck = document.getElementById("chat-settings-locked-checkbox");
  const ephemeralRow = document.getElementById("chat-settings-ephemeral-row");
  const ephemeralCheck = document.getElementById("chat-settings-ephemeral-checkbox");
  const ownerBadge = document.getElementById("chat-settings-owner-badge");
  const btnDeleteModal = document.getElementById("btn-delete-chat-modal");
  const pickerGrid = document.getElementById("chat-icon-picker-grid");

  const currentIcon =
    (activeThread.icon && activeThread.icon.trim()) ||
    (activeThread.is_ephemeral ? "🕶️" : activeThread.is_locked ? "🔒" : "💬");

  if (titleIn) titleIn.value = activeThread.title || "Chat";
  if (iconIn) iconIn.value = currentIcon;
  if (lockRow) {
    lockRow.style.display = isMainChat ? "none" : "flex";
  }
  if (lockCheck) {
    lockCheck.checked = isMainChat ? false : Boolean(activeThread.is_locked);
    lockCheck.disabled = isMainChat || Boolean(activeThread.is_ephemeral);
  }
  if (ephemeralRow) {
    ephemeralRow.style.display = isMainChat ? "none" : "flex";
  }
  if (ephemeralCheck) {
    ephemeralCheck.checked = isMainChat ? false : Boolean(activeThread.is_ephemeral);
    ephemeralCheck.disabled = isMainChat;
  }
  if (ownerBadge) {
    if (isMainChat) {
      ownerBadge.textContent = "🌐 SHARED";
    } else if (activeThread.is_ephemeral) {
      ownerBadge.textContent = `🕶️ PRIVATE INCOGNITO (${(activeThread.owner_name || "OWNER").toUpperCase()})`;
    } else if (activeThread.is_locked) {
      ownerBadge.textContent = `🔒 LOCKED (${(activeThread.owner_name || "OWNER").toUpperCase()})`;
    } else {
      ownerBadge.textContent = "🌐 SHARED";
    }
  }
  if (pickerGrid) {
    pickerGrid.querySelectorAll(".chat-icon-choice").forEach((b) => {
      b.classList.toggle("selected", b.getAttribute("data-icon") === currentIcon);
    });
  }
  const btnClearModal = document.getElementById("btn-clear-chat-messages");
  if (btnClearModal) {
    btnClearModal.style.display = isMainChat ? "none" : "inline-block";
  }
  if (btnDeleteModal) {
    const myProfId = sessionCtx.profile_id || "usr-host";
    const canDelete =
      !isMainChat &&
      (sessionCtx.is_host || activeThread.owner_profile_id === myProfId);
    btnDeleteModal.style.display = canDelete ? "inline-block" : "none";
  }
  if (modal) modal.classList.add("open");
}

async function saveIndividualChatSettings(e) {
  e.preventDefault();
  const activeThread = chatThreadsList.find((c) => c.chat_id === activeChatId);
  if (!activeThread) return;

  const isMainChat = activeThread.chat_id === "chat-main";
  const titleIn = document.getElementById("chat-settings-title-input");
  const iconIn = document.getElementById("chat-settings-icon-input");
  const lockCheck = document.getElementById("chat-settings-locked-checkbox");
  const ephemeralCheck = document.getElementById("chat-settings-ephemeral-checkbox");

  const newTitle = (titleIn && titleIn.value.trim()) || activeThread.title || "Chat";
  const newEphemeral = isMainChat ? false : Boolean(ephemeralCheck && ephemeralCheck.checked);
  const newLocked = isMainChat ? false : (newEphemeral || Boolean(lockCheck && lockCheck.checked));
  const newIcon =
    (iconIn && iconIn.value.trim()) || (newEphemeral ? "🕶️" : newLocked ? "🔒" : "💬");

  const r = await apiFetch(`/api/v1/chats/${encodeURIComponent(activeChatId)}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      title: newTitle,
      icon: newIcon,
      is_locked: newLocked,
      is_ephemeral: newEphemeral,
    }),
  });
  if (r.ok) {
    const data = await r.json();
    if (Array.isArray(data.chats)) {
      chatThreadsList = data.chats;
    }
    renderChatThreadsBar();
    await loadMessages();
    const modal = document.getElementById("chat-settings-modal");
    if (modal) modal.classList.remove("open");
  }
}

async function clearActiveChatMessagesFromModal() {
  const activeThread = chatThreadsList.find((c) => c.chat_id === activeChatId);
  if (!activeThread || activeThread.chat_id === "chat-main") return;
  if (
    !window.confirm(
      `Clear all messages in "${activeThread.title || "this chat"}"?`
    )
  ) {
    return;
  }
  const r = await apiFetch(
    `/api/v1/messages?chat_id=${encodeURIComponent(activeChatId)}`,
    { method: "DELETE" }
  );
  if (r.ok) {
    renderedMessageIds.clear();
    highestRenderedMessageId = 0;
    await loadMessages();
    await loadChatThreads();
    const modal = document.getElementById("chat-settings-modal");
    if (modal) modal.classList.remove("open");
  }
}

async function deleteActiveChat() {
  const activeThread = chatThreadsList.find((c) => c.chat_id === activeChatId);
  if (!activeThread || activeThread.chat_id === "chat-main") return;
  if (
    !window.confirm(
      `Delete chat "${activeThread.title}" and all its messages?`
    )
  ) {
    return;
  }
  const r = await apiFetch(`/api/v1/chats/${encodeURIComponent(activeChatId)}`, {
    method: "DELETE",
  });
  if (!r.ok) return;
  const data = await r.json();
  if (Array.isArray(data.chats)) {
    chatThreadsList = data.chats;
  }
  activeChatId = "chat-main";
  localStorage.setItem("jarvis_active_chat_id", activeChatId);
  highestRenderedMessageId = 0;
  renderChatThreadsBar();
  await loadMessages();
}

async function loadMessages() {
  const r = await apiFetch(
    `/api/v1/messages?chat_id=${encodeURIComponent(activeChatId)}`
  );
  if (r.status === 403 && activeChatId !== "chat-main") {
    activeChatId = "chat-main";
    localStorage.setItem("jarvis_active_chat_id", activeChatId);
    await loadChatThreads();
    return loadMessages();
  }
  if (!r.ok) return;
  const msgs = await r.json();
  const stream = document.getElementById("chat-stream");
  stream.innerHTML = "";
  renderedMessageIds.clear();
  highestRenderedMessageId = 0;
  hideNewMessageScrollIndicator();

  const activeThread = chatThreadsList.find((c) => c.chat_id === activeChatId);
  const isLocked = Boolean(activeThread && activeThread.is_locked);
  const isEphemeral = Boolean(activeThread && activeThread.is_ephemeral);
  const threadTitle = (activeThread && activeThread.title) || "Main Neural Channel";

  if (msgs.length === 0) {
    let badgeText = "💬 J.A.R.V.I.S. // NEURAL CHANNEL";
    let statusText = "SHARED CHANNEL";
    let bodyText = `Channel <b>${escapeHtml(threadTitle)}</b> is ready. Send a prompt below, or click the <b>⚙️</b> gear icon on the left chat rail to set a custom icon, rename this chat, or lock it to your profile.`;

    if (isEphemeral) {
      badgeText = "🕶️ PRIVATE INCOGNITO CHANNEL — NO PERSISTENT MEMORY";
      statusText = "RAM ONLY (VOLATILE)";
      bodyText = `This conversation (<b>${escapeHtml(threadTitle)}</b>) is in <b>Private Incognito Mode</b>. Messages are kept exclusively in temporary RAM and are <b>never written to persistent disk memory</b>. Tasks, memories, and personal traits are isolated and will not be stored. When the server restarts, this chat and its messages vanish completely.`;
    } else if (isLocked) {
      badgeText = "🔒 PRIVATE PROFILE-LOCKED CHANNEL";
      statusText = `LOCKED TO ${escapeHtml((activeThread.owner_name || "OWNER").toUpperCase())}`;
      bodyText = `This chat (<b>${escapeHtml(threadTitle)}</b>) is <b>locked to ${escapeHtml(activeThread.owner_name || "your profile")}</b>.`;
    }

    stream.innerHTML = `
      <div class="msg-card assistant-msg" id="welcome-card">
        <div class="msg-meta-bar">
          <span class="msg-badge">${badgeText} — ${escapeHtml(threadTitle.toUpperCase())}</span>
          <span>${statusText}</span>
        </div>
        <div class="msg-body">${bodyText}</div>
      </div>`;
    return;
  }
  msgs.forEach((m) => appendMessageCard(m, true));
  stream.scrollTop = stream.scrollHeight;
}

function updateLiveActivityBanner(busState, lastEvent) {
  const stream = document.getElementById("chat-stream");
  if (!stream) return;
  let banner = document.getElementById("live-bus-activity-card");
  const isBusy =
    busState &&
    busState !== "IDLE" &&
    busState !== "MAIN_READY" &&
    !busState.endsWith("_READY");

  if (!isBusy) {
    if (banner) banner.remove();
    return;
  }

  const wasNearBottom = isChatStreamNearBottom();
  const isNewBanner = !banner;
  if (!banner) {
    banner = document.createElement("div");
    banner.id = "live-bus-activity-card";
    banner.className = "msg-card assistant-msg";
    banner.style.borderColor = "var(--amber-pin)";
    banner.style.background = "linear-gradient(90deg, rgba(255,23,55,0.14), rgba(16,16,24,0.95))";
    stream.appendChild(banner);
  }
  banner.innerHTML = `
    <div style="display:flex; align-items:center; gap:10px; font-family:var(--font-mono); font-size:12px; color:var(--amber-pin);">
      <span class="pulse-dot"></span>
      <strong>⚡ J.A.R.V.I.S. ACTIVE ON BUS [${escapeHtml(busState)}]:</strong>
      <span style="color:var(--text-primary);">${escapeHtml(lastEvent || "Processing neural handoff...")}</span>
    </div>`;
  // Only auto-scroll if the banner was just inserted and the user wasn't scrolled up reading history
  if (isNewBanner && wasNearBottom) {
    stream.scrollTop = stream.scrollHeight;
  }
}

const streamBuffers = {};

function removeStreamingCards(streamId) {
  document
    .querySelectorAll(streamId ? `[data-stream-id="${streamId}"]` : ".streaming-card")
    .forEach((el) => el.remove());
  if (streamId) delete streamBuffers[streamId];
}

function handleChatStreamEvent(d) {
  if (!d || !sessionCtx.authenticated) return;
  if ((d.chat_id || "chat-main") !== activeChatId) return;
  const stream = document.getElementById("chat-stream");
  if (!stream) return;
  if (d.kind === "abort") {
    removeStreamingCards(d.stream_id);
    return;
  }
  if (!d.text) return;
  const wasNearBottom = isChatStreamNearBottom();
  let card = document.querySelector(`[data-stream-id="${d.stream_id}"]`);
  if (!card) {
    const welcome = document.getElementById("welcome-card");
    if (welcome) welcome.remove();
    const banner = document.getElementById("live-bus-activity-card");
    if (banner) banner.remove();
    card = document.createElement("div");
    card.className = "msg-card assistant-msg streaming-card";
    card.setAttribute("data-stream-id", d.stream_id);
    card.innerHTML = `
      <div class="msg-meta-bar"><span class="msg-badge">MODULE: MAIN // STREAMING…</span></div>
      <div class="msg-body"></div>`;
    stream.appendChild(card);
    streamBuffers[d.stream_id] = "";
  }
  streamBuffers[d.stream_id] = (streamBuffers[d.stream_id] || "") + d.text;
  card.querySelector(".msg-body").innerHTML = formatMarkdownLite(streamBuffers[d.stream_id]);
  if (wasNearBottom) stream.scrollTop = stream.scrollHeight;
}

function appendMessageCard(msg, isInitialLoad = false) {
  if (!msg) return;
  if (!isInitialLoad && msg.role === "assistant") removeStreamingCards();
  if (msg.id && renderedMessageIds.has(msg.id)) {
    return;
  }
  if (msg.id) {
    renderedMessageIds.add(msg.id);
    if (msg.id > highestRenderedMessageId) {
      highestRenderedMessageId = msg.id;
    }
  }

  const stream = document.getElementById("chat-stream");
  const wasNearBottom = isInitialLoad || isChatStreamNearBottom();

  const welcome = document.getElementById("welcome-card");
  if (welcome) welcome.remove();
  const activeBanner = document.getElementById("live-bus-activity-card");
  if (activeBanner) activeBanner.remove();

  const div = document.createElement("div");
  const isUser = msg.role === "user";
  div.className = `msg-card ${isUser ? "user-msg" : "assistant-msg"}`;

  const meta = msg.metadata || {};
  const slotLabel = (meta.target_slot || (isUser ? "USER" : "MAIN")).toUpperCase();
  const modelLabel = meta.model_id || "";
  const sourceDevice = meta.source_device || "Host MacBook Pro";
  const rawProfName = meta.profile_name || "";
  const honorific = meta.honorific || "";
  const profName =
    rawProfName || honorific
      ? resolvePreferredUserName(
          { display_name: rawProfName, honorific },
          rawProfName || honorific
        )
      : "";
  const speedStr = meta.tokens_per_sec ? ` • ${meta.tokens_per_sec} tok/s` : "";
  const timeStr = meta.elapsed_sec ? ` • ${meta.elapsed_sec}s` : "";

  let extraHtml = "";
  if (Array.isArray(meta.life_actions) && meta.life_actions.length > 0) {
    const actionBadges = meta.life_actions
      .map((a) => {
        const label = (a.type || "action").replace("_", " ").toUpperCase();
        const itemText = (a.item && (a.item.title || a.item.content)) || "";
        return `📌 <strong>${escapeHtml(label)}:</strong> "${escapeHtml(itemText)}"`;
      })
      .join(" &nbsp;|&nbsp; ");
    extraHtml += `
      <div style="margin-top:8px; padding:7px 12px; background:rgba(255,159,28,0.12); border:1px solid var(--amber-pin); border-radius:var(--radius-sm); font-family:var(--font-mono); font-size:11px; color:var(--amber-pin); box-shadow:var(--shiny-specular);">
        ${actionBadges}
      </div>`;
    loadTasks();
    loadMemories();
  }
  if (Array.isArray(meta.learned_traits_added) && meta.learned_traits_added.length > 0) {
    extraHtml += `
      <div style="margin-top:8px; padding:7px 12px; background:rgba(0,229,163,0.08); border:1px solid var(--emerald-ok); border-radius:var(--radius-sm); font-family:var(--font-mono); font-size:11px; color:var(--emerald-ok); box-shadow:var(--shiny-specular);">
        🧬 <strong>USER PROFILE EVOLVED (${escapeHtml(profName || "User")}):</strong> ${escapeHtml(meta.learned_traits_added.join(" • "))}
      </div>`;
  }
  if (meta.translated_prompt) {
    extraHtml += `
      <div class="translated-prompt-box">
        <strong>🔄 PROMPT TRANSLATED BY MAIN MODEL FOR [${escapeHtml(slotLabel)}]:</strong><br/>
        ${escapeHtml(meta.translated_prompt)}
      </div>`;
  }

  if (meta.image_url) {
    extraHtml += `
      <div class="generated-img-wrap">
        <img src="${escapeHtml(meta.image_url)}" alt="Generated by Jarvis Diffusion Specialist" />
      </div>
      <div style="margin-top:8px;">
        <button type="button" class="btn-outline" style="padding:4px 10px; font-size:10px;" data-regen-prompt="${escapeHtml(meta.translated_prompt || "Regenerate the previous image with a fresh perspective")}" onclick="regenerateImageFromCard(this)">
          🔄 REGENERATE IMAGE
        </button>
      </div>`;
  }

  if (meta.swap_timeline && meta.swap_timeline.length > 0) {
    const stepsHtml = meta.swap_timeline
      .map(
        (s) => `
        <div class="swap-step-line">
          <span style="color:${s.status === "error" ? "var(--red-bright)" : "var(--emerald-ok)"};">●</span>
          <strong style="color:var(--amber-pin);">${escapeHtml(s.step)}:</strong>
          <span>${escapeHtml(s.detail)}</span>
        </div>`
      )
      .join("");
    extraHtml += `<div class="swap-trace-box"><div style="margin-bottom:4px; color:var(--red-bright); font-weight:700;">UNIFIED MEMORY SWAP &amp; HANDOFF TRACE:</div>${stepsHtml}</div>`;
  }

  const speakerTag = profName ? `👤 ${profName.toUpperCase()} // ${sourceDevice.toUpperCase()}` : sourceDevice.toUpperCase();
  const recipientTag = profName
    ? ` → 👤 ${profName}${honorific ? ` ("${honorific}")` : ""}`
    : "";
  const ephemeralTag = meta.is_ephemeral ? " [🕶️ RAM ONLY]" : "";
  const badgeTitle = isUser
    ? `COMMAND INPUT // ${escapeHtml(speakerTag)}${ephemeralTag}`
    : `MODULE: ${escapeHtml(slotLabel)} ${modelLabel ? `(${escapeHtml(modelLabel)})` : ""}${escapeHtml(recipientTag)}${ephemeralTag}`;

  div.innerHTML = `
    <div class="msg-meta-bar">
      <span class="msg-badge">${badgeTitle}</span>
      <span>${escapeHtml(speedStr + timeStr)}</span>
    </div>
    <div class="msg-body">${formatMarkdownLite(msg.content)}</div>
    ${extraHtml}
  `;
  stream.appendChild(div);
  if (wasNearBottom) {
    stream.scrollTop = stream.scrollHeight;
    hideNewMessageScrollIndicator();
  } else {
    showNewMessageScrollIndicator();
  }
}

window.regenerateImageFromCard = async function (btnEl) {
  const promptText = btnEl.getAttribute("data-regen-prompt") || "Regenerate the previous image";
  const input = document.getElementById("prompt-input");
  const routeSelect = document.getElementById("route-override");
  if (input && routeSelect) {
    input.value = `Generate an image: ${promptText}`;
    routeSelect.value = "diffusion";
    document.getElementById("chat-form").requestSubmit();
  }
};

async function onChatSubmit(e) {
  e.preventDefault();
  const input = document.getElementById("prompt-input");
  const routeSelect = document.getElementById("route-override");
  const btn = document.getElementById("btn-send");
  const prompt = input.value.trim();
  if (!prompt) return;

  const boundProfileId = sessionCtx.profile_id || "usr-host";
  input.value = "";
  btn.disabled = true;
  btn.textContent = "WORKING...";
  scrollToChatBottom(true);

  try {
    const r = await apiFetch("/api/v1/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        prompt,
        route_override: routeSelect.value,
        profile_id: boundProfileId,
        chat_id: activeChatId,
      }),
    });
    if (r.status === 401) {
      sessionCtx.authenticated = false;
      await detectDeviceAndApplyMode();
      return;
    }
    const reply = await r.json();
    appendMessageCard(reply);
  } catch (err) {
    appendMessageCard({
      role: "assistant",
      content: `Network/Server error: ${err.message}`,
      metadata: { target_slot: "error" },
    });
  } finally {
    btn.disabled = false;
    btn.textContent = "EXECUTE";
  }
}

/* ==================== SETTINGS & MODEL SELECTOR ==================== */
async function loadSettingsAndCatalog() {
  if (!(sessionCtx.is_host || sessionCtx.can_access_admin)) return;
  const [setRes, catRes] = await Promise.all([
    apiFetch("/api/v1/settings"),
    apiFetch("/api/v1/catalog"),
  ]);
  if (!setRes.ok || !catRes.ok) return;
  currentSettings = await setRes.json();
  catalogData = await catRes.json();

  updateTopICHeaderModels();
  renderModelSelectorGrid();
  renderGeneralSettingsForm();
  renderInstalledOllamaModels();
}

function updateTopICHeaderModels() {
  if (!currentSettings || !currentSettings.models) return;
  ["main", "coding", "diffusion", "reasoning"].forEach((slot) => {
    const el = document.getElementById(`ic-model-${slot}`);
    if (el && currentSettings.models[slot]) {
      el.textContent = currentSettings.models[slot].model_id;
    }
  });
}

function renderInstalledOllamaModels() {
  if (!catalogData) return;
  const list = catalogData.installed_ollama_models || [];
  const cntEl = document.getElementById("installed-ollama-count");
  if (cntEl) cntEl.textContent = `${list.length} INSTALLED IN OLLAMA`;
  const pills = document.getElementById("installed-models-pills");
  if (!pills) return;
  if (list.length === 0) {
    pills.innerHTML = `<span style="font-family:var(--font-mono); font-size:11px; color:var(--amber-pin);">
      ⚠️ 0 Ollama models downloaded yet. Click "⬇ Pull" on any recommended model card below.
    </span>`;
  } else {
    pills.innerHTML = list
      .map(
        (m) =>
          `<span class="chip-badge" style="padding:4px 8px;">✓ ${escapeHtml(m.name)} (${(
            (m.size || 0) /
            1024 ** 3
          ).toFixed(1)} GB)</span>`
      )
      .join("");
  }
}

function renderModelSelectorGrid() {
  const grid = document.getElementById("model-slots-grid");
  if (!grid || !currentSettings || !catalogData) return;

  const slotMeta = [
    {
      key: "main",
      title: "IC-01 // MAIN ORCHESTRATOR & ROUTER",
      desc: "Always-on daily assistant, prompt translator for specialists, and sanity-check error diagnostician.",
    },
    {
      key: "coding",
      title: "IC-02 // CODING SPECIALIST MODEL",
      desc: "Receives translated software engineering specs after Main Model unloads from Unified Memory.",
    },
    {
      key: "diffusion",
      title: "IC-03 // IMAGE DIFFUSION SPECIALIST",
      desc: "Receives translated visual prompts and renders images on Apple Metal MPS (`stabilityai/sdxl-turbo`).",
    },
    {
      key: "reasoning",
      title: "IC-04 // DEEP REASONING & MATH SPECIALIST",
      desc: "Chain-of-Thought specialist for formal verification, deep logic, and architecture planning.",
    },
  ];

  grid.innerHTML = slotMeta
    .map((sm) => {
      const cfg = currentSettings.models[sm.key] || {};
      const recs = catalogData.recommended[sm.key] || [];
      const cliPreview = (catalogData.llama_cpp_cli_previews || {})[sm.key] || "";

      const isDiffusion = sm.key === "diffusion";

      const providerOptions = isDiffusion
        ? `<option value="diffusion_mps" ${cfg.provider === "diffusion_mps" ? "selected" : ""}>PyTorch Apple Metal MPS (Diffusers SDXL-Turbo / SD1.5)</option>
           <option value="builtin_synth" ${cfg.provider === "builtin_synth" ? "selected" : ""}>Built-In Cyber-Synth Blueprint (Procedural Fallback)</option>`
        : `<option value="ollama" ${cfg.provider === "ollama" ? "selected" : ""}>Ollama (Dynamic Keep-Alive Memory Swap + Q8_0 KV)</option>
           <option value="llama_cpp" ${cfg.provider === "llama_cpp" ? "selected" : ""}>llama.cpp Server (--n-cpu-moe &amp; -ctk q8_0 flags)</option>`;

      const extraFields = isDiffusion
        ? `
          <div class="slot-param-grid">
            <div class="form-row">
              <label>Steps</label>
              <input type="number" class="form-input" id="slot-${sm.key}-steps" value="${cfg.steps ?? 4}" />
            </div>
            <div class="form-row">
              <label>Guidance</label>
              <input type="number" step="0.5" class="form-input" id="slot-${sm.key}-guidance" value="${cfg.guidance_scale ?? 0.0}" />
            </div>
            <div class="form-row">
              <label>Resolution</label>
              <input type="number" step="64" class="form-input" id="slot-${sm.key}-width" value="${cfg.width ?? 512}" />
            </div>
          </div>`
        : `
          <div class="slot-param-grid">
            <div class="form-row">
              <label>--n-cpu-moe (MoE RAM Layers)</label>
              <input type="number" class="form-input" id="slot-${sm.key}-ncmoe" value="${cfg.n_cpu_moe ?? 0}" />
            </div>
            <div class="form-row">
              <label>-ctk/-ctv (KV Cache Quant)</label>
              <select class="form-select" id="slot-${sm.key}-kv">
                <option value="q8_0" ${cfg.kv_cache_type === "q8_0" ? "selected" : ""}>q8_0 (8-bit Recommended)</option>
                <option value="q4_0" ${cfg.kv_cache_type === "q4_0" ? "selected" : ""}>q4_0 (4-bit Extreme)</option>
                <option value="f16" ${cfg.kv_cache_type === "f16" ? "selected" : ""}>f16 (Unquantized)</option>
              </select>
            </div>
            <div class="form-row">
              <label>Context Window</label>
              <input type="number" step="1024" class="form-input" id="slot-${sm.key}-ctx" value="${cfg.ctx_size ?? 8192}" />
            </div>
          </div>
          <div class="form-row">
            <label>Local .gguf File Path (Only required if Provider = llama.cpp)</label>
            <input type="text" class="form-input" id="slot-${sm.key}-gguf" value="${escapeHtml(cfg.gguf_path || "")}" placeholder="/Users/discotots/models/Qwen3-30B-A3B-Q4_K_M.gguf" />
          </div>
          <div style="font-family:var(--font-mono); font-size:10px; color:var(--text-muted); background:#060609; padding:8px 10px; border-radius:var(--radius-sm); border:1px solid #221117; margin-bottom:8px; word-break:break-all;">
            <strong style="color:var(--amber-pin);">Article CLI Equivalent:</strong> ${escapeHtml(cliPreview)}
          </div>`;

      const recsHtml = recs
        .map(
          (r) => `
          <div class="catalog-item">
            <div class="catalog-item-top">
              <span style="color:var(--text-primary); font-weight:600;">${escapeHtml(r.name)}</span>
              <span class="catalog-badge">${escapeHtml(r.badge)} • ${r.size_gb}GB • ${escapeHtml(r.speed_estimate)}</span>
            </div>
            <div style="font-size:11px; color:var(--text-secondary); line-height:1.4;">
              ${escapeHtml(r.description)}
            </div>
            <div class="catalog-item-bottom">
              <code style="font-family:var(--font-mono); font-size:10px; color:var(--red-bright);">${escapeHtml(r.id)}</code>
              <div class="btn-group">
                <button type="button" class="btn-outline" style="padding:4px 10px; font-size:11px;" onclick="selectRecommendedModel('${sm.key}', '${r.id}', '${r.backend}')">
                  USE IN SLOT
                </button>
                ${
                  r.backend === "ollama"
                    ? `<button type="button" class="btn-crimson" style="padding:4px 10px; font-size:11px;" onclick="pullOllamaModel('${r.id}')">⬇ PULL</button>`
                    : ""
                }
              </div>
            </div>
          </div>`
        )
        .join("");

      return `
        <div class="slot-config-card">
          <div class="slot-header">
            <span class="slot-title">${sm.title}</span>
            <button type="button" class="btn-outline" style="padding:4px 8px; font-size:10px;" onclick="runSanityCheck(['${sm.key}'])">
              ⚡ TEST SLOT
            </button>
          </div>
          <p style="font-size:11px; color:var(--text-secondary); margin-bottom:10px;">${sm.desc}</p>
          <div class="slot-field-grid">
            <div class="form-row">
              <label>Runtime Provider</label>
              <select class="form-select" id="slot-${sm.key}-provider">${providerOptions}</select>
            </div>
            <div class="form-row">
              <label>Selected Model ID / Tag</label>
              <input type="text" class="form-input" id="slot-${sm.key}-model" value="${escapeHtml(cfg.model_id || "")}" />
            </div>
          </div>
          ${extraFields}
          <div class="nav-section-label" style="margin-top:8px;">RECOMMENDED FOR M1 PRO 32GB:</div>
          <div class="catalog-pick-list">${recsHtml}</div>
        </div>`;
    })
    .join("");

  const notesBox = document.getElementById("hardware-notes-box");
  if (notesBox && catalogData.hardware) {
    notesBox.textContent = catalogData.hardware.architecture_notes;
  }
}

window.selectRecommendedModel = async function (slot, modelId, backend) {
  const provEl = document.getElementById(`slot-${slot}-provider`);
  const modEl = document.getElementById(`slot-${slot}-model`);
  if (provEl && (backend === "ollama" || backend === "builtin_synth" || backend === "diffusion_mps")) {
    provEl.value = backend;
  }
  if (modEl) {
    modEl.value = modelId;
  }
  await saveModelSlotsFromUI();
};

window.pullOllamaModel = async function (modelId) {
  const box = document.getElementById("pull-progress-box");
  const input = document.getElementById("pull-model-input");
  if (input) input.value = modelId;
  box.style.display = "block";
  box.textContent = `Initializing Ollama download stream for '${modelId}'...`;

  try {
    const response = await apiFetch("/api/v1/models/pull", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ model_id: modelId }),
    });
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      const chunk = decoder.decode(value, { stream: true });
      const lines = chunk.split("\n").filter((l) => l.startsWith("data: "));
      for (const line of lines) {
        const raw = line.replace("data: ", "").trim();
        try {
          const obj = JSON.parse(raw);
          if (obj.error) {
            box.textContent = `❌ Pull Error: ${obj.error}`;
          } else {
            const pct =
              obj.completed && obj.total
                ? ` (${Math.round((obj.completed / obj.total) * 100)}%)`
                : "";
            box.textContent = `⬇ Pulling ${modelId}: ${obj.status || "downloading"}${pct}`;
          }
        } catch (e) {}
      }
    }
    box.textContent = `✅ Model '${modelId}' pull stream finished. Refreshing catalog...`;
    await loadSettingsAndCatalog();
  } catch (err) {
    box.textContent = `❌ Pull request failed: ${err.message}`;
  }
};

async function saveModelSlotsFromUI() {
  if (!(sessionCtx.is_host || sessionCtx.can_access_admin)) return;
  const models = {};
  ["main", "coding", "reasoning"].forEach((slot) => {
    models[slot] = {
      provider: document.getElementById(`slot-${slot}-provider`).value,
      model_id: document.getElementById(`slot-${slot}-model`).value.trim(),
      n_cpu_moe: parseInt(document.getElementById(`slot-${slot}-ncmoe`).value || "0", 10),
      kv_cache_type: document.getElementById(`slot-${slot}-kv`).value,
      ctx_size: parseInt(document.getElementById(`slot-${slot}-ctx`).value || "8192", 10),
      gguf_path: document.getElementById(`slot-${slot}-gguf`).value.trim(),
      n_gpu_layers: 99,
    };
  });

  models.diffusion = {
    provider: document.getElementById("slot-diffusion-provider").value,
    model_id: document.getElementById("slot-diffusion-model").value.trim(),
    steps: parseInt(document.getElementById("slot-diffusion-steps").value || "4", 10),
    guidance_scale: parseFloat(document.getElementById("slot-diffusion-guidance").value || "0"),
    width: parseInt(document.getElementById("slot-diffusion-width").value || "512", 10),
    height: parseInt(document.getElementById("slot-diffusion-width").value || "512", 10),
  };

  const r = await apiFetch("/api/v1/settings", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ models }),
  });
  currentSettings = await r.json();
  updateTopICHeaderModels();
  appendLiveTrace("SETTINGS_SAVED", "Updated neural model slots & M1 Pro optimization flags");
}

function renderGeneralSettingsForm() {
  if (!currentSettings || !(sessionCtx.is_host || sessionCtx.can_access_admin)) return;
  document.getElementById("cfg-assistant-name").value = currentSettings.assistant_name || "J.A.R.V.I.S.";
  document.getElementById("cfg-user-name").value = currentSettings.user_name || "Sir";
  document.getElementById("cfg-system-persona").value = currentSettings.system_persona || "";
  const mm = currentSettings.memory_management || {};
  document.getElementById("cfg-unload-main").checked = mm.unload_main_on_handoff !== false;
  document.getElementById("cfg-reload-main").checked = mm.reload_main_after_handoff !== false;
  document.getElementById("cfg-ollama-host").value = mm.ollama_host || "http://127.0.0.1:11434";
  document.getElementById("cfg-llama-bin").value = mm.llama_server_bin || "llama-server";
}

async function saveGeneralSettingsFromUI() {
  if (!(sessionCtx.is_host || sessionCtx.can_access_admin)) return;
  const payload = {
    assistant_name: document.getElementById("cfg-assistant-name").value.trim(),
    user_name: document.getElementById("cfg-user-name").value.trim(),
    system_persona: document.getElementById("cfg-system-persona").value.trim(),
    memory_management: {
      unload_main_on_handoff: document.getElementById("cfg-unload-main").checked,
      reload_main_after_handoff: document.getElementById("cfg-reload-main").checked,
      ollama_host: document.getElementById("cfg-ollama-host").value.trim(),
      llama_server_bin: document.getElementById("cfg-llama-bin").value.trim(),
    },
  };
  const r = await apiFetch("/api/v1/settings", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  currentSettings = await r.json();
  appendLiveTrace("CORE_CONFIG_SAVED", "Updated Jarvis persona & Unified Memory unload/reload policy");
}

/* ==================== SANITY CHECK & AI ERROR DIAGNOSTICS ==================== */
window.runSanityCheck = async function (slots = null) {
  if (!(sessionCtx.is_host || sessionCtx.can_access_admin)) return;
  const container = document.getElementById("sanity-results-container");
  if (container) {
    container.innerHTML = `<div style="font-family:var(--font-mono); font-size:12px; color:var(--amber-pin); padding:10px;">
      ⚡ Probing configured neural models in Unified Memory &amp; collecting diagnostics via Main Model...
    </div>`;
  }

  const r = await apiFetch("/api/v1/sanity-check", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ slots }),
  });
  const report = await r.json();
  renderSanityReport(report);
  await loadSanityLogs();
};

function renderSanityReport(report) {
  const container = document.getElementById("sanity-results-container");
  if (!container || !report) return;

  const cardsHtml = (report.results || [])
    .map((res) => {
      const passed = res.ok;
      return `
        <div class="sanity-result-card ${passed ? "" : "failed"}">
          <div class="sanity-card-header">
            <strong>[${escapeHtml(res.slot.toUpperCase())}] ${escapeHtml(res.model_id)} (${escapeHtml(res.provider)})</strong>
            <span style="color:${passed ? "var(--emerald-ok)" : "var(--red-bright)"}; font-weight:800;">
              ${passed ? `✓ ONLINE (${res.latency_ms}ms)` : `✗ LOAD FAILED (${res.latency_ms}ms)`}
            </span>
          </div>
          ${
            !passed && res.raw_error
              ? `<div style="font-family:var(--font-mono); font-size:10px; color:#ff99a8; background:#060609; padding:8px 10px; border-radius:var(--radius-sm); margin-bottom:6px; border:1px solid rgba(255,23,55,0.3);">
                  <strong>Captured Error Reason:</strong> ${escapeHtml(res.raw_error)}
                 </div>`
              : ""
          }
          <div style="font-size:12px; color:var(--text-primary); line-height:1.5;">
            <strong style="color:var(--amber-pin);">J.A.R.V.I.S. Main Model Report:</strong> ${formatMarkdownLite(res.ai_explanation || "")}
          </div>
          ${
            !passed && res.provider === "ollama"
              ? `<div style="margin-top:8px;">
                   <button type="button" class="btn-crimson" style="padding:4px 10px; font-size:10px;" onclick="pullOllamaModel('${res.model_id}')">
                     ⬇ ONE-CLICK PULL '${escapeHtml(res.model_id)}' IN OLLAMA
                   </button>
                 </div>`
              : ""
          }
        </div>`;
    })
    .join("");

  container.innerHTML = cardsHtml;
}

async function loadSanityLogs() {
  if (!(sessionCtx.is_host || sessionCtx.can_access_admin)) return;
  const r = await apiFetch("/api/v1/sanity-logs");
  if (!r.ok) return;
  const logs = await r.json();
  const mini = document.getElementById("recent-sanity-mini");
  if (!mini) return;
  if (logs.length === 0) {
    mini.textContent = "No sanity checks logged yet.";
    return;
  }
  mini.innerHTML = logs
    .slice(0, 6)
    .map(
      (l) => `
      <div style="padding:5px 0; border-bottom:1px dashed #251118;">
        <span style="color:${l.status === "PASS" ? "var(--emerald-ok)" : "var(--red-bright)"}; font-weight:700;">
          [${escapeHtml(l.status)}]
        </span>
        <strong>${escapeHtml(l.slot.toUpperCase())}</strong> (${escapeHtml(l.model_id)})
      </div>`
    )
    .join("");
}

/* ==================== USER PROFILES & AI DOSSIERS ==================== */
function initUserProfileControls() {
  const btnNew = document.getElementById("btn-toggle-new-profile");
  const form = document.getElementById("profile-editor-form");
  const btnCancel = document.getElementById("btn-cancel-profile-edit");

  if (btnNew && form) {
    btnNew.addEventListener("click", () => {
      const myProfileId = sessionCtx.profile_id || "usr-host";
      openProfileEditor(myProfileId);
    });
  }

  if (btnCancel && form) {
    btnCancel.addEventListener("click", () => {
      form.style.display = "none";
      const errBox = document.getElementById("prof-form-error");
      if (errBox) {
        errBox.style.display = "none";
        errBox.textContent = "";
      }
    });
  }

  if (form) {
    form.addEventListener("submit", onSaveProfileForm);
  }
}

async function loadUserProfiles() {
  try {
    const r = await apiFetch("/api/v1/profiles");
    if (!r.ok) return;
    const data = await r.json();
    userProfilesList = data.profiles || [];
    renderUserProfilesUI(userProfilesList);
    if (sessionCtx.is_host && cachedRemoteDevices.length > 0) {
      renderPairedDevicesList(cachedRemoteDevices);
    }
  } catch (e) {}
}

function resolvePreferredUserName(profile, fallbackDeviceName = "Host Operator") {
  const genericDisplayNames = new Set([
    "primary creator (host)",
    "iphone operator",
    "android operator",
    "remote user",
    "host operator",
    "new user",
    "iphone",
    "android device",
    "android",
    "ipad",
  ]);
  const genericHonorifics = new Set([
    "sir",
    "chief",
    "friend",
    "companion",
    "user",
    "iphone",
    "android device",
    "android",
    "remote user",
    "",
  ]);

  const rawDisplay = ((profile && profile.display_name) || "").trim();
  const rawHonorific = ((profile && profile.honorific) || "").trim();

  if (rawHonorific && !genericHonorifics.has(rawHonorific.toLowerCase())) {
    return rawHonorific;
  }
  if (rawDisplay && !genericDisplayNames.has(rawDisplay.toLowerCase())) {
    return rawDisplay;
  }
  return rawHonorific || rawDisplay || fallbackDeviceName;
}

function syncActiveProfileSelect() {
  const myProfileId = sessionCtx.profile_id || "usr-host";
  const matchedProfile =
    (Array.isArray(userProfilesList) &&
      userProfilesList.find((p) => p.profile_id === myProfileId)) ||
    sessionCtx.active_profile ||
    null;

  const preferredName = resolvePreferredUserName(
    matchedProfile,
    sessionCtx.device_name || "Host Operator"
  );
  const displayName =
    (matchedProfile && matchedProfile.display_name) ||
    sessionCtx.device_name ||
    "Host Operator";
  const honorific =
    (matchedProfile && matchedProfile.honorific) || "Sir";

  if (matchedProfile) {
    sessionCtx.active_profile = matchedProfile;
  }

  const headerBadge = document.getElementById("header-user-badge");
  if (headerBadge) {
    headerBadge.innerHTML = `<span style="font-size:12px;">👤</span><span class="user-capsule-name" style="max-width:110px; overflow:hidden; text-overflow:ellipsis; white-space:nowrap;">${escapeHtml(preferredName)}</span>`;
    headerBadge.title = `Active User Persona: ${preferredName} ("${honorific}")`;
  }

  const promptInput = document.getElementById("prompt-input");
  if (promptInput) {
    promptInput.placeholder = `Command J.A.R.V.I.S. as ${preferredName} (e.g., 'Write a Swift iOS networking class' or 'Create an image of...')`;
  }
}

function renderUserProfilesUI(profiles) {
  syncActiveProfileSelect();
  const badge = document.getElementById("profiles-count-badge");
  if (badge) badge.textContent = `${profiles.length} PROFILES`;

  const grid = document.getElementById("user-profiles-grid");
  if (!grid) return;

  grid.innerHTML = profiles
    .map((p) => {
      const myProfileId = sessionCtx.profile_id || (sessionCtx.is_host ? "usr-host" : "");
      const isHost = Boolean(sessionCtx.is_host);
      const isActiveDeviceProf = Boolean(myProfileId && p.profile_id === myProfileId);
      // Each profile should only be allowed to edit their own profile, all others are locked.
      // The exception is the host computer, they can edit all details on all profiles.
      const canEditThisProfile = Boolean(isHost || isActiveDeviceProf);
      const traits = Array.isArray(p.learned_traits) ? p.learned_traits : [];
      const devs = Array.isArray(p.linked_devices) && p.linked_devices.length > 0
        ? p.linked_devices.join(", ")
        : "Unassigned / Manual";

      const traitsHtml =
        traits.length > 0
          ? traits
              .map(
                (t) =>
                  `<span style="display:inline-block; background:rgba(255,23,55,0.08); border:1px solid rgba(255,23,55,0.25); border-radius:var(--radius-pill); padding:3px 10px; font-size:11px; color:var(--text-primary); margin:2px 4px 2px 0;">• ${escapeHtml(
                    t
                  )}</span>`
              )
              .join("")
          : `<span style="color:var(--text-muted); font-size:11px;">Listening for personality &amp; preference signals...</span>`;

      const actionButtonsHtml = canEditThisProfile
        ? `
              <button
                type="button"
                class="btn-outline"
                style="padding:4px 10px; font-size:10px; border-color:var(--emerald-ok); color:var(--emerald-ok); border-radius:var(--radius-pill);"
                id="btn-analyze-${escapeHtml(p.profile_id)}"
                onclick="analyzeProfileHistory('${escapeHtml(p.profile_id)}')"
                title="Have Jarvis scan all past messages from this user and update their behavioral dossier"
              >
                🧠 AI Analyze History
              </button>
              <button
                type="button"
                class="btn-outline"
                style="padding:4px 10px; font-size:10px; border-radius:var(--radius-pill);"
                onclick="openProfileEditor('${escapeHtml(p.profile_id)}')"
              >
                ✏️ Edit
              </button>
              ${
                p.profile_id !== "usr-host" && isHost
                  ? `<button type="button" class="btn-outline" style="padding:4px 10px; font-size:10px; color:#ff8093; border-radius:var(--radius-pill);" onclick="deleteUserProfileById('${escapeHtml(
                      p.profile_id
                    )}')">✕</button>`
                  : ""
              }`
        : `<span class="chip-badge" style="color:var(--text-muted); border-color:#2b131b; border-radius:var(--radius-pill);">🔒 VIEW ONLY (LOCKED)</span>`;

      return `
        <div class="panel-box" style="border-color:${isActiveDeviceProf ? "var(--amber-pin)" : "var(--red-dim)"}; background:#09090f; margin-bottom:0;">
          <div style="display:flex; justify-content:space-between; align-items:flex-start; gap:8px; margin-bottom:8px; flex-wrap:wrap;">
            <div>
              <div style="display:flex; align-items:center; gap:8px; flex-wrap:wrap;">
                <span style="display:inline-block; width:10px; height:10px; border-radius:50%; background:${escapeHtml(
                  p.avatar_color || "#ff1737"
                )};"></span>
                <strong style="font-size:14px; color:var(--text-primary);">${escapeHtml(p.display_name)}</strong>
                <span class="chip-badge" style="color:var(--amber-pin); border-color:var(--amber-pin);">
                  Addresses As: "${escapeHtml(p.honorific)}"
                </span>
                ${
                  isActiveDeviceProf
                    ? `<span class="chip-badge" style="color:var(--emerald-ok); border-color:var(--emerald-ok);">● YOUR DEVICE PROFILE</span>`
                    : ""
                }
              </div>
              <div style="font-family:var(--font-mono); font-size:10px; color:var(--text-secondary); margin-top:4px;">
                Role: <b>${escapeHtml(p.role_relation)}</b> • Interactions: <b>${p.interaction_count || 0}</b> • Linked Devices: <code>${escapeHtml(devs)}</code>
              </div>
            </div>
            <div style="display:flex; gap:6px; flex-wrap:wrap; align-items:center;">
              ${actionButtonsHtml}
            </div>
          </div>

          <div style="background:rgba(6,6,10,0.9); border-left:3px solid var(--red-core); padding:10px 14px; border-radius:var(--radius-md); font-size:12px; color:var(--text-primary); line-height:1.55; margin-bottom:10px; box-shadow:var(--shiny-specular);">
            <div style="font-family:var(--font-mono); font-size:9.5px; color:var(--red-bright); font-weight:700; margin-bottom:3px; letter-spacing:0.5px;">
              🧠 J.A.R.V.I.S. BEHAVIORAL DOSSIER:
            </div>
            ${escapeHtml(p.bio_summary)}
          </div>

          <div style="display:grid; grid-template-columns:1fr; gap:8px; font-size:11px; margin-bottom:10px;">
            <div style="background:rgba(7,7,12,0.85); padding:8px 12px; border-radius:var(--radius-md); border:1px solid #1e1016; box-shadow:var(--shiny-specular);">
              <strong style="color:var(--amber-pin); font-family:var(--font-mono); font-size:10px;">🎭 DETECTED HUMOR &amp; VIBE:</strong>
              <span style="color:var(--text-secondary);"> ${escapeHtml(p.humor_and_tone)}</span>
            </div>
            <div style="background:rgba(7,7,12,0.85); padding:8px 12px; border-radius:var(--radius-md); border:1px solid #1e1016; box-shadow:var(--shiny-specular);">
              <strong style="color:var(--emerald-ok); font-family:var(--font-mono); font-size:10px;">🎯 J.A.R.V.I.S. RESPONSE STRATEGY:</strong>
              <span style="color:var(--text-secondary);"> ${escapeHtml(p.response_directive)}</span>
            </div>
          </div>

          <div>
            <div style="font-family:var(--font-mono); font-size:9px; color:var(--text-secondary); margin-bottom:4px;">
              🧬 LEARNED TRAITS, RUNNING GAGS &amp; INTERESTS:
            </div>
            <div>${traitsHtml}</div>
          </div>
        </div>`;
    })
    .join("");
}

window.openProfileEditor = function (profileId) {
  const myProfileId = sessionCtx.profile_id || (sessionCtx.is_host ? "usr-host" : "");
  const isHost = Boolean(sessionCtx.is_host);
  // Each profile is only allowed to edit their own profile; all others are locked.
  // The exception is the host computer, which can edit all details on all profiles.
  if (!isHost && profileId !== myProfileId) {
    alert("🔒 Profile Locked: You are only permitted to edit your own profile. Only the Host computer can edit all profiles.");
    return;
  }
  const prof = (userProfilesList || []).find((p) => p.profile_id === profileId);
  if (!prof) return;
  const form = document.getElementById("profile-editor-form");
  if (!form) return;

  const errBox = document.getElementById("prof-form-error");
  if (errBox) {
    errBox.style.display = "none";
    errBox.textContent = "";
  }

  document.getElementById("prof-edit-id").value = prof.profile_id;
  document.getElementById("prof-form-heading").textContent = `EDIT USER PROFILE // ${prof.display_name.toUpperCase()}${
    isHost && prof.profile_id !== myProfileId ? " (HOST COMPUTER OVERRIDE)" : ""
  }`;
  document.getElementById("prof-name-input").value = prof.display_name || "";
  document.getElementById("prof-honorific-input").value = prof.honorific || "";
  document.getElementById("prof-role-input").value = prof.role_relation || "";
  document.getElementById("prof-humor-input").value = prof.humor_and_tone || "";
  document.getElementById("prof-directive-input").value = prof.response_directive || "";
  document.getElementById("prof-bio-input").value = prof.bio_summary || "";
  document.getElementById("prof-traits-input").value = (prof.learned_traits || []).join("\n");
  const colorIn = document.getElementById("prof-color-input");
  if (colorIn) {
    colorIn.value = prof.avatar_color || "#ff1737";
  }

  form.style.display = "block";
  form.scrollIntoView({ behavior: "smooth", block: "nearest" });
};

async function onSaveProfileForm(e) {
  if (e && e.preventDefault) e.preventDefault();
  const form = document.getElementById("profile-editor-form");
  const saveBtn = document.getElementById("btn-save-profile") || (form ? form.querySelector('button[type="submit"]') : null);
  const errorBox = document.getElementById("prof-form-error");
  if (errorBox) {
    errorBox.style.display = "none";
    errorBox.textContent = "";
  }

  const editId = document.getElementById("prof-edit-id").value.trim();
  const nameVal = document.getElementById("prof-name-input").value.trim();
  const honorificVal = document.getElementById("prof-honorific-input").value.trim();

  if (!nameVal || !honorificVal) {
    if (errorBox) {
      errorBox.textContent = "❌ Display Name and Honorific are required fields.";
      errorBox.style.display = "block";
    }
    return;
  }

  const traitsRaw = document.getElementById("prof-traits-input").value;
  const learnedTraits = traitsRaw
    .split("\n")
    .map((s) => s.trim())
    .filter(Boolean);

  const colorIn = document.getElementById("prof-color-input");
  const payload = {
    display_name: nameVal,
    honorific: honorificVal,
    role_relation: document.getElementById("prof-role-input").value.trim(),
    humor_and_tone: document.getElementById("prof-humor-input").value.trim(),
    response_directive: document.getElementById("prof-directive-input").value.trim(),
    bio_summary: document.getElementById("prof-bio-input").value.trim(),
    learned_traits: learnedTraits,
    avatar_color: colorIn ? colorIn.value.trim() : undefined,
  };

  const originalBtnText = saveBtn ? saveBtn.textContent : "💾 SAVE USER PROFILE";
  if (saveBtn) {
    saveBtn.disabled = true;
    saveBtn.textContent = "💾 SAVING...";
  }

  const url = editId ? `/api/v1/profiles/${encodeURIComponent(editId)}` : "/api/v1/profiles";
  const method = editId ? "PATCH" : "POST";

  try {
    const r = await apiFetch(url, {
      method,
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });

    if (!r.ok) {
      let errMsg = `Failed to save profile (HTTP ${r.status})`;
      try {
        const errJson = await r.json();
        if (errJson && errJson.detail) {
          errMsg = typeof errJson.detail === "string" ? errJson.detail : JSON.stringify(errJson.detail);
        }
      } catch (_) {}
      if (errorBox) {
        errorBox.textContent = `❌ ${errMsg}`;
        errorBox.style.display = "block";
      } else {
        alert(errMsg);
      }
      return;
    }

    const data = await r.json();
    if (Array.isArray(data.profiles)) {
      userProfilesList = data.profiles;
      renderUserProfilesUI(userProfilesList);
    } else {
      await loadUserProfiles();
    }
    if (form) form.style.display = "none";
  } catch (err) {
    const msg = `Network error saving profile: ${err.message || err}`;
    if (errorBox) {
      errorBox.textContent = `❌ ${msg}`;
      errorBox.style.display = "block";
    } else {
      alert(msg);
    }
  } finally {
    if (saveBtn) {
      saveBtn.disabled = false;
      saveBtn.textContent = originalBtnText;
    }
  }
}

window.analyzeProfileHistory = async function (profileId) {
  const myProfileId = sessionCtx.profile_id || (sessionCtx.is_host ? "usr-host" : "");
  const isHost = Boolean(sessionCtx.is_host);
  if (!isHost && profileId !== myProfileId) {
    alert("🔒 Profile Locked: You can only analyze your own profile history. Only the Host computer can manage all profiles.");
    return;
  }
  const btn = document.getElementById(`btn-analyze-${profileId}`);
  if (btn) {
    btn.disabled = true;
    btn.textContent = "🧠 Analyzing Messages...";
  }
  try {
    const r = await apiFetch(`/api/v1/profiles/${encodeURIComponent(profileId)}/analyze`, {
      method: "POST",
    });
    if (!r.ok) {
      const err = await r.json().catch(() => ({}));
      alert(err.detail || "Failed to analyze profile history");
    } else {
      const data = await r.json();
      if (Array.isArray(data.profiles)) {
        userProfilesList = data.profiles;
        renderUserProfilesUI(userProfilesList);
      } else {
        await loadUserProfiles();
      }
    }
  } catch (e) {
    alert("Network error: " + (e.message || e));
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = "🧠 AI Analyze History";
    }
  }
};

window.deleteUserProfileById = async function (profileId) {
  if (!sessionCtx.is_host) {
    alert("🔒 Access Denied: Only the Host computer can delete user profiles.");
    return;
  }
  if (!confirm(`Are you sure you want to delete profile "${profileId}"?`)) return;
  try {
    const r = await apiFetch(`/api/v1/profiles/${encodeURIComponent(profileId)}`, { method: "DELETE" });
    if (r.ok) {
      await loadUserProfiles();
    } else {
      const err = await r.json().catch(() => ({}));
      alert(err.detail || "Failed to delete user profile.");
    }
  } catch (e) {
    alert("Network error deleting profile: " + (e.message || e));
  }
};

/* ==================== LIFE OS: TASKS, MEMORIES & BRIEFING ==================== */
async function loadTasks() {
  const r = await apiFetch("/api/v1/tasks");
  if (!r.ok) return;
  const tasks = await r.json();
  renderTasksList(tasks);
}

function renderTasksList(tasks) {
  const pending = tasks.filter((t) => !t.completed).length;
  const badge = document.getElementById("task-count-badge");
  if (badge) badge.textContent = `${pending} PENDING`;

  const container = document.getElementById("tasks-list");
  if (!container) return;
  container.innerHTML = tasks
    .map(
      (t) => `
      <div class="task-item ${t.completed ? "done" : ""}">
        <div style="display:flex; align-items:center; gap:10px;">
          <input type="checkbox" ${t.completed ? "checked" : ""} onchange="toggleTaskItem(${t.id})" />
          <div>
            <div style="font-size:13px; color:var(--text-primary);">${escapeHtml(t.title)}</div>
            <div style="font-family:var(--font-mono); font-size:10px; color:var(--text-muted);">
              ${escapeHtml(t.category)} • Due: ${escapeHtml(t.due_date)}
            </div>
          </div>
        </div>
        <div style="display:flex; align-items:center; gap:6px;">
          <span class="priority-tag priority-${escapeHtml(t.priority)}">${escapeHtml(t.priority)}</span>
          <button class="btn-outline" style="padding:2px 6px; font-size:10px;" onclick="deleteTaskItem(${t.id})">✕</button>
        </div>
      </div>`
    )
    .join("");
}

async function onAddTask(e) {
  e.preventDefault();
  const title = document.getElementById("task-title-input").value.trim();
  const priority = document.getElementById("task-priority-input").value;
  const due = document.getElementById("task-due-input").value.trim() || "Today";
  if (!title) return;

  await apiFetch("/api/v1/tasks", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ title, priority, due_date: due, category: "Life OS" }),
  });
  document.getElementById("task-title-input").value = "";
}

window.toggleTaskItem = async function (id) {
  await apiFetch(`/api/v1/tasks/${id}`, { method: "PATCH" });
};

window.deleteTaskItem = async function (id) {
  await apiFetch(`/api/v1/tasks/${id}`, { method: "DELETE" });
};

async function loadMemories() {
  const r = await apiFetch("/api/v1/memories");
  if (!r.ok) return;
  const mems = await r.json();
  renderMemoriesList(mems);
}

function renderMemoriesList(mems) {
  const container = document.getElementById("memories-list");
  if (!container) return;
  container.innerHTML = mems
    .map(
      (m) => `
      <div class="task-item">
        <div>
          <span class="chip-badge" style="margin-right:6px;">${escapeHtml(m.tag)}</span>
          <span style="font-size:12px;">${escapeHtml(m.content)}</span>
        </div>
        <button class="btn-outline" style="padding:2px 6px; font-size:10px;" onclick="deleteMemoryItem(${m.id})">✕</button>
      </div>`
    )
    .join("");
}

async function onAddMemory(e) {
  e.preventDefault();
  const content = document.getElementById("memory-content-input").value.trim();
  const tag = document.getElementById("memory-tag-input").value;
  if (!content) return;
  await apiFetch("/api/v1/memories", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ content, tag }),
  });
  document.getElementById("memory-content-input").value = "";
}

window.deleteMemoryItem = async function (id) {
  await apiFetch(`/api/v1/memories/${id}`, { method: "DELETE" });
};

async function onGenerateBriefing() {
  const box = document.getElementById("briefing-content");
  box.textContent = "Synthesizing executive briefing from your tasks, memories, and M1 Pro telemetry...";
  const r = await apiFetch("/api/v1/briefing");
  const data = await r.json();
  box.innerHTML = formatMarkdownLite(data.briefing || "");
}

/* ==================== HELPERS ==================== */
function escapeHtml(str) {
  return String(str || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function formatMarkdownLite(text) {
  let safe = escapeHtml(text);
  safe = safe.replace(/```([\s\S]*?)```/g, "<pre><code>$1</code></pre>");
  safe = safe.replace(/`([^`]+)`/g, "<code>$1</code>");
  safe = safe.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
  return safe;
}
